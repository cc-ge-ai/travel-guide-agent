"""工具启停状态的持久化（data/tool_states.json）。

停用的工具不会再出现在模型 Prompt、可选动作和规划清单里，也就不会被大模型加载。
MCP 工具用「别名」记录，服务重启后重新注册时再按这里的状态恢复。
"""

from __future__ import annotations

import json
import os
from typing import Any

from .. import config
from .registry import ToolRegistry, registry


def load() -> dict[str, bool]:
    path = config.TOOL_STATE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    items: Any = data.get("tools", {}) if isinstance(data, dict) else {}
    if not isinstance(items, dict):
        return {}
    return {str(name): bool(value) for name, value in items.items()}


def save(states: dict[str, bool]) -> None:
    path = config.TOOL_STATE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps({"tools": states}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def apply(target: ToolRegistry | None = None) -> dict[str, bool]:
    """把持久化状态套到已注册的工具上；没有记录的工具默认启用。"""
    reg = target or registry
    states = load()
    reg.apply_states(states)
    return states


def set_enabled(name: str, enabled: bool, target: ToolRegistry | None = None) -> bool:
    reg = target or registry
    reg.set_enabled(name, enabled)  # 工具不存在时抛 KeyError，由路由转成 404
    states = load()
    states[name] = bool(enabled)
    save(states)
    return bool(enabled)
