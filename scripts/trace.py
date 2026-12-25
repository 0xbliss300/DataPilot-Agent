"""离线查询本地追踪 JSONL，不连接模型或数据库。"""
import argparse
import json
from pathlib import Path

from datapilot_agent.tracer.reader import error_report, format_tree, read_traces, statistics


def main(argv=None):
    """解析命令行并向终端输出脱敏 JSON 和调用树，参数错误或未找到链路时退出码为 2。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, action="append", help="指定追踪 JSONL，可重复")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "show", "stats", "errors"):
        sub = commands.add_parser(name)
        sub.add_argument("--file", dest="files", type=Path, action="append", help="指定追踪 JSONL，可重复")
        if name == "list":
            sub.add_argument("--limit", type=int, default=5)
        if name == "show":
            choice = sub.add_mutually_exclusive_group(required=True)
            choice.add_argument("--last", action="store_true")
            choice.add_argument("--trace-id")
            choice.add_argument("id", nargs="?")
    args = parser.parse_args(argv)
    reports = Path(__file__).resolve().parents[1] / "reports"
    paths = (args.file or []) + (args.files or [])
    if any(not path.is_file() for path in paths):
        parser.error("指定的追踪文件不存在")
    try:
        traces = read_traces(paths or [reports / f"{source}-trace.jsonl" for source in ("chat", "web", "demo")])
    except OSError:
        parser.error("读取追踪文件失败")
    summaries = [summary for summary, _ in traces]
    if args.command == "show":
        for summary, spans in traces:
            if args.last or summary["trace_id"] == (args.trace_id or args.id):
                print(json.dumps(summary, ensure_ascii=False, indent=2))
                print(format_tree(spans))
                return
        parser.error("未找到指定链路")
    if args.command == "list":
        if args.limit < 0:
            parser.error("--limit 不能为负数")
        keys = ("trace_id", "ended_at", "status", "stop_reason", "end_to_end_ms", "total_model_calls",
                "total_tokens", "sql_calls", "probe_calls", "warning")
        rows = [{key: item[key] for key in keys} for item in summaries[:args.limit]]
    elif args.command == "stats":
        rows = [statistics(summaries)]
    else:
        rows = [error_report(traces)]
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
