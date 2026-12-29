"""诗词元数据：今日赏析、作者小传、诗词地图地名。

独立于「AI 艺术总监」系统提示词，用一次额外的 le 调用产出中文元数据，
失败时返回空字段，不影响打卡主链路。
"""

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Optional

from openai import OpenAI

logger = logging.getLogger(__name__)

POETRY_META_SYSTEM = """你是一位古典诗词编辑。根据给出的诗句，输出严格合法的 JSON，不要输出 Markdown 代码块或任何解释。

JSON 结构：
{
  "appreciation": "80-120 字中文赏析：意象、情感与写作手法",
  "author_bio": "60-100 字作者小传：朝代、字号、代表风格",
  "place": {"name": "现代城市名，如 苏州", "province": "中国省级行政区名，如 江苏"}
}

要求：
1. appreciation 与 author_bio 使用简体中文，简洁凝练。
2. place 填诗句中最具代表性的地名，转换成今天的行政区划；没有明确地名时填 null。
3. 省份必须是以下之一：北京、天津、上海、重庆、河北、山西、辽宁、吉林、黑龙江、江苏、浙江、安徽、福建、江西、山东、河南、湖北、湖南、广东、海南、四川、贵州、云南、陕西、甘肃、青海、台湾、内蒙古、广西、西藏、宁夏、新疆、香港、澳门。"""

POETRY_META_USER = """请为下面这首诗词输出元数据：

<poetry>
{sentence}
</poetry>"""

PROVINCES = {
    "北京", "天津", "上海", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江",
    "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
    "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海", "台湾",
    "内蒙古", "广西", "西藏", "宁夏", "新疆", "香港", "澳门",
}

MAX_APPRECIATION_CHARS = 300
MAX_BIO_CHARS = 200


def parse_sentence_meta(sentence: str) -> Dict[str, str]:
    """把 '诗句\r\n——作者《题目》' 拆成 content / author / title。"""
    text = (sentence or "").strip()
    author = ""
    title = ""
    content = text

    match = re.search(r"——\s*(.+?)《(.+?)》\s*$", text)
    if match:
        author, title = match.group(1).strip(), match.group(2).strip()
        content = text[: match.start()].strip()
    return {"content": content, "author": author, "title": title}


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _clean_place(value: Any) -> Optional[Dict[str, str]]:
    if not isinstance(value, dict):
        return None
    name = _clean_text(value.get("name"), 40)
    province = _clean_text(value.get("province"), 20)
    province = province.rstrip("省市")
    if not name or province not in PROVINCES:
        return None
    return {"name": name, "province": province}


def parse_poetry_meta(raw: str) -> Dict[str, Any]:
    """解析模型返回的 JSON 文本，字段不合法时返回空值。"""
    text = (raw or "").strip()
    if not text:
        return {}
    # 容忍模型偶尔包一层代码围栏
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}

    meta: Dict[str, Any] = {}
    appreciation = _clean_text(data.get("appreciation"), MAX_APPRECIATION_CHARS)
    if appreciation:
        meta["appreciation"] = appreciation
    author_bio = _clean_text(data.get("author_bio"), MAX_BIO_CHARS)
    if author_bio:
        meta["author_bio"] = author_bio
    place = _clean_place(data.get("place"))
    if place:
        meta["place"] = place
    return meta


def load_author_cache(path: Path) -> Dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_author_cache(path: Path, cache: Dict[str, str]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Failed to save author cache: %s", type(exc).__name__)


def generate_poetry_meta(
    config,
    sentence: str,
    authors_cache_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """调用 le 生成赏析 / 作者小传 / 地名；任何失败都返回空字典。"""
    api = config.openai
    if not api.api_key:
        logger.info("Poetry meta skipped: missing key")
        return {}

    parsed = parse_sentence_meta(sentence)
    cache = load_author_cache(authors_cache_path) if authors_cache_path else {}

    raw_text = ""
    try:
        client = OpenAI(api_key=api.api_key, base_url=api.base_url,
                        timeout=api.timeout, max_retries=0)
        response = client.chat.completions.create(
            model=api.model,
            messages=[
                {"role": "system", "content": POETRY_META_SYSTEM},
                {"role": "user", "content": POETRY_META_USER.format(sentence=sentence)},
            ],
        )
        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        raw_text = getattr(message, "content", "") or ""
    except Exception as exc:
        logger.warning("Poetry meta request failed: %s", type(exc).__name__)
        return {}

    meta = parse_poetry_meta(raw_text)
    if not meta:
        logger.warning("Poetry meta parse failed")
        return {}

    author = parsed.get("author") or ""
    cached_bio = cache.get(author) if author else None
    if cached_bio:
        meta["author_bio"] = cached_bio
    elif meta.get("author_bio") and author:
        cache[author] = meta["author_bio"]
        if authors_cache_path:
            save_author_cache(authors_cache_path, cache)

    logger.info(
        "Poetry meta generated: appreciation=%d chars author_bio=%d chars place=%s",
        len(meta.get("appreciation", "")),
        len(meta.get("author_bio", "")),
        "yes" if meta.get("place") else "no",
    )
    return meta
