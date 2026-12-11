"""一个可独立运行的 MCP 服务端（stdio 传输，一行一个 JSON-RPC 消息）。

它把"只有本地知识库才知道"的三类能力暴露给 Agent：
- food_recommend  当地美食推荐
- travel_tips     季节/天气相关的出行贴士
- packing_list    行李清单

启动方式（由 mcp_servers.json 自动拉起，也可以手动测试）：
    python3 -m backend.mcp.server_travel

注意：stdout 是协议通道，任何调试信息都必须写 stderr。
"""

from __future__ import annotations

import json
import sys
from datetime import date
from typing import Any

from backend.tools.data import CITIES, FOODS

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "travel-extra", "version": "1.0.0"}

# 城市专属提醒（不放进景点库，专门给"贴士"工具用）
CITY_NOTES = {
    "北京": ["故宫/国博需提前 7 天左右实名预约，周一多闭馆", "早晚高峰地铁非常拥挤，尽量错峰"],
    "天津": ["从北京坐高铁 30 分钟可达，适合一日游", "海河沿岸夜景比白天更值得逛"],
    "上海": ["迪士尼建议买早享卡并提前看演出时间", "博物馆类多数周一闭馆"],
    "杭州": ["西湖景区周末人多，建议早上 8 点前到", "灵隐寺需先买飞来峰门票再买寺院票"],
    "南京": ["中山陵、博物院需预约，注意周一闭馆", "夫子庙夜游秦淮河体验更好"],
    "苏州": ["拙政园、苏博需提前预约，园林早上人少", "古城内适合步行/骑行，停车不方便"],
    "武汉": ["东湖很大，建议租自行车或景区电瓶车", "夏天非常闷热，注意补水"],
    "成都": ["大熊猫基地务必早上 7:30 前到，中午熊猫就睡了", "都江堰+青城山建议安排一整天"],
    "重庆": ["导航显示 1 公里可能要爬坡 20 分钟，穿舒服的鞋", "洪崖洞晚上 7 点后人流极大"],
    "西安": ["兵马俑建议请讲解或租语音导览，否则看不懂", "陕历博免费票需提前抢"],
    "厦门": ["鼓浪屿轮渡必须提前网上订票，按船次上岛", "厦大需预约，环岛路适合骑行"],
    "广州": ["早茶 9 点前到不用排队", "夏季多雷雨，带伞"],
    "青岛": ["海边风大，即使夏天也要带外套", "崂山景区内交通耗时较长"],
    "丽江": ["海拔 2400 米，第一天别剧烈运动；上雪山备氧气瓶", "紫外线极强，防晒霜 SPF50+"],
    "三亚": ["紫外线很强，防晒和补水是重点", "海鲜去第一市场买再找加工店更划算"],
}

SEASON_TIPS = {
    "华北": {12: "干冷多风，羽绒服+润唇膏；室内暖气干燥要多喝水",
             1: "一年中最冷，注意防寒；春节前后景点人多",
             7: "闷热多雷雨，午后尽量安排室内"},
    "华东": {12: "湿冷刺骨，建议穿加绒裤；室内多无暖气",
             1: "湿冷+阴雨，鞋子选防水的",
             7: "梅雨后高温高湿，防暑"},
    "西南": {12: "阴冷潮湿，火锅正当时", 7: "多雨，随身带伞"},
    "西北": {12: "干冷，风大，注意保湿", 7: "白天晒，早晚温差大"},
    "华南": {12: "白天可穿薄外套，早晚凉", 7: "高温多雨，防晒防雨"},
    "闽南": {12: "海风大，薄羽绒或风衣", 7: "台风季关注天气预报"},
    "海岛": {12: "冬季是旺季，海水仍可下水但偏凉", 7: "紫外线强，防晒霜必备"},
    "高原": {12: "昼夜温差 15℃+，羽绒服+防晒", 7: "雨季，路况可能受影响"},
}


def _norm_city(raw: Any) -> str:
    city = str(raw or "").strip()
    for known in CITIES:
        if known in city:
            return known
    raise ValueError(f"暂不支持城市 {city!r}，可选：{'、'.join(CITIES)}")


def food_recommend(city: str, people: int = 2) -> dict:
    city = _norm_city(city)
    people = max(1, min(int(people or 2), 10))
    foods = FOODS.get(city, [])
    per_person = round(sum(f["price"] for f in foods) / max(1, len(foods)))
    return {
        "city": city,
        "foods": foods,
        "estimated_cost": per_person * people,
        "tip": "人均参考价，景区内餐厅通常上浮 30% 左右",
        "source": "MCP: travel-extra",
    }


def travel_tips(city: str, month: int | None = None, weather: str = "晴") -> dict:
    city = _norm_city(city)
    month = int(month or date.today().month)
    if not 1 <= month <= 12:
        raise ValueError("month 需在 1~12 之间")
    zone = CITIES[city]["zone"]
    tips: list[str] = []

    seasonal = SEASON_TIPS.get(zone, {}).get(month)
    if seasonal:
        tips.append(seasonal)
    else:
        tips.append("出发前一天再看一次天气预报，按天气调整户外安排")

    if "雨" in str(weather):
        tips.append("有降水，带折叠伞和防滑鞋，室内景点优先")
    if any(k in str(weather) for k in ("雪", "低温")):
        tips.append("注意保暖防滑，口罩围巾手套备齐")
    if any(k in str(weather) for k in ("晴", "高温")) and month in (5, 6, 7, 8, 9):
        tips.append("晴天紫外线强，防晒霜/帽子/墨镜")

    tips.extend(CITY_NOTES.get(city, []))
    tips.append("节假日第一天和最后一天返程最挤，尽量错峰")

    return {
        "city": city,
        "month": month,
        "tips": tips,
        "source": "MCP: travel-extra",
    }


def packing_list(city: str, days: int = 2, rain: bool = False, cold: bool = False) -> dict:
    city = _norm_city(city)
    days = max(1, min(int(days or 2), 15))
    zone = CITIES[city]["zone"]

    clothes = ["换洗衣物", "舒适步行鞋"]
    if cold or zone in ("华北", "西北", "高原"):
        clothes += ["厚外套/羽绒服", "保暖内衣", "围巾手套"]
    else:
        clothes += ["薄外套", "透气短袖"]

    items = {
        "证件": ["身份证", "学生证/老年证（有优惠）", "预订信息截图"],
        "电子": ["手机充电器", "充电宝（≤100Wh 可随身）", "耳机"],
        "洗护": ["牙具", "防晒霜", "润唇膏"],
        "衣物": clothes,
        "药品": ["感冒药", "肠胃药", "创可贴"],
        "其他": ["折叠伞" if rain else "便携水杯", "小背包", f"{days} 天的常用药量"],
    }
    if zone == "高原":
        items["药品"] += ["红景天/氧气瓶"]
    if zone == "海岛":
        items["衣物"] += ["泳衣", "沙滩鞋"]

    return {
        "city": city,
        "days": days,
        "checklist": items,
        "tip": "液体单瓶 ≤100ml 才能随身带上飞机，超量请托运",
        "source": "MCP: travel-extra",
    }


TOOLS = [
    {
        "name": "food_recommend",
        "description": "推荐当地特色美食与人均花费",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名"},
                "people": {"type": "integer", "description": "人数，默认2"},
            },
            "required": ["city"],
        },
    },
    {
        "name": "travel_tips",
        "description": "给出季节、天气、预约相关的出行贴士",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名"},
                "month": {"type": "integer", "description": "月份 1-12"},
                "weather": {"type": "string", "description": "天气现象，如 晴/小雨"},
            },
            "required": ["city"],
        },
    },
    {
        "name": "packing_list",
        "description": "按城市、天数、天气生成行李清单",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名"},
                "days": {"type": "integer", "description": "天数，默认2"},
                "rain": {"type": "boolean", "description": "是否会下雨"},
                "cold": {"type": "boolean", "description": "是否寒冷"},
            },
            "required": ["city"],
        },
    },
]

HANDLERS = {
    "food_recommend": food_recommend,
    "travel_tips": travel_tips,
    "packing_list": packing_list,
}


def _reply(message_id: Any, result: dict | None = None, error: dict | None = None) -> None:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": message_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result or {}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg: dict) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # 通知类消息没有 id，不需要回复
    if method is None:
        return
    if method.startswith("notifications/"):
        return

    if method == "initialize":
        _reply(msg_id, {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        })
    elif method == "ping":
        _reply(msg_id, {})
    elif method == "tools/list":
        _reply(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        handler = HANDLERS.get(name)
        if handler is None:
            _reply(msg_id, error={"code": -32602, "message": f"未知工具 {name}"})
            return
        try:
            data = handler(**arguments)
            _reply(msg_id, {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "isError": False,
            })
        except Exception as exc:  # noqa: BLE001 - 把参数错误回传给客户端
            _reply(msg_id, {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            })
    else:
        _reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> None:
    print(f"[travel-extra] MCP server 已启动", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(f"[travel-extra] 忽略非法 JSON: {line[:120]}", file=sys.stderr, flush=True)
            continue
        handle(msg)


if __name__ == "__main__":
    main()
