"""预算工具：按城市等级、天数、人数做分项估算。"""

from __future__ import annotations

import math

from .data import CITIES
from .registry import ToolError


def estimate_budget(
    city: str,
    days: int = 2,
    travelers: int = 2,
    transport_price: int | None = None,
    ticket_total: int | None = None,
) -> dict:
    city = str(city).strip()
    if city not in CITIES:
        raise ToolError(f"暂不支持城市 {city}，可选：{'、'.join(CITIES)}")

    days = max(1, min(int(days or 2), 10))
    travelers = max(1, min(int(travelers or 2), 8))
    tier = CITIES[city]["tier"]

    hotel_unit = 480 if tier == 1 else 320
    # 一日游当天往返，不需要住宿；只有跨天行程才按"晚数 = 天数 - 1"计算
    nights = max(0, days - 1)
    rooms = math.ceil(travelers / 2)
    meal_unit = 110 if tier == 1 else 85

    transport = (int(transport_price) * 2 * travelers) if transport_price else 0
    hotel = hotel_unit * nights * rooms
    meals = meal_unit * travelers * days
    local = 45 * travelers * days
    tickets = int(ticket_total) if ticket_total is not None else 60 * travelers * days

    breakdown = [
        {"item": "城际交通（往返）", "amount": transport,
         "note": f"推荐班次 ¥{int(transport_price)}/人 · ×2 往返 ×{travelers} 人" if transport else "未提供票价，请在车票结果中补算"},
        {"item": "住宿", "amount": hotel,
         "note": (f"{nights} 晚 × {rooms} 间 × ¥{hotel_unit}" if nights
                  else "一日游当天往返，无需住宿")},
        {"item": "餐饮", "amount": meals, "note": f"{days} 天 × {travelers} 人 × ¥{meal_unit}"},
        {"item": "市内交通", "amount": local, "note": "地铁/打车平均每天每人 ¥45"},
        {"item": "门票", "amount": tickets,
         "note": "按景点门票合计" if ticket_total is not None else "按每人每天 ¥60 估算"},
    ]
    total = sum(item["amount"] for item in breakdown)

    return {
        "city": city,
        "days": days,
        "travelers": travelers,
        "currency": "CNY",
        "breakdown": breakdown,
        "total": total,
        "per_person": round(total / travelers),
        "note": "不含购物与娱乐演出；旺季酒店价格可能上浮 30%~60%",
        "source": "本地预算模型",
    }
