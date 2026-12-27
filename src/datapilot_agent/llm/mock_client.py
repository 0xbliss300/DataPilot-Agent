"""Only replay the fixed D1 case."""
from .contracts import GenerateSQLRequest, GenerateSQLResponse
from ..core.errors import ContractViolationError

DEMO = GenerateSQLRequest(**{
    "request_id": "demo-001",
    "model_version": "mock",
    "dialect": "sqlite",
    "question": "2025 年 3 月净销售额是多少？",
    "schema": [
        "orders(id,day,paid_cents)",
        "refunds(order_id,cents)"
    ],
    "rules": [
        "按下单月",
        "订单均已支付",
        "减去所有成功退款",
        "单位为分"
    ],
    "attempt": 1,
    "feedback": None
})
QUERY_B = """WITH r AS (
    SELECT order_id, SUM(cents) AS total FROM refunds GROUP BY order_id
)
SELECT SUM(o.paid_cents - COALESCE(r.total, 0))
FROM orders o LEFT JOIN r ON o.id = r.order_id
WHERE o.day >= '2025-03-01' AND o.day < '2025-04-01'"""


class MockLLMClient:
    provider = model = "mock"

    def generate(self, request):
        if request != DEMO:
            raise ContractViolationError("INVALID_INPUT")
        return GenerateSQLResponse(request.request_id, request.model_version, QUERY_B)
