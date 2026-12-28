"""不可变授权上限。模型参数不能向默认授权集合添加表、字段或函数。"""
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping
from .schema import SchemaResource

FUNCTIONS = frozenset(("sum count avg min max total coalesce ifnull nullif round abs substr substring "
                       "strftime date datetime julianday lower upper length trim row_number rank dense_rank lag lead").split())


@dataclass(frozen=True)
class ResourcePolicy:
    allowed_tables: frozenset[str] = frozenset(SchemaResource.columns)
    allowed_columns: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: SchemaResource.columns)
    allowed_functions: frozenset[str] = FUNCTIONS
    allowed_tools: frozenset[str] = frozenset()
    max_rows: int = 100
    timeout_seconds: float = 2.0
    read_only: bool = True

    dataset: str = "demo"

    @classmethod
    def for_dataset(cls, dataset, **limits):
        """按可信数据集定义初始化权限上限，角色可进一步收紧。"""
        columns = SchemaResource(dataset=dataset).columns
        return cls(frozenset(columns), columns, dataset=dataset, **limits)

    def __post_init__(self):
        if (self.read_only is not True or type(self.max_rows) is not int or not 1 <= self.max_rows <= 100
                or type(self.timeout_seconds) not in (int, float) or not 0 < self.timeout_seconds <= 2):
            raise ValueError("资源必须只读且限制在 2 秒、100 行以内")
        tables, funcs = frozenset(self.allowed_tables), frozenset(self.allowed_functions)
        source = SchemaResource(dataset=self.dataset).columns
        if not tables <= source.keys() or not funcs <= FUNCTIONS:
            raise ValueError("超出表或函数授权范围")
        columns = {}
        for name, values in self.allowed_columns.items():
            names = frozenset(values)
            if name not in source or not names <= set(source[name]):
                raise ValueError("超出字段授权范围")
            if name in tables and names:
                columns[name] = tuple(c for c in source[name] if c in names)
        object.__setattr__(self, "allowed_tables", frozenset(columns))
        object.__setattr__(self, "allowed_columns", MappingProxyType(columns))
        object.__setattr__(self, "allowed_functions", funcs)
        object.__setattr__(self, "allowed_tools", frozenset(self.allowed_tools))

    def restrict(self, other):
        """角色策略与请求策略取交集，无法恢复已移除的字段。"""
        return ResourcePolicy(self.allowed_tables & other.allowed_tables,
                              {t: set(cols).intersection(other.allowed_columns.get(t, ()))
                               for t, cols in self.allowed_columns.items()},
                              self.allowed_functions & other.allowed_functions,
                              self.allowed_tools & other.allowed_tools,
                              min(self.max_rows, other.max_rows), min(self.timeout_seconds, other.timeout_seconds),
                              dataset=self.dataset)
