"""由 Day05 入口在 datapilot-rl 环境执行，工作目录为配套 RL 仓库。"""
import json
from pathlib import Path
import sys

from datapilot.prompts import VERSION, prompt
from datapilot.serve import build_manifest, load_generator, resolve_model


def main():
    source, output, adapter = sys.argv[1:]
    path, name = resolve_model(adapter)
    manifest = build_manifest(path, name)
    if VERSION != "d2-v1" or manifest["max_new_tokens"] != 256:
        raise ValueError("训练模板或解码配置不一致")
    generate = load_generator(path)
    rows = []
    for item in json.loads(Path(source).read_text(encoding="utf8")):
        # 反馈作为问题前缀传入训练模板，不传标准答案或评判字段。
        text = prompt(item["question"])
        raw, stop, n, m = generate([dict(role="user", content=text)], 256)
        rows.append(dict(prompt=text, raw=raw, finish=stop, tokens=n, output_tokens=m))
    Path(output).write_text(json.dumps(dict(manifest=manifest, rows=rows)), encoding="utf8")


if __name__ == "__main__":
    main()
