"""主模型与规划器委派已注册的销售业务动作。"""
from .base import ActionOutput, ActionStatus
from .results import SalesQueryResult
from ..core.errors import request_status


class SalesQueryAction:
    def __init__(self, query, *, compare_months=False):
        self.name = "tool.compare_months" if compare_months else "tool.query_sales"
        self._query = query

    def run(self, context, payload: str) -> ActionOutput[SalesQueryResult]:
        """只映射查询终态，委派记录由调用方持有。"""
        result = self._query(context, payload)
        if type(result) is not SalesQueryResult:
            raise TypeError("销售查询必须返回 SalesQueryResult")
        reason, message = result.reason, result.reply
        status = ActionStatus(request_status(reason))
        if status == ActionStatus.SUCCESS:
            return ActionOutput.success(result)
        data = None if status in (ActionStatus.DENIED, ActionStatus.UNSUPPORTED) else result
        return ActionOutput(status, data, reason, message)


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
