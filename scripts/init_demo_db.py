from pathlib import Path
from datapilot_agent.resource.sqlite_db import initialize

DB = Path(__file__).resolve().parents[1] / "data/demo.db"

if __name__ == "__main__":
    initialize(DB)
    print(DB)
