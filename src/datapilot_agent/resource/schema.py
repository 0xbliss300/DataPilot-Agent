"""仅从可信元数据生成模型可见的表签名，不反射业务数据库。"""
from dataclasses import dataclass, replace
import re
from .commerce import VERSION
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


def _table(name, *fields):
    return TableSpec(name, (ColumnSpec("id", "INTEGER", "编号"), *(ColumnSpec(*f) for f in fields)), "id")


COMMERCE = SchemaSpec((
    _table("users", ("registered_day", "TEXT", "注册日"), ("region", "TEXT", "地区")),
    _table("categories", ("name", "TEXT", "品类名称")),
    _table("products", ("category_id", "INTEGER", "品类编号"), ("name", "TEXT", "商品名称")),
    _table("orders", ("user_id", "INTEGER", "用户编号"), ("day", "TEXT", "下单日 YYYY-MM-DD"),
           ("paid_cents", "INTEGER", "订单实付", "分")),
    _table("order_items", ("order_id", "INTEGER", "订单编号"), ("product_id", "INTEGER", "商品编号"),
           ("quantity", "INTEGER", "数量", "件"), ("paid_cents", "INTEGER", "明细总实付，已含数量，", "分")),
    _table("refunds", ("order_id", "INTEGER", "订单编号"), ("item_id", "INTEGER", "明细编号"),
           ("cents", "INTEGER", "成功退款", "分"), ("refund_day", "TEXT", "退款日")),
), tuple(RelationSpec(parent, "id", child, key, "one_to_many", "一对多") for parent, child, key in (
    ("users", "orders", "user_id"), ("categories", "products", "category_id"),
    ("orders", "order_items", "order_id"), ("products", "order_items", "product_id"),
    ("order_items", "refunds", "item_id"), ("orders", "refunds", "order_id"),
)), ("订单已支付，净额按下单日归属，金额返回整数分，日期左闭右开。",), VERSION)
CATALOG = MappingProxyType({"demo": SALES, "commerce": COMMERCE})


class SchemaResource:
    info = ResourceInfo("sales_schema", ResourceType.SCHEMA, "授权销售元数据", SALES.version)
    columns = _columns(SALES.tables)
    rules = SALES.rules

    @property
    def is_commerce(self):
        return self.info.version == VERSION

    @property
    def supports_full_sales(self):
        """内置汇总提示与完整销售模板均要求所有业务字段可见。"""
        return self.spec.version == SALES.version and self.columns == _columns(SALES.tables)

    def __init__(self, allowed=None, *, functions=None, dataset="demo"):
        """按列裁剪。任一端不可见时丢弃关系，不向受限角色发送全库业务规则。"""
        from .policy import FUNCTIONS
        self.functions = FUNCTIONS if functions is None else FUNCTIONS.intersection(functions)
        source = CATALOG[dataset]
        self.info = replace(type(self).info, version=source.version)
        allowed = _columns(source.tables) if allowed is None else allowed
        tables = []
        for table in source.tables:
            names = allowed.get(table.name, ())
            cols = tuple(c for c in table.columns if c.name in names)
            if cols:
                key = table.primary_key
                tables.append(TableSpec(table.name, cols, key if key in names else ""))
        self.columns = _columns(tables)
        relations = tuple(r for r in source.relations
                          if r.source_column in self.columns.get(r.source_table, ())
                          and r.target_column in self.columns.get(r.target_table, ()))
        self.rules = source.rules if self.columns == _columns(source.tables) else ("仅使用授权字段，信息不足时不得推断缺失数据。",)
        self.spec = SchemaSpec(tuple(tables), relations, self.rules, source.version)

    def for_question(self, question):
        """在已授权列上投影问题需要的连接路径，不能补回被移除的字段。"""
        if self.info.version != VERSION:
            return self
        names = set()
        if re.search("商品|产品|品类|分类|products|categories|order_items", question, re.I):
            names.update(("products", "order_items"))
            if re.search("品类|分类|categories", question, re.I):
                names.add("categories")
        if re.search("地区|用户|客户|注册|users|复购|购买人数", question, re.I):
            names.update(("users", "orders"))
        if not names or re.search("订单|下单|年|月|日|周|季度|orders|day", question, re.I):
            names.add("orders")
        if re.search("退|净|扣|refund|net", question, re.I):
            names.add("refunds")
        if names.isdisjoint(self.columns):
            names = set(self.columns)
        return SchemaResource({k: v for k, v in self.columns.items() if k in names},
                              functions=self.functions, dataset="commerce")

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
        if self.info.version == VERSION:
            return self.to_prompt().splitlines()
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
        if self.info.version == VERSION:
            lines.extend(COMMERCE.rules)
            lines.append("允许函数 " + ", ".join(sorted(self.functions)))
            grain = "order_items" if "order_items" in self.columns else "orders"
            if grain == "order_items" and "name" in self.columns.get("products", ()):
                lines.append("商品名格式为商品 A，按明细统计，不重复累计整单金额。")
            key = "item_id" if grain == "order_items" else "order_id"
            if ({key, "cents"} <= set(self.columns.get("refunds", ()))
                    and {"id", "paid_cents"} <= set(self.columns.get(grain, ()))):
                lines.append(f"净额用 {grain} 实付减退款，退款先按 {key} 汇总再左连接，未退款按零。")
            return "\n".join(lines)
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
