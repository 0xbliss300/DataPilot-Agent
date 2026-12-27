"""主模型与规划器委派已注册的销售业务动作。"""
from .base import ActionOutput, ActionStatus
from ..core.errors import STOP_REASONS


class SalesQueryAction:
    def __init__(self, query, results, check_budget, *, compare_months=False):
        self.name = "tool.compare_months" if compare_months else "tool.query_sales"
        self._query = query
        self._results = results
        self._check_budget = check_budget

    def run(self, context, payload: str) -> ActionOutput[dict]:
        """查询或比较一次，保留网页明细并向中间件返回结构化终态。"""
        result = self._query(context, payload)
        if type(result) is not dict:
            raise TypeError("销售查询必须返回字典")
        reason = result.get("reason")
        if type(reason) is not str or (reason not in STOP_REASONS and reason != "FAILED"):
            raise ValueError("销售查询返回了无效的结束原因")
        if reason == "SUCCESS":
            self._check_budget(context)
        else:
            message = result["reply"]
            if not isinstance(message, str):
                raise TypeError("销售查询必须返回文本说明")
        # 网页展示所有已完成的委派，包含拒绝和失败的查询明细。
        self._results.append(result)
        if reason == "SUCCESS":
            return ActionOutput.success(result)
        if reason == "DENIED":
            return ActionOutput.denied(message)
        if reason in ("CLARIFY", "MISSING_TOPIC"):
            return ActionOutput(ActionStatus.NEED_CLARIFICATION, result, reason, message)
        if reason == "UNSUPPORTED":
            return ActionOutput.unsupported(message)
        return ActionOutput.failure(reason, message, data=result)


class MonthlyPlanAction:
    name = "tool.plan_monthly"

    def __init__(self, planner):
        self._planner = planner

    def run(self, context, payload: dict) -> ActionOutput[str]:
        """委派已绑定的子规划器，由子规划器校验月份及指标。"""
        return ActionOutput.success(self._planner.receive(payload))


def execute_sales_tool(executor, context, action, payload, *, stage):
    """让后置钩子观察守卫拒绝，然后将原异常交回请求编排层分类。"""
    rejection = None

    def on_denied(exc):
        nonlocal rejection
        rejection = exc

    output = executor.execute(context, action, payload, stage=stage, on_denied=on_denied)
    if rejection is not None:
        raise rejection
    return output
