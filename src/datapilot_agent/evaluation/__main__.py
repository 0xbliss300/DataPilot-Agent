"""运行 python -m datapilot_agent.evaluation --help 查看选项。"""
import argparse
from .runner import run


def main():
    parser = argparse.ArgumentParser(description="Agent 任务评测与恢复")
    parser.add_argument("--suite", choices=["sample","commerce"])
    parser.add_argument("--provider", choices=["mock","local","templates"])
    parser.add_argument("--category", choices=["product","category","user","trend","multi","control"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--resume")
    try:
        args = parser.parse_args()
        if args.limit is not None and args.limit < 1:
            parser.error("--limit 须为正数")
        folder, summary = run(**vars(args))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(summary["rates"]["final"], folder / "report.md")


if __name__ == "__main__":
    main()
