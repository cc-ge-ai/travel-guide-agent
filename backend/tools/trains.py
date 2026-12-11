"""车票工具：本地铁路时刻表 + 航班兜底估算。

数据来源：
- 城市对之间的（里程、时长、二等座价格）写在 data.RAIL_LINKS；
- 具体车次号、发车时刻、余票由 (线路, 日期) 做确定性生成，因此可复现；
- 没有直达高铁的城市对，按两地经纬度估算飞行时间与票价。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from .data import CITIES, RAIL_LINKS, WEEKDAYS, seeded_rng
from .registry import ToolError

_AIRLINES = ["CA", "MU", "CZ", "HU", "MF", "HO"]


def _link_key(a: str, b: str) -> tuple[str, bool]:
    key = f"{a}|{b}"
    if key in RAIL_LINKS:
        return key, True
    key = f"{b}|{a}"
    if key in RAIL_LINKS:
        return key, True
    return f"{a}|{b}", False


def _haversine_km(a: str, b: str) -> float:
    lat1, lon1 = CITIES[a]["hub"]
    lat2, lon2 = CITIES[b]["hub"]
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _add_minutes(hhmm: str, minutes: int) -> str:
    base = datetime.strptime(hhmm, "%H:%M")
    return (base + timedelta(minutes=minutes)).strftime("%H:%M")


def _seat_status(rng) -> str:
    return rng.choices(["充足", "有票", "紧张", "候补"], weights=[3, 4, 2, 1])[0]


def _departure_penalty(hhmm: str) -> int:
    """越晚出发越吃亏：当天到达后还要玩，下午/傍晚的车次降权。"""
    hour = int(str(hhmm).split(":")[0])
    if hour < 12:
        return 0
    if hour < 16:
        return 40
    return 70


def search_trains(from_city: str, to_city: str, date: str | None = None) -> dict:
    a, b = str(from_city).strip(), str(to_city).strip()
    for city in (a, b):
        if city not in CITIES:
            raise ToolError(f"暂不支持城市 {city}，可选：{'、'.join(CITIES)}")
    if a == b:
        raise ToolError("出发城市和到达城市不能相同")

    day = (datetime.today() + timedelta(days=1)).date()
    if date:
        try:
            day = datetime.strptime(str(date).strip(), "%Y-%m-%d").date()
        except ValueError:
            raise ToolError("date 格式应为 YYYY-MM-DD，例如 2026-12-20") from None

    rng = seeded_rng("train", a, b, day.isoformat())
    key, has_rail = _link_key(a, b)
    options: list[dict] = []
    notes: list[str] = []

    if has_rail:
        dist, dur, price = RAIL_LINKS[key]
        depart_times = ["06:58", "08:42", "11:17", "14:30", "18:06"]
        for i in range(4):
            base_dt = depart_times[i]
            # 给发车时刻加 0~2 分钟内的小抖动，让不同日期看起来不完全一样
            dt = _add_minutes(base_dt, rng.randint(0, 2))
            duration = dur + rng.randint(0, 14)
            options.append({
                "mode": "高铁",
                "no": f"G{rng.randint(1000, 8999)}",
                "depart": dt,
                "arrive": _add_minutes(dt, duration),
                "duration_min": duration,
                "price": round(price * (1 + rng.uniform(-0.04, 0.10))),
                "price_first": round(price * 1.65),
                "seats": _seat_status(rng),
                "from_station": CITIES[a]["station"],
                "to_station": CITIES[b]["station"],
            })
        if dur >= 300:
            # 超长途加一班普速卧铺，给预算敏感的用户
            dt = "19:35"
            sleeper_dur = int(dur * 1.85)
            options.append({
                "mode": "普速卧铺",
                "no": f"Z{rng.randint(10, 299)}",
                "depart": dt,
                "arrive": _add_minutes(dt, sleeper_dur),
                "duration_min": sleeper_dur,
                "price": round(price * 0.55),
                "price_first": round(price * 0.82),
                "seats": _seat_status(rng),
                "from_station": CITIES[a]["station"],
                "to_station": CITIES[b]["station"],
            })
        if dist > 1500:
            notes.append(f"全程约 {dist} 公里，高铁耗时较长，也可以考虑飞机")

    flight_km = _haversine_km(a, b)
    if not has_rail or flight_km > 900:
        for i in range(2):
            dt = ["08:20", "15:45"][i]
            duration = int(75 + flight_km / 11)  # 含起降的近似飞行时间
            options.append({
                "mode": "飞机",
                "no": f"{_AIRLINES[rng.randint(0, len(_AIRLINES) - 1)]}{rng.randint(1000, 9999)}",
                "depart": dt,
                "arrive": _add_minutes(dt, duration),
                "duration_min": duration,
                "price": round(420 + flight_km * 0.42),
                "price_first": round((420 + flight_km * 0.42) * 1.9),
                "seats": _seat_status(rng),
                "from_station": CITIES[a]["airport"],
                "to_station": CITIES[b]["airport"],
            })
        notes.append("航班价格不含机建燃油费，且需额外预留 2 小时安检值机时间")

    # 飞机要额外值机/安检；同时优先上午出发，保证当天有游玩时间
    options.sort(key=lambda o: (o["duration_min"]
                                + (120 if o["mode"] == "飞机" else 0)
                                + _departure_penalty(o["depart"])))

    return {
        "from_city": a,
        "to_city": b,
        "date": day.isoformat(),
        "weekday": WEEKDAYS[day.weekday()],
        "mode": "高铁" if has_rail and flight_km <= 900 else ("飞机" if not has_rail else "高铁+飞机"),
        "options": options,
        "note": "；".join(notes) if notes else "均为当日直达班次，建议提前 3 天购票",
        "source": "本地时刻表（确定性生成）",
    }
