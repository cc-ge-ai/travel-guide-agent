"""把 MCP 服务提供的工具注册进统一的 ToolRegistry。

模型看到的是一张扁平的工具清单，但它并不知道（也不需要知道）
某些工具其实跑在另一个进程里、通过 JSON-RPC 调用。
"""

from __future__ import annotations

from typing import Any

from ..tools.registry import Tool, ToolRegistry, registry
from .client import MCPManager, MCPServer


def _schema_to_params(schema: dict[str, Any]) -> dict[str, dict]:
    props = schema.get("properties", {}) or {}
    required = set(schema.get("required", []) or [])
    params: dict[str, dict] = {}
    for name, spec in props.items():
        raw_type = spec.get("type", "string")
        if raw_type in ("integer", "number"):
            ptype = "integer"
        elif raw_type == "array":
            ptype = "array"
        elif raw_type == "boolean":
            ptype = "boolean"
        else:
            ptype = "string"
        params[name] = {
            "type": ptype,
            "required": name in required,
            "desc": spec.get("description", ""),
        }
    return params


def _unsupported_handler(**_kwargs):
    raise RuntimeError("MCP 工具必须通过 MCPManager 异步调用")


def register_mcp_tools(manager: MCPManager, target: ToolRegistry | None = None) -> ToolRegistry:
    reg = target or registry
    # 先清掉旧的 MCP 工具，方便热重启
    for name in [t.name for t in reg.all() if t.source == "mcp"]:
        del reg._tools[name]  # noqa: SLF001 - 注册表内部维护，此处是受控清理

    for alias, (server_name, real_name) in manager.alias_map.items():
        server: MCPServer | None = manager.server(server_name)
        info = next((t for t in (server.tools if server else []) if t.name == real_name), None)
        if info is None:
            continue
        try:
            reg.register(Tool(
                name=alias,
                label=info.name,
                description=info.description or f"{server_name} 提供的工具",
                params=_schema_to_params(info.input_schema),
                handler=_unsupported_handler,
                source="mcp",
                server=server_name,
            ))
        except ValueError:
            continue
    return reg
