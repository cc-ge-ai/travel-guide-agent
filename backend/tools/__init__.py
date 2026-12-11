"""工具包入口：把 5 个内置工具注册进全局 Registry，并对外提供统一执行函数。"""

from __future__ import annotations

from typing import Any

from .. import config  # noqa: F401  (确保 data 目录已创建)
from .attractions import search_attractions
from .budget import estimate_budget
from .registry import Tool, ToolError, ToolRegistry, registry
from .route import plan_route
from .trains import search_trains
from .weather import get_weather

__all__ = [
    "Tool", "ToolError", "ToolRegistry", "registry",
    "run_tool", "register_builtin_tools", "tool_prompt_lines",
]


def register_builtin_tools(target: ToolRegistry | None = None) -> ToolRegistry:
    """注册 5 个内置工具。重复调用是幂等的（同名工具跳过）。"""
    reg = target or registry
    if reg.get("get_weather"):
        return reg

    registrations = [
        Tool(
            name="get_weather",
            label="天气查询",
            description="查询某个城市某一天的天气、气温和出行建议",
            params={
                "city": {"type": "string", "required": True, "desc": "城市名，如 杭州"},
                "date": {"type": "string", "required": False, "desc": "日期 YYYY-MM-DD"},
            },
            handler=get_weather,
        ),
        Tool(
            name="search_trains",
            label="车票查询",
            description="查询两个城市之间某天的火车/高铁/航班，含时刻、耗时、票价、余票",
            params={
                "from_city": {"type": "string", "required": True, "desc": "出发城市"},
                "to_city": {"type": "string", "required": True, "desc": "到达城市"},
                "date": {"type": "string", "required": False, "desc": "日期 YYYY-MM-DD"},
            },
            handler=search_trains,
        ),
        Tool(
            name="search_attractions",
            label="景点检索",
            description="查询某城市的景点清单，可按偏好（自然/人文/美食/亲子/夜景/海岛/古镇）筛选",
            params={
                "city": {"type": "string", "required": True, "desc": "城市名"},
                "prefer": {"type": "string", "required": False, "desc": "偏好关键词，默认任意"},
                "limit": {"type": "integer", "required": False, "desc": "返回数量，默认6"},
            },
            handler=search_attractions,
        ),
        Tool(
            name="plan_route",
            label="路线规划",
            description="把一组景点排成每天的游玩顺序，并估算点位之间距离与通勤时间",
            params={
                "city": {"type": "string", "required": True, "desc": "城市名"},
                "spots": {"type": "array", "required": True, "desc": "景点名列表"},
                "days": {"type": "integer", "required": False, "desc": "游玩天数，默认1"},
            },
            handler=plan_route,
        ),
        Tool(
            name="estimate_budget",
            label="预算估算",
            description="按城市、天数、人数估算住宿/餐饮/门票/交通等花费",
            params={
                "city": {"type": "string", "required": True, "desc": "城市名"},
                "days": {"type": "integer", "required": False, "desc": "天数"},
                "travelers": {"type": "integer", "required": False, "desc": "人数，默认2"},
                "transport_price": {"type": "integer", "required": False, "desc": "单人单程票价"},
                "ticket_total": {"type": "integer", "required": False, "desc": "门票总额"},
            },
            handler=estimate_budget,
        ),
    ]

    for tool in registrations:
        try:
            reg.register(tool)
        except ValueError:
            pass  # 已注册，跳过
    return reg


def run_tool(name: str, args: dict[str, Any] | None = None, reg: ToolRegistry | None = None) -> dict:
    """执行工具：先做参数校验/归一化，再调用 handler。"""
    reg = reg or registry
    tool = reg.get(name)
    if tool is None:
        raise ToolError(f"没有名为 {name} 的工具。可用工具：{'、'.join(reg.names())}")
    cleaned = reg.coerce_args(tool, args or {})
    return tool.handler(**cleaned)


def tool_prompt_lines(reg: ToolRegistry | None = None) -> list[str]:
    """把启用中的工具清单压成给模型看的若干行文本。"""
    reg = reg or registry
    lines = []
    for tool in reg.available():
        extra = f"（来自 MCP 服务 {tool.server}）" if tool.server else ""
        lines.append(f"- {tool.signature()}  {tool.description}{extra}")
    return lines


register_builtin_tools()
