"""Open-Meteo 天气 MCP 服务（stdio 传输，一行一个 JSON-RPC 消息）。

Open-Meteo 提供免费、无需 API Key 的天气接口，这里把它包装成标准 MCP 工具：
- geocode_city     城市名 -> 经纬度
- weather_now      当前天气
- weather_forecast 未来几天预报

启动方式（由 mcp_servers.json 自动拉起，也可以手动测试）：
    python3 -m backend.mcp.server_weather

注意：stdout 是协议通道，任何调试信息都必须写 stderr。
"""

from __future__ import annotations

import json
import sys
from typing import Any

import httpx

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "open-meteo", "version": "1.0.0"}

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WEATHER_CODES = {
    0: "晴", 1: "大部晴朗", 2: "局部多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
    56: "冻毛毛雨", 57: "强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨",
    85: "小阵雪", 86: "强阵雪",
    95: "雷暴", 96: "雷暴伴小冰雹", 99: "雷暴伴大冰雹",
}


def _get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        with httpx.Client(timeout=15.0, trust_env=False) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()
    except httpx.HTTPStatusError as exc:
        raise ValueError(f"Open-Meteo 返回 HTTP {exc.response.status_code}") from None
    except httpx.HTTPError as exc:
        raise ValueError(f"访问 Open-Meteo 失败: {type(exc).__name__}: {exc}") from None


def _geocode(name: str, count: int = 1) -> dict[str, Any]:
    query = str(name or "").strip()
    if not query:
        raise ValueError("city 不能为空")
    data = _get_json(GEOCODE_URL, {
        "name": query,
        "count": max(1, min(int(count or 1), 10)),
        "language": "zh",
        "format": "json",
    })
    results = data.get("results") or []
    if not results:
        raise ValueError(f"Open-Meteo 找不到城市「{query}」，可以换成更通用的城市名")
    return results[0]


def geocode_city(city: str, count: int = 1) -> dict:
    item = _geocode(city, count)
    return {
        "query": city,
        "name": item.get("name"),
        "country": item.get("country"),
        "admin1": item.get("admin1"),
        "latitude": item.get("latitude"),
        "longitude": item.get("longitude"),
        "timezone": item.get("timezone"),
        "source": "MCP: open-meteo",
    }


def weather_now(city: str) -> dict:
    place = _geocode(city)
    data = _get_json(FORECAST_URL, {
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
        "timezone": "auto",
    })
    current = data.get("current") or {}
    code = current.get("weather_code")
    return {
        "city": place.get("name"),
        "time": current.get("time"),
        "temperature": current.get("temperature_2m"),
        "apparent_temperature": current.get("apparent_temperature"),
        "humidity": current.get("relative_humidity_2m"),
        "wind_speed": current.get("wind_speed_10m"),
        "weather": WEATHER_CODES.get(code, f"代码 {code}"),
        "source": "MCP: open-meteo",
    }


def weather_forecast(city: str, days: int = 3) -> dict:
    place = _geocode(city)
    days = max(1, min(int(days or 3), 16))
    data = _get_json(FORECAST_URL, {
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,wind_speed_10m_max",
        "timezone": "auto",
        "forecast_days": days,
    })
    daily = data.get("daily") or {}
    dates = daily.get("time") or []
    items = []
    for index, date in enumerate(dates):
        code = (daily.get("weather_code") or [None] * len(dates))[index]
        items.append({
            "date": date,
            "weather": WEATHER_CODES.get(code, f"代码 {code}"),
            "temp_max": _at(daily.get("temperature_2m_max"), index),
            "temp_min": _at(daily.get("temperature_2m_min"), index),
            "rain_probability": _at(daily.get("precipitation_probability_max"), index),
            "wind_max": _at(daily.get("wind_speed_10m_max"), index),
        })
    return {
        "city": place.get("name"),
        "latitude": place.get("latitude"),
        "longitude": place.get("longitude"),
        "days": days,
        "forecast": items,
        "source": "MCP: open-meteo",
    }


def _at(values: list | None, index: int) -> Any:
    if not values or index >= len(values):
        return None
    return values[index]


TOOLS = [
    {
        "name": "geocode_city",
        "description": "把城市名解析成经纬度（Open-Meteo 地理编码）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 杭州"},
                "count": {"type": "integer", "description": "返回候选数量，默认 1"},
            },
            "required": ["city"],
        },
    },
    {
        "name": "weather_now",
        "description": "查询城市当前天气（温度、体感、湿度、风力）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 杭州"},
            },
            "required": ["city"],
        },
    },
    {
        "name": "weather_forecast",
        "description": "查询城市未来几天天气预报（最高/最低温、降水概率、风力）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 杭州"},
                "days": {"type": "integer", "description": "预报天数 1-16，默认 3"},
            },
            "required": ["city"],
        },
    },
]

HANDLERS = {
    "geocode_city": geocode_city,
    "weather_now": weather_now,
    "weather_forecast": weather_forecast,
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
        except Exception as exc:  # noqa: BLE001 - 把参数/网络错误回传给客户端
            _reply(msg_id, {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            })
    else:
        _reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> None:
    print("[open-meteo] MCP server 已启动", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(f"[open-meteo] 忽略非法 JSON: {line[:120]}", file=sys.stderr, flush=True)
            continue
        handle(msg)


if __name__ == "__main__":
    main()
