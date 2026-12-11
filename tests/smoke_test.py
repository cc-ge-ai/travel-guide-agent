#!/usr/bin/env python3
"""离线冒烟测试：不依赖 Ollama，也不需要 Web 服务在运行。

运行：python3 tests/smoke_test.py
覆盖：需求解析、工具确定性、一日游容量、多日路线、预算住宿、
      模板摘要、补充建议校验，以及一次完整的 MCP 握手与工具调用。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.agent import planner  # noqa: E402
from backend.agent.parse_action_helpers import is_note_grounded  # noqa: E402
from backend.agent.request import parse_request  # noqa: E402
from backend.mcp import config_store  # noqa: E402
from backend.mcp.client import MCPManager  # noqa: E402
from backend.tools.attractions import search_attractions  # noqa: E402
from backend.tools.budget import estimate_budget  # noqa: E402
from backend.tools.route import plan_route  # noqa: E402
from backend.tools.trains import search_trains  # noqa: E402
from backend.tools.weather import get_weather  # noqa: E402

PASSED = 0


def check(name: str, cond, detail="") -> None:
    global PASSED
    if not cond:
        raise AssertionError(f"{name} | {detail}")
    PASSED += 1
    print(f"PASS {name}" + (f" | {detail}" if detail != "" else ""))


def test_request() -> None:
    req = parse_request("本周末从南京到苏州一日游，两个人，喜欢古镇和园林")
    check("解析：一日游天数", req.days == 1, req.days)
    check("解析：人数", req.travelers == 2, req.travelers)
    check("解析：偏好", req.preference == "古镇", req.preference)
    check("解析：城市对", (req.from_city, req.to_city) == ("南京", "苏州"))

    req2 = parse_request("12月20日从北京到西安玩3天，喜欢历史")
    check("解析：日期里的 20日 不当成天数", req2.days == 3, req2.days)
    check("解析：日期", req2.date == "2026-12-20", req2.date)


def test_tools() -> None:
    w1 = get_weather("苏州", "2026-12-12")
    w2 = get_weather("苏州", "2026-12-12")
    check("天气：同城同日可复现", w1 == w2)
    check("天气：字段自洽", 0 <= w1["rain_prob"] <= 100 and w1["temp_low"] < w1["temp_high"])

    trains = search_trains("南京", "苏州", "2026-12-12")
    check("车票：班次充足", len(trains["options"]) >= 4, len(trains["options"]))
    first_hour = int(trains["options"][0]["depart"].split(":")[0])
    check("车票：优先上午出发", first_hour < 12, trains["options"][0]["depart"])

    attrs = search_attractions("苏州", "古镇园林", 6)
    check("景点：返回 6 条", len(attrs["items"]) == 6, len(attrs["items"]))

    route = plan_route("苏州", ["周庄古镇", "苏州博物馆", "拙政园", "平江路"], 1)
    check("路线：一日游只排一天", route["days"] == 1, route["days"])
    check("路线：游玩时长不超容量", route["plan"][0]["visit_hours"] <= 7.5,
          route["plan"][0]["visit_hours"])
    names = [s["name"] for d in route["plan"] for s in d["spots"]]
    check("路线：剔除过远的周庄", "周庄古镇" not in names, names)
    check("路线：通勤时长合理", route["plan"][0]["transfer_minutes"] <= 180,
          route["plan"][0]["transfer_minutes"])

    route3 = plan_route("杭州", ["灵隐寺", "西湖", "西溪湿地", "龙井村"], 3)
    check("路线：多日行程补齐天数", route3["days"] == 3, route3["days"])
    check("路线：每天都有景点", all(d["spots"] for d in route3["plan"]))

    budget = estimate_budget("苏州", 1, 2, 107, 160)
    hotel = next(b for b in budget["breakdown"] if b["item"] == "住宿")
    check("预算：一日游无住宿", hotel["amount"] == 0, hotel["note"])

    budget3 = estimate_budget("杭州", 3, 2, 76, 1030)
    hotel3 = next(b for b in budget3["breakdown"] if b["item"] == "住宿")
    check("预算：三日游住两晚", hotel3["amount"] == 960, hotel3["amount"])


def test_summary() -> None:
    req = parse_request("本周末从南京到苏州一日游，两个人，喜欢古镇和园林")
    results = {
        "get_weather": get_weather("苏州", req.date),
        "search_trains": search_trains("南京", "苏州", req.date),
        "plan_route": plan_route("苏州", ["拙政园", "苏州博物馆", "平江路"], 1),
        "estimate_budget": estimate_budget("苏州", 1, 2, 107, 160),
    }
    summary = planner.build_summary(req, results)
    best = results["search_trains"]["options"][0]
    check("摘要：包含真实车次", best["no"] in summary)
    check("摘要：包含预算", str(results["estimate_budget"]["total"]) in summary)
    check("摘要：无住宿日仍说一日游", "1 日行程" in summary)

    note = "建议上午先逛园林，午后转室内展馆，傍晚沿河散步收尾。"
    result = planner.compose_result(req, results, note, "model")
    check("卡片：包含路线板块", any(s["type"] == "route" for s in result["sections"]))
    check("卡片：保留补充建议", result["note_source"] == "model" and result["note"] == note)
    check("卡片：首日路线高亮",
          any(h["label"] == "首日路线" for h in result["highlights"]))

    check("建议：接受纯文字", is_note_grounded(note))
    check("建议：拒绝数字", not is_note_grounded("第1天先玩拙政园，门票80元。"))
    check("建议：拒绝金额", not is_note_grounded("整体预算大约五百元，人均很划算，适合周末出发。"))


def test_mcp_config() -> None:
    """标准 mcpServers 写法要能解析成内部结构。"""
    http_items = config_store.parse({
        "mcpServers": {
            "mcd-mcp": {
                "type": "streamablehttp",
                "url": "https://mcp.mcd.cn",
                "headers": {"Authorization": "Bearer demo"},
            }
        }
    })
    check("配置：HTTP 服务已解析",
          http_items[0]["type"] == "streamablehttp"
          and http_items[0]["url"] == "https://mcp.mcd.cn"
          and http_items[0]["headers"]["Authorization"] == "Bearer demo",
          http_items)

    stdio_items = config_store.parse({
        "mcpServers": {
            "demo": {
                "type": "stdio",
                "command": "python3",
                "args": ["-m", "backend.mcp.server_weather"],
                "env": {"DEMO": "1"},
            }
        }
    })
    check("配置：stdio 命令与 env 已合并",
          stdio_items[0]["command"] == ["python3", "-m", "backend.mcp.server_weather"]
          and stdio_items[0]["env"] == {"DEMO": "1"},
          stdio_items)


async def test_mcp() -> None:
    manager = MCPManager()
    servers = await manager.start_all()
    try:
        check("MCP：服务已启动",
              {s.name for s in servers} == {"travel-extra", "weather-openmeteo"},
              [s.name for s in servers])
        check("MCP：工具已注册",
              {"food_recommend", "travel_tips", "packing_list",
               "geocode_city", "weather_now", "weather_forecast"} <= set(manager.alias_map))
        data = await manager.call("food_recommend", {"city": "苏州", "people": 2})
        check("MCP：调用返回美食", data.get("city") == "苏州" and bool(data.get("foods")),
              [f["name"] for f in data.get("foods", [])][:3])
    finally:
        await manager.stop_all()


def main() -> None:
    test_request()
    test_tools()
    test_summary()
    test_mcp_config()
    asyncio.run(test_mcp())
    print(f"\n全部通过：{PASSED} 项检查")


if __name__ == "__main__":
    main()
