"""离线查询本地追踪 JSONL，不连接模型或数据库。"""
import argparse
import json
from pathlib import Path

from datapilot_agent.tracer.reader import (
    error_report,
    format_errors_report,
    format_list_table,
    format_show_report,
    format_stats_report,
    format_tree,
    read_traces,
    statistics,
)


def main(argv=None):
    """解析命令行并向终端输出脱敏 JSON 或纯文本报告，参数错误或未找到链路时退出码为 2。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, action="append", help="指定追踪 JSONL，可重复")
    parser.add_argument("--format", choices=("json", "text"), default=None, help="输出格式，默认 json")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "show", "stats", "errors"):
        sub = commands.add_parser(name)
        sub.add_argument("--file", dest="files", type=Path, action="append", help="指定追踪 JSONL，可重复")
        # 子命令使用独立 dest 且默认 None，避免覆盖顶层显式传入的 --format。
        sub.add_argument("--format", dest="sub_format", choices=("json", "text"), default=None, help="输出格式，默认 json")
        if name == "list":
            sub.add_argument("--limit", type=int, default=5)
            sub.add_argument("--conv-id", help="仅展示指定会话的链路")
        if name == "show":
            choice = sub.add_mutually_exclusive_group(required=True)
            choice.add_argument("--last", action="store_true")
            choice.add_argument("--trace-id")
            choice.add_argument("id", nargs="?")
    args = parser.parse_args(argv)
    output_format = args.sub_format or args.format or "json"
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
                if output_format == "text":
                    print(format_show_report(summary, spans))
                else:
                    print(json.dumps(summary, ensure_ascii=False, indent=2))
                    print(format_tree(spans))
                return
        parser.error("未找到指定链路")
    if args.command == "list":
        if args.limit < 0:
            parser.error("--limit 不能为负数")
        if args.conv_id is not None:
            summaries = [item for item in summaries if item.get("conv_id") == args.conv_id]
        selected = summaries[:args.limit]
        if output_format == "text":
            print(format_list_table(selected))
            return
        keys = ("trace_id", "ended_at", "status", "stop_reason", "end_to_end_ms", "total_model_calls",
                "total_tokens", "sql_calls", "probe_calls", "warning")
        rows = [{key: item[key] for key in keys} for item in selected]
    elif args.command == "stats":
        stats_data = statistics(summaries)
        if output_format == "text":
            print(format_stats_report(stats_data))
            return
        rows = [stats_data]
    else:
        report_data = error_report(traces)
        if output_format == "text":
            print(format_errors_report(report_data))
            return
        rows = [report_data]
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
