"""合并地名回填结果：backfill_output.json + backfill_input.jsonl → data/<年份>.json。

- backfill_output.json 里只列了有地名的日期，其余日期按 null 处理
- 保留 data/ 里已有的赏析、作者小传、图片路径等字段
- 图片路径从 OUT_DIR/<date>/ 里找

用法：python scripts/merge_backfill.py
"""

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backfill_places import build_record, load_year  # noqa: E402
from poetry_meta import PROVINCES  # noqa: E402


def main() -> int:
    input_path = ROOT / "backfill_input.jsonl"
    output_path = ROOT / "backfill_output.json"
    data_dir = ROOT / "data"
    output_dir = ROOT / "OUT_DIR"

    inputs = []
    for line in input_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            inputs.append(json.loads(line))
    places = json.loads(output_path.read_text(encoding="utf-8"))
    print(f"input dates={len(inputs)} place entries={len(places)}")

    # 校验：键必须是输入里的日期，省份必须在白名单内
    input_dates = {item["date"] for item in inputs}
    unknown = sorted(set(places) - input_dates)
    bad_province = sorted(k for k, v in places.items() if v["province"] not in PROVINCES)
    if unknown:
        print("WARN dates not in input:", unknown)
    if bad_province:
        print("ERROR bad province:", bad_province)
        return 1

    # 已有记录（保留赏析 / 小传 / 图片等）
    existing = {}
    for path in sorted(data_dir.glob("*.json")):
        if path.stem.isdigit():
            for day in load_year(path).get("days", []):
                if isinstance(day, dict) and day.get("date"):
                    existing[day["date"]] = day

    records = {}
    for item in inputs:
        date, sentence = item["date"], item["sentence"]
        records[date] = build_record(date, sentence, places.get(date), output_dir, existing.get(date))

    # 保留 data 里已有但输入里没有的日期（如 2026-12-30 的新记录）
    for date, day in existing.items():
        records.setdefault(date, day)

    by_year = {}
    for date, record in records.items():
        by_year.setdefault(date[:4], []).append(record)

    for year, items in sorted(by_year.items()):
        items.sort(key=lambda d: d["date"])
        path = data_dir / f"{year}.json"
        payload = {
            "year": int(year),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "days": items,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with_place = sum(1 for d in items if d.get("place"))
        print(f"{path.name}: {len(items)} days, {with_place} with place")

    total = sum(len(v) for v in by_year.values())
    with_place = sum(1 for r in records.values() if r.get("place"))
    print(f"total days={total} with_place={with_place}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
