"""生命周期中间件：追踪、预算、契约、动作权限预检与异常分类。"""
from contextlib import nullcontext
import re

from ..resource.base import QueryDenied
from ..resource.schema import SchemaResource

ALLOWED_ACTIONS = frozenset({"clarify", "sql", "verify", "render"})
FORBIDDEN_KEYWORDS = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|TRIGGER|LOAD_EXTENSION)\b",
    re.I,
)
SYSTEM_TABLES = re.compile(r"\bSQLITE_(?:TEMP_)?(?:MASTER|SCHEMA)\b", re.I)
CTE_NAMES = re.compile(
    r"(?:\bWITH\s+(?:RECURSIVE\s+)?|,)\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\([^)]*\))?\s+AS\s*\(",
    re.I,
)
TABLE_REFS = re.compile(r"\b(?:FROM|JOIN)\s+(?:main\.)?([a-zA-Z_][a-zA-Z0-9_]*)\b", re.I)
STRING_OR_COMMENT = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*.*?\*/",
    re.S,
)


def _strip_literals_and_comments(sql: str) -> str:
    """移除字面量与注释，避免字符串中的词误触发关键字检查或注释绕过前缀检查。"""
    return STRING_OR_COMMENT.sub(" ", sql)


class AgentMiddleware:
    def around(self, context, stage, **meta):
        return nullcontext()

    def before(self, context, request):
        pass

    def after(self, context, response):
        pass

    def before_action(self, context, action, payload):
        pass

    def after_action(self, context, action, output):
        pass

    def on_error(self, context, stage, exc) -> str | None:
        return None


class TracingMiddleware(AgentMiddleware):
    def __init__(self, tracer):
        self.tracer = tracer

    def around(self, context, stage, **meta):
        return self.tracer.span(
            context.request_id,
            stage,
            source=context.source,
            conv_id=context.conv_id,
            provider=context.provider,
            model_version=meta.pop("model_version", context.model_version),
            prompt_version=meta.pop("prompt_version", context.prompt_version),
            agent=meta.pop("agent", None),
            **meta,
        )

    def on_error(self, context, stage, exc):
        if isinstance(exc, TimeoutError):
            return "TIMEOUT"
        if isinstance(exc, QueryDenied):
            return "DENIED"
        return None


class BudgetGuardMiddleware(AgentMiddleware):
    """检查生成次数上限及单调时钟总截止时间，预算耗尽时在调用前拦截。"""

    def __init__(self, clock=None):
        self._clock = clock

    def _now(self):
        return None if self._clock is None else self._clock()

    def before(self, context, request):
        if not 1 <= request.attempt <= context.max_attempts <= 3:
            raise ValueError("Budget exceeded")
        context.stage_timeout(context.llm_timeout, now=self._now())

    def before_action(self, context, action, payload):
        if action in ("sql", "verify"):
            context.stage_timeout(context.sql_timeout, now=self._now())

    def on_error(self, context, stage, exc):
        if isinstance(exc, TimeoutError):
            return "TIMEOUT"
        if isinstance(exc, ValueError) and str(exc) == "Budget exceeded":
            return "BUDGET_EXHAUSTED"
        return None


class ContractGuardMiddleware(AgentMiddleware):
    def before(self, context, request):
        if (request.request_id != context.request_id or request.model_version != context.model_version
                or request.dialect != context.dialect or not request.schema or not request.rules
                or (request.attempt == 1) != (request.feedback is None)):
            raise ValueError("INVALID_INPUT")

    def after(self, context, response):
        if response.finish_reason != "stop":
            raise ValueError("TRUNCATED")
        if (response.request_id != context.request_id or response.model_version != context.model_version
                or not response.sql.strip() or response.source != context.source):
            raise ValueError("Invalid generation response")

    def on_error(self, context, stage, exc):
        if isinstance(exc, ValueError):
            text = str(exc)
            if text in ("INVALID_INPUT", "TRUNCATED"):
                return text
            if text == "Invalid generation response":
                return "INVALID_RESPONSE"
        return None


class PermissionGuardMiddleware(AgentMiddleware):
    """调用资源前检查动作与只读 SQL 权限。SQLite 授权回调作为兜底防线继续保留。"""

    def __init__(self, *, allowed_actions=ALLOWED_ACTIONS, allowed_tables=None):
        self.allowed_actions = frozenset(allowed_actions)
        self.allowed_tables = frozenset(
            SchemaResource.columns if allowed_tables is None else allowed_tables
        )

    def before_action(self, context, action, payload):
        if action not in self.allowed_actions:
            raise QueryDenied(f"动作未获授权：{action}")
        if action in ("sql", "verify") and isinstance(payload, str):
            self._check_sql(payload)

    def _check_sql(self, sql: str):
        if not sql or len(sql) > 12000 or not re.match(r"\s*(select|with)\b", sql, re.I):
            raise QueryDenied("仅支持单条只读查询")
        cleaned = _strip_literals_and_comments(sql).strip()
        if not re.match(r"(select|with)\b", cleaned, re.I):
            raise QueryDenied("仅支持单条只读查询")
        # 允许末尾单个分号，禁止多语句拼接。
        body = cleaned[:-1].rstrip() if cleaned.endswith(";") else cleaned
        if ";" in body:
            raise QueryDenied("SQL 未获授权或包含多条语句")
        if FORBIDDEN_KEYWORDS.search(body) or SYSTEM_TABLES.search(body):
            raise QueryDenied("SQL 未获授权或包含多条语句")
        ctes = {name.lower() for name in CTE_NAMES.findall(body)}
        allowed = {name.lower() for name in self.allowed_tables} | ctes
        for table in TABLE_REFS.findall(body):
            if table.lower() not in allowed:
                raise QueryDenied("SQL 未获授权或包含多条语句")

    def on_error(self, context, stage, exc):
        if isinstance(exc, QueryDenied):
            return "DENIED"
        return None
