"""按能力分离协议，保留旧查询异常的导入路径。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable
from .types import QueryResult, ResourceInfo
from .errors import QueryDenied, QueryError, QueryTimeout

if TYPE_CHECKING:
    from .policy import ResourcePolicy


@runtime_checkable
class Resource(Protocol):
    @property
    def info(self) -> ResourceInfo: ...


@runtime_checkable
class SQLResource(Resource, Protocol):
    def execute(self, sql: str, *, timeout_seconds: float, max_rows: int) -> QueryResult:
        """执行只读查询。实现必须落实调用方传入的秒数和行数上限。"""
        ...


@runtime_checkable
class GovernedSQLResource(SQLResource, Protocol):
    """会话信任的只读查询能力。包装器须显式转发执行端的真实策略。"""

    @property
    def policy(self) -> ResourcePolicy: ...


def resolve_sql_policy(resource) -> ResourcePolicy | None:
    """解析资源公开声明的策略，拒绝冲突声明，不检查包装器内部对象。"""
    from .policy import ResourcePolicy
    from .schema import SchemaResource

    policy = getattr(resource, "policy", None)
    if policy is None:
        return None
    if not isinstance(policy, ResourcePolicy) or not isinstance(resource, GovernedSQLResource):
        raise QueryDenied("SQL 资源策略无效")
    schema = getattr(resource, "schema", None)
    if schema is not None:
        expected = SchemaResource(policy.allowed_columns, dataset=policy.dataset)
        if (not isinstance(schema, SchemaResource)
                or schema.info != expected.info or schema.describe() != expected.describe()
                or schema.allowed_columns() != expected.allowed_columns() or schema.rules != expected.rules):
            raise QueryDenied("SQL 资源声明的元数据与授权策略冲突")
    if (getattr(resource, "max_rows", policy.max_rows) != policy.max_rows
            or getattr(resource, "timeout_seconds", policy.timeout_seconds) != policy.timeout_seconds):
        raise QueryDenied("SQL 资源声明的执行限制与授权策略冲突")
    return policy


def validate_request_schema(request, schema, prompt_version):
    """受限请求的表签名与规则必须由会话授权生成，保留全量 v1 回放兼容。"""
    if not schema.allowed_columns():
        raise QueryDenied("SQL 资源未授权查询字段")
    if (not schema.supports_full_sales or prompt_version.endswith(("schema-v2", "semantic-v3"))) and (
        request.schema != schema.tables() or request.rules != schema.prompt_rules(prompt_version)
    ):
        raise ValueError("请求包含未授权的元数据")
