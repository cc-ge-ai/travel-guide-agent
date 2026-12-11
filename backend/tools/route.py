"""路线工具：从候选景点里挑出玩得完的组合，再按天、按时段排好顺序。

全程离线，只用景点库里的相对坐标算直线距离：
1. 容量裁剪 —— 每天按 7.5 小时净游玩时间估算，太远（超出当天活动半径）或
   性价比低的景点会被剔除，避免"一日游排出四个点、十小时行程"。
2. 最近邻排序 —— 经典的贪心启发式，从车站/机场出发每次去最近的下一站。
3. 分天与时段 —— 按累计游玩时长切分天数，同一天内按"早上/上午/下午/夜晚"
   的最佳游览时间微调顺序。
"""

from __future__ import annotations

import math

from .data import ATTRACTIONS, CITIES
from .registry import ToolError

# 步行/打车/地铁的平均速度与固定开销，用于估算耗时
_WALK_MAX_KM = 2.0
_SPEED = {"步行": 4.5, "打车": 20.0, "地铁": 28.0}
_FIXED_MIN = {"步行": 0, "打车": 8, "地铁": 6}
_DAY_HOURS = 7.5
# 火车站/机场到市中心的粗略偏移（约 5 公里），让"落地到第一站"的接驳时间不为 0
_HUB_XY = (3.0, -4.0)
# 一天能覆盖的活动半径（公里），随天数放宽：一日游 26km，三日游可去 54km 的郊县
_DAY_RADIUS_BASE = 12.0
_DAY_RADIUS_STEP = 14.0
_TIME_ORDER = {"早上": 0, "上午": 1, "任意": 1, "全天": 2, "下午": 2, "傍晚": 3, "夜晚": 4}


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _leg(from_name: str, to_name: str, a: tuple, b: tuple) -> dict:
    dist = _distance(a, b)
    if dist <= _WALK_MAX_KM:
        mode = "步行"
    elif dist <= 12:
        mode = "地铁"
    else:
        mode = "打车"
    minutes = round(dist / _SPEED[mode] * 60) + _FIXED_MIN[mode]
    return {
        "from": from_name,
        "to": to_name,
        "distance_km": round(dist, 1),
        "mode": mode,
        "minutes": minutes,
    }


def _select_spots(pool: list[list], spots: list[str] | None, days: int) -> tuple[list[list], list[str]]:
    """把模型给的景点名映射回景点库，再按容量与半径做裁剪。"""

    mapped: list[list] = []
    if spots:
        for raw in spots:
            text = str(raw).strip()
            hit = next(
                (spot for spot in pool if text and (text in spot[0] or spot[0] in text)),
                None,
            )
            if hit and hit not in mapped:
                mapped.append(hit)
    if not mapped:
        # 没给或全部对不上时，退化为按评分取热门景点，保证工具永远有输出
        mapped = sorted(pool, key=lambda s: -s[4])

    # 模型常常只挑 4 个点；多日行程需要更多候选，才能把每一天排满
    target = min(len(pool), max(days * 2 + 1, len(mapped)))
    if len(mapped) < target:
        extras = [s for s in sorted(pool, key=lambda s: -s[4]) if s not in mapped]
        mapped.extend(extras[: target - len(mapped)])

    capacity = days * _DAY_HOURS
    radius = _DAY_RADIUS_BASE + _DAY_RADIUS_STEP * days

    # 性价比排序：评分高、游玩时间短、离市中心近的优先
    ranked = sorted(
        mapped,
        key=lambda s: -(s[4] / max(0.8, s[2] + math.hypot(s[5], s[6]) / 25)),
    )

    picked: list[list] = []
    dropped: list[str] = []
    total_hours = 0.0
    for spot in ranked:
        if total_hours + spot[2] > capacity:
            dropped.append(spot[0])
            continue
        if math.hypot(spot[5], spot[6]) > radius:
            dropped.append(spot[0])
            continue
        picked.append(spot)
        total_hours += spot[2]

    if not picked:  # 极端情况下至少保留一个
        picked = [ranked[0]]
        dropped = [name for name in dropped if name != ranked[0][0]]

    return picked, dropped


def plan_route(city: str, spots: list[str] | None = None, days: int = 1) -> dict:
    city = str(city).strip()
    if city not in CITIES:
        raise ToolError(f"暂不支持城市 {city}，可选：{'、'.join(CITIES)}")

    days = max(1, min(int(days or 1), 5))
    pool = ATTRACTIONS[city]
    chosen, dropped = _select_spots(pool, spots, days)

    # 最近邻排序：从车站/机场（_HUB_XY）出发，每次挑离当前位置最近的点
    remaining = list(chosen)
    ordered: list[list] = []
    current = _HUB_XY
    while remaining:
        nxt = min(remaining, key=lambda s: _distance(current, (s[5], s[6])))
        ordered.append(nxt)
        current = (nxt[5], nxt[6])
        remaining.remove(nxt)

    # 按天数均衡分组：候选够就每天至少一个点，避免"三日游被压成两日"
    target_days = min(days, len(ordered))
    base, extra = divmod(len(ordered), target_days)
    sizes = [base + (1 if i < extra else 0) for i in range(target_days)]
    chunks: list[list[list]] = []
    cursor = 0
    for size in sizes:
        chunks.append(ordered[cursor:cursor + size])
        cursor += size

    # 某天超出 7.5 小时净游玩时，把最后一个点顺延到后一天
    for i in range(len(chunks) - 1):
        while (sum(s[2] for s in chunks[i]) > _DAY_HOURS and len(chunks[i]) > 1):
            chunks[i + 1].insert(0, chunks[i].pop())

    # 同一天内按最佳游览时段微调顺序（时间相同的保持最近邻顺序）
    for chunk in chunks:
        chunk.sort(key=lambda s: _TIME_ORDER.get(str(s[7]), 2))

    plan = []
    for idx, chunk in enumerate(chunks, start=1):
        legs = []
        cursor_name = CITIES[city]["transfer_hub"]
        cursor_xy = _HUB_XY
        total_km = 0.0
        total_min = 0
        total_hours = 0.0
        for spot in chunk:
            xy = (spot[5], spot[6])
            leg = _leg(cursor_name, spot[0], cursor_xy, xy)
            legs.append(leg)
            total_km += leg["distance_km"]
            total_min += leg["minutes"]
            total_hours += spot[2]
            cursor_name, cursor_xy = spot[0], xy
        plan.append({
            "day": idx,
            "spots": [{"name": s[0], "hours": s[2], "ticket": s[3], "best_time": s[7]} for s in chunk],
            "legs": legs,
            "total_km": round(total_km, 1),
            "transfer_minutes": total_min,
            "visit_hours": round(total_hours, 1),
        })

    note = "距离为直线估算，实际通勤以导航为准；建议把室内/室外景点按天气错开"
    if dropped:
        note += f"；已按 {days} 天容量剔除：{'、'.join(dropped[:3])}"

    return {
        "city": city,
        "days": len(plan),
        "plan": plan,
        "note": note,
        "source": "本地最近邻路径规划",
    }
