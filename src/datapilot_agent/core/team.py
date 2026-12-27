"""同步编排。每个请求只有一个生成预算，失败、超时与澄清均在这里统一终止。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial
from time import monotonic
from typing import Callable

from .agent_runtime import AgentRuntime
from .context import AgentContext
from .errors import AgentConfigurationError, BudgetExhaustedError, ContractViolationError, LoopDetectedError
from .message import AgentMessage, AgentReviewInfo
from .middleware import (
    BudgetGuardMiddleware,
    ContractGuardMiddleware,
    LoopGuardMiddleware,
    TracingMiddleware,
    extract_usage,
    stage_budget,
)
from .state import RunState
from .sql_action_bindings import bind_sql_actions
from ..action.base import ActionOutput, ActionStatus
from ..action.monthly_action import monthly_prompt, reference_sql
from ..action.payloads import MonthlyInput, RenderInput, SQLInput, VerifyInput
from ..action.results import ClarifyResult, QueryResult, ReviewDecision
from ..resource.schema import SchemaResource
from ..resource.stats import ResourceStats
from ..resource.probe import ProbeResource
from ..agents.clarifier import ClarifierAgent
from ..agents.verifier import VerifierAgent
from ..memory.session_memory import AgentMemory
from ..resource.base import QueryDenied
from ..verification.policy import Policy


@dataclass
class _ClarificationScope:
    memory: AgentMemory
    context: AgentContext
    question: str
    output: ActionOutput[ClarifyResult] | None


_clarification_scope: ContextVar[_ClarificationScope | None] = ContextVar("_clarification_scope", default=None)


@contextmanager
def _reuse_clarification(memory, context, question, output):
    """将主代理已授权的解析结果仅交给对应的直接 SQL 请求。"""
    scope = _ClarificationScope(memory, context, question, output)
    token = _clarification_scope.set(scope)
    try:
        yield
    finally:
        scope.output = None
        _clarification_scope.reset(token)


@dataclass(frozen=True)
class SQLWorkflowConfig:
    """批次策略由外层提供，独立回放保留原有缓存所有权。"""
    clock: Callable[[], float] = monotonic
    emit: Callable | None = None
    policy: Policy | None = None
    probe_resource: ProbeResource | None = None
    item_id: str | int | None = None
    release_execution: bool = False

    def __post_init__(self):
        if (not callable(self.clock) or (self.emit is not None and not callable(self.emit))
                or (self.policy is not None and not isinstance(self.policy, Policy))
                or (self.probe_resource is not None and not isinstance(self.probe_resource, ProbeResource))
                or type(self.release_execution) is not bool):
            raise AgentConfigurationError("无效的 SQL 流程配置")


class AgentTeam:
    def __init__(self, analyst, *, config=None, clock=None):
        config = config or SQLWorkflowConfig()
        self.agent = analyst
        self.context = analyst.context
        self.emit = config.emit
        self.release_execution = config.release_execution
        self.policy = config.policy or Policy(config=self.context.verification)
        self.probe_resource = config.probe_resource
        self.item_id = config.item_id
        self.clock = clock or config.clock
        self.pipeline = analyst.pipeline
        self.loop_guard = self.pipeline.get(LoopGuardMiddleware)
        if self.loop_guard is None:
            raise AgentConfigurationError("SQL 流程缺少循环熔断中间件")
        if config.policy is not None and config.policy.config != self.context.verification:
            raise AgentConfigurationError("复查策略与上下文不一致")

    def _execute_candidate(self, expected_sql, action, payload):
        """角色只能使用已绑定的查询实例，预检、缓存和拒绝回调仍走原入口。"""
        if (action is not self.agent.action or type(payload) is not SQLInput
                or type(payload.sql) is not str or payload.sql != expected_sql
                or payload.candidate_id != self.state.candidate_id or payload.purpose != "candidate"):
            return ActionOutput.denied("未授权的候选动作")
        return self.execute_sql(payload)

    def _check_budget(self):
        budget_guard = self.pipeline.get(BudgetGuardMiddleware)
        if budget_guard is not None:
            budget_guard.check_budget(self.context)
        else:
            self.context.budget.check(self.clock())

    def _check_bindings(self):
        """在实际使用前核对模型与策略，兼容不声明版本的旧回放客户端。"""
        ContractGuardMiddleware.validate_sql_bindings(self.context, self.agent.client, self.policy)

    def _is_nested(self) -> bool:
        tracing = self.pipeline.get(TracingMiddleware)
        return bool(tracing and tracing.tracer.active)

    def _classify_error(self, stage: str, exc: BaseException) -> str:
        return self.pipeline.classify_error(self.context, stage, exc).code

    def _bind_actions(self):
        self.actions = bind_sql_actions(
            self.agent, state=self.state, span=self.span, clock=self.clock,
            policy=self.policy, probe_resource=self.probe_resource,
        )

    def _run_action(self, action, payload, *, on_denied=None):
        state = self.state
        return self.actions.executor.execute(
            self.context, action, payload, stage=state.stage, attempt=state.attempt,
            candidate_id=state.candidate_id, on_denied=on_denied,
        )

    def _expect_action(self, output, *allowed):
        """在消费业务数据前核对本步骤可处理的状态，保留动作的错误分类。"""
        if output.status in allowed:
            return output
        if output.error_code is None:
            raise ContractViolationError("INVALID_RESPONSE", "动作返回了此步骤无法处理的结果")
        self.state.stop_reason = output.error_code
        if output.status == ActionStatus.DENIED:
            raise QueryDenied(output.message)
        raise ValueError(output.message or "动作返回了此步骤无法处理的结果")

    def _run_verification(self, action, payload):
        output = self._run_action(action, payload)
        # 只有带明确探针故障结论的失败才可继续渲染警告。
        if isinstance(output.data, ReviewDecision) and (
            (output.status == ActionStatus.FAILED and output.error_code == "PROBE_ERROR"
             and "PROBE_ERROR" in output.warning_codes and not output.retryable
             and output.data.verdict == "error")
            or (output.status == ActionStatus.SUCCESS and output.data.verdict != "error")
        ):
            return output
        return self._expect_action(output)

    def execute_sql(self, payload: SQLInput) -> ActionOutput[QueryResult]:
        """候选和参考查询共享权限预检与观察者，返回单次执行结果。"""
        sql = self.actions.sql

        def on_denied(exc):
            # 权限预检拒绝也需通知页面，不进入底层资源或缓存。
            stats = self.state.resource_stats.setdefault("business_db", ResourceStats())
            self.sql_precheck_denied += 1
            stats.requests += 1
            stats.precheck_denied += 1
            output = ActionOutput.denied(str(exc))
            sql.execution.record(self.context, payload, "denied", error_code="DENIED")
            if sql.observer:
                sql.observer(payload.sql.strip(), output, False)

        output = self._run_action(sql, payload, on_denied=on_denied)
        return self._expect_action(output, ActionStatus.SUCCESS, ActionStatus.DENIED, ActionStatus.FAILED)

    def _render(self, payload):
        self.state.stage = "RENDER"
        with self.span("render", agent="RenderAction"):
            outcome = self._run_action(self.actions.render, payload)
            return self._expect_action(outcome, ActionStatus.SUCCESS).data.content

    def compare_monthly(self, plan: ClarifyResult, candidate: QueryResult | None) -> str:
        """用同一只读入口取得参考值，候选缺失时仍需核对。参考查询失败直接终止。"""
        metric = plan.state.metric if plan.state else "净销售额"
        display = plan.state.display_unit if plan.state else ""
        months = plan.target, plan.baseline, plan.unit
        self.state.stage = "EXECUTE"
        reference = self.execute_sql(SQLInput(reference_sql(*months, metric), self.state.candidate_id, "reference"))
        reference = self._expect_action(reference, ActionStatus.SUCCESS)
        self.state.stage = "VERIFY"
        with self.span("monthly.verify", agent="VerifierAgent") as event:
            source = plan.state.source("unit") if plan.state else None
            default_unit = source is not None and (source.original_kind or source.kind) == "default"
            payload = MonthlyInput(*months, candidate, reference.data, metric, display, default_unit)
            outcome = self._run_action(self.actions.monthly, payload)
            result = self._expect_action(outcome, ActionStatus.SUCCESS).data
            self.state.monthly_source = result.source
            event.update(monthly_source=result.source, approved=result.source == "model",
                         reason="UNAVAILABLE" if candidate is None else
                         "MATCH" if result.source == "model" else "MISMATCH")
        return self._render(RenderInput(result.result, unit=plan.unit, summary=result.summary,
                                        metric=metric, display_unit=display))

    @contextmanager
    def span(self, stage, **meta):
        with self.pipeline.around(self.context, stage, **meta) as event:
            if self.state.attempt:
                event["attempt"] = self.state.attempt
            if self.state.candidate_id:
                event["candidate_id"] = self.state.candidate_id
            try:
                yield event
            except BaseException as exc:
                code = self._classify_error(stage, exc)
                if event.get("status", "success") == "success":
                    event["status"] = "denied" if code == "DENIED" else "failed"
                if not event.get("error_code") or code == "TIMEOUT":
                    event["error_code"] = code
                raise

    def _resolve(self, request, turn):
        """解析时仅传入授权元数据。追踪保留字段名，不记录其值或模型输入。"""
        ctx = self.context
        schema = getattr(self.agent.action.resource, "schema", None)
        with self.span("memory.resolve", turn=turn) as event:
            outcome = None
            scope = _clarification_scope.get()
            if (scope is not None and scope.memory is self.agent.memory and scope.context is ctx
                    and scope.question == request.question):
                outcome, scope.output = scope.output, None
            if outcome is None:
                outcome = ClarifierAgent.resolve(
                    self._run_action, self.actions.clarify, self.agent.memory, ctx.conv_id, request.question,
                    turn=turn, reference_date=ctx.reference_date, timezone=ctx.timezone,
                    allowed_columns=schema.allowed_columns() if schema else None,
                    permission_version=ctx.permission_version,
                )
            self._expect_action(outcome, ActionStatus.SUCCESS, ActionStatus.DENIED,
                                ActionStatus.UNSUPPORTED, ActionStatus.NEED_CLARIFICATION)
            ClarifierAgent.record_resolution(outcome, event, partial(self.span, "memory.merge", turn=turn))
        return outcome

    def _finish(self, request, plan, reply, turn):
        """仅根请求写入完整问答。子查询的候选条件由主请求决定是否提交。"""
        ctx, memory = self.context, self.agent.memory
        self._check_budget()
        if ctx.parent_request_id is not None:
            return reply
        if plan and plan.pending:
            with self.span("memory.pending", turn=turn, missing_fields=plan.pending.missing_fields):
                self._check_budget()
                memory.business.save_pending(ctx.conv_id, plan.pending)
        elif plan and (plan.intent == "cancel" or (plan.cancel_pending and self.state.stop_reason != "SUCCESS")):
            with self.span("memory.cancel", turn=turn):
                self._check_budget()
                memory.business.cancel_pending(ctx.conv_id)
        elif self.state.stop_reason == "SUCCESS":
            schema = getattr(self.agent.action.resource, "schema", None)
            preserve_topic = plan.state is None and schema and schema.allowed_columns() == SchemaResource.columns
            with self.span("memory.commit", turn=turn):
                # 结构化状态优先。旧单月模板仅在授权版本匹配且模板所需字段均可见时复用。
                self._check_budget()
                memory.topics.pop(ctx.conv_id, None)
                if plan.state is None:
                    memory.business.clear(ctx.conv_id)
                    if preserve_topic:
                        memory.confirm(ctx.conv_id, plan.resolved_question,
                                       permission_version=ctx.permission_version)
                else:
                    memory.business.commit(ctx.conv_id, plan.state)
        memory.conversation.append(ctx.conv_id, request.question, reply.content,
                                   self.state.stop_reason, local=True, request_id=ctx.request_id)
        return reply

    def run(self, request):
        """接收一轮提问。重试只替换生成请求，不追加新的用户消息。"""
        self.state = RunState()
        self.sql_precheck_denied = 0
        self._bind_actions()
        self.pipeline.reset()
        memory, ctx = self.agent.memory, self.context
        turn = memory.conversation.next_turn(ctx.conv_id)
        self.state.seen_failures = memory.execution.failures(ctx)
        self.loop_guard.bind_failures(self.state.seen_failures)
        root_stage = "sql.request" if self._is_nested() else "request"
        with self.span(root_stage, agent="AgentTeam") as root:
            db = self.agent.action.resource
            root.update(
                max_attempts=ctx.max_attempts,
                sql_timeout=ctx.sql_timeout if hasattr(ctx, "sql_timeout") else getattr(db, "timeout_seconds", None),
                max_rows=ctx.max_rows if hasattr(ctx, "max_rows") else getattr(db, "max_rows", None),
                strategy=self.policy.strategy,
                risk_threshold=ctx.risk_threshold,
            )
            try:
                self._check_budget()
                self._check_bindings()
                if request.attempt != 1 or not request.question.strip():
                    raise ValueError("请输入有效的首轮问题")
                self.state.stage = "RESOLVE"
                with self.span("resolve", agent="ClarifierAgent") as resolution:
                    outcome = self._resolve(request, turn)
                    plan = outcome.data
                    code = "MONTHLY" if plan and plan.intent == "monthly" else outcome.error_code
                    if self.emit:
                        self.emit("ClarifierAgent", {"DENIED": "权限拒绝", "UNSUPPORTED": "缺少数据",
                                  "CLARIFY": "等待补充条件", "MONTHLY": "确认两个月份和统计口径"}.get(code, "检查查询范围"))
                    self._check_budget()
                    if outcome.status == "denied":
                        self.state.stage = "DENIED"
                        self.state.stop_reason = code
                        raise QueryDenied(outcome.message)
                    if plan and plan.intent == "cancel":
                        self.state.stage = "DONE"
                        self.state.stop_reason = "CANCELLED"
                        reply = AgentMessage("analyst", outcome.message or "已取消待补充的问题。")
                        return self._finish(request, plan, reply, turn)
                    if outcome.status in ("unsupported", "need_clarification"):
                        self.state.stage = "WAIT_USER" if outcome.status == "need_clarification" else "DONE"
                        self.state.stop_reason = "MISSING_TOPIC" if plan and plan.intent == "missing_topic" else code
                        resolution["status"] = root["status"] = outcome.status.value
                        reply = AgentMessage("analyst", outcome.message)
                        return self._finish(request, plan, reply, turn)
                self.state.business_state = plan.state
                question = plan.resolved_question
                if plan.intent == "monthly":
                    reply = self._monthly_reply(request, plan)
                else:
                    reply = self._generate(replace(request, question=question))
                self.state.stage = "DONE"
                self.state.stop_reason = "SUCCESS"
                return self._finish(request, plan, reply, turn)
            except Exception as exc:
                code = self._classify_error(self.state.stage, exc)
                if code not in ("TIMEOUT", "DENIED"):
                    code = self.state.stop_reason or code
                self.state.stop_reason = code
                self.state.stage = "DENIED" if code == "DENIED" else "FAILED"
                root["status"] = "denied" if code == "DENIED" else "failed"
                root["error_code"] = code
                if ctx.parent_request_id is None:
                    memory.conversation.append(ctx.conv_id, request.question, "", code,
                                               local=True, request_id=ctx.request_id)
                raise
            finally:
                root.update(
                    sql_precheck_denied=self.sql_precheck_denied,
                    run_stage=self.state.stage,
                    warning=bool(self.state.decision and self.state.decision.verdict == "error"),
                    revised_unverified=bool(self.state.stop_reason == "SUCCESS" and self.state.decision
                                            and self.state.decision.verdict == "revise"),
                    monthly_source=self.state.monthly_source,
                    probe_calls=self.state.probe_calls,
                    llm_calls=self.state.llm_calls,
                    sql_calls=self.state.sql_executions,
                    cache_hits=self.state.cache_hits,
                    stop_reason=self.state.stop_reason,
                )
                try:
                    if self.release_execution:
                        memory.release(ctx, standalone=True, extra=(self.actions.sql.execution,),
                                       release_span=partial(self.span, "memory.release", turn=turn))
                finally:
                    self.state.seen_failures.clear()
                    self.pipeline.reset()

    def _monthly_reply(self, request, plan):
        with self.span("monthly", agent="AgentTeam"):
            candidate = None
            try:
                prompt = monthly_prompt(plan.target, plan.baseline, plan.unit,
                                        plan.state.metric if plan.state else "净销售额")
                candidate = self._generate(replace(request, question=prompt), raw=True)
            except TimeoutError:
                raise
            except (ValueError, RuntimeError):
                # 授权、超时、资源限制及协议校验失败均不得绕过。
                if self.state.stop_reason not in ("REPEATED_ERROR", "BUDGET_EXHAUSTED"):
                    raise
                # 候选阶段的失败已记录，后续参考查询异常需保留自身原因。
                self.state.stop_reason = ""
            self._check_budget()
            if self.emit:
                self.emit("VerifierAgent", "核对月份、列数及每项金额与订单数")
            reply = AgentMessage(
                "analyst",
                self.compare_monthly(plan, candidate),
            )
            if self.emit:
                self.emit("VerifierAgent", "核对通过，采用模型结果" if self.state.monthly_source == "model"
                          else "候选不可用或与核对结果不符，采用固定查询兜底")
            return reply

    def _generate(self, request, *, raw=False):
        agent, state = self.agent, self.state
        loop_guard = self.loop_guard
        while True:
            self._check_budget()
            state.attempt = request.attempt
            state.candidate_id = f"{self.context.request_id}#a{request.attempt}"
            state.stage = "GENERATE"
            with self.span("attempt", agent="AgentTeam") as attempt:
                if request.feedback:
                    attempt.update(previous_candidate_id=f"{self.context.request_id}#a{request.attempt - 1}",
                                   revision_reason=request.feedback["code"])
                self.pipeline.before(self.context, request)
                with self.span(
                    "llm.generate",
                    agent="SQLAnalystAgent",
                    input_tokens=None, executed=False,
                    output_tokens=None,
                ) as gen:
                    if self.emit:
                        self.emit("SQLAnalystAgent", f"{self.context.model_version} · 第 {request.attempt} 次生成 SQL")
                    self._check_bindings()
                    with stage_budget(self.context, self.context.llm_timeout, self.clock) as timeout:
                        gen.update(stage_timeout=timeout, stage_timeout_ms=round(timeout * 1000, 3), executed=True)
                        state.llm_calls += 1
                        try:
                            response = agent.thinking(request, timeout=timeout)
                        finally:
                            gen["model_verified"] = getattr(agent.client, "model_verified", False) is True
                            gen["input_tokens"], gen["output_tokens"] = extract_usage(agent.client)
                    self._check_bindings()
                    self.pipeline.after(self.context, response)

                state.stage = "EXECUTE"

                # 固定通过契约检查的 SQL，查询、复查与修订反馈均使用同一候选。
                candidate_sql = response.sql
                output = AgentRuntime.run_act(
                    agent, response, execute=partial(self._execute_candidate, candidate_sql),
                    check_budget=self._check_budget,
                    attempt=state.attempt, candidate_id=state.candidate_id,
                )

                if output.status == "success":
                    with self.span("review", agent="SQLAnalystAgent") as check:
                        self._check_budget()
                        review = agent.review(output.data)
                        self._check_budget()
                        if not review.approved:
                            check.update(status="failed", error_code=review.code)
                    warnings = ()
                    hint = "请检查查询"
                    if review.approved and raw:
                        return output.data
                    if review.approved and self.policy.strategy == "F":
                        VerifierAgent.skipped(self.span, "F", "DISABLED")
                    elif review.approved:
                        state.stage = "VERIFY"
                        # 复用已判错候选的结论，避免缓存命中后把同一错误当作修复成功或重复扣减 Policy 配额。
                        fresh = state.decision is None
                        if fresh:
                            self._check_bindings()
                            payload = VerifyInput(request, candidate_sql, output.data,
                                                  state.candidate_id, self.item_id)
                            verification = VerifierAgent.review(
                                self._run_verification, self.actions.verify, payload, state, self.policy, self.span,
                            )
                            state.decision = verification.data
                            warnings = verification.warning_codes
                        decision = state.decision
                        state.risk_tags = decision.risk.tags
                        repeated = loop_guard.has_failure(candidate_sql, decision.code)
                        if not fresh:
                            reason = "ALREADY_VERIFIED" if repeated else "REVISED_UNVERIFIED"
                            VerifierAgent.skipped(self.span, self.policy.strategy, reason)
                        if decision.verdict == "revise" and (fresh or repeated):
                            review = AgentReviewInfo(False, decision.code)
                            hint = decision.hint
                    if review.approved:
                        business = state.business_state
                        content = self._render(RenderInput(
                            output.data, warnings=warnings,
                            metric=business.metric if business and business.target else "",
                            display_unit=business.display_unit if business else "",
                            dimensions=business.dimensions if business else (),
                        ))
                        return AgentMessage("analyst", content, review)
                elif output.retryable:
                    review = AgentReviewInfo(False, output.error_code)
                    hint = output.message
                else:
                    state.stop_reason = output.error_code
                    state.stage = "DENIED" if output.status == "denied" else "FAILED"
                    attempt.update(status=output.status.value, error_code=output.error_code)
                    raise QueryDenied(output.message) if output.status == "denied" else ValueError(output.message)

                # 只有可修复错误才能进入下一轮。由 AgentTeam 与 LoopGuard 统一决定修订和重复错误终止。
                self._check_budget()
                attempt["error_code"] = review.code
                try:
                    loop_guard.check_failure(candidate_sql, review.code)
                except LoopDetectedError:
                    state.stop_reason = "REPEATED_ERROR"
                    state.stage = "FAILED"
                    raise
                if state.attempt >= self.context.max_attempts:
                    state.stop_reason = "BUDGET_EXHAUSTED"
                    state.stage = "FAILED"
                    raise BudgetExhaustedError("查询未通过检查，请换个问法")
                loop_guard.record_failure(candidate_sql, review.code)
                state.feedback = dict(previous_sql=candidate_sql, code=review.code, hint=hint)
                attempt["status"] = "retry"
                request = replace(request, attempt=state.attempt + 1, feedback=state.feedback)
