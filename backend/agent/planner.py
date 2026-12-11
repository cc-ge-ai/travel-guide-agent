"""任务清单、降级规划器、结果组装（Composer）。

两件事：
1. build_tasks —— 根据解析出的需求，生成"需要收集哪些信息"的清单，
   它既指导模型（写在 Prompt 的「还需要获取」里），也兜底（模型不干活时按它顺序执行）。
2. compose_result —— 把工具拿到的原始数据组装成前端可以直接渲染的结构化卡片。
   这一步是"有据可依"的关键：页面上的票价/天气/景点全部来自工具返回值。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Date
from typing import Any

from ..tools.registry import ToolRegistry


@dataclass
class Task:
    tool: str
    args: dict[str, Any]
    why: str
    done: bool = False


def build_tasks(req, registry: ToolRegistry) -> list[Task]:
    tasks: list[Task] = []

    def add(tool: str, args: dict, why: str) -> None:
        target = registry.get(tool)
        # 被用户停用的工具不进入规划清单，模型也就不会加载它
        if target is not None and target.enabled:
            tasks.append(Task(tool=tool, args=args, why=why))

    # 天气优先用内置工具；用户关掉它时，自动改用 MCP 的 Open-Meteo 工具
    weather_tool = next(
        (name for name in ("get_weather", "weather_forecast", "weather_now")
         if (tool := registry.get(name)) is not None and tool.enabled),
        None,
    )
    if weather_tool == "get_weather":
        add("get_weather", {"city": req.to_city, "date": req.date},
            f"确认{req.to_city}当天天气，决定室内/户外安排")
    elif weather_tool == "weather_forecast":
        add("weather_forecast", {"city": req.to_city, "days": req.days},
            f"用 Open-Meteo 查询{req.to_city}未来 {req.days} 天天气（MCP 工具）")
    elif weather_tool == "weather_now":
        add("weather_now", {"city": req.to_city},
            f"用 Open-Meteo 查询{req.to_city}当前天气（MCP 工具）")
    if req.needs_transport:
        add("search_trains", {"from_city": req.from_city, "to_city": req.to_city, "date": req.date},
            "查往返交通的车次、耗时与票价")
    add("search_attractions", {"city": req.to_city, "prefer": req.preference, "limit": 6},
        f"按「{req.preference}」偏好挑选{req.to_city}景点")
    add("plan_route", {"city": req.to_city, "spots": [], "days": req.days},
        "把景点排成每天的游玩顺序并估算通勤")
    add("food_recommend", {"city": req.to_city, "people": req.travelers},
        "补充当地美食（MCP 工具）")
    add("travel_tips", {"city": req.to_city, "month": Date.fromisoformat(req.date).month},
        "获取季节与天气相关贴士（MCP 工具）")
    add("packing_list", {"city": req.to_city, "days": req.days, "rain": False},
        "生成行李清单（MCP 工具）")
    add("estimate_budget", {"city": req.to_city, "days": req.days, "travelers": req.travelers},
        "汇总交通/住宿/餐饮/门票的预算")
    return tasks


WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _wind_level(kmh: Any) -> int:
    try:
        speed = float(kmh)
    except (TypeError, ValueError):
        return 0
    for limit, level in ((1, 0), (6, 1), (12, 2), (20, 3), (29, 4),
                         (39, 5), (50, 6), (62, 7), (75, 8), (89, 9)):
        if speed < limit:
            return level
    return 10


def weather_view(results: dict[str, dict], req) -> dict | None:
    """把内置天气或 Open-Meteo 返回统一成卡片需要的字段。"""
    weather = results.get("get_weather")
    if weather:
        return weather

    forecast = results.get("weather_forecast")
    if forecast:
        entries = forecast.get("forecast") or []
        if not entries:
            return None
        pick = next((e for e in entries if e.get("date") == req.date), entries[0])
        others = [e for e in entries if e.get("date") != pick.get("date")][:3]
        outlook = [
            {
                "date": e.get("date"),
                "weekday": WEEKDAY_NAMES[Date.fromisoformat(e["date"]).weekday()]
                if e.get("date") else "",
                "condition": e.get("weather", ""),
                "temp_high": e.get("temp_max"),
                "temp_low": e.get("temp_min"),
            }
            for e in others
        ]
        return {
            "city": forecast.get("city") or req.to_city,
            "date": pick.get("date"),
            "weekday": WEEKDAY_NAMES[Date.fromisoformat(pick["date"]).weekday()]
            if pick.get("date") else req.weekday,
            "condition": pick.get("weather", ""),
            "temp_high": pick.get("temp_max"),
            "temp_low": pick.get("temp_min"),
            "rain_prob": pick.get("rain_probability"),
            "wind_level": _wind_level(pick.get("wind_max")),
            "humidity": "—",
            "aqi": "—",
            "outdoor_ok": True,
            "advice": f"来自 Open-Meteo 实时预报（源数据日期 {pick.get('date')}）",
            "outlook": outlook,
            "source": forecast.get("source", "MCP: open-meteo"),
        }

    now = results.get("weather_now")
    if now:
        return {
            "city": now.get("city") or req.to_city,
            "date": req.date,
            "weekday": req.weekday,
            "condition": now.get("weather", ""),
            "temp_high": now.get("temperature"),
            "temp_low": now.get("temperature"),
            "rain_prob": "—",
            "wind_level": _wind_level(now.get("wind_speed")),
            "humidity": now.get("humidity", "—"),
            "aqi": "—",
            "outdoor_ok": True,
            "advice": "来自 Open-Meteo 当前实况",
            "outlook": [],
            "source": now.get("source", "MCP: open-meteo"),
        }
    return None


def refresh_dependent_args(tasks: list[Task], req) -> None:
    """根据已完成工具的结果，补齐后面任务的参数。

    例如：先查到车票，才能把票价填进预算；先知道天气，才知道要不要带伞。
    """
    by_tool = {t.tool: t for t in tasks}

    bus = next((t for t in tasks if t.tool == "search_trains" and t.done), None)
    if bus:
        data = bus.args.get("_result")
        if data:
            options = data.get("options", [])
            if options and "estimate_budget" in by_tool:
                # 与页面推荐的第一个班次保持一致，避免"推荐 ¥800、预算按 ¥516 算"
                by_tool["estimate_budget"].args.setdefault("transport_price", options[0]["price"])

    att = next((t for t in tasks if t.tool == "search_attractions" and t.done), None)
    if att:
        data = att.args.get("_result")
        if data and "plan_route" in by_tool:
            names = [i["name"] for i in data.get("items", [])[:4]]
            if names and not by_tool["plan_route"].args.get("spots"):
                by_tool["plan_route"].args["spots"] = names

    route = next((t for t in tasks if t.tool == "plan_route" and t.done), None)
    if route:
        data = route.args.get("_result")
        if data and "estimate_budget" in by_tool:
            tickets = sum(s.get("ticket", 0) for d in data.get("plan", []) for s in d.get("spots", []))
            by_tool["estimate_budget"].args.setdefault("ticket_total", tickets * req.travelers)

    collected = {t.tool: t.args["_result"] for t in tasks
                 if t.done and "_result" in t.args}
    data = weather_view(collected, req)
    if data:
        tips = by_tool.get("travel_tips")
        if tips is not None:
            tips.args["weather"] = data.get("condition", "")
        packing = by_tool.get("packing_list")
        if packing is not None:
            packing.args["rain"] = "雨" in str(data.get("condition", ""))
            packing.args["cold"] = (data.get("temp_low") or 20) <= 5


def mark_done(tasks: list[Task], tool: str, result: dict) -> Task | None:
    task = next((t for t in tasks if t.tool == tool), None)
    if task is None:
        return None
    task.done = True
    task.args["_result"] = result
    return task


def collected_results(tasks: list[Task]) -> dict[str, dict]:
    return {t.tool: t.args["_result"] for t in tasks if t.done and "_result" in t.args}


# --------------------------------------------------------------------------
# Composer：组装前端卡片
# --------------------------------------------------------------------------
def build_summary(req, results: dict[str, dict]) -> str:
    """用模板拼接一段"事实摘要"：每个数字都直接取自工具返回值。

    小模型写的总结经常编造车次或把人均/总价搞混，因此页面上展示的摘要
    由这里确定性生成，模型只负责写一段不带数字的补充建议。
    """
    route = results.get("plan_route")
    planned_days = route["days"] if route else req.days
    head = (f"{req.from_city}→{req.to_city} {planned_days} 日行程"
            + ("已排好：" if route else "概览：")
            + f"{req.date}（{req.weekday}）出发，{req.travelers} 人，偏好 {req.preference}。")
    if route and planned_days < req.days:
        head += f"（按景点容量实际排为 {planned_days} 天）"
    parts = [head]

    weather = weather_view(results, req)
    if weather:
        parts.append(f"{req.to_city}当天{weather['condition']}，"
                     f"{weather['temp_low']}~{weather['temp_high']}℃，"
                     f"降水概率 {weather['rain_prob']}%，{weather['advice']}。")

    trains = results.get("search_trains")
    options = (trains or {}).get("options") or []
    if options:
        best = options[0]
        if best.get("mode") == "飞机":
            kind, seat = "航班", "机票"
        elif best.get("mode") == "普速卧铺":
            kind, seat = "车次", "卧铺"
        else:
            kind, seat = "车次", "二等座"
        parts.append(f"推荐 {kind} {best['no']} {best['depart']}→{best['arrive']}，"
                     f"{seat} ¥{best['price']}/人。")

    route = results.get("plan_route")
    if route and route.get("plan"):
        days = []
        for day in route["plan"]:
            names = "、".join(s["name"] for s in day["spots"])
            days.append(f"第{day['day']}天 {names}（游玩约 {day['visit_hours']} 小时，"
                        f"通勤 {day['transfer_minutes']} 分钟）")
        parts.append("路线：" + "；".join(days) + "。")

    budget = results.get("estimate_budget")
    if budget:
        parts.append(f"预算合计约 ¥{budget['total']}，人均 ¥{budget['per_person']}。")

    return "".join(parts)


def compose_result(
    req,
    results: dict[str, dict],
    note: str = "",
    note_source: str = "none",
) -> dict:
    sections: list[dict] = []
    highlights: list[dict] = []

    sections.append({
        "type": "overview",
        "title": "行程概览",
        "data": req.to_dict(),
    })

    weather = weather_view(results, req)
    if weather:
        sections.append({"type": "weather", "title": "天气", "data": weather})
        highlights.append({"label": "天气", "value": f"{weather['condition']} {weather['temp_low']}~{weather['temp_high']}℃"})

    trains = results.get("search_trains")
    if trains:
        options = trains.get("options", [])[:4]
        sections.append({
            "type": "transport",
            "title": "城际交通",
            "data": {
                "from_city": trains["from_city"],
                "to_city": trains["to_city"],
                "date": trains["date"],
                "mode": trains["mode"],
                "options": options,
                "note": trains.get("note"),
            },
        })
        if options:
            best = options[0]
            highlights.append({"label": "推荐班次", "value": f"{best['no']} {best['depart']}→{best['arrive']} ¥{best['price']}"})

    attractions = results.get("search_attractions")
    if attractions:
        items = attractions.get("items", [])[:5]
        sections.append({
            "type": "attractions",
            "title": "推荐景点",
            "data": {
                "city": attractions["city"],
                "prefer": attractions.get("prefer"),
                "items": items,
                "note": attractions.get("note"),
            },
        })
        if items:
            highlights.append({"label": "推荐景点", "value": f"{items[0]['name']} {items[0]['rating']}分"})

    route = results.get("plan_route")
    if route:
        sections.append({"type": "route", "title": "每日路线", "data": route})
        if route.get("plan"):
            first = route["plan"][0]
            highlights.append({"label": "首日路线", "value": " → ".join(s["name"] for s in first["spots"])})

    food = results.get("food_recommend")
    if food:
        sections.append({"type": "food", "title": "当地美食", "data": food})

    tips = results.get("travel_tips")
    packing = results.get("packing_list")
    if tips or packing:
        sections.append({
            "type": "tips",
            "title": "出行贴士",
            "data": {
                "tips": tips.get("tips", []) if tips else [],
                "packing": packing.get("checklist", {}) if packing else {},
            },
        })

    budget = results.get("estimate_budget")
    if budget:
        sections.append({"type": "budget", "title": "预算估算", "data": budget})
        highlights.append({"label": "总预算", "value": f"¥{budget['total']}（人均 ¥{budget['per_person']}）"})

    return {
        "summary": build_summary(req, results),
        "note": note or "",
        "note_source": note_source,
        "highlights": highlights,
        "sections": sections,
    }


def compose_error_result(message: str) -> dict:
    """需求无法规划时的结果卡片：任务失败但会话不中断，用户能看到原因与下一步。"""
    return {
        "summary": message,
        "note": "",
        "note_source": "none",
        "error": True,
        "highlights": [{"label": "状态", "value": "未能完成"}],
        "sections": [{
            "type": "error",
            "title": "这个需求暂时规划不了",
            "data": {"message": message},
        }],
    }
