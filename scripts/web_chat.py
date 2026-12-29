"""在已配置 local 的 Agent 仓库运行本地网页。"""
import argparse
from init_demo_db import DB, add_dataset, prepare
from datapilot_agent.qa import online_settings
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.web import make_server
from datapilot_agent.core.config import load_config


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    add_dataset(parser)
    parser.add_argument("--offline-analysis", action="store_true", help="仅在 commerce 上使用内置分析，不调用模型")
    parser.add_argument("--no-history", action="store_true", help="禁用本次服务的历史读写")
    args = parser.parse_args()
    if args.offline_analysis:
        from datapilot_agent.verification.commerce_reference import OfflineAnalysis
        if args.dataset != "commerce":
            parser.error("--offline-analysis 需要 --dataset commerce")
        client, config = OfflineAnalysis(), None
    else:
        client, config = online_settings(DB.parents[1])
    path, version = prepare(args.dataset)
    history = (config or load_config(env={})).persistence
    history_path = DB.parents[1] / history.database if history.enabled and not args.no_history else None
    with make_server(
        client,
        path,
        dataset=args.dataset,
        config=config, history_path=history_path, persistence=history,
        main_factory=None if args.offline_analysis else lambda: MainClient(DB.parents[1] / ".env"),
        trace_path=DB.parents[1] / "reports/web-trace.jsonl",
    ) as server:
        print(f"DataPilot · {args.dataset} {version} · http://127.0.0.1:7860", flush=True)
        server.serve_forever()
