"""天气工具：按城市气候区 + 日期做「确定性伪随机」预报。

为什么不用真实天气 API？
- 需求要求纯本地、不接第三方；
- 用 (城市, 日期) 做随机种子，保证同一天问两次结果完全一致，演示和测试都可复现。
"""

from __future__ import annotations

from datetime import date as Date, datetime, timedelta

from .data import CITIES, CLIMATE, WEEKDAYS, seeded_rng
from .registry import ToolError

# 每种天气对应的权重系数（与当月降水概率相乘）
_CONDITION_WEIGHTS = [
    ("晴", 3.0),
    ("多云", 3.0),
    ("阴", 1.5),
    ("小雨", 2.2),
    ("中雨", 0.9),
    ("雷阵雨", 0.5),
    ("小雪", 0.6),
    ("雨夹雪", 0.4),
]


def parse_date(value: str | None) -> Date:
    """只接受 YYYY-MM-DD；留空默认明天。"""
    if not value:
        return Date.today() + timedelta(days=1)
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ToolError("date 格式应为 YYYY-MM-DD，例如 2026-12-20") from None


def _pick_condition(rng, rain_prob: float, month: int) -> str:
    candidates: list[tuple[str, float]] = []
    for name, weight in _CONDITION_WEIGHTS:
        if name in ("晴", "多云", "阴"):
            candidates.append((name, weight * (1.0 - rain_prob) * 2))
        elif name == "小雪" and month not in (11, 12, 1, 2, 3):
            continue
        elif name == "雨夹雪" and month not in (12, 1, 2):
            continue
        elif name == "雷阵雨" and month not in (5, 6, 7, 8, 9):
            continue
        else:
            candidates.append((name, weight * rain_prob))
    total = sum(w for _, w in candidates) or 1.0
    r = rng.random() * total
    upto = 0.0
    for name, weight in candidates:
        upto += weight
        if r <= upto:
            return name
    return candidates[-1][0]


def _advice(condition: str, high: int, low: int, wind: int) -> tuple[str, bool]:
    if condition in ("中雨", "雷阵雨", "雨夹雪"):
        return "降水明显，建议室内景点为主，随身带伞", False
    if condition in ("小雨",):
        return "有零星降水，带把折叠伞，行程可灵活调整", True
    if condition in ("小雪",):
        return "有雪，注意路面湿滑，穿防滑保暖的鞋", True
    if high >= 33:
        return "高温，避开正午户外活动，注意防晒补水", True
    if high <= 5:
        return "低温，羽绒服/厚外套必备，户外停留别太久", True
    if wind >= 5:
        return "风力较大，注意防风，骑行/游船等项目酌情调整", True
    return "天气友好，适合按计划游玩", True


def get_weather(city: str, date: str | None = None) -> dict:
    city = str(city).strip()
    if city not in CITIES:
        raise ToolError(f"暂不支持城市 {city}，可选：{'、'.join(CITIES)}")

    day = parse_date(date)
    zone = CITIES[city]["zone"]
    monthly = CLIMATE[zone]
    low_base, high_base, rain_prob = monthly[day.month - 1]

    rng = seeded_rng("weather", city, day.isoformat())
    high = high_base + rng.randint(-2, 3)
    low = low_base + rng.randint(-2, 2)
    if low >= high:
        low = high - 3
    condition = _pick_condition(rng, rain_prob, day.month)
    wind = rng.randint(1, 6)
    humidity = rng.randint(40, 90) if "雨" in condition else rng.randint(30, 70)
    aqi = rng.randint(28, 140)
    advice, outdoors_ok = _advice(condition, high, low, wind)

    outlook = []
    for offset in range(1, 4):
        d = day + timedelta(days=offset)
        r2 = seeded_rng("weather", city, d.isoformat())
        lo2, hi2, rp2 = monthly[d.month - 1]
        outlook.append({
            "date": d.isoformat(),
            "weekday": WEEKDAYS[d.weekday()],
            "condition": _pick_condition(r2, rp2, d.month),
            "temp_high": hi2 + r2.randint(-2, 3),
            "temp_low": lo2 + r2.randint(-2, 2),
        })

    return {
        "city": city,
        "date": day.isoformat(),
        "weekday": WEEKDAYS[day.weekday()],
        "condition": condition,
        "temp_high": high,
        "temp_low": low,
        "rain_prob": round(rain_prob * 100),
        "wind_level": wind,
        "humidity": humidity,
        "aqi": aqi,
        "outdoor_ok": outdoors_ok,
        "advice": advice,
        "outlook": outlook,
        "source": "本地气候模型（确定性生成）",
    }
