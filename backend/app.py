"""FastAPI 服务：任务 API + SSE 实时轨迹推送 + 静态页面。

接口一览：
  POST   /api/tasks            创建一个规划任务（立即返回 task_id）
  GET    /api/tasks            任务列表（左侧栏）
  GET    /api/tasks/{id}       任务详情（含完整轨迹）
  GET    /api/tasks/{id}/stream SSE：先回放已产生的步骤，再实时推送新步骤
  DELETE /api/tasks/{id}       删除任务
  GET    /api/toolbox          模型状态 / 工具清单 / MCP 状态 / 支持的城市
  GET    /api/mcp/servers      MCP 服务配置 + 运行时状态 + 工具 schema
  POST   /api/mcp/servers      新增或更新 MCP 服务并重启
  DELETE /api/mcp/servers/{name} 删除 MCP 服务
  POST   /api/mcp/servers/{name}/toggle 启用/停用 MCP 服务
  POST   /api/mcp/import       导入标准 mcpServers 配置（stdio 或 streamablehttp）
  POST   /api/mcp/test         测试一个已保存或临时的 MCP 服务
  POST   /api/mcp/call         调用某个 MCP 服务里的工具
  POST   /api/tools/{name}/toggle 启用/停用单个工具（内置或 MCP）
  POST   /api/tools/{name}/test 测试一个本地工具
  GET    /api/health           健康检查
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config
from .agent.agent import TravelAgent
from .agent.trace import Trace, TraceStore
from .llm import OllamaClient
from .mcp import config_store
from .mcp.client import MCPError, MCPManager, MCPServer
from .mcp.config_store import MCPConfigError
from .mcp.registration import register_mcp_tools
from .tools import register_builtin_tools, registry
from .tools import state_store as tool_state
from .tools.data import CITIES
from .tools.registry import ToolError


# --------------------------------------------------------------------------
# 任务事件总线：每个任务一个订阅者集合，SSE 连接从队列里取事件
# --------------------------------------------------------------------------
class TaskHub:
    def __init__(self) -> None:
        self.subscribers: dict[str, set[asyncio.Queue]] = {}

    def emit(self, event: dict[str, Any]) -> None:
        for queue in self.subscribers.get(event.get("task_id", ""), set()):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def subscribe(self, task_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self.subscribers.setdefault(task_id, set()).add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        self.subscribers.get(task_id, set()).discard(queue)


hub = TaskHub()
store = TraceStore()
llm = OllamaClient()
mcp = MCPManager()
agent = TravelAgent(llm=llm, mcp=mcp, registry=registry, store=store)
jobs: dict[str, asyncio.Task] = {}
mcp_lock = asyncio.Lock()


async def restart_mcp() -> list[MCPServer]:
    """重读 mcp_servers.json，重启所有服务并重新注册工具。"""
    async with mcp_lock:
        await mcp.stop_all()
        servers = await mcp.start_all()
        register_mcp_tools(mcp)
        tool_state.apply()  # 重新注册后恢复用户设置的启停状态
        return servers

EXAMPLES = [
    "下周末从上海去杭州玩2天，两个人，喜欢自然风景",
    "12月20日从北京到西安玩3天，喜欢历史和美食",
    "明天从广州去厦门玩2天，带娃亲子游，2人",
    "从成都去三亚玩4天，3个人，想躺平看海",
    "本周末从南京去苏州一日游，喜欢古镇和园林",
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    register_builtin_tools()
    tool_state.apply()
    try:
        await restart_mcp()
    except Exception as exc:  # noqa: BLE001 - MCP 挂了不能影响主服务
        print(f"[startup] MCP 启动失败: {exc}")
    yield
    for job in jobs.values():
        job.cancel()
    await mcp.stop_all()


app = FastAPI(title="旅小行 · 本地旅游攻略 Agent", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(config.WEB_DIR)), name="static")


# --------------------------------------------------------------------------
# 请求模型
# --------------------------------------------------------------------------
class NewTask(BaseModel):
    question: str = Field(min_length=2, max_length=500)


class MCPServerPayload(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    type: str | None = None
    command: list[str] | str | None = None
    args: list[str] | str | None = None
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    enabled: bool = True
    original_name: str | None = None


class MCPTestPayload(BaseModel):
    name: str | None = None
    type: str | None = None
    command: list[str] | str | None = None
    args: list[str] | str | None = None
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    tool: str | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)


class MCPCallPayload(BaseModel):
    server: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class ToolTestPayload(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)


class TogglePayload(BaseModel):
    enabled: bool


# --------------------------------------------------------------------------
# 任务
# --------------------------------------------------------------------------
@app.post("/api/tasks")
async def create_task(payload: NewTask):
    question = payload.question.strip()
    trace = Trace(question=question)
    trace.title = question[:40]
    trace.add("queue", "任务已创建", detail=question)
    # 先挂到 store，保证前端拿到 id 后立刻能 load / stream
    store.attach(trace, hub.emit)

    async def runner() -> None:
        await agent.run(question, emit=hub.emit, trace=trace)

    job = asyncio.create_task(runner())
    jobs[trace.task_id] = job
    job.add_done_callback(lambda _t: jobs.pop(trace.task_id, None))
    return {"id": trace.task_id, "title": trace.title, "status": "running"}


@app.get("/api/tasks")
async def list_tasks(limit: int = 40):
    return {"items": store.list(limit=limit)}


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    data = store.get(task_id)
    if data is None:
        raise HTTPException(404, "任务不存在")
    return data


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str):
    job = jobs.get(task_id)
    if job and not job.done():
        job.cancel()
    return {"deleted": store.delete(task_id)}


@app.get("/api/tasks/{task_id}/stream")
async def stream_task(task_id: str):
    queue = hub.subscribe(task_id)

    async def generator():
        try:
            trace = store.live.get(task_id)
            snapshot = store.get(task_id)
            if snapshot is None:
                yield _sse({"type": "error", "task_id": task_id, "message": "任务不存在"})
                return

            # 先回放已有步骤（避免刷新页面后轨迹丢失）
            yield _sse({"type": "task", "task_id": task_id, "title": snapshot.get("title"),
                        "status": snapshot.get("status")})
            for step in snapshot.get("steps", []):
                yield _sse({"type": "step", "task_id": task_id, "step": step,
                            "stats": snapshot.get("stats", {})})
            if snapshot.get("result"):
                yield _sse({"type": "result", "task_id": task_id, "result": snapshot["result"]})
            if snapshot.get("status") != "running":
                yield _sse({"type": "done", "task_id": task_id, "status": snapshot.get("status"),
                            "error": snapshot.get("error"), "stats": snapshot.get("stats", {})})
                return

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if event.get("type") == "done":
                    # 结束时把最终结果一起推给前端
                    final = store.get(task_id) or {}
                    if final.get("result"):
                        yield _sse({"type": "result", "task_id": task_id, "result": final["result"]})
                    yield _sse(event)
                    return
                yield _sse(event)
        finally:
            hub.unsubscribe(task_id, queue)

    return StreamingResponse(generator(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


# --------------------------------------------------------------------------
# 工具与运行时状态
# --------------------------------------------------------------------------
@app.get("/api/toolbox")
async def toolbox():
    health = await llm.health()
    tools = []
    for tool in registry.all():
        tools.append({
            "name": tool.name,
            "label": tool.display_name,
            "description": tool.description,
            "signature": tool.signature(),
            "source": tool.source,
            "server": tool.server,
            "enabled": tool.enabled,
            "params": tool.params,
        })
    return {
        "model": {**health, "name": llm.model, "temperature": config.LLM_TEMPERATURE},
        "tools": tools,
        "mcp": mcp.describe(),
        "cities": list(CITIES),
        "examples": EXAMPLES,
        "limits": {"max_steps": config.MAX_STEPS, "max_nudges": config.MAX_NUDGES},
    }


@app.post("/api/mcp/reload")
async def reload_mcp():
    servers = await restart_mcp()
    return {"servers": [s.describe() for s in servers],
            "tools": [t.name for t in registry.by_source("mcp")]}


# --------------------------------------------------------------------------
# MCP 管理：配置增删改 / 连接测试 / 工具查询与调用
# --------------------------------------------------------------------------
@app.get("/api/mcp/servers")
async def list_mcp_servers():
    try:
        configs = config_store.load()
    except MCPConfigError as exc:
        raise HTTPException(500, str(exc)) from None

    runtime = {s.name: s.describe() for s in mcp.servers}
    alias_by_real = {(server, real): alias
                     for alias, (server, real) in mcp.alias_map.items()}
    items = []
    for cfg in configs:
        live = runtime.get(cfg["name"], {})
        tools = []
        for info in live.get("tools", []):
            alias = alias_by_real.get((cfg["name"], info.get("name")))
            registered = registry.get(alias) if alias else None
            tools.append({
                **info,
                "alias": alias,
                "enabled": bool(cfg["enabled"] and registered and registered.enabled),
            })
        items.append({
            "name": cfg["name"],
            "type": cfg["type"],
            "command": cfg.get("command"),
            "cwd": cfg.get("cwd"),
            "url": cfg.get("url"),
            "headers": cfg.get("headers", {}),
            "env": cfg.get("env", {}),
            "enabled": cfg["enabled"],
            "status": live.get("status") if cfg["enabled"] else "disabled",
            "error": live.get("error"),
            "server_info": live.get("server_info", {}),
            "protocol_version": live.get("protocol_version"),
            "tool_count": len(tools),
            "tools": tools,
            "stderr_tail": live.get("stderr_tail", []),
        })
    return {"servers": items,
            "aliases": {k: list(v) for k, v in mcp.alias_map.items()}}


@app.post("/api/mcp/servers")
async def save_mcp_server(payload: MCPServerPayload):
    data = payload.model_dump()
    original_name = data.pop("original_name", None)
    try:
        config_store.upsert(data, original_name=original_name)
    except MCPConfigError as exc:
        raise HTTPException(400, str(exc)) from None

    await restart_mcp()
    live = mcp.server(data["name"])
    return {"saved": True, "server": live.describe() if live else None}


@app.delete("/api/mcp/servers/{name}")
async def delete_mcp_server(name: str):
    try:
        removed = config_store.remove(name)
    except MCPConfigError as exc:
        raise HTTPException(400, str(exc)) from None
    if not removed:
        raise HTTPException(404, f"没有名为「{name}」的 MCP 服务")
    await restart_mcp()
    return {"deleted": True}


@app.post("/api/mcp/servers/{name}/toggle")
async def toggle_mcp_server(name: str, payload: TogglePayload):
    try:
        item = config_store.set_enabled(name, payload.enabled)
    except MCPConfigError as exc:
        raise HTTPException(404, str(exc)) from None
    await restart_mcp()
    live = mcp.server(name)
    return {"enabled": item["enabled"], "server": live.describe() if live else None}


@app.post("/api/mcp/test")
async def test_mcp_server(payload: MCPTestPayload):
    """测试已保存的服务，或页面上尚未保存的临时配置（stdio / HTTP 均可）。"""
    raw = payload.model_dump(exclude_none=True)
    raw.pop("tool", None)
    raw.pop("tool_args", None)

    if any(raw.get(k) for k in ("command", "url")):
        try:
            cfg = config_store.normalize({
                **raw,
                "name": payload.name or "临时测试",
                "enabled": True,
            })
        except MCPConfigError as exc:
            raise HTTPException(400, str(exc)) from None
    elif payload.name:
        try:
            cfg = next((s for s in config_store.load() if s["name"] == payload.name), None)
        except MCPConfigError as exc:
            raise HTTPException(400, str(exc)) from None
        if cfg is None:
            raise HTTPException(404, f"没有名为「{payload.name}」的 MCP 服务")
    else:
        raise HTTPException(400, "请提供服务名、启动命令或 URL")

    server = MCPServer.from_config({**cfg, "enabled": True})
    try:
        await server.start()
        result: dict[str, Any] = {
            "ok": server.status == "ready",
            "name": cfg["name"],
            "type": server.transport,
            "status": server.status,
            "error": server.error,
            "server_info": server.server_info,
            "protocol_version": server.describe().get("protocol_version"),
            "tools": [t.to_dict() for t in server.tools],
            "stderr_tail": list(server.stderr_tail)[-8:],
        }
        if result["ok"] and payload.tool:
            try:
                result["call"] = await server.call_tool(payload.tool, payload.tool_args or {})
            except MCPError as exc:
                result["call_error"] = str(exc)
        return result
    finally:
        await server.close()


@app.post("/api/mcp/import")
async def import_mcp_config(payload: dict[str, Any]):
    """导入 Claude Desktop / Qwen Code 风格的 mcpServers 配置。"""
    try:
        imported = config_store.import_config(payload)
    except MCPConfigError as exc:
        raise HTTPException(400, str(exc)) from None

    await restart_mcp()
    return {
        "imported": imported,
        "servers": [s.describe() for s in mcp.servers],
    }


@app.post("/api/mcp/call")
async def call_mcp_tool(payload: MCPCallPayload):
    server = mcp.server(payload.server)
    if server is None or server.status != "ready":
        raise HTTPException(400, f"MCP 服务「{payload.server}」未就绪")
    if not any(t.name == payload.tool for t in server.tools):
        raise HTTPException(404, f"服务「{payload.server}」没有工具「{payload.tool}」")
    try:
        result = await server.call_tool(payload.tool, payload.args or {})
    except MCPError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "result": result}


# --------------------------------------------------------------------------
# 本地工具测试
# --------------------------------------------------------------------------
@app.post("/api/tools/{name}/toggle")
async def toggle_local_tool(name: str, payload: TogglePayload):
    """启用/停用单个工具（内置或 MCP 别名），状态持久化到 data/tool_states.json。"""
    if registry.get(name) is None:
        raise HTTPException(404, f"没有名为「{name}」的工具")
    enabled = tool_state.set_enabled(name, payload.enabled)
    return {"name": name, "enabled": enabled}


@app.post("/api/tools/{name}/test")
async def test_local_tool(name: str, payload: ToolTestPayload):
    tool = registry.get(name)
    if tool is None:
        raise HTTPException(404, f"没有名为「{name}」的工具")
    if tool.source != "builtin":
        raise HTTPException(400, "MCP 工具请使用 /api/mcp/call 调用")

    try:
        cleaned = registry.coerce_args(tool, payload.args or {})
        data = await asyncio.to_thread(tool.handler, **cleaned)
        return {"ok": True, "args": cleaned, "result": data}
    except ToolError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - 把执行异常原样返回给管理面板
        raise HTTPException(500, f"{type(exc).__name__}: {exc}") from None


@app.get("/api/health")
async def health():
    return {"ok": True, "model": await llm.health(), "mcp": mcp.describe()["servers"]}


# --------------------------------------------------------------------------
# 页面
# --------------------------------------------------------------------------
@app.get("/")
async def index():
    return FileResponse(config.WEB_DIR / "index.html")


@app.get("/favicon.ico")
async def favicon():
    return JSONResponse(status_code=204, content=None)
