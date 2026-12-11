"""极简 MCP (Model Context Protocol) 客户端，支持两种传输。

- stdio：手写 JSON-RPC 2.0，一行一条消息，通过子进程 stdin/stdout 通信；
- streamablehttp：JSON-RPC over HTTP POST，兼容 application/json 与 text/event-stream
  两种响应，自动携带 Mcp-Session-Id / MCP-Protocol-Version。

为什么自己写而不装 SDK？
- 本机环境没有预装 mcp SDK，装包属于第三方依赖；
- 协议本身很简单，自己写一遍能清楚看到"Agent 是怎么发现并调用外部工具的"。

支持的能力：
- initialize 握手（stdio 用 2024-11-05，HTTP 用 2025-03-26）
- tools/list 工具发现（含 nextCursor 分页）
- tools/call 工具调用（解析 content 里的 text 块）
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .. import config
from . import config_store

PROTOCOL_VERSION = "2024-11-05"
HTTP_PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "travel-agent", "version": "1.0.0"}


class MCPError(RuntimeError):
    pass


def _parse_sse(text: str) -> list[dict[str, Any]]:
    """把 SSE 文本切成 JSON-RPC 消息列表；忽略事件名和注释行。"""
    messages: list[dict[str, Any]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if not data_lines:
            continue
        try:
            payload = json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            messages.append(payload)
    return messages


@dataclass
class MCPToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]
    server: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "server": self.server,
        }


@dataclass
class MCPServer:
    """一条 MCP 服务连接：stdio 子进程，或一个 HTTP 端点。"""

    name: str
    command: list[str] | None = None
    cwd: Path = config.BASE_DIR
    enabled: bool = True
    transport: str = "stdio"            # stdio / streamablehttp
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)

    status: str = "stopped"             # stopped / starting / ready / error
    error: str | None = None
    server_info: dict[str, Any] = field(default_factory=dict)
    tools: list[MCPToolInfo] = field(default_factory=list)
    stderr_tail: deque[str] = field(default_factory=lambda: deque(maxlen=40))
    _proc: asyncio.subprocess.Process | None = None
    _http: httpx.AsyncClient | None = None
    _session_id: str | None = None
    _protocol_version: str = PROTOCOL_VERSION
    _next_id: int = 0
    _pending: dict[int, asyncio.Future] = field(default_factory=dict)
    _reader: asyncio.Task | None = None

    @classmethod
    def from_config(cls, item: dict[str, Any]) -> "MCPServer":
        transport = str(item.get("type") or "stdio").lower()
        if transport in config_store.HTTP_TYPES or item.get("url"):
            transport = "streamablehttp"
        return cls(
            name=item["name"],
            command=item.get("command"),
            cwd=Path(item.get("cwd") or config.BASE_DIR),
            enabled=bool(item.get("enabled", True)),
            transport=transport,
            url=str(item.get("url") or ""),
            headers=dict(item.get("headers") or {}),
            env=dict(item.get("env") or {}),
        )

    # ---------------- 启动与握手 ----------------
    async def start(self) -> list[MCPToolInfo]:
        self.status = "starting"
        self.error = None
        try:
            if self.transport == "streamablehttp":
                self.tools = await self._start_http()
            else:
                self.tools = await self._start_stdio()
            self.status = "ready"
            return self.tools
        except Exception as exc:  # noqa: BLE001 - 任何失败都要反映到状态栏
            self.status = "error"
            self.error = f"{type(exc).__name__}: {exc}"
            await self.close()
            return []

    async def _start_stdio(self) -> list[MCPToolInfo]:
        assert self.command
        resolved = shutil.which(self.command[0])
        if resolved is None:
            raise MCPError(f"找不到可执行文件: {self.command[0]}")

        env = dict(os.environ)
        env["PYTHONPATH"] = str(config.BASE_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUNBUFFERED"] = "1"
        env.update(self.env)
        self._proc = await asyncio.create_subprocess_exec(
            *self.command,
            cwd=str(self.cwd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        self._reader = asyncio.create_task(self._read_loop())
        asyncio.create_task(self._drain_stderr())

        result = await self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        }, timeout=20)
        self.server_info = result.get("serverInfo", {})
        version = result.get("protocolVersion")
        if isinstance(version, str) and version:
            self._protocol_version = version
        await self._notify("notifications/initialized", {})

        return await self._list_tools(
            lambda method, params: self._request(method, params, timeout=20)
        )

    async def _start_http(self) -> list[MCPToolInfo]:
        if not self.url:
            raise MCPError("HTTP 类型的 MCP 服务缺少 url")
        self._session_id = None
        self._protocol_version = HTTP_PROTOCOL_VERSION
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            trust_env=config.HTTP_TRUST_ENV,
        )

        result = await self._http_request("initialize", {
            "protocolVersion": HTTP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        }, timeout=25, with_protocol=False)
        self.server_info = result.get("serverInfo", {})
        version = result.get("protocolVersion")
        if isinstance(version, str) and version:
            self._protocol_version = version
        await self._http_notify("notifications/initialized", {})

        return await self._list_tools(
            lambda method, params: self._http_request(method, params, timeout=25)
        )

    async def _list_tools(
        self, request: Callable[[str, dict], Awaitable[dict]]
    ) -> list[MCPToolInfo]:
        tools: list[MCPToolInfo] = []
        cursor: str | None = None
        for _ in range(10):  # 防止服务端游标异常导致死循环
            listed = await request("tools/list", {"cursor": cursor} if cursor else {})
            for item in listed.get("tools", []):
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                tools.append(MCPToolInfo(
                    name=item["name"],
                    description=item.get("description", ""),
                    input_schema=item.get("inputSchema")
                    or {"type": "object", "properties": {}},
                    server=self.name,
                ))
            cursor = listed.get("nextCursor")
            if not cursor:
                break
        return tools

    # ---------------- stdio 读写循环 ----------------
    async def _read_loop(self) -> None:
        assert self._proc and self._proc.stdout
        while True:
            line = await self._proc.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                self.stderr_tail.append(f"[非 JSON 输出] {text[:200]}")
                continue

            if "id" in msg and msg["id"] in self._pending:
                future = self._pending.pop(msg["id"])
                if not future.done():
                    if "error" in msg:
                        future.set_exception(MCPError(msg["error"].get("message", "unknown error")))
                    else:
                        future.set_result(msg.get("result", {}))
            elif "method" in msg:
                # 服务端反向请求：本客户端只实现 ping，其余一律回报不支持
                if "id" in msg:
                    await self._send({
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32601, "message": f"Method not supported: {msg['method']}"},
                    })

        # 进程退出，清理所有挂起请求
        for future in self._pending.values():
            if not future.done():
                future.set_exception(MCPError(f"MCP 服务 {self.name} 已断开"))
        self._pending.clear()
        if self.status == "ready":
            self.status = "error"
            self.error = "MCP 服务进程意外退出"

    async def _drain_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        while True:
            line = await self._proc.stderr.readline()
            if not line:
                break
            self.stderr_tail.append(line.decode("utf-8", errors="replace").rstrip())

    async def _send(self, payload: dict) -> None:
        if not self._proc or not self._proc.stdin:
            raise MCPError(f"MCP 服务 {self.name} 未启动")
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self._proc.stdin.write(data)
        await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict, timeout: float = 20) -> dict:
        self._next_id += 1
        req_id = self._next_id
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        await self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            raise MCPError(f"{method} 超时（{timeout}s）") from None

    async def _notify(self, method: str, params: dict) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    # ---------------- HTTP 传输 ----------------
    def _http_headers(self, with_protocol: bool = True) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update(self.headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if with_protocol and self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    async def _http_request(
        self, method: str, params: dict, timeout: float = 30, with_protocol: bool = True
    ) -> dict:
        self._next_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": method,
            "params": params,
        }
        message = await self._http_post(payload, timeout=timeout, with_protocol=with_protocol)
        if "error" in message:
            raise MCPError(message["error"].get("message", "unknown error"))
        return message.get("result", {})

    async def _http_notify(self, method: str, params: dict) -> None:
        await self._http_post(
            {"jsonrpc": "2.0", "method": method, "params": params},
            timeout=20,
            expect_reply=False,
        )

    async def _http_post(
        self,
        payload: dict,
        timeout: float = 30,
        with_protocol: bool = True,
        expect_reply: bool = True,
    ) -> dict:
        if self._http is None:
            raise MCPError(f"MCP 服务 {self.name} 未启动")
        try:
            resp = await self._http.post(
                self.url,
                json=payload,
                headers=self._http_headers(with_protocol=with_protocol),
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise MCPError(f"请求 {self.url} 失败: {type(exc).__name__}: {exc}") from None

        session = resp.headers.get("mcp-session-id")
        if session:
            self._session_id = session

        if resp.status_code >= 400:
            detail = (resp.text or "").strip()[:300]
            raise MCPError(f"HTTP {resp.status_code}: {detail or '服务端未返回错误详情'}")
        if not expect_reply:
            return {}

        message = self._decode_response(resp, payload.get("id"))
        if message is None:
            snippet = (resp.text or "").strip()[:200]
            raise MCPError(f"服务端没有返回 JSON-RPC 响应: {snippet or '空响应'}")
        return message

    @staticmethod
    def _decode_response(resp: httpx.Response, req_id: Any) -> dict | None:
        text = resp.text or ""
        ctype = resp.headers.get("content-type", "")
        looks_sse = "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:", ":"))

        if looks_sse:
            messages = _parse_sse(text)
            for msg in messages:
                if msg.get("id") == req_id:
                    return msg
            for msg in reversed(messages):
                if "result" in msg or "error" in msg:
                    return msg
            return None

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise MCPError(f"无法解析服务端响应: {text[:200]}") from None

        if isinstance(data, list):
            for msg in data:
                if isinstance(msg, dict) and msg.get("id") == req_id:
                    return msg
            for msg in reversed(data):
                if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                    return msg
            return None
        return data if isinstance(data, dict) else None

    # ---------------- 工具调用 ----------------
    async def call_tool(self, name: str, arguments: dict) -> dict:
        if self.transport == "streamablehttp":
            result = await self._http_request(
                "tools/call", {"name": name, "arguments": arguments}, timeout=60
            )
        else:
            result = await self._request(
                "tools/call", {"name": name, "arguments": arguments}, timeout=45
            )

        is_error = bool(result.get("isError"))
        texts: list[str] = []
        for block in result.get("content", []):
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(block.get("text", ""))
        raw_text = "\n".join(texts)
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError:
            data = {"text": raw_text}
        if is_error:
            raise MCPError(raw_text or "工具执行失败")
        return data

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
            self._reader = None
        if self._http is not None:
            try:
                await self._http.aclose()
            except Exception:  # noqa: BLE001 - 关闭失败不影响状态更新
                pass
            self._http = None
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    self._proc.kill()
                except ProcessLookupError:
                    pass
        if self.status != "error":
            self.status = "stopped"

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "name": self.name,
            "type": self.transport,
            "status": self.status,
            "error": self.error,
            "server_info": self.server_info,
            "protocol_version": self._protocol_version,
            "tool_count": len(self.tools),
            "tools": [t.to_dict() for t in self.tools],
            "stderr_tail": list(self.stderr_tail)[-8:],
        }
        if self.transport == "streamablehttp":
            info["url"] = self.url
            info["header_names"] = sorted(self.headers)
            info["session_id"] = self._session_id
        else:
            info["command"] = self.command or []
            info["cwd"] = str(self.cwd)
            info["env_names"] = sorted(self.env)
        return info


class MCPManager:
    """管理多个 MCP 服务，并把它们的工具注册进 Agent 的工具表。"""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or config.MCP_CONFIG
        self.servers: list[MCPServer] = []
        # 别名 -> (server, 原始工具名)，别名会被模型直接调用
        self.alias_map: dict[str, tuple[str, str]] = {}

    async def start_all(self) -> list[MCPServer]:
        await self.stop_all()
        if not self.config_path.exists():
            return []
        try:
            conf = json.loads(self.config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise MCPError(f"mcp_servers.json 解析失败: {exc}") from None

        for item in config_store.parse(conf):
            if not item.get("enabled", True):
                continue
            server = MCPServer.from_config(item)
            self.servers.append(server)
            await server.start()
            for tool in server.tools:
                alias = tool.name
                if alias in self.alias_map:
                    alias = f"{server.name}__{tool.name}"
                self.alias_map[alias] = (server.name, tool.name)
        return self.servers

    def server(self, name: str) -> MCPServer | None:
        return next((s for s in self.servers if s.name == name), None)

    async def call(self, alias: str, arguments: dict) -> dict:
        if alias not in self.alias_map:
            raise MCPError(f"未知的 MCP 工具别名: {alias}")
        server_name, real_name = self.alias_map[alias]
        server = self.server(server_name)
        if server is None or server.status != "ready":
            raise MCPError(f"MCP 服务 {server_name} 不可用")
        return await server.call_tool(real_name, arguments)

    async def stop_all(self) -> None:
        for server in self.servers:
            await server.close()
        self.servers = []
        self.alias_map = {}

    def describe(self) -> dict[str, Any]:
        return {
            "config_path": str(self.config_path),
            "servers": [s.describe() for s in self.servers],
            "tool_aliases": {k: list(v) for k, v in self.alias_map.items()},
        }
