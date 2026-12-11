"""把用户的一句话需求解析成结构化 TripRequest。

0.6B 模型不适合做"从自然语言里抽槽位"这种活，所以这层用规则解析，
可靠性高、也能把解析结果直接展示在页面上（用户能确认 Agent 理解对了没有）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as Date, timedelta

from ..tools.data import CITIES, CITY_ALIASES, WEEKDAYS

CN_NUM = {"零": 0, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

PREFER_WORDS = {
    "美食": "美食", "吃货": "美食", "小吃": "美食",
    "亲子": "亲子", "带娃": "亲子", "孩子": "亲子", "乐园": "亲子",
    "自然": "自然", "山水": "自然", "风景": "自然", "户外": "自然",
    "人文": "人文", "历史": "人文", "博物馆": "人文", "文化": "人文",
    "夜景": "夜景", "看灯": "夜景",
    "海岛": "海岛", "海边": "海岛", "沙滩": "海岛", "海": "海岛",
    "古镇": "古镇", "水乡": "古镇",
}


class RequestError(ValueError):
    """需求无法解析时抛出，message 直接展示给用户。"""


@dataclass
class TripRequest:
    question: str
    from_city: str
    to_city: str
    date: str
    days: int
    travelers: int
    preference: str = "任意"
    notes: list[str] = field(default_factory=list)

    @property
    def end_date(self) -> str:
        d = Date.fromisoformat(self.date) + timedelta(days=self.days - 1)
        return d.isoformat()

    @property
    def weekday(self) -> str:
        return WEEKDAYS[Date.fromisoformat(self.date).weekday()]

    @property
    def needs_transport(self) -> bool:
        return self.from_city != self.to_city

    @property
    def title(self) -> str:
        prefix = f"{self.from_city}→" if self.needs_transport else ""
        return f"{prefix}{self.to_city} · {self.days}日游（{self.date}）"

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "from_city": self.from_city,
            "to_city": self.to_city,
            "date": self.date,
            "end_date": self.end_date,
            "weekday": self.weekday,
            "days": self.days,
            "travelers": self.travelers,
            "preference": self.preference,
            "notes": self.notes,
            "needs_transport": self.needs_transport,
        }


def _find_cities(text: str) -> list[tuple[int, str]]:
    """返回文本中出现的城市（按出现位置排序、去重）。"""
    hits: list[tuple[int, str]] = []
    for alias, city in sorted(CITY_ALIASES.items(), key=lambda kv: -len(kv[0])):
        for m in re.finditer(re.escape(alias), text):
            hits.append((m.start(), city))
    for city in sorted(CITIES, key=lambda c: -len(c)):
        for m in re.finditer(re.escape(city), text):
            hits.append((m.start(), city))
    hits.sort()
    seen: set[str] = set()
    result = []
    for pos, city in hits:
        if city not in seen:
            seen.add(city)
            result.append((pos, city))
    return result


def _parse_number(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token in CN_NUM:
        return CN_NUM[token]
    if token.startswith("十") and len(token) == 2 and token[1] in CN_NUM:
        return 10 + CN_NUM[token[1]]
    return None


def _next_weekend(today: Date) -> Date:
    if today.weekday() == 5:      # 周六
        return today
    if today.weekday() == 6:      # 周日：默认指的是"下个周末"
        return today + timedelta(days=6)
    return today + timedelta(days=(5 - today.weekday()) % 7)


def _parse_date(text: str, today: Date) -> tuple[str, str | None]:
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if m:
        y, mo, d = map(int, m.groups())
        try:
            return Date(y, mo, d).isoformat(), None
        except ValueError:
            raise RequestError(f"日期 {m.group(0)} 不合法") from None

    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", text)
    if m:
        mo, d = map(int, m.groups())
        year = today.year
        try:
            target = Date(year, mo, d)
            if target < today:  # 跨年
                target = Date(year + 1, mo, d)
            return target.isoformat(), None
        except ValueError:
            raise RequestError(f"日期 {m.group(0)} 不合法") from None

    if "后天" in text:
        return (today + timedelta(days=2)).isoformat(), None
    if "明天" in text or "明日" in text:
        return (today + timedelta(days=1)).isoformat(), None
    if "今天" in text or "今日" in text:
        return today.isoformat(), None

    if "下周末" in text or "下个周末" in text:
        return (_next_weekend(today) + timedelta(days=7)).isoformat(), "按『下周末的周六』计算"
    if "周末" in text or "周六" in text or "星期六" in text:
        return _next_weekend(today).isoformat(), "按最近的周六计算"
    if "周日" in text or "周天" in text or "星期日" in text:
        wk = _next_weekend(today) + timedelta(days=1)
        return wk.isoformat(), "按最近的周日计算"

    m = re.search(r"(?:下)?周([一二三四五六日天])", text)
    if m:
        wd = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}[m.group(1)]
        delta = (wd - today.weekday()) % 7
        if "下周" in text:
            delta += 7
        return (today + timedelta(days=delta)).isoformat(), None

    fallback = _next_weekend(today)
    return fallback.isoformat(), "未说明日期，默认最近的周六"


def parse_request(question: str, today: Date | None = None) -> TripRequest:
    text = (question or "").strip()
    if not text:
        raise RequestError("请输入你的出行需求，例如：下周末从上海去杭州玩 2 天，2 个人，喜欢自然风景")

    today = today or Date.today()
    notes: list[str] = []
    found = _find_cities(text)
    mentioned = [c for _, c in found]

    from_city: str | None = None
    to_city: str | None = None

    # 显式表达：「从上海去杭州」「上海到杭州」
    m = re.search(r"从\s*([\u4e00-\u9fa5]{1,4}?)\s*(?:出发|启程|去|到|飞|坐|乘)", text)
    if m:
        from_city = next((c for c in mentioned if c in m.group(1) or m.group(1) in c), None)
    m2 = re.search(r"([\u4e00-\u9fa5]{2,4}?)\s*(?:到|去|飞往|前往)\s*([\u4e00-\u9fa5]{2,4})", text)
    if m2:
        a = next((c for c in mentioned if c in m2.group(1) or m2.group(1) in c), None)
        b = next((c for c in mentioned if c in m2.group(2) or m2.group(2) in c), None)
        from_city = from_city or a
        to_city = to_city or b

    if from_city is None and len(mentioned) >= 2:
        from_city = mentioned[0]
    if to_city is None:
        to_city = next((c for c in mentioned if c != from_city), None)

    if to_city is None:
        raise RequestError(
            "没识别出目的地。当前支持的城市有："
            + "、".join(CITIES)
            + "。例如：下周末从上海去杭州玩2天"
        )

    if from_city is None:
        from_city = "北京" if to_city == "上海" else "上海"
        notes.append(f"未说明出发地，默认从{from_city}出发")
    if from_city == to_city:
        from_city = "北京" if to_city != "北京" else "上海"
        notes.append(f"出发地与目的地相同，已把出发地调整为{from_city}")

    # 天数：先匹配"X天"，再匹配"X日游"，避免把日期里的"20日"当成天数
    days = None
    m = re.search(r"(\d+)\s*天", text)
    if m:
        days = int(m.group(1))
    if days is None:
        m = re.search(r"([一两二三四五六七八九十])\s*天", text)
        if m:
            days = _parse_number(m.group(1))
    if days is None:
        m = re.search(r"(\d+|[一两二三四五六七八九十])\s*日游", text)
        if m:
            days = _parse_number(m.group(1))
    if days is None and "周末" in text:
        days = 2
    if days is None:
        days = 2
        notes.append("未说明天数，默认 2 天")
    days = max(1, min(days, 10))

    # 人数
    travelers = None
    m = re.search(r"(\d+)\s*(?:人|位|个)", text)
    if m:
        travelers = int(m.group(1))
    if travelers is None:
        m = re.search(r"([一两二三四五六七八九十])\s*(?:人|位|个)", text)
        if m:
            travelers = _parse_number(m.group(1))
    if travelers is None:
        travelers = 2
        notes.append("未说明人数，默认 2 人")
    travelers = max(1, min(travelers, 10))

    # 匹配偏好前先去掉城市名，否则"上海"里的"海"会被误判成海岛偏好
    pref_text = text
    for name in list(CITIES) + list(CITY_ALIASES):
        pref_text = pref_text.replace(name, "")
    prefs: list[str] = []
    for keyword, canonical in PREFER_WORDS.items():
        if keyword in pref_text and canonical not in prefs:
            prefs.append(canonical)
    preference = "、".join(prefs) if prefs else "任意"

    when, date_note = _parse_date(text, today)
    if date_note:
        notes.append(date_note)

    return TripRequest(
        question=question,
        from_city=from_city,
        to_city=to_city,
        date=when,
        days=days,
        travelers=travelers,
        preference=preference,
        notes=notes,
    )
