"""景点工具：从硬编码景点库里按城市 + 偏好筛选排序。"""

from __future__ import annotations

from .data import ATTRACTIONS, CITIES
from .registry import ToolError

# 用户偏好关键词 → 景点标签
PREFER_KEYWORDS = {
    "美食": ["美食"], "吃货": ["美食"],
    "亲子": ["亲子", "乐园"], "带娃": ["亲子", "乐园"], "孩子": ["亲子", "乐园"],
    "自然": ["自然", "户外"], "山水": ["自然", "户外"], "爬山": ["户外"],
    "人文": ["人文"], "历史": ["人文"], "文化": ["人文"],
    "夜景": ["夜景"], "拍照": ["打卡", "文艺", "夜景"],
    "文艺": ["文艺"], "古镇": ["古镇"], "海岛": ["海岛", "海景"],
    "海": ["海岛", "海景"],
}


def _normalize_prefer(prefer: str | None) -> list[str]:
    if not prefer:
        return []
    tags: list[str] = []
    for word, mapped in PREFER_KEYWORDS.items():
        if word in str(prefer):
            tags.extend(mapped)
    return tags


def search_attractions(city: str, prefer: str | None = "任意", limit: int = 6) -> dict:
    city = str(city).strip()
    if city not in CITIES:
        raise ToolError(f"暂不支持城市 {city}，可选：{'、'.join(CITIES)}")

    limit = max(1, min(int(limit or 6), 10))
    wanted = _normalize_prefer(prefer)
    items = []
    for name, tags, hours, ticket, rating, x, y, best, note in ATTRACTIONS[city]:
        score = rating
        if wanted:
            score += 0.6 * sum(1 for tag in wanted if tag in tags)
        items.append({
            "name": name,
            "tags": tags,
            "hours": hours,
            "ticket": ticket,
            "rating": rating,
            "best_time": best,
            "note": note,
            "x": x,
            "y": y,
            "_score": score,
        })

    items.sort(key=lambda it: (-it["_score"], -it["rating"]))
    items = items[:limit]
    for item in items:
        del item["_score"]  # 打分是内部逻辑，不暴露给模型

    return {
        "city": city,
        "prefer": prefer or "任意",
        "matched_tags": wanted,
        "count": len(items),
        "items": items,
        "note": "评分与票价来自本地景点库，具体以景区当日公告为准",
        "source": "本地景点库",
    }
