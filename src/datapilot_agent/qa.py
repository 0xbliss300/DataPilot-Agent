from uuid import uuid4

from .action.render_action import RenderAction
from .action.sql_action import SQLAction
from .agents.sql_analyst import SQLAnalystAgent
from .agents.user_proxy import UserProxyAgent
from .core.context import AgentContext
from .llm.contracts import GenerateSQLRequest
from .memory.session_memory import AgentMemory
from .resource.sqlite_db import COLUMNS


def ask(question, client, resource):
    if not question.strip():
        raise ValueError("请输入问题")
    context = AgentContext(uuid4().hex, uuid4().hex, client.model, 2, client.provider)
    request = GenerateSQLRequest(
        context.request_id, client.model, "sqlite", question,
        [f"{name}({', '.join(sorted(columns))})" for name, columns in COLUMNS.items()],
        ["orders.id 是订单主键，day 是下单日，paid_cents 是实付分，均已支付",
         "refunds.order_id 关联订单，cents 是成功退款分，一笔订单可多次退款",
         "净销售额为实付减全部成功退款，按下单日归属，未记录退款时间"],
    )
    memory = AgentMemory()
    agent = SQLAnalystAgent().bind(context, memory, client, SQLAction(resource, memory),
                                   RenderAction()).build()
    return UserProxyAgent(agent).receive(request).content
