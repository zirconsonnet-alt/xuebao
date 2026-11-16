"""下载指定公开海龟汤题库，去除猜测训练记录，保存统一题目与来源快照。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.vendors.nonebot_plugin_sp.question_bank import BUNDLED_BANKS, normalize_records


SOURCES = [
    {
        "name": "turtlebench",
        "homepage": "https://huggingface.co/datasets/Duguce/TurtleBench1.5k",
        "license": "Apache-2.0（数据卡声明）",
        "files": ["https://huggingface.co/datasets/Duguce/TurtleBench1.5k/resolve/main/chinese/staging/stories.json"],
        "readme": "https://huggingface.co/datasets/Duguce/TurtleBench1.5k/raw/main/README.md",
    },
    {
        "name": "turtlebench_extended_zh",
        "homepage": "https://huggingface.co/datasets/nycu-ai113-dl-final-project/TurtleBench-extended-zh",
        "license": "数据卡标记 Apache-2.0，同时声明仅限学术研究",
        "files": [f"https://huggingface.co/datasets/nycu-ai113-dl-final-project/TurtleBench-extended-zh/resolve/main/{name}"
                  for name in ("train_8k.json", "test_1.5k.json")],
        "readme": "https://huggingface.co/datasets/nycu-ai113-dl-final-project/TurtleBench-extended-zh/raw/main/README.md",
    },
    {
        "name": "astrbot_soupai",
        "homepage": "https://github.com/KONpiGG/astrbot_plugin_soupai",
        "license": "仓库 LICENSE 为 AGPL-3.0，README 声明 MIT；题目独立授权未核实",
        "files": ["https://raw.githubusercontent.com/KONpiGG/astrbot_plugin_soupai/master/network_soupai.json"],
        "readme": "https://raw.githubusercontent.com/KONpiGG/astrbot_plugin_soupai/master/README.md",
        "license_url": "https://raw.githubusercontent.com/KONpiGG/astrbot_plugin_soupai/master/LICENSE",
    },
    {
        "name": "situation_puzzle",
        "homepage": "https://github.com/ZeroTang05/Situation-Puzzle",
        "license": "GPL-3.0（仓库声明）；含第三方改编故事，逐题来源见来源快照",
        "files": ["https://raw.githubusercontent.com/ZeroTang05/Situation-Puzzle/dev/data/library.json"],
        "readme": "https://raw.githubusercontent.com/ZeroTang05/Situation-Puzzle/dev/README.md",
        "license_url": "https://raw.githubusercontent.com/ZeroTang05/Situation-Puzzle/dev/LICENSE",
        "attribution_url": "https://raw.githubusercontent.com/ZeroTang05/Situation-Puzzle/dev/data/sources.md",
    },
]


def download(url):
    with urlopen(Request(url, headers={"User-Agent": "xuebao-turtle-soup-importer"}), timeout=60) as response:
        return response.read()


def fetch_source(source):
    records, snapshots, inputs = [], {}, []
    for url in source["files"]:
        raw = download(url)
        data = json.loads(raw.decode("utf-8-sig"))
        records.extend(data)
        inputs.append({"url": url, "sha256": hashlib.sha256(raw).hexdigest(), "records": len(data)})
    for key, suffix in (("readme", "README.md"), ("license_url", "LICENSE.txt"), ("attribution_url", "sources.md")):
        if source.get(key):
            snapshots[f"{source['name']}.{suffix}"] = download(source[key])
    puzzles = normalize_records(records, source["name"])
    return source, inputs, puzzles, snapshots


def main():
    # 先全部下载和解析成功，再写文件，避免失败时留下半套题库。
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(fetch_source, SOURCES))
    BUNDLED_BANKS.mkdir(parents=True, exist_ok=True)
    snapshots_dir = BUNDLED_BANKS / "sources"
    snapshots_dir.mkdir(exist_ok=True)
    manifest = {"downloaded_at": datetime.now(timezone.utc).isoformat(), "sources": []}
    for source, inputs, puzzles, snapshots in results:
        filename = f"{source['name']}.json"
        output = json.dumps([asdict(puzzle) for puzzle in puzzles], ensure_ascii=False, indent=2) + "\n"
        (BUNDLED_BANKS / filename).write_text(output, encoding="utf-8")
        for name, content in snapshots.items():
            (snapshots_dir / name).write_bytes(content)
        manifest["sources"].append({**source, "inputs": inputs, "unique_puzzles": len(puzzles), "output": filename})
        print(f"{source['name']}: {sum(item['records'] for item in inputs)} records -> {len(puzzles)} puzzles")
    (BUNDLED_BANKS / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
