"""冻结会话的 SQL、探针和本地工具角色绑定。"""
from dataclasses import dataclass, replace
from uuid import uuid4

from ..core.config import ExecutionConfig
from .base import SQLResource, resolve_sql_policy
from .errors import QueryDenied
from .pack import ResourcePack
from .policy import ResourcePolicy
from .probe import ProbeResource
from .registry import ResourceRegistry
from .schema import SchemaResource, SchemaSpec
from .tool import ToolResource, date_tools
from .types import ResourceType


@dataclass(frozen=True)
class SessionResources:
    sql_name: str
    analyst: ResourcePack
    verifier: ResourcePack | None
    local: ResourcePack
    policy: ResourcePolicy | None
    schema_spec: SchemaSpec
    execution: ExecutionConfig
    scope: str

    @property
    def resource(self) -> SQLResource:
        return self.analyst.get(self.sql_name, ResourceType.SQL)

    @property
    def schema(self) -> SchemaResource:
        schema = self.analyst.get(SchemaResource.info.name, ResourceType.SCHEMA)
        columns = {} if self.policy is None else self.policy.allowed_columns
        if (schema.functions != (self.policy.allowed_functions if self.policy else frozenset())
                or schema.allowed_columns() != columns
                or schema.describe() != self.schema_spec or schema.rules != self.schema_spec.rules):
            raise QueryDenied("会话元数据授权已变更，请重新绑定会话资源")
        return schema

    @property
    def probe(self) -> ProbeResource | None:
        if self.verifier is None:
            return None
        return self.verifier.get(ProbeResource.info.name, ResourceType.PROBE)

    @property
    def tools(self) -> ToolResource:
        return self.local.get(ToolResource.info.name, ResourceType.TOOL)

    def require_current(self):
        """包装器更改公开策略后，现有角色绑定不能继续使用。"""
        if resolve_sql_policy(self.resource) != self.policy:
            raise QueryDenied("SQL 资源策略已变更，请重新绑定会话资源")

    def require_sql(self):
        self.require_current()
        if self.policy is None or not self.schema.allowed_columns():
            raise QueryDenied("SQL 资源未授权查询字段")


def bind_session_resources(resource: SQLResource, execution: ExecutionConfig) -> SessionResources:
    """以 SQL 资源声明的授权作为上限，返回冻结的角色能力和执行限制。"""
    policy = resolve_sql_policy(resource)
    registry = ResourceRegistry()
    registry.register(resource)
    schema = SchemaResource({} if policy is None else policy.allowed_columns,
                            functions=policy.allowed_functions if policy else (), dataset=policy.dataset if policy else "demo")
    registry.register(schema)
    if policy is not None:
        execution = replace(execution, sql_timeout=min(execution.sql_timeout, policy.timeout_seconds),
                            max_rows=min(execution.max_rows, policy.max_rows))
        effective = replace(policy, timeout_seconds=execution.sql_timeout, max_rows=execution.max_rows)
        probe = ProbeResource(effective) if policy.dataset == "demo" else None
        if probe is not None:
            registry.register(probe)
    else:
        effective = ResourcePolicy(allowed_tables=frozenset(), allowed_functions=frozenset())
        probe = None
    tools = date_tools(effective)
    registry.register(tools)
    registry.freeze()

    analyst = registry.create_pack({resource.info.name, schema.info.name})
    verifier = None if probe is None else registry.create_pack({probe.info.name})
    local = registry.create_pack({tools.info.name})
    bindings = SessionResources(resource.info.name, analyst, verifier, local, policy, schema.describe(),
                                execution, uuid4().hex)
    bindings.require_current()
    return bindings
