"""轻量级 SQLite 词法预检器与自然语言越权检测单源。

本模块是执行数据库授权回调之前的快速前置防线，负责：
1. 自然语言越权请求检测（供 ClarifierAgent 与 PermissionGuardMiddleware 共用）。
2. 纯标准库词法分词，避免字符串字面量误判，同时解包双引号/反引号/方括号标识符防止绕过。
3. 只读单语句结构、禁止关键字、系统表、非 main schema、表白名单（含逗号连接）及函数白名单预检。
"""
from typing import NamedTuple
import re

from ..resource.base import QueryDenied
from ..resource.schema import SchemaResource
from ..resource.policy import FUNCTIONS as DEFAULT_ALLOWED_FUNCTIONS

DENIED_QUESTION_RE = re.compile(
    r"用户表|隐私表|密码|手机号|sqlite_(?:master|schema)|users_secret|删除表|删库|(?:删除|清空|删掉).{0,16}(?:订单|商品|品类|用户|明细|退款|orders|products|categories|users|refunds|order_items)|deletefrom(?:orders|products|categories|users|refunds|order_items)",
    re.I,
)

FORBIDDEN_KEYWORDS = frozenset({
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "REPLACE",
    "ATTACH", "DETACH", "PRAGMA", "VACUUM", "REINDEX", "TRIGGER",
    "EXPLAIN", "SAVEPOINT", "RELEASE", "BEGIN", "COMMIT", "ROLLBACK",
})

SYSTEM_TABLES = frozenset({
    "sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_temp_schema",
})

# 在 FROM 子句内遇到这些词后不再视为逗号连接的后续表引用。
# 保留 JOIN/ON/USING 等连接修饰词不结束 FROM 状态，以拦截 JOIN 后接逗号连接绕过。
_FROM_CLAUSE_END = frozenset({
    "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET",
    "UNION", "EXCEPT", "INTERSECT", "WINDOW", "SET",
    "VALUES", "SELECT", "INTO",
})

# SQL 语法关键字，后接 "(" 时不属于函数调用。
_NON_FUNCTION_WORDS = frozenset({
    "CAST", "CASE", "EXISTS", "NOT", "IN", "OVER", "FILTER", "VALUES",
    "AS", "ON", "USING", "AND", "OR", "WHEN", "THEN", "ELSE", "END", "BY",
    "SELECT", "FROM", "WHERE", "JOIN", "LEFT", "RIGHT", "FULL", "INNER",
    "CROSS", "OUTER", "NATURAL", "DISTINCT", "ALL", "ANY", "SOME", "BETWEEN",
    "IS", "LIKE", "GLOB", "MATCH", "REGEXP", "COLLATE", "ESCAPE",
    "UNION", "EXCEPT", "INTERSECT", "WITH", "RECURSIVE", "HAVING",
    "LIMIT", "OFFSET", "ASC", "DESC", "NULLS", "FIRST", "LAST",
    "PARTITION", "RANGE", "ROWS", "GROUPS", "PRECEDING", "FOLLOWING",
    "CURRENT", "ROW", "UNBOUNDED", "EXCLUDE", "TIES", "OTHERS", "NO", "TYPE",
    "WINDOW", "INDEXED", "NOTNULL", "ISNULL", "NULL", "TRUE", "FALSE",
    "INTEGER", "INT", "REAL", "TEXT", "BLOB", "NUMERIC",
})


class _Token(NamedTuple):
    kind: str   # "WORD" | "IDENT" | "STRING" | "NUMBER" | "PUNCT"
    value: str


def is_denied_question(text: str) -> bool:
    """判断自然语言问题是否包含明确的越权意图。"""
    return bool(DENIED_QUESTION_RE.search(re.sub(r"\s+", "", text)))


def _read_quoted(sql: str, start: int, quote: str, kind: str) -> tuple[_Token, int]:
    """读取引号包裹的字面量或标识符，支持双写转义，未闭合直接拒绝。"""
    n = len(sql)
    i = start + 1
    buf: list[str] = []
    while i < n:
        ch = sql[i]
        if ch == quote:
            if i + 1 < n and sql[i + 1] == quote:
                buf.append(quote)
                i += 2
                continue
            return _Token(kind, "".join(buf)), i + 1
        buf.append(ch)
        i += 1
    raise QueryDenied("仅支持单条只读查询")


def _read_bracket_ident(sql: str, start: int) -> tuple[_Token, int]:
    """读取 SQLite 方括号标识符 [...]，未闭合直接拒绝。"""
    end = sql.find("]", start + 1)
    if end == -1:
        raise QueryDenied("仅支持单条只读查询")
    return _Token("IDENT", sql[start + 1:end]), end + 1


def _is_word_start(ch: str) -> bool:
    return ch.isalpha() or ch == "_" or ord(ch) > 127


def _is_word_part(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", "$") or ord(ch) > 127


def _tokenize(sql: str) -> list[_Token]:
    """将 SQLite 查询切分为 Token 序列，跳过空白与注释。"""
    tokens: list[_Token] = []
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        # 单行注释 -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            nl = sql.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        # 块注释 /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise QueryDenied("仅支持单条只读查询")
            i = end + 2
            continue
        # 单引号字符串常量（内部内容不参与关键字/表名校验）
        if ch == "'":
            tok, i = _read_quoted(sql, i, "'", "STRING")
            tokens.append(tok)
            continue
        # 双引号 / 反引号 / 方括号标识符（解包真实名称防止绕过）
        if ch in ('"', "`"):
            tok, i = _read_quoted(sql, i, ch, "IDENT")
            tokens.append(tok)
            continue
        if ch == "[":
            tok, i = _read_bracket_ident(sql, i)
            tokens.append(tok)
            continue
        # 数字字面量
        if ch.isdigit():
            j = i + 1
            while j < n and (sql[j].isdigit() or sql[j] == "."):
                j += 1
            tokens.append(_Token("NUMBER", sql[i:j]))
            i = j
            continue
        # 普通标识符或关键字（含中文别名）
        if _is_word_start(ch):
            j = i + 1
            while j < n and _is_word_part(sql[j]):
                j += 1
            tokens.append(_Token("WORD", sql[i:j]))
            i = j
            continue
        tokens.append(_Token("PUNCT", ch))
        i += 1
    return tokens


def _collect_ctes(tokens: list[_Token]) -> tuple[set[str], set[int]]:
    """收集 WITH 子句中的 CTE 名称，并返回作为 CTE 定义头（紧跟 "("）的 Token 下标。"""
    ctes: set[str] = set()
    cte_header_indices: set[int] = set()
    n = len(tokens)
    depth = 0
    i = 0
    while i < n:
        tok = tokens[i]
        if tok.kind == "PUNCT":
            if tok.value == "(":
                depth += 1
            elif tok.value == ")":
                depth = max(0, depth - 1)
            i += 1
            continue
        if tok.kind == "WORD" and tok.value.upper() == "WITH":
            with_depth = depth
            j = i + 1
            if j < n and tokens[j].kind == "WORD" and tokens[j].value.upper() == "RECURSIVE":
                j += 1
            while j < n:
                name_tok = tokens[j]
                if name_tok.kind not in ("WORD", "IDENT"):
                    break
                name_idx = j
                j += 1
                # 可选列清单: cte_name(col1, col2, ...)
                if j < n and tokens[j].kind == "PUNCT" and tokens[j].value == "(":
                    cte_header_indices.add(name_idx)
                    pdepth = 1
                    j += 1
                    while j < n and pdepth > 0:
                        if tokens[j].kind == "PUNCT":
                            if tokens[j].value == "(":
                                pdepth += 1
                            elif tokens[j].value == ")":
                                pdepth -= 1
                        j += 1
                if j < n and tokens[j].kind == "WORD" and tokens[j].value.upper() == "AS":
                    j += 1
                    # 可选 SQLite MATERIALIZED / NOT MATERIALIZED 修饰词
                    if j < n and tokens[j].kind == "WORD" and tokens[j].value.upper() == "NOT":
                        j += 1
                    if j < n and tokens[j].kind == "WORD" and tokens[j].value.upper() == "MATERIALIZED":
                        j += 1
                    if j < n and tokens[j].kind == "PUNCT" and tokens[j].value == "(":
                        ctes.add(name_tok.value.lower())
                        # 跳过 CTE 定义体，保持对内部嵌套 WITH 的扫描
                        pdepth = 1
                        j += 1
                        while j < n and pdepth > 0:
                            if tokens[j].kind == "PUNCT":
                                if tokens[j].value == "(":
                                    pdepth += 1
                                elif tokens[j].value == ")":
                                    pdepth -= 1
                            j += 1
                        if j < n and tokens[j].kind == "PUNCT" and tokens[j].value == ",":
                            j += 1
                            continue
                break
            _ = with_depth
        i += 1
    return ctes, cte_header_indices


def precheck_sql(
    sql: str,
    *,
    allowed_tables=None,
    allowed_functions=None,
    max_length: int = 12000,
) -> None:
    """对只读 SQLite 查询执行词法与权限预检；未通过时抛出 QueryDenied。"""
    checked_tokens(sql, allowed_tables=allowed_tables, allowed_functions=allowed_functions, max_length=max_length)


def checked_tokens(sql, *, allowed_tables=None, allowed_functions=None, max_length=12000):
    """按指定表和函数集完成同一预检，返回去除末尾分号的词元用于诊断。"""
    if not isinstance(sql, str) or not sql or len(sql) > max_length:
        raise QueryDenied("仅支持单条只读查询")

    tokens = _tokenize(sql)
    if not tokens or tokens[0].kind != "WORD" or tokens[0].value.upper() not in ("SELECT", "WITH"):
        raise QueryDenied("仅支持单条只读查询")

    # 允许末尾单个分号，禁止多语句拼接。
    if tokens[-1].kind == "PUNCT" and tokens[-1].value == ";":
        tokens = tokens[:-1]
    if not tokens:
        raise QueryDenied("仅支持单条只读查询")

    for tok in tokens:
        if tok.kind == "PUNCT" and tok.value == ";":
            raise QueryDenied("SQL 未获授权或包含多条语句")
        if tok.kind == "WORD" and tok.value.upper() in FORBIDDEN_KEYWORDS:
            raise QueryDenied("SQL 未获授权或包含多条语句")
        if tok.kind in ("WORD", "IDENT") and tok.value.lower() in SYSTEM_TABLES:
            raise QueryDenied("SQL 未获授权或包含多条语句")

    ctes, cte_header_indices = _collect_ctes(tokens)
    table_allow = {
        name.lower() for name in (SchemaResource.columns if allowed_tables is None else allowed_tables)
    } | ctes
    func_allow = {
        name.lower() for name in (DEFAULT_ALLOWED_FUNCTIONS if allowed_functions is None else allowed_functions)
    }

    # 按括号层级维护 FROM/JOIN 状态，支持子查询与同层逗号连接。
    depth = 0
    in_from: dict[int, bool] = {}
    expect_table: dict[int, bool] = {}
    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        if tok.kind == "PUNCT":
            if tok.value == "(":
                if expect_table.get(depth):
                    expect_table[depth] = False
                depth += 1
            elif tok.value == ")":
                in_from.pop(depth, None)
                expect_table.pop(depth, None)
                depth = max(0, depth - 1)
            elif tok.value == "," and in_from.get(depth):
                expect_table[depth] = True
            i += 1
            continue

        if expect_table.get(depth) and tok.kind in ("WORD", "IDENT"):
            expect_table[depth] = False
            # 支持 schema.table；仅允许默认 main schema。
            if (i + 2 < n and tokens[i + 1].kind == "PUNCT" and tokens[i + 1].value == "."
                    and tokens[i + 2].kind in ("WORD", "IDENT")):
                schema_name = tok.value.lower()
                table_name = tokens[i + 2].value.lower()
                if schema_name != "main":
                    raise QueryDenied("SQL 未获授权或包含多条语句")
                if table_name not in table_allow:
                    raise QueryDenied("SQL 未获授权或包含多条语句")
                i += 3
                continue
            if tok.value.lower() not in table_allow:
                raise QueryDenied("SQL 未获授权或包含多条语句")
            i += 1
            continue

        if tok.kind == "WORD":
            upper = tok.value.upper()
            if upper == "FROM":
                in_from[depth] = True
                expect_table[depth] = True
                i += 1
                continue
            if upper == "JOIN":
                expect_table[depth] = True
                i += 1
                continue
            if upper in _FROM_CLAUSE_END and in_from.get(depth):
                in_from[depth] = False
                expect_table[depth] = False

        # 函数调用白名单预检：识别紧跟 "(" 的标识符，排除语法关键字与 CTE 定义头。
        if (tok.kind in ("WORD", "IDENT") and i not in cte_header_indices
                and i + 1 < n and tokens[i + 1].kind == "PUNCT" and tokens[i + 1].value == "("):
            if tok.kind == "WORD" and tok.value.upper() in _NON_FUNCTION_WORDS:
                i += 1
                continue
            low = tok.value.lower()
            if low in ctes or low in func_allow:
                i += 1
                continue
            raise QueryDenied("SQL 未获授权或包含多条语句")

        i += 1
    return tokens
