from pathlib import Path
from datapilot_agent.resource.sqlite_db import initialize as initialize_minimal, extend_demo

DB = Path(__file__).resolve().parents[1] / "data/demo.db"

def initialize(path):
    """应用使用扩展演示库，测试可以独立创建三单样本。"""
    initialize_minimal(path)
    extend_demo(path)


if __name__ == "__main__":
    if DB.exists():
        extend_demo(DB)
    else:
        initialize(DB)
    print(DB)
