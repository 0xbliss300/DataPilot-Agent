"""独立于 Action 的资源标识与查询结果。"""
from dataclasses import dataclass
from enum import StrEnum


class ResourceType(StrEnum):
    SQL = "sql"
    SCHEMA = "schema"
    PROBE = "probe"
    TOOL = "tool"


@dataclass(frozen=True)
class ResourceInfo:
    name: str
    resource_type: ResourceType
    description: str
    version: str = "1"

    def __post_init__(self):
        if (type(self.name) is not str or not self.name.isidentifier()
                or not isinstance(self.resource_type, ResourceType)):
            raise ValueError("资源名称或类型无效")
        if type(self.description) is not str or type(self.version) is not str:
            raise ValueError("资源描述和版本必须为字符串")


@dataclass(frozen=True)
class QueryResult:
    """耗时为毫秒。空结果与含 NULL 的行不同。"""
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    elapsed_ms: float
