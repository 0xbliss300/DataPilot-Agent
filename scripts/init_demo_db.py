"""初始化、CLI 和 Web 共用同一组固定路径，不接受浏览器传入的路径。"""
import argparse
from pathlib import Path

from datapilot_agent.resource.commerce import initialize_commerce
from datapilot_agent.resource.schema import CATALOG
from datapilot_agent.resource.sqlite_db import initialize as initialize_minimal, extend_demo

DB = Path(__file__).resolve().parents[1] / "data/demo.db"


def initialize(path):
    """原库默认使用完整样本，三单测试单独初始化。"""
    initialize_minimal(path)
    extend_demo(path)


def add_dataset(parser):
    """注册启动参数，历史命令默认使用 demo。"""
    parser.add_argument("--dataset", choices=tuple(CATALOG), default="demo")


def prepare(dataset, *, refresh=False):
    """返回选定库路径。显式初始化时复核六表库，绝不覆盖旧库。"""
    version = CATALOG[dataset].version
    path = DB.with_name(f"{dataset}.db")
    if dataset == "commerce":
        if refresh or not path.exists():
            report = initialize_commerce(path)
            if refresh:
                print(report)
    elif not path.exists():
        initialize(path)
    elif refresh:
        extend_demo(path)
    return path, version


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    add_dataset(parser)
    print(prepare(parser.parse_args().dataset, refresh=True)[0])
