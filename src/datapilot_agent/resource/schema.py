"""仅从可信元数据生成模型可见的表签名，不反射业务数据库。"""
from dataclasses import dataclass
from types import MappingProxyType
from .types import ResourceInfo, ResourceType


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    dtype: str
    description: str
    unit: str = ""


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[ColumnSpec, ...]
    primary_key: str = ""


@dataclass(frozen=True)
class RelationSpec:
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    cardinality: str
    description: str


@dataclass(frozen=True)
class SchemaSpec:
    tables: tuple[TableSpec, ...]
    relations: tuple[RelationSpec, ...]
    rules: tuple[str, ...]
    version: str = "1"


SALES = SchemaSpec((
    TableSpec("orders", (ColumnSpec("id", "INTEGER", "订单编号"),
                         ColumnSpec("day", "TEXT", "下单日 YYYY-MM-DD"),
                         ColumnSpec("paid_cents", "INTEGER", "实付金额", "分")), "id"),
    TableSpec("refunds", (ColumnSpec("order_id", "INTEGER", "订单编号"),
                          ColumnSpec("cents", "INTEGER", "退款金额", "分"))),
), (RelationSpec("orders", "id", "refunds", "order_id", "one_to_many", "一笔订单可多次退款"),), (
    "order_id 对应 orders.id。",
    "日期按下单日，订单均已支付，金额单位为分。",
    "退款均成功，订单净额为实付减去该订单全部退款，未退款按零扣除。",
    "一笔订单可多次退款，净销售额按下单日归属，未记录退款时间。",
))


def _columns(tables):
    return MappingProxyType({t.name: tuple(c.name for c in t.columns) for t in tables})


class SchemaResource:
    info = ResourceInfo("sales_schema", ResourceType.SCHEMA, "授权销售元数据", SALES.version)
    columns = _columns(SALES.tables)
    rules = SALES.rules

    @property
    def supports_full_sales(self):
        """内置汇总提示与完整销售模板均要求所有业务字段可见。"""
        return self.columns == _columns(SALES.tables)

    def __init__(self, allowed=None, *, functions=None):
        """按列裁剪。任一端不可见时丢弃关系，不向受限角色发送全库业务规则。"""
        from .policy import FUNCTIONS
        self.functions = FUNCTIONS if functions is None else FUNCTIONS.intersection(functions)
        allowed = self.columns if allowed is None else allowed
        tables = []
        for table in SALES.tables:
            names = allowed.get(table.name, ())
            cols = tuple(c for c in table.columns if c.name in names)
            if cols:
                key = table.primary_key
                tables.append(TableSpec(table.name, cols, key if key in names else ""))
        self.columns = _columns(tables)
        relations = tuple(r for r in SALES.relations
                          if r.source_column in self.columns.get(r.source_table, ())
                          and r.target_column in self.columns.get(r.target_table, ()))
        self.rules = SALES.rules if self.columns == type(self).columns else ("仅使用授权字段，信息不足时不得推断缺失数据。",)
        self.spec = SchemaSpec(tuple(tables), relations, self.rules, SALES.version)

    def tables(self=None):
        """兼容既有 SchemaResource.tables() 和 v1 字段顺序。"""
        columns = SchemaResource.columns if self is None else self.columns
        return [f"{name}({','.join(names)})" for name, names in columns.items()]

    def get_table(self, name):
        for table in self.spec.tables:
            if table.name == name:
                return table
        raise KeyError("未授权表")

    def get_columns(self, name):
        return self.get_table(name).columns

    def allowed_columns(self):
        return self.columns

    def get_relations(self):
        return self.spec.relations

    def describe(self):
        return self.spec

    def prompt_rules(self, version):
        """显式选择 schema-v2 才增加结构化提示，保持 v1 回放逐字兼容。"""
        return self.to_prompt().splitlines() if version.endswith("schema-v2") else list(self.rules)

    def to_prompt(self):
        """扩展描述供显式选择新版提示的调用方使用，保留 v1 回放输入。"""
        from .dialect import example

        lines = []
        for table in self.spec.tables:
            for c in table.columns:
                key = " 主键" if table.primary_key == c.name else ""
                lines.append(f"{table.name}.{c.name} {c.dtype}{key} {c.description}{c.unit}")
        for r in self.spec.relations:
            lines.append(f"{r.source_table}.{r.source_column} -> {r.target_table}.{r.target_column} "
                         f"外键 {r.cardinality} {r.description}。")
        # 基础字段描述已包含单位、日期和关联关系，避免重复描述诱导无关 JOIN。
        if self.supports_full_sales:
            lines.append("订单均已支付。仅计算净额时先按订单汇总成功退款，再左连接订单，实付减退款，未退按零。")
            lines.append("订单数和实付金额只查 orders，不关联退款。")
        else:
            lines.extend(self.rules)
        for name, label in (("to_char", "按月"), ("year", "按年")):
            expr = example(name, self, self.functions)
            if expr:
                lines.append(f"SQLite {label}用 {expr}。")
        zero = example("nvl", self, self.functions)
        if zero and self.supports_full_sales:
            lines.append(f"未退款按零扣除可用 {zero}。")
        return "\n".join(lines)
