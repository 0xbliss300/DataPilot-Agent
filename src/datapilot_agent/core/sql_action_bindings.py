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
from .errors import AgentConfigurationError
from ..resource.base import resolve_sql_policy
from ..resource.probe import ProbeResource
from ..resource.schema import SchemaResource


@dataclass(frozen=True)
class SQLActionBindings:
    executor: ActionExecutor
    schema: SchemaResource
    sql: SQLAction
    verify: VerifyAction
    clarify: ClarifyAction
    monthly: MonthlyAction
    render: RenderAction


def bind_sql_actions(analyst, *, state, span, clock, policy, probe_resource=None) -> SQLActionBindings:
    """隔离请求执行状态，共享会话策略和调用方提供的资源。"""
    sql_policy = resolve_sql_policy(analyst.action.resource)
    if sql_policy != analyst.resource_policy:
        raise AgentConfigurationError("SQL 资源授权在流程绑定后变更")
    sql = analyst.action.bind(state=state, span=span, clock=clock, resource_policy=sql_policy)
    schema = SchemaResource({} if sql_policy is None else sql_policy.allowed_columns,
                            functions=sql_policy.allowed_functions if sql_policy else (),
                            dataset=sql_policy.dataset if sql_policy else "demo")
    probe = probe_resource
    if probe is not None:
        if sql_policy is None or probe.policy.restrict(sql_policy) != probe.policy:
            raise AgentConfigurationError("探针资源策略超出业务 SQL 资源授权")
    elif sql_policy is not None and sql_policy.dataset == "demo":
        probe = ProbeResource(sql_policy)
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
    return SQLActionBindings(executor, schema, sql, verify, clarify.action, monthly, analyst.renderer)
