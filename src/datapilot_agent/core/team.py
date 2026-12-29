"""同步编排。每个请求只有一个生成预算，失败、超时与澄清均在这里统一终止。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial
from time import monotonic
from typing import Callable

from .agent_runtime import AgentRuntime
from .context import AgentContext
from .errors import AgentConfigurationError, BudgetExhaustedError, ContractViolationError, LoopDetectedError, request_status
from .message import AgentMessage, AgentReviewInfo
from .middleware import (
    BudgetGuardMiddleware,
    ContractGuardMiddleware,
    LoopGuardMiddleware,
    PermissionGuardMiddleware,
    TracingMiddleware,
)
from .state import RunState
from .sql_action_bindings import bind_sql_actions
from ..action.base import ActionOutput, ActionStatus
from ..action.monthly_action import monthly_prompt, reference_sql
from ..action.payloads import MonthlyInput, RenderInput, SQLInput, VerifyInput
from ..action.results import ClarifyResult, QueryResult, ReviewDecision
from ..resource.stats import BUSINESS_DB, ResourceStats
from ..resource.probe import ProbeResource
from ..agents.clarifier import ClarifierAgent
from ..agents.verifier import VerifierAgent
from ..memory.session_memory import AgentMemory
from ..memory.types import BusinessState
from ..resource.base import QueryDenied, validate_request_schema
from ..verification.product import product_reference
from ..verification.commerce_reference import OfflineAnalysis, reference as commerce_sql
from ..action.commerce_render import present_analysis
from ..verification.policy import Policy
from ..verification.sales import UNVERIFIED, verify_period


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
    planned: BusinessState | None = None
    sql_validation: bool = False
    semantic_validation: bool = False

    def __post_init__(self):
        if (not callable(self.clock) or (self.emit is not None and not callable(self.emit))
                or (self.policy is not None and not isinstance(self.policy, Policy))
                or (self.probe_resource is not None and not isinstance(self.probe_resource, ProbeResource))
                or type(self.semantic_validation) is not bool
                or type(self.release_execution) is not bool or type(self.sql_validation) is not bool):
            raise AgentConfigurationError("无效的 SQL 流程配置")


class AgentTeam:
    def __init__(self, analyst, *, config=None, clock=None):
        config = config or SQLWorkflowConfig()
        self.agent = analyst
        self.context = analyst.context
        self.emit = config.emit
        self.planned = config.planned
        self.sql_validation = config.sql_validation or config.semantic_validation
        self.semantic_validation = config.semantic_validation
        if self.planned is not None and (type(self.planned) is not BusinessState or
                                         not self.context.parent_request_id):
            raise AgentConfigurationError("月度计划仅用于子查询核验")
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

        self.candidate_schema = self.actions.schema
        # 调用方可安装更窄的权限守卫。若诊断元数据无法准确代表它，保留原拒绝路径。
        policy = self.actions.sql.resource_policy
        self.validate_candidates = self.sql_validation and policy is not None and all(
            type(guard) is PermissionGuardMiddleware and guard.policy == policy
            and policy.allowed_tables <= guard.allowed_tables and "sql" in guard.allowed_actions
            for guard in self.pipeline.middlewares if isinstance(guard, PermissionGuardMiddleware)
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
            stats = self.state.resource_stats.setdefault(BUSINESS_DB, ResourceStats())
            self.sql_precheck_denied += 1
            stats.requests += 1
            stats.precheck_denied += 1
            output = ActionOutput.denied(str(exc))
            sql.execution.record(self.context, payload, "denied", error_code="DENIED")
            if sql.observer:
                sql.observer(payload.sql.strip(), output, False)

        if self.validate_candidates and payload.purpose == "candidate":
            try:
                failure = sql.validate(self.context, payload, self.candidate_schema)
            except QueryDenied as exc:
                on_denied(exc)
                return ActionOutput.denied(str(exc))
            if failure:
                sql.execution.record(self.context, payload, "failed", error_code=failure.error_code)
                if sql.observer:
                    sql.observer(payload.sql.strip(), failure, False)
                return failure
            if self.state.semantic_spec:
                from ..verification.sql_analysis import analyze
                with self.span("semantic.analyze", agent="VerifierAgent") as event:
                    self.state.analysis = analyze(payload.sql, self.state.semantic_spec)
                    event.update(risk=self.state.analysis.score, semantic_risks=self.state.analysis.risks)
                self._check_budget()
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
            self.state.evidence_verified = True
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
        columns = self.actions.schema.allowed_columns()
        with self.span("memory.resolve", turn=turn) as event:
            outcome = None
            scope = _clarification_scope.get()
            if (scope is not None and scope.memory is self.agent.memory and scope.context is ctx
                    and scope.question == request.question):
                outcome, scope.output = scope.output, None
            if self.planned and self.planned.commerce_group:
                # 仅接收绑定到当前父请求、当前授权和快照的内部结构化步骤。
                from ..resource.schema import SchemaResource
                from ..verification.commerce_reference import instruction
                if (columns != SchemaResource(dataset="commerce").columns
                        or self.planned.snapshot_id != ctx.snapshot_id
                        or self.planned.permission_version != ctx.permission_version):
                    raise QueryDenied("规划步骤的授权或快照已变化。")
                outcome = ActionOutput.success(ClarifyResult(
                    state=self.planned, resolved_question=instruction(self.planned)))
            if outcome is None:
                outcome = ClarifierAgent.resolve(
                    self._run_action, self.actions.clarify, self.agent.memory.business, ctx.conv_id, request.question,
                    turn=turn, reference_date=ctx.reference_date, timezone=ctx.timezone,
                    allowed_columns=columns,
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
                memory.save_pending(ctx, plan.pending)
        elif plan and (plan.intent == "cancel" or (plan.cancel_pending and self.state.stop_reason != "SUCCESS")):
            with self.span("memory.cancel", turn=turn):
                self._check_budget()
                memory.cancel_pending(ctx)
        elif self.state.stop_reason == "SUCCESS":
            preserve_topic = (plan.state is None and self.actions.schema.supports_full_sales
                              and (not self.semantic_validation or self.state.evidence_verified))
            # 旧主题只保存用户原文模板，不将未核验的数值当成结构化业务条件。
            memory.confirm_result(
                ctx, self.state.business_state, status=self.state.stop_reason,
                verified=self.state.evidence_verified or preserve_topic,
                check_budget=self._check_budget, span=partial(self.span, "memory.commit", turn=turn),
                fallback_question=plan.resolved_question if preserve_topic else "",
            )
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
                validate_request_schema(request, self.actions.schema, ctx.prompt_version)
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
                if isinstance(self.agent.client, OfflineAnalysis):
                    if not (self.actions.schema.is_commerce and plan.state and plan.state.commerce_group):
                        self.state.stop_reason = "UNSUPPORTED"
                        self.state.stage = "DONE"
                        return self._finish(request, plan, AgentMessage(
                            "analyst", "内置分析仅支持商品、品类、用户和月度趋势，请明确时间、指标和维度。"), turn)
                    # 同一动作守卫执行白名单模板，不计模型调用，也不把模板与自身比较。
                    self.state.candidate_id = f"{ctx.request_id}#a1"
                    self.state.stage = "EXECUTE"
                    if self.emit:
                        self.emit("SQLAnalystAgent", "使用内置指标查询")
                    result = self.execute_sql(SQLInput(commerce_sql(plan.state), self.state.candidate_id))
                    data = self._expect_action(result, ActionStatus.SUCCESS).data
                    self.state.evidence_verified = True
                    reply = self._analysis_reply(plan.state, data, offline=True)
                elif plan.intent == "monthly":
                    reply = self._monthly_reply(request, plan)
                else:
                    reply = self._generate(replace(request, question=question))
                self.state.stage = "FINALIZE"
                with self.span("agent.finalize", agent="SQLAnalystAgent"):
                    reply = AgentRuntime.run_finalize(self.agent, reply, check_budget=self._check_budget)
                    if type(reply) is not AgentMessage or type(reply.content) is not str or not reply.content.strip():
                        raise ContractViolationError("INVALID_RESPONSE", "SQL 最终回复必须是含非空内容的 AgentMessage")
                self.state.stage = "DONE"
                self.state.stop_reason = "SUCCESS"
                return self._finish(request, plan, reply, turn)
            except Exception as exc:
                code = self._classify_error(self.state.stage, exc)
                if code not in ("TIMEOUT", "DENIED"):
                    code = self.state.stop_reason or code
                self.state.stop_reason = code
                self.state.stage = "DENIED" if code == "DENIED" else "FAILED"
                root["status"] = request_status(code)
                root["error_code"] = code
                if ctx.parent_request_id is None:
                    memory.conversation.append(ctx.conv_id, request.question, "", code,
                                               local=True, request_id=ctx.request_id)
                raise
            finally:
                root.update(
                    sql_precheck_denied=self.sql_precheck_denied,
                    run_stage=self.state.stage,
                    warning=bool((self.state.decision and self.state.decision.verdict == "error")
                                 or self.state.semantic_status in ("UNVERIFIED", "NOT_APPLICABLE")),
                    revised_unverified=bool(self.state.stop_reason == "SUCCESS" and self.state.decision
                                            and not (self.semantic_validation and self.state.evidence_verified)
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

    def _think(self, request):
        self.pipeline.before(self.context, request)
        with self.span("llm.generate", agent="SQLAnalystAgent", input_tokens=None,
                       executed=False, output_tokens=None) as event:
            def on_start(timeout):
                self.state.llm_calls += 1

            if self.emit:
                self.emit("SQLAnalystAgent", f"{self.context.model_version} · 第 {request.attempt} 次生成 SQL")
            self._check_bindings()
            response = AgentRuntime.run_thinking(
                self.agent, request, clock=self.clock, event=event, on_start=on_start,
            )
            self._check_bindings()
            self.pipeline.after(self.context, response)
            return response

    def _verify_candidate(self, request, candidate_sql, result, review):
        warnings = ()
        hint = "请检查查询"
        if not review.approved:
            return review, warnings, hint
        if self.policy.strategy == "F":
            VerifierAgent.skipped(self.span, "F", "DISABLED")
            return review, warnings, hint

        state = self.state
        state.stage = "VERIFY"
        # 复用已判错候选的结论，避免缓存命中后把同一错误当作修复成功或重复扣减 Policy 配额。
        fresh = state.decision is None
        if fresh:
            self._check_bindings()
            payload = VerifyInput(request, candidate_sql, result, state.candidate_id, self.item_id)
            verification = VerifierAgent.review(
                self._run_verification, self.actions.verify, payload, state, self.policy, self.span,
            )
            state.decision = verification.data
            warnings = verification.warning_codes
        decision = state.decision
        state.risk_tags = decision.risk.tags
        repeated = self.loop_guard.has_failure(candidate_sql, decision.code)
        if not fresh:
            reason = "ALREADY_VERIFIED" if repeated else "REVISED_UNVERIFIED"
            VerifierAgent.skipped(self.span, self.policy.strategy, reason)
        if decision.verdict == "revise" and (fresh or repeated):
            return AgentReviewInfo(False, decision.code), warnings, decision.hint
        return review, warnings, hint

    def _period_reference(self, sql):
        # 参考查询复用候选的动作守卫、授权、时限、缓存和执行统计。
        self._check_budget()
        self._check_bindings()
        if self.emit:
            self.emit("VerifierAgent", "核对业务范围及实际结果")
        output = self.execute_sql(SQLInput(sql, self.state.candidate_id, "reference"))
        return self._expect_action(output, ActionStatus.SUCCESS).data

    def _prepare_semantics(self, request):
        """每个 SQL 子任务只解析一次，后续修订沿用相同约束。"""
        v3 = self.context.prompt_version.endswith("semantic-v3")
        if not (v3 or self.semantic_validation) or not self.validate_candidates:
            return request
        with self.span("semantic.resolve", agent="ClarifierAgent") as event:
            schema = self.actions.schema
            spec = ClarifierAgent.semantics(request.question, self.state.business_state or self.planned, schema)
            event["eligible"] = spec is not None
            if self.semantic_validation and spec:
                # 若策略禁用了参考表达式依赖的函数，不扩大授权，也不为合法候选强制发起越权查询。
                from ..verification.reference import reference_sql
                from .sql_precheck import precheck_sql
                try:
                    precheck_sql(reference_sql(spec), allowed_tables=schema.columns, allowed_functions=schema.functions)
                except QueryDenied:
                    event["eligible"] = False
                else:
                    self.state.semantic_spec = spec
            if not v3 or not schema.supports_full_sales:
                return request
            from ..llm.sql_prompt import semantic_rules

            return replace(request, rules=semantic_rules(spec, schema))

    def _semantic_review(self, request, sql, result, review):
        """合并合成反例和业务库证据。每个修订候选都需要重新核验。"""
        from ..verification.semantic_validator import SemanticDecision, conflict

        state = self.state
        state.stage = "VERIFY"
        state.evidence_verified = False
        warnings = ()
        if not state.semantic_spec:
            decision = SemanticDecision("NOT_APPLICABLE")
        else:
            fresh = state.decision is None
            review, warnings, hint = self._verify_candidate(request, sql, result, review)
            if not review.approved:
                decision = conflict(review.code)
            elif fresh and state.decision and state.decision.verdict == "error":
                decision = SemanticDecision("VERIFICATION_ERROR", "PROBE_ERROR")
            else:
                decision = VerifierAgent.validate(
                    state, sql, result, self._period_reference, self.span,
                    probed=bool(fresh and state.decision and state.decision.verdict == "pass"),
                )
        with self.span("semantic.decision", agent="VerifierAgent") as event:
            state.semantic_status = decision.verdict
            state.evidence_verified = decision.verdict == "VERIFIED"
            event.update(semantic_status=decision.verdict, evidence=decision.confidence,
                         approved=state.evidence_verified, error_code=decision.code or None)
            if decision.verdict == "MISMATCH":
                event["status"] = "failed"
                return AgentReviewInfo(False, decision.code), warnings, decision.hint
            if not state.evidence_verified:
                warnings = (UNVERIFIED, *warnings)
        return review, warnings, ""

    def _analysis_reply(self, state, data, *, offline=False):
        self.state.display_result, note, self.state.display_values = present_analysis(state, data)
        from ..memory.business_memory import with_ranking
        self.state.business_state = with_ranking(state, self.state.display_result)
        if offline:
            note = "内置分析，未调用模型。" + note
        return AgentMessage("analyst", self._render(RenderInput(self.state.display_result, summary=note)))

    def _generate(self, request, *, raw=False):
        """每轮复核候选结果；月度核对可单独取得原始 QueryResult。"""
        agent, state = self.agent, self.state
        if not raw:
            request = self._prepare_semantics(request)
        # 授权检查使用完整会话快照，模型仅看到解析后的必要连接路径。
        schema = self.actions.schema
        analysis = state.business_state
        if not (schema.is_commerce and analysis and analysis.commerce_group):
            analysis = None
        if schema.is_commerce:
            # 全店去重只需 orders.user_id，按地区统计才需要 users。
            scope = "订单统计" if analysis and analysis.commerce_group == "user" and not analysis.region else request.question
            view = self.candidate_schema = schema.for_question(scope)
            request = replace(request, schema=view.tables(), rules=view.prompt_rules(self.context.prompt_version))
        if analysis:
            analysis_sql = commerce_sql(analysis)
        product_sql = product_reference(request.question, schema)
        loop_guard = self.loop_guard
        while True:
            self._check_budget()
            state.semantic_status = ""
            state.attempt = request.attempt
            state.candidate_id = f"{self.context.request_id}#a{request.attempt}"
            state.stage = "GENERATE"
            with self.span("attempt", agent="AgentTeam") as attempt:
                if request.feedback:
                    attempt.update(previous_candidate_id=f"{self.context.request_id}#a{request.attempt - 1}",
                                   revision_reason=request.feedback["code"])
                response = self._think(request)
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
                        review = AgentRuntime.run_review(agent, output.data, check_budget=self._check_budget)
                        if not review.approved:
                            check.update(status="failed", error_code=review.code)
                    if review.approved and raw:
                        return output.data
                    if analysis and review.approved:
                        state.stage = "VERIFY"
                        with self.span("review", agent="VerifierAgent") as event:
                            expected = self._period_reference(analysis_sql)
                            actual = output.data
                            valid = (len(actual.columns)==len(expected.columns) and actual.rows==expected.rows
                                     and all(type(x) is type(y) for a,b in zip(actual.rows,expected.rows)
                                             for x,y in zip(a,b)))
                            event["approved"] = state.evidence_verified = valid
                            if not valid:
                                event.update(status="failed",error_code="METRIC_MISMATCH")
                                review = AgentReviewInfo(False,"METRIC_MISMATCH")
                                hint = "请核对日期、分组、输出列顺序与去重，金额保留整数分。"
                        if valid:
                            return self._analysis_reply(analysis, actual)
                    elif product_sql and review.approved:
                        state.stage = "VERIFY"
                        with self.span("review", agent="VerifierAgent") as event:
                            expected = self._period_reference(product_sql).rows
                            rows = output.data.rows
                            state.evidence_verified = rows == expected and (
                                rows[0][0] is None or type(rows[0][0]) is int)
                            event["approved"] = state.evidence_verified
                            warnings = ()
                            if not state.evidence_verified:
                                event.update(status="failed", error_code="METRIC_MISMATCH")
                                review = AgentReviewInfo(False, "METRIC_MISMATCH")
                                hint = "按商品名称筛选，按明细汇总退款并左连接，返回一行一列整数分。"
                    elif self.semantic_validation and review.approved and not schema.is_commerce:
                        review, warnings, hint = self._semantic_review(request, candidate_sql, output.data, review)
                    else:
                        review, warnings, hint = self._verify_candidate(request, candidate_sql, output.data, review)
                    business = state.business_state
                    target = business or self.planned
                    if (review.approved and target and target.target
                            and (not self.semantic_validation or schema.is_commerce)):
                        state.stage = "VERIFY"
                        with self.span("review", agent="VerifierAgent") as event:
                            verified = verify_period(target, candidate_sql, output.data, self._period_reference)
                            state.evidence_verified = verified is True
                            event["approved"] = state.evidence_verified
                            if verified is False:
                                event.update(status="failed", error_code="METRIC_MISMATCH")
                                review = AgentReviewInfo(False, "METRIC_MISMATCH")
                                hint = "请核对指标、下单日期范围、退款汇总粒度与分组维度"
                            elif verified is None:
                                warnings = (UNVERIFIED, *warnings)
                    if review.approved and schema.is_commerce and not product_sql and not state.evidence_verified:
                        warnings = (UNVERIFIED,)
                    if review.approved and product_sql:
                        state.verified_product = state.evidence_verified
                        value = output.data.rows[0][0]
                        summary = "" if value is None else f"净销售额为 {value // 100}.{value % 100:02d} 元。"
                        content = self._render(RenderInput(output.data, metric="净销售额",
                                                          display_unit="分", summary=summary))
                        return AgentMessage("analyst", content, review)
                    if review.approved:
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
