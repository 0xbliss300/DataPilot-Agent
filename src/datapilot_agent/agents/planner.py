"""执行主模型的月度指标计划。只接受已授权的指标和自然月，并共享外层截止时间与追踪树。"""
from contextlib import nullcontext
from dataclasses import replace
from functools import partial
import re
from threading import Lock
from time import monotonic
from uuid import uuid4

from ..action.executor import ActionExecutor
from ..action.results import QueryResult, SalesQueryResult
from ..action.sales_actions import SalesQueryAction, execute_sales_tool
from ..core.agent_runtime import AgentRuntime
from ..core.agent import Agent, exclusive_run
from ..core.errors import ContractViolationError
from ..llm.errors import ModelServiceError
from ..memory.temporal import month_range
from ..memory.types import BusinessState, DateRange
from ..core.budget import TimeBudget
from ..core.config import ModelConfig
from ..core.context import AgentContext
from ..core.middleware import (
    BudgetGuardMiddleware,
    MiddlewarePipeline,
    ModelContractGuard,
)

from ..verification.metrics import METRICS

# 沿用月度提示的别名，聚合表达式以指标注册表为准。
FIELDS = {key: (title, METRICS[title].expression.replace("r.amount", "t.r"))
          for key,title in dict(net="净销售额",orders="订单数",refunds="退款金额",paid="实付金额").items()}
MAX_PLAN_QUERIES = 8


def month_index(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", value):
        raise RuntimeError("计划月份无效，请指定完整年月。")
    return int(value[:4])*12 + int(value[-2:])-1


def month(i):
    return f"{i//12:04d}-{i%12+1:02d}"


def complete(client, messages, context, clock, event, *, tools, client_prompt):
    """主模型与重规划共用调用保护。旧版客户端不接收 timeout 时仍检查返回时刻。"""
    def validate():
        try:
            ModelContractGuard.validate_client_identity(context, client, client_prompt=client_prompt)
        except ContractViolationError:
            event["error_code"] = "MODEL_MISMATCH"
            raise

    event.update(executed=False, input_tokens=None, output_tokens=None, model_verified=False)
    validate()
    timed = AgentRuntime.validate_generate(client.complete, allow_untimed=True, tools=tools)

    def invoke(timeout):
        kwargs = {"tools": tools}
        if timed:
            kwargs["timeout"] = timeout
        try:
            reply = client.complete(messages, **kwargs)
        except ModelServiceError as exc:
            event["error_code"] = exc.code
            raise
        validate()
        return reply

    return AgentRuntime.call_model(context, client, invoke, clock=clock, event=event)


class PlannerAgent(Agent):
    def __init__(
        self,
        client,
        tool,
        emit,
        results,
        *,
        tracer=None,
        conv_id=None,
        request_id=None,
        deadline=None,
        llm_timeout=60.0,
        clock=None,
        prompt_version="planner-v1",
        context=None,
        client_prompt=None,
        prior_main_queries=0,
    ):
        if type(prior_main_queries) is not int or not 0 <= prior_main_queries <= MAX_PLAN_QUERIES:
            raise ValueError("已执行的主查询次数必须是 0 至 8 的整数")
        self.client, self.tool, self.emit, self.results = client, tool, emit, results
        self._run_lock = Lock()
        self.replans = 0
        self.tracer = tracer or getattr(getattr(tool, "session", None), "tracer", None)
        session = getattr(tool, "session", None)
        self.clock = clock or getattr(session, "clock", None) or monotonic
        self.client_prompt = client_prompt or getattr(client, "prompt_version", "main-v1")
        budget = getattr(tool, "budget", None)
        tool_deadline = getattr(tool, "deadline", None)
        limits = [limit for limit in (deadline, tool_deadline, getattr(budget, "deadline", None))
                  if limit is not None]
        cutoff = min(limits) if limits else None
        if context is None:
            model = ModelConfig(getattr(client, "provider", "openai"), getattr(client, "model", "unknown"),
                                prompt_version, min(llm_timeout, getattr(session, "llm_timeout", llm_timeout)))
            if budget is not None and cutoff is not None and (budget.deadline is None or cutoff < budget.deadline):
                budget = budget.with_deadline(cutoff)
            parent = getattr(tool, "parent", None)
            if parent is not None:
                model = replace(model, timeout_seconds=min(model.timeout_seconds, parent.llm_timeout))
                context = parent.child("planner", request_id=request_id, model=model)
            elif callable(getattr(session, "root_context", None)):
                if conv_id is not None and conv_id != session.conv_id:
                    raise ValueError("规划上下文与会话不一致")
                context = session.root_context(
                    request_id=request_id, deadline=cutoff if budget is None else None, budget=budget,
                    model=model, agent_name="planner", clock=self.clock,
                )
            else:
                context = AgentContext(
                    conv_id or getattr(session, "conv_id", None) or uuid4().hex,
                    request_id or uuid4().hex, model=model, agent_name="planner",
                    budget=budget or TimeBudget.create(deadline=cutoff, now=self.clock()),
                )
        if cutoff is not None and (context.deadline is None or cutoff < context.deadline):
            context = replace(context, budget=context.budget.with_deadline(cutoff))
        self.context = context
        # 本轮已执行的主查询计入计划的八次限制，结果列表可以由调用方复用。
        self.pipeline = MiddlewarePipeline.with_defaults(
            clock=self.clock, contract_guard=None, max_tool_calls=MAX_PLAN_QUERIES - prior_main_queries,
        )
        self._budget_guard = self.pipeline.get(BudgetGuardMiddleware)
        self._planned = None
        self.verified = True
        self._executor = ActionExecutor(self.pipeline)
        self._query_action = SalesQueryAction(self._receive_query)
        self._executor.register(self._query_action, str, SalesQueryResult)

    def _receive_query(self, context, question):
        receive_planned = getattr(self.tool, "receive_planned", None)
        if callable(receive_planned):
            result = receive_planned(question, context, self.clock, planned=self._planned)
        else:
            result = self.send(self.tool, question)
        # 独立规划器兼容旧工具，字典只在此入口转换。
        typed = result
        if type(result) is dict:
            table = result.get("table")
            if table:
                table = QueryResult(tuple(table.get("columns", ())), tuple(map(tuple, table["rows"])), 0)
            typed = SalesQueryResult(question, result.get("reply", ""), result["reason"], table)
        if type(typed) is not SalesQueryResult:
            raise TypeError("无效的规划查询结果")
        if typed.reason == "SUCCESS":
            self._budget_guard.check_budget(context)
        self.results.append(result)
        return typed

    def _span(self, stage, **extra):
        if not self.tracer:
            return nullcontext({})
        return self.tracer.span(self.context.request_id, stage, **self.context.trace_fields(),
                                agent="PlannerAgent", budget=self.context.budget, **extra)

    def receive(self, plan):
        """接收主模型选择的指标顺序，保留成功步骤，失败时仅调整未完成任务。"""
        with exclusive_run(self._run_lock):
            return self._run_plan(plan)

    def _run_plan(self, plan):
        self.pipeline.reset()
        self.replans = 0
        self.verified = True
        memory = getattr(getattr(self.tool, "session", None), "memory", None)
        execution_scope = (
            memory.execution_scope(self.context, release_span=partial(self._span, "memory.release"))
            if memory is not None else nullcontext()
        )
        with self._span("planner.run") as span_event, execution_scope:
            self._budget_guard.check_budget(self.context)
            with self._span("planner.validate") as check:
                try:
                    if set(plan) != {"start", "end", "steps"}:
                        raise RuntimeError("计划字段不完整")
                    start, end = month_index(plan["start"]), month_index(plan["end"])
                    steps = plan["steps"]
                    if (not 0 <= end-start < 24 or not isinstance(steps, list) or not 1 <= len(steps) <= 4
                            or any(not isinstance(s, str) or s not in FIELDS for s in steps)
                            or len(set(steps)) != len(steps)):
                        raise RuntimeError("请指定至多 24 个连续月份和不重复的指标。")
                    months = [month(i) for i in range(start, end+1)]
                except RuntimeError:
                    check.update(approved=False, error_code="INVALID_PLAN")
                    raise
                check["approved"] = True
            self._budget_guard.check_budget(self.context)
            self.emit("PlannerAgent", f"{months[0]} 至 {months[-1]} · " +
                      " → ".join(FIELDS[s][0] for s in steps) + " → 核对与汇总")
            values = {}
            for i, key in enumerate(steps, 1):
                self.emit("Executor", f"{i}/{len(steps)} · 按月统计{FIELDS[key][0]}")
                data = self.query(key, months)
                if data is None:
                    data = self.replan(key, months)
                if data is None:
                    raise RuntimeError("重新规划后仍未取得完整月度数据，已停止。请核对下方查询。")
                values[key] = data
                self.emit("VerifierAgent", f"{FIELDS[key][0]} · {len(data)} 个月，月份和数值格式通过")
            if {"net", "paid", "refunds"} <= values.keys():
                with self._span("planner.check", metric="net") as check:
                    if any(values["net"][m] != values["paid"][m]-values["refunds"][m] for m in months):
                        check.update(approved=False, error_code="METRIC_MISMATCH")
                        raise RuntimeError("实付减退款与净销售额不一致，已停止汇总。")
                    check["approved"] = True
                self.emit("VerifierAgent", "逐月核对通过：实付减退款等于净销售额")
            self.emit("PlannerAgent", "计划完成，按已查询数据汇总")
            span_event["replans"] = self.replans
            reply = self.summary(values, months)
            self.context.budget.check(self.clock())
            return reply

    def commerce_query(self, state, title):
        """在现有工具守卫、执行缓存及截止时间内委派一项经营查询。"""
        self._budget_guard.check_budget(self.context)
        self._planned = state
        try:
            output = execute_sales_tool(self._executor, self.context, self._query_action,
                                        title, stage="planner.query")
        finally:
            self._planned = None
        if output.status != "success":
            raise ContractViolationError(output.error_code or "RUNTIME_ERROR", output.message)
        if not output.data.verified or not output.data.table:
            raise ContractViolationError("INVALID_ROWS","该步骤没有可核验的结果。")
        return output.data

    def query(self, key, months, alternate=False):
        self._budget_guard.check_budget(self.context)
        label, expr = FIELDS[key]
        dates = ",".join(f"'{m}'" for m in months)
        group = "substr(o.day,1,7)"
        condition = f"{group} IN ({dates})"
        if alternate:
            condition = f"o.day>='{months[0]}-01' AND o.day<'{month(month_index(months[-1])+1)}-01'"
        join = "退款先按订单汇总为 r 再左连接为 t，无退款按零。" if key in ("net", "refunds") else "只查 orders o。"
        q = (f"按月统计{label}，使用 {condition} 筛选并按月份分组。{join}"
             f"依次输出 {group}、{expr}，每月一行。")
        # 计划范围来自通过校验的参数，避免从生成的提示词倒推月份和指标。
        start = month_range(*map(int, months[0].split("-"))).start
        end = month_range(*map(int, months[-1].split("-"))).end
        self._planned = BusinessState(metric=label, target=DateRange(start, end), dimensions=("月份",))
        try:
            output = execute_sales_tool(
                self._executor, self.context, self._query_action, q, stage="planner.query",
            )
        finally:
            self._planned = None
        if output.error_code == "TIMEOUT":
            raise TimeoutError(output.message or "请求总时间预算已耗尽")
        if output.status != "success":
            if output.error_code not in ("BUDGET_EXHAUSTED", "REPEATED_ERROR", "QUERY_LIMIT"):
                raise RuntimeError(output.message or "工具拒绝，停止计划")
            with self._span("planner.check", metric=key) as check:
                check.update(status="failed", approved=False, error_code=output.error_code)
            return None
        with self._span("planner.check", metric=key) as check:
            rows = output.data.text_rows()
            valid = (len(rows) == len(months) and all(len(r) == 2 and r[0] in months and
                     re.fullmatch(r"-?[0-9]+", r[1] or "") for r in rows))
            values = {m: int(v) for m, v in rows} if valid else {}
            if len(values) != len(months):
                check.update(status="failed", approved=False, error_code="INVALID_ROWS")
                return None
            self.verified &= output.data.verified
            check["approved"] = True
            return values

    def replan(self, key, months):
        if self.replans >= 2:
            return None
        self.context.budget.check(self.clock())
        self._budget_guard.ensure_tool_capacity()
        reason = self.results[-1]["reason"]
        if reason == "SUCCESS":
            reason = "列数、数值或月份覆盖不符"
        self.emit("Replanning", f"{reason} · 保留已完成步骤，请主模型调整{FIELDS[key][0]}查询")
        with self._span("planner.replan", input_tokens=None, output_tokens=None, executed=False,
                        metric=key, reason="INVALID_ROWS" if self.results[-1]["reason"] == "SUCCESS"
                        else self.results[-1]["reason"]) as gen:
            self.context.budget.check(self.clock())
            try:
                msg, _ = complete(
                    self.client,
                    [dict(role="user", content=(
                        f"{months[0]} 至 {months[-1]} 按月统计{FIELDS[key][0]}失败，原因为{reason}。"
                        "请选择新策略，仅返回英文单词 RANGE（改用起止日期）或 SPLIT（分成两段）。"))],
                    self.context, self.clock, gen, tools=False, client_prompt=self.client_prompt,
                )
            finally:
                self.replans += int(gen["executed"])
            strategy = msg["content"].strip().upper()
            if strategy not in ("RANGE", "SPLIT"):
                gen["error_code"] = "INVALID_STRATEGY"
                raise RuntimeError("主模型未返回有效的重新规划策略。")
            gen["replan_strategy"] = strategy
        if strategy == "SPLIT" and len(months) > 1:
            # 只有两个子区间都能查询时才执行拆分，避免仅完成其中一段。
            self._budget_guard.ensure_tool_capacity(2)
            self.emit("PlannerAgent", "新计划 · 拆分为两个时间段，再合并结果")
            mid = len(months)//2
            left = self.query(key, months[:mid], True)
            right = self.query(key, months[mid:], True)
            return left | right if left and right else None
        self.emit("PlannerAgent", "新计划 · 使用左闭右开的日期区间")
        return self.query(key, months, True)

    @staticmethod
    def summary(values, months):
        lines = []
        for key, data in values.items():
            total = sum(data.values())
            lines.append(FIELDS[key][0] + (f" {total} 单" if key == "orders" else f" {total/100:.2f} 元"))
        answer = [f"{months[0]} 至 {months[-1]} 合计，" + "，".join(lines) + "。"]
        if "net" in values:
            net = values["net"]
            high, low = max(net.values()), min(net.values())
            for label, amount in [("最高", high), ("最低", low)]:
                for m in months:
                    if net[m] == amount:
                        detail = [f"{FIELDS[k][0]} {v[m]} 单" if k == "orders" else
                                  f"{FIELDS[k][0]} {v[m]/100:.2f} 元" for k,v in values.items()]
                        answer.append(f"{label}月 {m}，" + "，".join(detail) + "。")
            a, b = max(net, key=net.get), min(net, key=net.get)
            if high != low and "refunds" in values:
                refunds = values["refunds"][a]-values["refunds"][b]
                answer.append(f"最高月比最低月净额多 {(high-low)/100:.2f} 元，实付差额 {(high-low+refunds)/100:+.2f} 元，退款对净额差异的贡献 {-refunds/100:+.2f} 元。")
            if high != low and "orders" in values:
                answer.append(f"两月订单数相差 {values['orders'][a]-values['orders'][b]:+d} 单。仅凭交易记录无法判断订单量变化的原因。")
        return "\n".join(answer)
