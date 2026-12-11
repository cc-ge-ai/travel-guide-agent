"""mcp_servers.json 的读写、校验与标准配置兼容。

页面上的「MCP 服务」管理面板通过这里保存配置。写入采用临时文件 + 原子替换，
避免保存失败时把原有配置弄坏。

支持两种文件/粘贴格式：
1. 本项目内部格式（保存时使用）：
   {"servers": [{"name": "x", "type": "stdio", "command": ["python3", "-m", "..."], "enabled": true}]}
2. 通用 MCP 配置（Claude Desktop / Qwen Code 等工具使用）：
   {"mcpServers": {"x": {"type": "streamablehttp", "url": "https://...", "headers": {...}}}}
   同时兼容 {"mcpServers": {"x": {"command": "npx", "args": [...], "env": {...}}}} 的 stdio 写法。
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

from .. import config

HTTP_TYPES = {"streamablehttp", "streamable-http", "http", "remote", "http-stream"}
STDIO_TYPES = {"stdio", "local"}


class MCPConfigError(Exception):
    """配置不合法（字段缺失、服务重名等），消息会直接展示给用户。"""


def _text(value: Any) -> str:
    return os.path.expandvars(str(value or "").strip())


def _string_map(raw: Any, field_name: str) -> dict[str, str]:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise MCPConfigError(f"{field_name} 必须是字符串键值对象")
    result: dict[str, str] = {}
    for key, value in raw.items():
        key_text = _text(key)
        if not key_text:
            continue
        if isinstance(value, (dict, list)) or value is None:
            raise MCPConfigError(f"{field_name}「{key_text}」的值必须是字符串")
        result[key_text] = _text(value)
    return result


def _command_list(item: dict[str, Any]) -> list[str]:
    raw_command = item.get("command")
    if isinstance(raw_command, str):
        command = shlex.split(_text(raw_command))
    elif isinstance(raw_command, list):
        command = [_text(x) for x in raw_command if _text(x)]
    else:
        command = []

    raw_args = item.get("args")
    if isinstance(raw_args, str):
        command += shlex.split(_text(raw_args))
    elif isinstance(raw_args, list):
        command += [_text(x) for x in raw_args if _text(x)]
    return command


def normalize(item: dict[str, Any]) -> dict[str, Any]:
    name = str(item.get("name", "")).strip()
    if not name:
        raise MCPConfigError("服务名不能为空")
    if len(name) > 64:
        raise MCPConfigError("服务名不能超过 64 个字符")

    raw_type = str(item.get("type") or item.get("transport") or "").strip().lower()
    url = _text(item.get("url") or item.get("httpUrl"))
    is_http = bool(url) or raw_type in HTTP_TYPES

    if raw_type and raw_type not in (HTTP_TYPES | STDIO_TYPES):
        raise MCPConfigError(
            f"不支持的连接类型「{raw_type}」，可用：stdio、streamablehttp"
        )

    enabled = bool(item.get("enabled", True))

    if is_http:
        if not url:
            raise MCPConfigError("HTTP 类型的 MCP 服务需要填写 url，例如 https://mcp.mcd.cn")
        if not re.match(r"^https?://", url, re.IGNORECASE):
            raise MCPConfigError("url 必须以 http:// 或 https:// 开头")
        return {
            "name": name,
            "type": "streamablehttp",
            "url": url,
            "headers": _string_map(item.get("headers"), "headers"),
            "enabled": enabled,
        }

    command = _command_list(item)
    if not command:
        raise MCPConfigError(
            "stdio 类型的 MCP 服务需要启动命令，例如 python3 -m backend.mcp.server_travel"
        )

    normalized: dict[str, Any] = {
        "name": name,
        "type": "stdio",
        "command": command,
        "enabled": enabled,
    }
    cwd = item.get("cwd")
    if cwd:
        normalized["cwd"] = str(Path(_text(cwd)).expanduser())
    env = _string_map(item.get("env"), "env")
    if env:
        normalized["env"] = env
    return normalized


def parse(data: Any) -> list[dict[str, Any]]:
    """解析标准 mcpServers / 内部 servers / 数组三种写法。"""
    if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
        items = [{"name": name, **cfg}
                 for name, cfg in data["mcpServers"].items() if isinstance(cfg, dict)]
    elif isinstance(data, dict) and isinstance(data.get("servers"), dict):
        items = [{"name": name, **cfg}
                 for name, cfg in data["servers"].items() if isinstance(cfg, dict)]
    elif isinstance(data, dict):
        items = data.get("servers", [])
    elif isinstance(data, list):
        items = data
    else:
        raise MCPConfigError("配置必须是 JSON 对象或数组")

    if not isinstance(items, list):
        raise MCPConfigError("servers 必须是数组")
    return [normalize(item) for item in items if isinstance(item, dict)]


def load() -> list[dict[str, Any]]:
    path = config.MCP_CONFIG
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MCPConfigError(f"mcp_servers.json 解析失败: {exc}") from None
    return parse(data)


def save(servers: list[dict[str, Any]]) -> None:
    clean = [normalize(item) for item in servers]
    names = [s["name"] for s in clean]
    if len(names) != len(set(names)):
        raise MCPConfigError("服务名不能重复")

    path = config.MCP_CONFIG
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps({"servers": clean}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def upsert(item: dict[str, Any], original_name: str | None = None) -> dict[str, Any]:
    servers = load()
    normalized = normalize(item)
    lookup = (original_name or normalized["name"]).strip()

    for index, server in enumerate(servers):
        if server["name"] == lookup:
            servers[index] = normalized
            break
    else:
        if any(s["name"] == normalized["name"] for s in servers):
            raise MCPConfigError(f"服务名「{normalized['name']}」已存在")
        servers.append(normalized)

    save(servers)
    return normalized


def remove(name: str) -> bool:
    servers = load()
    kept = [s for s in servers if s["name"] != name]
    if len(kept) == len(servers):
        return False
    save(kept)
    return True


def set_enabled(name: str, enabled: bool) -> dict[str, Any]:
    servers = load()
    target = next((s for s in servers if s["name"] == name), None)
    if target is None:
        raise MCPConfigError(f"没有名为「{name}」的 MCP 服务")
    target["enabled"] = bool(enabled)
    save(servers)
    return target


def import_config(data: Any) -> list[str]:
    """导入标准配置：同名覆盖，新服务追加，返回导入的服务名。"""
    incoming = parse(data)
    if not incoming:
        raise MCPConfigError("没有找到任何 MCP 服务配置")

    servers = load()
    index_by_name = {s["name"]: i for i, s in enumerate(servers)}
    imported: list[str] = []
    for item in incoming:
        if item["name"] in index_by_name:
            servers[index_by_name[item["name"]]] = item
        else:
            index_by_name[item["name"]] = len(servers)
            servers.append(item)
        imported.append(item["name"])
    save(servers)
    return imported
