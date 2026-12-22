from init_demo_db import DB, initialize
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.agents.sql_analyst import SQLAnalystAgent
from datapilot_agent.agents.user_proxy import UserProxyAgent
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import TracingMiddleware
from datapilot_agent.llm.mock_client import DEMO
from datapilot_agent.policy_client import policy_client
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.resource.sqlite_db import SQLiteResource
from datapilot_agent.tracer.tracer import Tracer


if __name__ == "__main__":
    if not DB.exists():
        initialize(DB)
    memory, tracer, resource = AgentMemory(), Tracer(), SQLiteResource(DB)
    context = AgentContext("demo", DEMO.request_id, DEMO.model_version)
    analyst = SQLAnalystAgent().bind(context, memory, policy_client("mock"),
                                     SQLAction(resource, memory), RenderAction(["2025 年 3 月净销售额（分）"]),
                                     TracingMiddleware(tracer)).build()
    reply = UserProxyAgent(analyst).receive(DEMO)
    print(f"source=mock request_id={context.request_id} executions={resource.executions}")
    print(reply.content)
    tracer.export(DB.parents[1] / "reports/demo-trace.jsonl")
