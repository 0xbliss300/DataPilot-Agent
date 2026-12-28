"""只在空的内存库编译 SQLite 候选。绝不在此执行候选或访问业务库。"""
from contextlib import closing
import sqlite3

from .sql_precheck import _collect_ctes, checked_tokens
from ..resource.dialect import FOREIGN_FUNCTIONS
from ..resource.errors import QueryDenied
from ..resource.schema import CATALOG
from ..resource.sqlite_db import authorize


def _column_code(message, tokens, schema):
    # 仅在 SQLite 已确认解析失败时细分原因。复杂作用域不猜测别名或列归属。
    if message.startswith("ambiguous column name:"):
        return "AMBIGUOUS_COLUMN"
    if not message.startswith("no such column:"):
        return None
    words = [t.value.lower() if t.kind in ("WORD", "IDENT") else "" for t in tokens]
    if words.count("select") != 1:
        return "UNKNOWN_COLUMN"
    name = message.partition(": ")[2].lower()
    prefix, _, column = name.rpartition(".")
    aliases = set()
    for i, word in enumerate(words[:-1]):
        if word not in ("from", "join"):
            continue
        j = i + 1
        if words[j] == "main" and j + 2 < len(words):
            j += 2
        table = words[j]
        if table not in schema.columns:
            continue
        j += 1
        if j < len(words) and words[j] == "as":
            j += 1
        alias = words[j] if j < len(words) else ""
        if alias in ("where", "group", "order", "limit", "join", "left", "inner", "on", "having"):
            alias = ""
        aliases.add(alias or table)
    if prefix and prefix not in aliases:
        return "UNKNOWN_ALIAS"
    if any(column in columns for columns in schema.columns.values()):
        return "COLUMN_TABLE_MISMATCH"
    return "UNKNOWN_COLUMN"


def diagnose(sql, schema, policy):
    """返回错误码和已知方言函数名。权限冲突抛 QueryDenied，未知语法交原执行器。"""
    # 仅诊断阶段识别异方言函数。诊断通过后仍需完整的原权限预检。
    tokens = checked_tokens(sql, allowed_tables=policy.allowed_tables,
                            allowed_functions=policy.allowed_functions | FOREIGN_FUNCTIONS)
    names = {t.value.lower() for t in tokens if t.kind in ("WORD", "IDENT")}
    tables = CATALOG[policy.dataset].tables
    # 提示词省略的表不等于禁止访问的表。共用 id/name 时按真实角色授权判断。
    hidden = {c.name for t in tables for c in t.columns if c.name not in policy.allowed_columns.get(t.name, ())}
    _, headers = _collect_ctes(tokens)
    foreign = next((t.value.lower() for i, (t, following) in enumerate(zip(tokens, tokens[1:]))
                    if i not in headers and t.kind in ("WORD", "IDENT") and t.value.lower() in FOREIGN_FUNCTIONS
                    and following == ("PUNCT", "(")), "")
    with closing(sqlite3.connect(":memory:")) as db:
        for table in tables:
            columns = ", ".join(f"{c.name} {c.dtype}" for c in table.columns)
            db.execute(f"CREATE TABLE {table.name} ({columns})")
        # 占位只让 EXPLAIN 能走完授权检查，业务连接从不注册这些函数。
        if foreign:
            for fn in FOREIGN_FUNCTIONS:
                db.create_function(fn, -1, lambda *args: None)

        def check(op, table, column, database, trigger):
            if op == sqlite3.SQLITE_FUNCTION and column.lower() in FOREIGN_FUNCTIONS:
                return sqlite3.SQLITE_OK
            return authorize(op, table, column, database, trigger, policy=policy)

        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 50)
        db.set_authorizer(check)
        try:
            plan = db.execute("EXPLAIN " + sql)
            # Python 3.11 的 SQLite 可将不存在的双引号列当作字符串常量。
            # 仅读取 EXPLAIN 指令，不执行计划。与单引号字面量重名时保守放行。
            quoted = {t.value for t in tokens if t.kind == "IDENT" and t.value.isidentifier()}
            quoted.difference_update(t.value for t in tokens if t.kind == "STRING")
            if quoted and any(row[1] == "String8" and row[5] in quoted for row in plan):
                if names & hidden:
                    raise QueryDenied("SQL 未获授权")
                return "UNKNOWN_COLUMN", ""
        except sqlite3.Error as exc:
            message = str(exc)
            # 未知列有时比授权回调更早报错。此时不允许受限列进入修订反馈。
            if (names & hidden or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_AUTH
                    or "authorized" in message or message.startswith("no such table:")
                    or isinstance(exc, sqlite3.ProgrammingError)):
                raise QueryDenied("SQL 未获授权") from None
            code = _column_code(message, tokens, schema)
            if code:
                return code, ""
            # 无法编译时不将未知错误降级为方言修复。
            return None
    if foreign in ("to_char", "date_format"):
        # 年、月维度不能混用。只对明确格式收窄示例。
        formats = {t.value.lower() for t in tokens if t.kind == "STRING"}
        if formats & {"yyyy", "%y"}:
            foreign = "year"
        elif formats & {"mm", "%m"}:
            foreign = "month"
    return ("DIALECT_MISMATCH", foreign) if foreign else None
