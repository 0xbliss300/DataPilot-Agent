"""识别演示库意图，仅返回待确认状态，由调用方更新会话。"""
import re

from .base import ActionOutput
from .payloads import ClarifyInput
from .results import ClarifyResult
from ..core.context import AgentContext
from ..core.sql_precheck import is_denied_question
from ..memory.session_memory import resolve_question


def _monthly(match, unit, question):
    # 同年省略的年份取目标年，不从跨轮历史中推算。
    return ActionOutput.success(ClarifyResult(
        target=f"{int(match[1]):04d}-{int(match[2]):02d}",
        baseline=f"{int(match[3] or match[1]):04d}-{int(match[4]):02d}",
        unit=unit, intent="monthly", resolved_question=question,
    ))


class ClarifyAction:
    name = "clarify"

    def run(self, context: AgentContext, payload: ClarifyInput) -> ActionOutput[ClarifyResult]:
        """按问题和本会话的待确认标记返回意图，权限拒绝优先。"""
        text = re.sub(r"\s+", "", payload.question).rstrip("？?。")
        pending = payload.pending_comparison
        if is_denied_question(text):
            return ActionOutput.denied("仅允许查询已授权的订单和退款字段。")
        if re.search(r"品类|商品分类|order_items|products", text, re.I):
            return ActionOutput.unsupported("当前演示库缺少商品和订单明细，暂不支持品类分析。")

        # 只接受完整匹配，避免丢弃用户附加的筛选条件。
        pair = r"(\d{4})年(0?[1-9]|1[0-2])月(?:比|相比|和|与)(?:(\d{4})年)?(0?[1-9]|1[0-2])月"
        report = re.fullmatch(pair + "订单退款净销售额汇总", text)
        if report:
            return _monthly(report, "经营汇总", payload.question)
        monthly = re.fullmatch(r"按月统计" + pair + r"的?净销售额(?:，列出月份和净销售额)?", text)
        if monthly:
            return _monthly(monthly, "月度", payload.question)
        comparison = re.fullmatch(pair + r"净销售额(?:下降|变化)(?:了)?多少[，,]?(?:按)?(百分比|金额)", text)
        if pending and not comparison:
            comparison = re.fullmatch(pair + r"[，,]?(?:按)?(百分比|金额)", text)
        if comparison:
            return _monthly(comparison, comparison[5], payload.question)
        if re.fullmatch(r"净销售额(?:下降|变化)了?多少", text) or (
                pending and re.fullmatch(pair + r"|百分比|金额", text)):
            missing = ("target", "baseline", "unit")
            if re.fullmatch(pair, text):
                missing = ("unit",)
            elif text in ("金额", "百分比"):
                missing = ("target", "baseline")
            return ActionOutput.need_clarification(
                "请给出目标月、基准月和单位，例如 2025年4月比3月，按百分比（或按金额）。",
                data=ClarifyResult(pending_comparison=True, intent="comparison", missing_fields=missing),
            )
        question = resolve_question(payload.confirmed_topic, payload.question)
        if question is None:
            return ActionOutput.need_clarification(
                "请补充年份和统计指标，例如 2025年4月净销售额。",
                data=ClarifyResult(intent="missing_topic", missing_fields=("confirmed_topic",)),
            )
        return ActionOutput.success(ClarifyResult(resolved_question=question))
