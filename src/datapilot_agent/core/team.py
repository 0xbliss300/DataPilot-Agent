"""同步编排。每个请求只有一个生成预算，失败与澄清均在这里终止。"""
from contextlib import contextmanager, ExitStack
from dataclasses import replace

from .message import AgentMessage, AgentReviewInfo
from .state import RunState
from ..agents.clarifier import ClarifierAgent
from ..agents.verifier import VerifierAgent
from ..verification.policy import Policy


class AgentTeam:
    def __init__(self, analyst):
        self.agent = analyst
        self.context = analyst.context
        self.emit = None
        self.policy = Policy()
        self.item_id = None

    @contextmanager
    def span(self, stage):
        with ExitStack() as stack:
            event = {}
            for guard in self.agent.middleware:
                record = stack.enter_context(guard.around(self.context, stage))
                if record is not None:
                    event = record
            if self.state.attempt:
                event["attempt"] = self.state.attempt
            yield event

    def run(self, request):
        """接收一轮提问。重试只替换生成请求，不追加新的用户消息。"""
        self.state = RunState()
        memory, ctx = self.agent.memory, self.context
        history = memory.history[ctx.conv_id]
        with self.span("request") as root:
            db = self.agent.action.resource
            root.update(max_attempts=ctx.max_attempts, sql_timeout=getattr(db, "timeout_seconds", None),
                        max_rows=getattr(db, "max_rows", None))
            try:
                if request.attempt != 1 or not request.question.strip():
                    raise ValueError("请输入有效的首轮问题")
                history.append(AgentMessage("user", request.question))
                del history[:-39]
                with self.span("resolve") as resolution:
                    code, action = ClarifierAgent().resolve(memory, request.question)
                    if self.emit:
                        self.emit("ClarifierAgent", {"DENIED": "权限拒绝", "UNSUPPORTED": "缺少数据",
                                  "CLARIFY": "等待补充条件", "MONTHLY": "确认两个月份和统计口径"}.get(code, "检查查询范围"))
                    if code == "DENIED":
                        self.state.stop_reason = code
                        raise ValueError(action)
                    if code in ("UNSUPPORTED", "CLARIFY"):
                        self.state.stop_reason = code
                        resolution["status"] = root["status"] = (
                            "unsupported" if code == "UNSUPPORTED" else "need_clarification")
                        reply = AgentMessage("analyst", action)
                        history.append(reply)
                        return reply
                    question = memory.resolve(ctx.conv_id, request.question)
                    if question is None:
                        resolution["status"] = root["status"] = "need_clarification"
                        self.state.stop_reason = "MISSING_TOPIC"
                        reply = AgentMessage("analyst", "请补充年份和统计指标，例如 2025年4月净销售额。")
                if question is not None:
                    if code == "MONTHLY":
                        with self.span("monthly"):
                            candidate = None
                            try:
                                candidate = self._generate(replace(request, question=action.prompt()), raw=True)
                            except (ValueError, RuntimeError):
                                # 授权、资源限制及协议校验失败均不得绕过。
                                if self.state.stop_reason not in ("REPEATED_ERROR", "BUDGET_EXHAUSTED"):
                                    raise
                            if self.emit:
                                self.emit("VerifierAgent", "核对月份、列数及每项金额与订单数")
                            reply = AgentMessage("analyst", action.run(self.agent, self.state, self.span, candidate))
                            if self.emit:
                                self.emit("VerifierAgent", "核对通过，采用模型结果" if self.state.monthly_source == "model"
                                          else "候选不可用或与核对结果不符，采用固定查询兜底")
                    else:
                        reply = self._generate(replace(request, question=question))
                    memory.confirm(ctx.conv_id, question)
                    self.state.stop_reason = "SUCCESS"
                history.append(reply)
                return reply
            except Exception as exc:
                self.state.stop_reason = self.state.stop_reason or type(exc).__name__
                root["status"] = "denied" if self.state.stop_reason == "DENIED" else "failed"
                root["error_code"] = self.state.stop_reason
                raise
            finally:
                root.update(probe_calls=self.state.probe_calls, llm_calls=self.state.llm_calls, sql_calls=self.state.sql_executions,
                            cache_hits=self.state.cache_hits, stop_reason=self.state.stop_reason)
                self.state.seen_failures.clear()

    def _generate(self, request, *, raw=False):
        agent, state = self.agent, self.state
        while True:
            state.attempt = request.attempt
            with self.span("attempt") as attempt:
                for guard in agent.middleware:
                    guard.before(self.context, request)
                with self.span("llm.generate"):
                    if self.emit:
                        self.emit("SQLAnalystAgent", f"{self.context.model_version} · 第 {request.attempt} 次生成 SQL")
                    state.llm_calls += 1
                    response = agent.thinking(request)
                    for guard in agent.middleware:
                        guard.after(self.context, response)
                output = agent.act(response, state=state, span=self.span)
                if output.status == "success":
                    with self.span("review") as check:
                        review = agent.review(output.data)
                        if not review.approved:
                            check.update(status="failed", error_code=review.code)
                    hint = "请检查查询"
                    if review.approved and raw:
                        return output.data
                    if review.approved and self.policy.strategy != "F":
                        # 复用已判错候选的结论，避免缓存命中后把同一错误当作修复成功。
                        fresh = state.decision is None
                        if fresh:
                            state.decision = VerifierAgent().review(
                                request, response.sql, output.data, state, self.policy, self.item_id, self.span)
                        decision = state.decision
                        repeated = (response.sql.strip(), decision.code) in state.seen_failures
                        if decision.verdict == "revise" and (fresh or repeated):
                            review = AgentReviewInfo(False, decision.code)
                            hint = decision.hint
                    if review.approved:
                        with self.span("render"):
                            content = agent.renderer.run(output.data)
                            if state.decision and state.decision.verdict == "error":
                                content += "\n\n探针运行失败，未完成复查。"
                            return AgentMessage("analyst", content, review)
                elif output.retryable:
                    review = AgentReviewInfo(False, output.error_code)
                    hint = output.message
                else:
                    state.stop_reason = output.error_code
                    attempt.update(status=output.status, error_code=output.error_code)
                    raise ValueError(output.message)

                # 只有可修复错误才能进入下一轮。相同候选的失败记录来自缓存。
                key = response.sql.strip(), review.code
                attempt["error_code"] = review.code
                if key in state.seen_failures:
                    state.stop_reason = "REPEATED_ERROR"
                    raise RuntimeError("重复生成相同 SQL 和错误，已停止")
                if state.attempt >= self.context.max_attempts:
                    state.stop_reason = "BUDGET_EXHAUSTED"
                    raise ValueError("查询未通过检查，请换个问法")
                state.seen_failures.add(key)
                attempt["status"] = "retry"
                request = replace(request, attempt=state.attempt + 1,
                                  feedback=dict(previous_sql=response.sql, code=review.code, hint=hint))
