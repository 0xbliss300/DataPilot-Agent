"""只提交完整任务。中断时丢弃最后一行未完成的写入。"""
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from uuid import uuid4
import re


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_manifest(root, run_id):
    """仅读取运行根目录下合法编号的清单。"""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("运行编号无效")
    manifest = json.loads((root / run_id / "manifest.json").read_text(encoding="utf8"))
    if digest(manifest["config"]) != manifest["digest"]:
        raise ValueError("运行清单已改变")
    return manifest


def open_run(config, resume=None, root=Path("reports/agent-eval")):
    """配置变化时分配新目录，不混用模型、数据、题库和解码参数。"""
    if resume:
        folder = root / resume
        manifest = read_manifest(root, resume)
        if manifest["digest"] == digest(config):
            file = folder / "results.jsonl"
            raw = file.read_bytes()
            end = raw.rfind(b"\n") + 1
            if end != len(raw):
                with file.open("r+b") as stream:
                    stream.truncate(end)
            rows = [json.loads(line) for line in raw[:end].splitlines()]
            if len({r["id"] for r in rows}) != len(rows):
                raise ValueError("恢复记录包含重复题号")
            return folder, rows
    folder = root / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8])
    folder.mkdir(parents=True)
    (folder / "results.jsonl").touch()
    (folder / "manifest.json").write_text(json.dumps(dict(config=config, digest=digest(config)),
                                                     indent=2, ensure_ascii=False), encoding="utf8")
    return folder, []


def append(folder, row):
    with (folder / "results.jsonl").open("a", encoding="utf8") as file:
        file.write(json.dumps(row, ensure_ascii=False)+"\n")
        file.flush()
        os.fsync(file.fileno())
