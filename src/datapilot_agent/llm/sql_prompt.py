"""本机 Chat Completions 提示。v1 保持训练模板逐字兼容。"""
import json
import re


_SUFFIX = "指标约束："


def semantic_rules(spec, schema):
    """只给必要的指标表达式和分组约束。未知问题返回已有的表字段提示。"""
    from ..verification.metrics import METRICS

    if spec is None:
        return schema.prompt_rules("schema-v2")
    metric = METRICS[spec.metric]
    rules = list(schema.rules)
    if spec.metric == "净销售额" and {"sum", "coalesce"} <= schema.functions:
        hint = "先按 order_id 分组退款，SUM(cents) AS amount，汇总表 r 左连接到 orders o。"
        if spec.dimension == "订单编号":
            hint += f"逐单净额用 {metric.per_order}。"
        else:
            hint += f"总净额用 {metric.expression}。"
        rules.append(_SUFFIX + hint)
    elif spec.metric == "退款次数" and spec.dimension == "订单编号" and "count" in schema.functions:
        hint = f"orders o 左连接 refunds r，按 o.id 分组，退款次数用 {metric.expression}。"
        if spec.sort:
            hint += "按 o.id " + ("降序" if spec.sort == "DESC" else "升序") + "排序。"
        rules.append(_SUFFIX + hint)
    else:
        rules.extend(spec.instructions())
    if spec.dimension == "月份":
        rules.extend(r for r in schema.prompt_rules("schema-v2") if r.startswith("SQLite 按月"))
    return rules


def build_prompt(request, version):
    """仅拼接授权元数据和既有修订契约，不引入预期结果。"""
    lines = ["只输出一条完整的 SQLite 查询，不加说明或代码围栏。"]
    question = request.question
    v3 = version.endswith("semantic-v3")
    # 未覆盖的意图回退到 v2 的字段裁剪，避免臆造指标定义。
    fallback = v3 and any(r.startswith(("orders.", "refunds.")) for r in request.rules)
    if v3 and not fallback:
        lines.extend(request.schema)
        for rule in request.rules:
            if rule.startswith((_SUFFIX, "SQLite 按")):
                question += " " + rule.removeprefix(_SUFFIX)
            else:
                lines.append(rule)
    elif fallback or version.endswith("schema-v2"):
        # 只对明确的订单查询缩小模型可见范围。保留权限校验时的完整授权快照。
        order_only = (not any("允许函数 " in r for r in request.rules)
                      and all(t.startswith(("orders(", "refunds(")) for t in request.schema)
                      and any(t.startswith("orders(") for t in request.schema)
                      and re.search(r"订单|下单|实付|orders|paid_cents", question, re.I)
                      and not re.search(r"退|净|扣|返款|返还|冲销|refund|\bnet\b", question, re.I))
        if order_only:
            lines.extend(t for t in request.schema if t.startswith("orders("))
            lines.extend(r for r in request.rules if r.startswith("orders.") and "refunds." not in r)
            lines.append("只用 orders 的授权字段，日期按下单日，整月范围左闭右开。")
            # 只提示当前分组维度。将格式约束紧跟问题，避免混用年、月表达式。
            for pattern, label in ((r"按年|每年|年份|年度", "按年"), (r"按月|每个?月|月份|月度|YYYY-MM", "按月")):
                if re.search(pattern, request.question, re.I):
                    for rule in request.rules:
                        if rule.startswith("SQLite " + label):
                            question += " " + rule
        else:
            lines.extend([*request.schema, *request.rules])
            lines.extend(["仅用 SQLite 和以上表列。字段必须属于对应表，有别名时使用别名.字段。",
                          "日期范围左闭右开。只输出一条只读 SELECT 或 WITH 查询。"])
    else:
        lines.extend([*request.schema, *request.rules])
    if request.feedback:
        lines.append("请修正上次查询：" + json.dumps(request.feedback, ensure_ascii=False))
    if request.feedback and request.feedback.get("code") == "DIALECT_MISMATCH":
        # 小模型容易照抄错误表达式，末尾只强调授权替代示例。
        question += " 请使用 SQLite 语法。" + request.feedback["hint"]
    lines.append("问题：" + question)
    return "\n".join(lines)
