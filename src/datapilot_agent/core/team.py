"""同步编排。每个请求只有一个生成预算，失败、超时与澄清均在这里统一终止。"""
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from inspect import getattr_static
from time import monotonic

from .message import AgentMessage, AgentReviewInfo
from .middleware import TracingMiddleware, stage_budget, extract_usage
from .state import RunState
from ..action.base import ActionOutput
from ..agents.clarifier import ClarifierAgent
from ..agents.verifier import VerifierAgent
from ..resource.base import QueryDenied
from ..llm.errors import ModelServiceError
from ..verification.policy import Policy


class AgentTeam:
    def __init__(self, analyst, *, clock=None):
        self.agent = analyst
        self.context = analyst.context
        self.emit = None
        self.policy = Policy(config=self.context.verification)
        self.item_id = None
        self.clock = clock or monotonic

    def _check_budget(self):
        self.context.budget.check(self.clock())

    def _check_bindings(self):
        """在实际使用前核对模型与策略，兼容不声明版本的旧回放客户端。"""
        ctx, client = self.context, self.agent.client
        for key, expected in (("provider", ctx.provider), ("model", ctx.model_version),
                              ("prompt_version", ctx.prompt_version)):
            # 避免触发旧客户端 __getattr__ 动态生成不存在的身份属性。
            if getattr_static(client, key, None) is not None and getattr(client, key) != expected:
                raise ValueError("INVALID_INPUT")
        cfg = ctx.verification
        if ((self.policy.strategy, self.policy.threshold, self.policy.ratio)
                != (cfg.strategy, cfg.risk_threshold, cfg.probe_budget_ratio)
                or (cfg.seed is not None and self.policy.config.seed != cfg.seed)):
            raise ValueError("复查策略与上下文不一致")

    def _is_nested(self) -> bool:
        return any(
            isinstance(guard, TracingMiddleware) and guard.tracer.active
            for guard in self.agent.middleware
        )

    def _classify_error(self, stage: str, exc: BaseException) -> str:
        for guard in self.agent.middleware:
            code = guard.on_error(self.context, stage, exc)
            if code:
                return code
        if isinstance(exc, TimeoutError):
            return "TIMEOUT"
        if isinstance(exc, QueryDenied):
            return "DENIED"
        if isinstance(exc, ModelServiceError):
            return exc.code
        return "RUNTIME_ERROR" if isinstance(exc, RuntimeError) else "INTERNAL_ERROR"

    def _run_action(self, action_name: str, payload, runner):
        for guard in self.agent.middleware:
            guard.before_action(self.context, action_name, payload)
        self._check_budget()
        output = runner()
        self._check_budget()
        for guard in self.agent.middleware:
            guard.after_action(self.context, action_name, output)
        self._check_budget()
        return output

    @contextmanager
    def span(self, stage, **meta):
        with ExitStack() as stack:
            event = {}
            for guard in self.agent.middleware:
                record = stack.enter_context(guard.around(self.context, stage, **meta))
                if record is not None:
                    event = record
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

    def run(self, request):
        """接收一轮提问。重试只替换生成请求，不追加新的用户消息。"""
        self.state = RunState()
        memory, ctx = self.agent.memory, self.context
        history = memory.history[ctx.conv_id]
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
                history.append(AgentMessage("user", request.question))
                del history[:-39]
                self.state.stage = "RESOLVE"
                with self.span("resolve", agent="ClarifierAgent") as resolution:
                    code, action = self._run_action(
                        "clarify",
                        request.question,
                        lambda: ClarifierAgent().resolve(memory, request.question),
                    )
                    if self.emit:
                        self.emit("ClarifierAgent", {"DENIED": "权限拒绝", "UNSUPPORTED": "缺少数据",
                                  "CLARIFY": "等待补充条件", "MONTHLY": "确认两个月份和统计口径"}.get(code, "检查查询范围"))
                    self._check_budget()
                    if code == "DENIED":
                        self.state.stage = "DENIED"
                        self.state.stop_reason = code
                        raise QueryDenied(action)
                    if code in ("UNSUPPORTED", "CLARIFY"):
                        self.state.stage = "WAIT_USER" if code == "CLARIFY" else "DONE"
                        self.state.stop_reason = code
                        resolution["status"] = root["status"] = (
                            "unsupported" if code == "UNSUPPORTED" else "need_clarification")
                        reply = AgentMessage("analyst", action)
                        history.append(reply)
                        return reply
                    question = memory.resolve(ctx.conv_id, request.question)
                    if question is None:
                        self.state.stage = "WAIT_USER"
                        resolution["status"] = root["status"] = "need_clarification"
                        self.state.stop_reason = "MISSING_TOPIC"
                        reply = AgentMessage("analyst", "请补充年份和统计指标，例如 2025年4月净销售额。")
                if question is not None:
                    if code == "MONTHLY":
                        with self.span("monthly", agent="ClarifyAction"):
                            candidate = None
                            try:
                                candidate = self._generate(replace(request, question=action.prompt()), raw=True)
                            except TimeoutError:
                                raise
                            except (ValueError, RuntimeError):
                                # 授权、超时、资源限制及协议校验失败均不得绕过。
                                if self.state.stop_reason not in ("REPEATED_ERROR", "BUDGET_EXHAUSTED"):
                                    raise
                            self._check_budget()
                            if self.emit:
                                self.emit("VerifierAgent", "核对月份、列数及每项金额与订单数")
                            reply = AgentMessage(
                                "analyst",
                                action.run(self.agent, self.state, self.span, candidate, clock=self.clock),
                            )
                            if self.emit:
                                self.emit("VerifierAgent", "核对通过，采用模型结果" if self.state.monthly_source == "model"
                                          else "候选不可用或与核对结果不符，采用固定查询兜底")
                    else:
                        reply = self._generate(replace(request, question=question))
                    self._check_budget()
                    memory.confirm(ctx.conv_id, question)
                    self.state.stage = "DONE"
                    self.state.stop_reason = "SUCCESS"
                history.append(reply)
                return reply
            except Exception as exc:
                code = self._classify_error(self.state.stage, exc)
                if code not in ("TIMEOUT", "DENIED"):
                    code = self.state.stop_reason or code
                self.state.stop_reason = code
                self.state.stage = "DENIED" if code == "DENIED" else "FAILED"
                root["status"] = "denied" if code == "DENIED" else "failed"
                root["error_code"] = code
                raise
            finally:
                root.update(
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
                self.state.seen_failures.clear()

    def _generate(self, request, *, raw=False):
        agent, state = self.agent, self.state
        while True:
            self._check_budget()
            state.attempt = request.attempt
            state.candidate_id = f"{self.context.request_id}#a{request.attempt}"
            state.stage = "GENERATE"
            with self.span("attempt", agent="AgentTeam") as attempt:
                if request.feedback:
                    attempt.update(previous_candidate_id=f"{self.context.request_id}#a{request.attempt - 1}",
                                   revision_reason=request.feedback["code"])
                for guard in agent.middleware:
                    guard.before(self.context, request)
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
                    for guard in agent.middleware:
                        guard.after(self.context, response)

                state.stage = "EXECUTE"
                try:
                    output = self._run_action(
                        "sql",
                        response.sql,
                        lambda: agent.act(response, state=state, span=self.span, clock=self.clock),
                    )
                except QueryDenied as exc:
                    # 权限预检拒绝时不调用底层资源，同时保留观察者记录与 after_action 钩子。
                    output = ActionOutput("denied", error_code="DENIED", message=str(exc))
                    if getattr(agent.action, "observer", None):
                        agent.action.observer(response.sql.strip(), output, False)
                    for guard in agent.middleware:
                        guard.after_action(self.context, "sql", output)

                if output.status == "success":
                    with self.span("review", agent="SQLAnalystAgent") as check:
                        self._check_budget()
                        review = agent.review(output.data)
                        self._check_budget()
                        if not review.approved:
                            check.update(status="failed", error_code=review.code)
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
                            state.decision = self._run_action(
                                "verify",
                                response.sql,
                                lambda: VerifierAgent().review(
                                    request,
                                    response.sql,
                                    output.data,
                                    state,
                                    self.policy,
                                    self.item_id,
                                    self.span,
                                    context=self.context,
                                    clock=self.clock,
                                ),
                            )
                        decision = state.decision
                        state.risk_tags = decision.risk.tags
                        repeated = (response.sql.strip(), decision.code) in state.seen_failures
                        if not fresh:
                            reason = "ALREADY_VERIFIED" if repeated else "REVISED_UNVERIFIED"
                            VerifierAgent.skipped(self.span, self.policy.strategy, reason)
                        if decision.verdict == "revise" and (fresh or repeated):
                            review = AgentReviewInfo(False, decision.code)
                            hint = decision.hint
                    if review.approved:
                        state.stage = "RENDER"
                        with self.span("render", agent="RenderAction"):
                            content = self._run_action("render", output.data, lambda: agent.renderer.run(output.data))
                            if state.decision and state.decision.verdict == "error":
                                content += "\n\n探针运行失败，未完成复查。"
                            return AgentMessage("analyst", content, review)
                elif output.retryable:
                    review = AgentReviewInfo(False, output.error_code)
                    hint = output.message
                else:
                    state.stop_reason = output.error_code
                    state.stage = "DENIED" if output.status == "denied" else "FAILED"
                    attempt.update(status=output.status, error_code=output.error_code)
                    raise QueryDenied(output.message) if output.status == "denied" else ValueError(output.message)

                # 只有可修复错误才能进入下一轮。由 AgentTeam 统一决定修订和重复错误终止。
                self._check_budget()
                key = response.sql.strip(), review.code
                attempt["error_code"] = review.code
                if key in state.seen_failures:
                    state.stop_reason = "REPEATED_ERROR"
                    state.stage = "FAILED"
                    raise RuntimeError("重复生成相同 SQL 和错误，已停止")
                if state.attempt >= self.context.max_attempts:
                    state.stop_reason = "BUDGET_EXHAUSTED"
                    state.stage = "FAILED"
                    raise ValueError("查询未通过检查，请换个问法")
                state.seen_failures.add(key)
                state.feedback = dict(previous_sql=response.sql, code=review.code, hint=hint)
                attempt["status"] = "retry"
                request = replace(request, attempt=state.attempt + 1, feedback=state.feedback)
