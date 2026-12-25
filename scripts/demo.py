from init_demo_db import DB, initialize
from datapilot_agent.llm.mock_client import DEMO
from datapilot_agent.policy_client import policy_client
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.sqlite_db import SQLiteResource


if __name__ == "__main__":
    if not DB.exists():
        initialize(DB)
    session = ChatSession(policy_client("mock"), SQLiteResource(DB), max_attempts=1)
    print(session.settings())
    try:
        answer = session.submit(DEMO, ["2025 年 3 月净销售额（分）"])
        print(f"source=mock request_id={DEMO.request_id} executions={session.resource.executions}")
        print(answer)
    finally:
        session.tracer.release(DB.parents[1] / "reports/demo-trace.jsonl")
