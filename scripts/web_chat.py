"""在已配置 local 的 Agent 仓库运行本地网页。"""
from init_demo_db import DB, initialize
from datapilot_agent.qa import online_settings
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.web import make_server


if __name__ == "__main__":
    client, config = online_settings(DB.parents[1])
    if not DB.exists():
        initialize(DB)
    with make_server(
        client,
        DB,
        config=config,
        main_factory=lambda: MainClient(DB.parents[1] / ".env"),
        trace_path=DB.parents[1] / "reports/web-trace.jsonl",
    ) as server:
        print("DataPilot · http://127.0.0.1:7860", flush=True)
        server.serve_forever()
