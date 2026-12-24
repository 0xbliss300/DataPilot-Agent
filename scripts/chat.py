import argparse
import sys

import httpx

from init_demo_db import DB, initialize
from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.verification.policy import Policy
from datapilot_agent.resource.sqlite_db import SQLiteResource


def main():
    parser = argparse.ArgumentParser(description="对本地订单与退款演示库提问")
    parser.add_argument("question", nargs="?")
    parser.add_argument("--strategy", choices=("F", "H", "I"), default="F", help="执行修复、随机复查或风险复查")
    args = parser.parse_args()
    try:
        client = ChatClient.from_env(DB.parents[1] / ".env")
    except httpx.InvalidURL:
        parser.error("BASE_URL 格式有误")
    except ValueError as exc:
        parser.error(str(exc))
    if not DB.exists():
        initialize(DB)
    session = ChatSession(client, SQLiteResource(DB), policy=Policy(args.strategy))
    print(session.settings(), file=sys.stderr)
    if args.question is None:
        print(f"{client.provider} / {client.model} · 输入 /reset 开启新会话，exit 退出")
    while True:
        try:
            question = args.question if args.question is not None else input("你 > ").strip()
            if args.question is None and question.lower() in {"exit", "quit", "退出"}:
                return 0
            if args.question is None and question == "/reset":
                session.reset()
                print("已开启新会话")
                continue
            try:
                print(session.ask(question))
            finally:
                session.tracer.export(DB.parents[1] / "reports/chat-trace.jsonl")
        except (EOFError, KeyboardInterrupt):
            return 0
        except (RuntimeError, ValueError) as exc:
            print(f"查询失败，{exc}", file=sys.stderr)
            if args.question is not None:
                return 1
        if args.question is not None:
            return 0


if __name__ == "__main__":
    sys.exit(main())
