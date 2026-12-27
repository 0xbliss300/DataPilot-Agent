"""为每个 SQL 请求装配动作及其输入输出契约。"""
from dataclasses import dataclass

from ..action.clarify_action import ClarifyAction, clarify_spec
from ..action.executor import ActionExecutor, ActionSpec
from ..action.monthly_action import MonthlyAction
from ..action.payloads import MonthlyInput, RenderInput, SQLInput, VerifyInput
from ..action.render_action import RenderAction
from ..action.results import MonthlyResult, QueryResult, RenderResult, ReviewDecision
from ..action.sql_action import SQLAction
from ..action.verify_action import VerifyAction
from ..resource.probe import ProbeResource


@dataclass(frozen=True)
class SQLActionBindings:
    executor: ActionExecutor
    sql: SQLAction
    verify: VerifyAction
    clarify: ClarifyAction
    monthly: MonthlyAction
    render: RenderAction


def bind_sql_actions(analyst, *, state, span, clock, policy, probe_resource=None) -> SQLActionBindings:
    """隔离请求执行状态，共享会话策略和调用方提供的资源。"""
    sql = analyst.action.bind(state=state, span=span, clock=clock)
    probe = probe_resource or ProbeResource(getattr(sql.resource, "policy", None))
    verify = VerifyAction(state, policy, span=span, clock=clock, resource=probe)
    clarify = clarify_spec()
    monthly = MonthlyAction()
    executor = ActionExecutor(analyst.pipeline)
    for spec in (
        ActionSpec(sql, SQLInput, QueryResult),
        ActionSpec(verify, VerifyInput, ReviewDecision),
        clarify,
        ActionSpec(monthly, MonthlyInput, MonthlyResult),
        ActionSpec(analyst.renderer, RenderInput, RenderResult),
    ):
        executor.register_spec(spec)
    return SQLActionBindings(executor, sql, verify, clarify.action, monthly, analyst.renderer)
