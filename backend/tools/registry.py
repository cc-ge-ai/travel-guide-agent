"""工具基座：工具描述、注册表、参数校验/纠错。

Agent 只认识「工具名 + JSON Schema 风格参数」，所有工具（本地内置或 MCP 远端）
都注册到同一个 ToolRegistry 里，这样模型看到的是一张统一的"能力清单"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .data import CITIES, normalize_city


class ToolError(Exception):
    """工具执行失败。message 会原样作为「观察结果」回喂给模型，帮它纠正参数。"""


@dataclass
class Tool:
    name: str
    description: str
    params: dict[str, dict]          # {"city": {"type": "string", "required": True, "desc": "..."}}
    handler: Callable[..., dict]
    source: str = "builtin"          # builtin / mcp
    server: str | None = None        # MCP 服务名
    label: str | None = None         # 展示用中文名
    enabled: bool = True             # 停用的工具不会进入模型 Prompt / 规划清单

    @property
    def display_name(self) -> str:
        return self.label or self.name

    def signature(self) -> str:
        """生成紧凑的参数签名，例如 get_weather(city:str, date:YYYY-MM-DD?)。"""
        parts = []
        for pname, spec in self.params.items():
            mark = "" if spec.get("required") else "?"
            parts.append(f"{pname}:{spec.get('type', 'string')}{mark}")
        return f"{self.name}({', '.join(parts)})"


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"工具重名: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def available(self) -> list[Tool]:
        """启用中的工具——模型只能看到并使用这些。"""
        return [t for t in self._tools.values() if t.enabled]

    def available_names(self) -> list[str]:
        return [t.name for t in self.available()]

    def by_source(self, source: str, enabled_only: bool = False) -> list[Tool]:
        tools = [t for t in self._tools.values() if t.source == source]
        return [t for t in tools if t.enabled] if enabled_only else tools

    def set_enabled(self, name: str, enabled: bool) -> Tool:
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(name)
        tool.enabled = bool(enabled)
        return tool

    def apply_states(self, states: dict[str, bool]) -> None:
        """按持久化的启停状态刷新已注册工具（未记录的工具默认启用）。"""
        for name, tool in self._tools.items():
            tool.enabled = bool(states.get(name, True))

    def unregister_source(self, source: str) -> None:
        for name in [n for n, t in self._tools.items() if t.source == source]:
            del self._tools[name]

    # ---------------- 参数校验 ----------------
    def coerce_args(self, tool: Tool, raw: dict[str, Any]) -> dict[str, Any]:
        """把模型给的参数做一次"宽容但严格"的归一化。

        - 多余字段直接丢弃（小模型经常编造字段）
        - 城市名走别名归一化
        - 数字字符串转 int，列表字符串按逗号拆开
        - 必填缺失 / 类型无法修复 → ToolError，附带正确用法提示
        """
        if not isinstance(raw, dict):
            raise ToolError(f"参数必须是 JSON 对象，你给的是 {type(raw).__name__}")

        cleaned: dict[str, Any] = {}
        for pname, spec in tool.params.items():
            value = raw.get(pname)
            if value is None or value == "":
                if spec.get("required"):
                    raise ToolError(
                        f"参数 {pname} 必填。正确用法：{tool.signature()}"
                    )
                continue

            ptype = spec.get("type", "string")
            try:
                if ptype == "string":
                    value = str(value).strip()
                    if "city" in pname:
                        normalized = normalize_city(value)
                        if normalized is None:
                            raise ToolError(
                                f"{pname}='{value}' 不在支持的城市列表里。可选：{'、'.join(CITIES)}"
                            )
                        value = normalized
                elif ptype == "integer":
                    value = int(float(str(value).strip()))
                elif ptype == "boolean":
                    value = bool(value) if isinstance(value, bool) else str(value).lower() in {"1", "true", "yes", "是"}
                elif ptype == "array":
                    if isinstance(value, str):
                        value = [x.strip() for x in value.replace("，", ",").replace("、", ",").split(",") if x.strip()]
                    elif not isinstance(value, list):
                        value = [value]
                    value = [str(x).strip() for x in value if str(x).strip()]
                    if spec.get("required") and not value:
                        raise ToolError(f"参数 {pname} 不能为空。正确用法：{tool.signature()}")
            except ToolError:
                raise
            except (TypeError, ValueError):
                raise ToolError(
                    f"参数 {pname} 类型应为 {ptype}，收到 {value!r}。正确用法：{tool.signature()}"
                ) from None
            cleaned[pname] = value

        return cleaned


# 全局注册表（内置工具在 tools/__init__.py 中注册，MCP 工具在启动时动态注册）
registry = ToolRegistry()
