"""读取本会话的不可变业务快照，状态写入由根请求编排层负责。"""
from ..action.payloads import ClarifyInput
from ..core.sql_precheck import is_denied_question
from ..memory.base import BusinessReader


class ClarifierAgent:
    denied = staticmethod(is_denied_question)

    @staticmethod
    def semantics(question, business, schema):
        """受限角色不扩展元数据，避免提示或验证查询跨越授权范围。"""
        from ..verification.semantic_spec import resolve_spec
        return resolve_spec(question, business) if schema.supports_full_sales else None

    @staticmethod
    def record_resolution(outcome, event, merge_span):
        """记录澄清状态和条件来源字段，避免采集业务值。"""
        event["status"] = outcome.status.value
        plan = outcome.data
        if plan is None:
            return
        if plan.missing_fields:
            event["missing_fields"] = plan.missing_fields
        state = plan.pending.state if plan.pending else plan.state
        if state is not None:
            with merge_span() as merge:
                for kind in ("explicit", "inherited", "derived"):
                    merge[kind + "_fields"] = [s.field for s in state.sources if s.kind == kind]

    @staticmethod
    def resolve(execute, action, memory: BusinessReader, conv_id, question, *, turn=0, reference_date=None,
                timezone="Asia/Shanghai", allowed_columns=None, permission_version="orders-refunds-v1"):
        """按会话读取条件，交给澄清动作复核本轮权限并返回候选决策。"""
        snapshot = memory.snapshot(conv_id)
        return execute(action, ClarifyInput(
            question, confirmed_topic=snapshot.topic,
            confirmed=snapshot.confirmed, pending=snapshot.pending,
            turn=turn, reference_date=reference_date, timezone=timezone,
            allowed_columns=allowed_columns, permission_version=permission_version,
        ))
