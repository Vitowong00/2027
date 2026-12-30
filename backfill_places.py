"""回填历史诗句的地名：读取 Issue #1 评论，批量调用 le 生成地名，写入 data/<年份>.json。

在 GitHub Actions 里手动触发（backfill.yml），需要 LE_API_KEY 与 GITHUB_TOKEN。
"""

import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from openai import OpenAI

from poetry_meta import PROVINCES, parse_sentence_meta

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("backfill")

GITHUB_API = "https://api.github.com"
BATCH_SIZE = 20
WORKERS = int(os.environ.get("BACKFILL_WORKERS", "5"))
BATCH_ATTEMPTS = 2

BATCH_SYSTEM = """你是古典诗词编辑。下面每首诗给出编号和诗句，请判断诗中最具代表性的地名，并转换成今天的城市名与省级行政区名。

只输出 JSON 数组，不要 Markdown：
[{"i": 0, "name": "南京", "province": "江苏"}, {"i": 1, "place": null}]

要求：
1. 省份必须属于以下之一：北京、天津、上海、重庆、河北、山西、辽宁、吉林、黑龙江、江苏、浙江、安徽、福建、江西、山东、河南、湖北、湖南、广东、海南、四川、贵州、云南、陕西、甘肃、青海、台湾、内蒙古、广西、西藏、宁夏、新疆、香港、澳门。
2. 没有明确地名时输出 {"i": n, "place": null}。
3. 每个编号都要有一条结果，顺序不限。"""


def fetch_issue_comments(repo: str, issue: int, token: str) -> List[dict]:
    """分页拉取 issue 的全部评论（按创建时间升序）。"""
    comments: List[dict] = []
    page = 1
    while True:
        response = requests.get(
            f"{GITHUB_API}/repos/{repo}/issues/{issue}/comments",
            params={"per_page": 100, "page": page},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"GitHub API {response.status_code}")
        batch = response.json()
        if not batch:
            break
        comments.extend(batch)
        page += 1
    return comments


def parse_comment(body: str) -> Optional[Tuple[str, str]]:
    """从一条评论里解析出 (日期, 诗句)。"""
    date_match = re.search(r"--(\d{4}-\d{2}-\d{2})", body or "")
    if not date_match:
        return None
    poem_match = re.search(r"今天的一句诗[:：]\s*\n(.+?)(?:\n\s*\n|\n关于|\Z)", body, re.S)
    if not poem_match:
        return None
    sentence = poem_match.group(1).strip()
    if not sentence:
        return None
    return date_match.group(1), sentence


def collect_days(comments: List[dict]) -> Dict[str, str]:
    """按日期取最后一条评论里的诗句（同一天多次运行以最后一次为准）。"""
    days: Dict[str, str] = {}
    for comment in comments:
        parsed = parse_comment(comment.get("body") or "")
        if parsed:
            days[parsed[0]] = parsed[1]
    return days


def clean_place(name, province) -> Optional[Dict[str, str]]:
    if not isinstance(name, str) or not isinstance(province, str):
        return None
    name = re.sub(r"\s+", " ", name).strip()[:40]
    province = province.strip().rstrip("省市")[:20]
    if not name or province not in PROVINCES:
        return None
    return {"name": name, "province": province}


def request_places(client: OpenAI, model: str, items: List[Tuple[str, str]]) -> Dict[str, Dict[str, str]]:
    """一批诗句 → {日期: place}。"""
    lines = "\n".join(f'{i}. {sentence}' for i, (_, sentence) in enumerate(items))
    prompt = f"请为下面 {len(items)} 首诗判断地名：\n\n{lines}"

    for attempt in range(1, BATCH_ATTEMPTS + 1):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": BATCH_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
            )
            text = (response.choices[0].message.content or "").strip()
            fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
            if fence:
                text = fence.group(1).strip()
            data = json.loads(text)
            if not isinstance(data, list):
                raise ValueError("not a list")
            result: Dict[str, Dict[str, str]] = {}
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                index = entry.get("i")
                if not isinstance(index, int) or not 0 <= index < len(items):
                    continue
                place = clean_place(entry.get("name"), entry.get("province"))
                if place:
                    result[items[index][0]] = place
            return result
        except Exception as exc:
            logger.warning("Batch attempt %d/%d failed: %s", attempt, BATCH_ATTEMPTS, type(exc).__name__)
            if attempt < BATCH_ATTEMPTS:
                time.sleep(3)
    return {}


def load_year(path: Path) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("days"), list):
                return data
        except Exception:
            pass
    return {"year": int(path.stem), "days": []}


def find_image(output_dir: Path, date_str: str) -> str:
    day_dir = output_dir / date_str
    if not day_dir.is_dir():
        return ""
    for path in sorted(day_dir.iterdir()):
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            return path.as_posix()
    return ""


def build_record(date_str: str, sentence: str, place: Optional[Dict[str, str]],
                 output_dir: Path, existing: Optional[dict] = None) -> dict:
    parsed = parse_sentence_meta(sentence)
    record = dict(existing or {})
    record.update({
        "date": date_str,
        "sentence": sentence,
        "author": parsed.get("author", ""),
        "title": parsed.get("title", ""),
        "place": place or record.get("place"),
    })
    for key, default in (
        ("created_at", ""), ("appreciation", ""), ("author_bio", ""),
        ("image", ""), ("image_source", ""), ("prompt_source", ""),
        ("weather", ""), ("quote", ""),
    ):
        record.setdefault(key, default)
    if not record.get("image"):
        record["image"] = find_image(output_dir, date_str)
    return record


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPO", "").strip()
    issue = int(os.environ.get("GET_UP_ISSUE_NUMBER", "1"))
    api_key = os.environ.get("LE_API_KEY", "").strip()
    if not token or not repo:
        logger.error("GITHUB_TOKEN / GITHUB_REPO missing")
        return 1
    if not api_key:
        logger.error("LE_API_KEY missing")
        return 1

    base_url = os.environ.get("LE_API_BASE", "").strip() or "https://elysia.h-e.top/v1"
    model = os.environ.get("FENXI_MODEL", "").strip() or "deepseek-v4-1-flash-261214"
    timeout = int(os.environ.get("LE_TIMEOUT", "120"))

    output_dir = Path(os.environ.get("OUTPUT_DIR", "OUT_DIR"))
    data_dir = Path("data")

    comments = fetch_issue_comments(repo, issue, token)
    days = collect_days(comments)
    logger.info("comments=%d dates=%d", len(comments), len(days))

    # 已有记录（保留已有赏析/小传/地名）
    existing: Dict[str, dict] = {}
    for path in sorted(data_dir.glob("*.json")):
        if not path.stem.isdigit():
            continue
        for day in load_year(path).get("days", []):
            if isinstance(day, dict) and day.get("date"):
                existing[day["date"]] = day

    pending = [(date, sentence) for date, sentence in sorted(days.items())
               if not (existing.get(date, {}).get("place"))]
    logger.info("pending place lookups=%d", len(pending))

    def write_outputs(places: Dict[str, Dict[str, str]]) -> Dict[str, dict]:
        """把当前进度写入 data/<年份>.json（每批完成后调用，支持断点续跑）。"""
        records: Dict[str, dict] = {}
        for date, sentence in sorted(days.items()):
            records[date] = build_record(date, sentence, places.get(date), output_dir, existing.get(date))

        # 保留 data 里已有但 issue 评论里没有的日期（例如 2026-12-30 的新记录）
        for date, day in existing.items():
            if date not in records:
                records[date] = day

        by_year: Dict[str, List[dict]] = {}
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
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        return records

    places: Dict[str, Dict[str, str]] = {}
    chunks = [pending[i:i + BATCH_SIZE] for i in range(0, len(pending), BATCH_SIZE)]
    logger.info("batches=%d batch_size=%d workers=%d", len(chunks), BATCH_SIZE, WORKERS)

    if chunks:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = [
                pool.submit(
                    request_places,
                    OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0),
                    model,
                    chunk,
                )
                for chunk in chunks
            ]
            for done, future in enumerate(as_completed(futures), 1):
                try:
                    places.update(future.result())
                except Exception as exc:
                    logger.warning("batch failed: %s", type(exc).__name__)
                if done % 3 == 0 or done == len(futures):
                    write_outputs(places)
                    logger.info("progress %d/%d batches, places=%d", done, len(futures), len(places))

    records = write_outputs(places)
    by_year: Dict[str, List[dict]] = {}
    for record in records.values():
        by_year.setdefault(record["date"][:4], []).append(record)
    for year, items in sorted(by_year.items()):
        with_place = sum(1 for d in items if d.get("place"))
        logger.info("year %s: %d days, %d with place", year, len(items), with_place)

    return 0


if __name__ == "__main__":
    sys.exit(main())
