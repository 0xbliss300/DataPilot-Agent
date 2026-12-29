import argparse
from pathlib import Path

from datapilot_agent.agents.main_agent import SalesTool
from datapilot_agent.reporting import build_report, save
import sys

import httpx

from init_demo_db import DB, add_dataset, prepare
from datapilot_agent.qa import ChatSession, online_settings
from datapilot_agent.resource.sqlite_db import SQLiteResource


def main():
    parser = argparse.ArgumentParser(description="对本地订单与退款演示库提问")
    parser.add_argument("question", nargs="?")
    parser.add_argument("--strategy", choices=("F", "H", "I"), help="执行修复、随机复查或风险复查")
    parser.add_argument("--request-timeout", type=float, help="整轮请求上限（秒）")
    add_dataset(parser)
    parser.add_argument("--offline-analysis", action="store_true", help="仅在 commerce 上使用内置分析，不调用模型")
    formats = ("markdown", "csv", "excel", "all")
    parser.add_argument("--export", choices=formats, help="导出本轮已核验结果")
    parser.add_argument("--output-dir", type=Path, default=Path("reports/exports"), help="本地报告目录")
    args = parser.parse_args()

    def write(report, fmt):
        if fmt not in formats:
            raise ValueError("请选择 markdown、csv、excel 或 all")
        if report is None:
            raise ValueError("本轮没有可导出的已核验结果")
        for path in save(report, fmt, args.output_dir):
            print(f"已导出 {path.resolve()}")

    report = None
    try:
        if args.offline_analysis:
            from datapilot_agent.verification.commerce_reference import OfflineAnalysis
            if args.dataset != "commerce":
                parser.error("--offline-analysis 需要 --dataset commerce")
            client, config = OfflineAnalysis(), None
        else:
            client, config = online_settings(DB.parents[1], strategy=args.strategy, request_timeout=args.request_timeout)
    except httpx.InvalidURL:
        parser.error("BASE_URL 格式有误")
    except ValueError as exc:
        parser.error(str(exc))
    path, version = prepare(args.dataset)
    from datapilot_agent.core.config import ExecutionConfig
    limits = config.execution if config else ExecutionConfig()
    db = SQLiteResource(path, dataset=args.dataset, timeout_seconds=limits.sql_timeout, max_rows=limits.max_rows)
    session = ChatSession(client, db, config=config, request_timeout=args.request_timeout)
    print(f"dataset={args.dataset} version={version}", session.settings(), file=sys.stderr)
    if args.question is None:
        print(f"{client.provider} / {client.model} · 输入 /reset 开启新会话，/export all 导出，exit 退出")
    while True:
        try:
            question = args.question if args.question is not None else input("你 > ").strip()
            if args.question is None and question.lower() in {"exit", "quit", "退出"}:
                return 0
            if args.question is None and question == "/reset":
                report = None
                session.reset()
                print("已开启新会话")
                continue
            if args.question is None and question.split()[:1] == ["/export"]:
                write(report, question.partition(" ")[2].strip() or "all")
                continue
            report = None
            try:
                result = SalesTool(session, lambda *_: None).receive(question, full_reply=True)
                print(result.reply)
                report = build_report(question, (result,), result.reason)
                if args.export:
                    write(report, args.export)
            finally:
                session.tracer.release(DB.parents[1] / "reports/chat-trace.jsonl")
        except (EOFError, KeyboardInterrupt):
            return 0
        except TimeoutError as exc:
            print(f"查询超时，{exc}", file=sys.stderr)
            if args.question is not None:
                return 1
        except (OSError, ImportError) as exc:
            print(f"文件操作失败，{exc}", file=sys.stderr)
            if args.question is not None:
                return 1
        except (RuntimeError, ValueError) as exc:
            print(f"查询失败，{exc}", file=sys.stderr)
            if args.question is not None:
                return 1
        if args.question is not None:
            return 0


if __name__ == "__main__":
    sys.exit(main())
