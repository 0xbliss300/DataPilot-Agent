"""在已配置 local 的 Agent 仓库运行本地网页。"""
from init_demo_db import DB, initialize
from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.web import make_server


if __name__ == "__main__":
    client = ChatClient.from_env(DB.parents[1] / ".env")
    if not DB.exists():
        initialize(DB)
    with make_server(
        client,
        DB,
        main_factory=lambda: MainClient(DB.parents[1] / ".env"),
        trace_path=DB.parents[1] / "reports/web-trace.jsonl",
    ) as server:
        print("DataPilot · http://127.0.0.1:7860", flush=True)
        server.serve_forever()
