"""纯澄清动作。只消费本轮输入及只读快照，无权执行查询或更新会话。"""
from dataclasses import replace
import re

from .base import ActionOutput
from .executor import ActionSpec
from .payloads import ClarifyInput
from .results import ClarifyResult
from ..core.context import AgentContext
from ..core.sql_precheck import is_denied_question
from ..memory.resolver import resolve_business
from ..memory.session_memory import FOLLOWUP, resolve_question
from ..memory.types import PendingClarification
from ..resource.schema import SchemaResource


def _prompt(state, missing):
    labels = {
        "metric": "统计指标", "target": "目标月（含年份）", "year": "年份",
        "baseline": "基准月（上月还是去年同期）", "comparison": "和去年同期还是去年全年比较",
        "unit": "单位（数量或百分比）" if state.metric == "订单数" else "单位（金额或百分比）",
    }
    return "请补充" + "、".join(labels[key] for key in missing) + "。"


def _resolved(state, question):
    target = state.target.start
    month = f"{target.year}年{target.month}月"
    if state.baseline:
        base = state.baseline.start
        return f"{month}比{base.year}年{base.month}月{state.metric}，按{state.unit}"
    prefix = {("日期",): "按日统计", ("月份",): "按月统计"}.get(state.dimensions, "")
    if state.display_unit == "元":
        return prefix + month + state.metric + "，请返回整数分"
    if state.is_followup or state.source("target").kind == "derived":
        return prefix + month + state.metric
    return question


class ClarifyAction:
    name = "clarify"

    def run(self, context: AgentContext, payload: ClarifyInput) -> ActionOutput[ClarifyResult]:
        """按条件返回拒绝、追问、取消或完整计划，未知复杂问题保持原文。"""
        text = re.sub(r"\s+", "", payload.question).rstrip("？?。")
        if is_denied_question(text):
            return ActionOutput.denied("仅允许查询已授权的订单和退款字段。")
        columns = payload.allowed_columns or {}
        if "order_items" in columns:
            from ..verification.commerce_spec import resolve
            from ..verification.commerce_reference import instruction
            from ..verification.commerce_spec import goal
            try:
                target = goal(text,context)
                if target:
                    if columns != SchemaResource(dataset="commerce").columns:
                        return ActionOutput.denied("当前授权不足以核对该分析。")
                    return ActionOutput.success(ClarifyResult(intent="commerce_plan",state=target,
                                                              resolved_question=text))
                analysis = resolve(text, payload, context.permission_version, context.snapshot_id)
            except ValueError:
                return ActionOutput.need_clarification("请提供有效的时间范围和排名数量。",
                                                       data=ClarifyResult(missing_fields=("target",)))
            if analysis:
                state, missing = analysis
                # 参考模板只在完整授权下启用，限制角色不能借提示或反馈获得隐藏列。
                if columns != SchemaResource(dataset="commerce").columns:
                    return ActionOutput.denied("当前授权不足以核对该分析。")
                if missing and state.metric:
                    return ActionOutput.need_clarification(missing, data=ClarifyResult(missing_fields=("scope",)))
                if missing:
                    return ActionOutput.need_clarification(missing, data=ClarifyResult(
                        missing_fields=("metric",),pending=PendingClarification(state,("metric",))))
                return ActionOutput.success(ClarifyResult(state=state, resolved_question=instruction(state),
                                                          cancel_pending=bool(payload.pending)))
        # 六表专用指标不能作为旧版订单口径的继承条件。
        if payload.confirmed and payload.confirmed.commerce_group:
            payload = replace(payload, confirmed=None)
        if payload.pending and payload.pending.state.commerce_group and not re.fullmatch(
                r"取消|算了|不用了|取消澄清|取消查询|取消刚才的问题|换个?话题|不查了|/cancel",text):
            payload = replace(payload, pending=None)
        if re.search(r"品类|商品|产品|order_items|products|categories", text, re.I):
            if not {"products", "order_items"} <= columns.keys():
                return ActionOutput.unsupported("当前演示库缺少商品和订单明细，暂不支持商品或品类分析。")
            # 商品条件不能被旧版月份解析器改写成全店查询。
            return ActionOutput.success(ClarifyResult(resolved_question=payload.question,
                                                      cancel_pending=bool(payload.pending)))
        if re.search(r"地区|购买人数|复购|用户数|客户数", text) and "users" not in columns:
            return ActionOutput.unsupported("当前演示库缺少用户维度。")
        if "refund_day" not in columns.get("refunds", ()) and re.search(r"退款时间|退款日|退款发生|退款月|退款成功日", text):
            return ActionOutput.unsupported("演示库未记录退款时间，仅支持按下单日归属退款。")
        cancel = bool(payload.pending)
        if re.fullmatch(r"取消|算了|不用了|取消澄清|取消查询|取消刚才的问题|换个?话题|不查了|/cancel", text):
            return ActionOutput.success(ClarifyResult(intent="cancel", cancel_pending=True))
        if re.fullmatch(r"(?:去年)?全年(?:比较|对比)?", text) and payload.pending and (
                payload.pending.state.comparison == "去年"):
            return ActionOutput.unsupported("暂不支持将单月与去年全年比较，可选择去年同期。")
        topic = re.match(r"^(?:换个?话题|新问题|另问|重新查询|(?:取消刚才的问题|算了|取消)[，,])[，,:：]?", text)
        if topic:
            text = text[topic.end():]
            payload = replace(payload, question=text, pending=None, confirmed=None, confirmed_topic=None,
                              pending_comparison=False)

        # 旧主题只用于保留复杂单月查询的附加条件。结构化状态优先。
        if not payload.confirmed and not payload.pending and FOLLOWUP.fullmatch(text):
            question = resolve_question(payload.confirmed_topic, text)
            if question is None:
                # 旧接口以 confirmed_topic 表示缺主题；实际待确认快照仍保留已指定的月。
                state, missing = resolve_business(text, payload, context.permission_version)
                return ActionOutput.need_clarification(
                    "请补充年份和统计指标，例如 2025年4月净销售额。",
                    data=ClarifyResult(intent="missing_topic", missing_fields=("confirmed_topic",),
                                       pending=PendingClarification(state, missing)),
                )
            if (is_denied_question(question) or context.permission_version != payload.permission_version or
                    context.permission_version != payload.confirmed_topic.permission_version or
                    payload.allowed_columns not in (None, SchemaResource.columns)):
                return ActionOutput.denied("历史条件不在授权范围内。")
            payload = replace(payload, question=question)
            text = re.sub(r"\s+", "", question).rstrip("？?。")
        try:
            result = resolve_business(text, payload, context.permission_version)
        except PermissionError:
            return ActionOutput.denied("当前授权不允许使用这些业务条件。")
        except ValueError:
            return ActionOutput.need_clarification("请提供有效的年份和月份。", data=ClarifyResult(
                intent="missing_topic", missing_fields=("target",)))
        if result is None:
            return ActionOutput.success(ClarifyResult(resolved_question=payload.question, cancel_pending=cancel))
        state, missing = result
        if state.dimensions == ("日期",) and state.comparison:
            return ActionOutput.unsupported("暂不支持按日比较两个月份。可先改为按月统计，再进行比较。")
        if missing:
            return ActionOutput.need_clarification(_prompt(state, missing), data=ClarifyResult(
                pending_comparison=bool(state.comparison), intent="comparison" if state.comparison else "missing_topic",
                missing_fields=missing, pending=PendingClarification(state, missing), cancel_pending=bool(topic),
            ))
        return ActionOutput.success(ClarifyResult(
            target=state.target.month, baseline=state.baseline.month if state.baseline else "",
            unit=state.unit, intent="monthly" if state.baseline else "query", state=state,
            resolved_question=_resolved(state, payload.question), cancel_pending=cancel,
        ))


def clarify_spec() -> ActionSpec[ClarifyInput, ClarifyResult]:
    """为当前执行器创建独立的澄清动作和输入输出规格。"""
    return ActionSpec(ClarifyAction(), ClarifyInput, ClarifyResult)
