"""每日打卡数据落盘：OUT_DIR/YYYY-MM-DD/day.json 与 data/<年份>.json。"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


def build_day_record(
    *,
    date_str: str,
    sentence: str,
    created_at: str,
    author: str = "",
    title: str = "",
    image_path: Optional[Path] = None,
    image_source: str = "",
    prompt_source: str = "",
    weather: str = "",
    quote: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """组装单日记录（供 day.json 与年度索引使用）。"""
    meta = meta or {}
    record: Dict[str, Any] = {
        "date": date_str,
        "sentence": sentence,
        "created_at": created_at,
        "author": author,
        "title": title,
        "appreciation": meta.get("appreciation", ""),
        "author_bio": meta.get("author_bio", ""),
        "place": meta.get("place"),
        "image": image_path.as_posix() if image_path else "",
        "image_source": image_source,
        "prompt_source": prompt_source,
        "weather": weather,
        "quote": quote,
    }
    return record


def write_day_record(output_dir: Path, record: Dict[str, Any]) -> Optional[Path]:
    """写入 OUT_DIR/YYYY-MM-DD/day.json。"""
    try:
        day_dir = output_dir / record["date"]
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / "day.json"
        path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path
    except Exception as exc:
        logger.warning("Failed to write day.json: %s", type(exc).__name__)
        return None


def update_year_index(data_dir: Path, record: Dict[str, Any]) -> Optional[Path]:
    """把当天记录写入 data/<年份>.json，同一天重复运行时覆盖旧记录。"""
    try:
        date_str = record["date"]
        year = date_str[:4]
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / f"{year}.json"

        days = []
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                days = existing.get("days", []) if isinstance(existing, dict) else []
            except Exception:
                logger.warning("Year index unreadable, rebuilding: %s", path.name)
                days = []

        days = [d for d in days if isinstance(d, dict) and d.get("date") != date_str]
        days.append(record)
        days.sort(key=lambda d: d.get("date", ""))

        payload = {"year": int(year), "updated_at": datetime.now().isoformat(timespec="seconds"), "days": days}
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path
    except Exception as exc:
        logger.warning("Failed to update year index: %s", type(exc).__name__)
        return None
