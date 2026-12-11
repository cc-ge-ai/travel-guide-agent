"""Agent 主循环：ReAct 风格的「思考 → 调工具 → 看结果」循环。

针对 0.6B 小模型的三个护栏（README 里有详细说明）：
1. 计划校验：只允许调用「清单里还没做的工具」，选错会被纠偏；
2. 参数校验：城市/日期不合法时把工具的报错原文回喂，让它改；
3. 降级规划器：模型连续跑偏或 Ollama 掉线时，用规则把剩余工具跑完，
   保证任务一定有完整、真实（来自工具）的产出，而不是一个空壳。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from .. import config
from ..llm import LLMError, OllamaClient
from ..mcp.client import MCPManager
from ..tools import registry as default_registry
from ..tools.registry import Tool, ToolError, ToolRegistry
from . import planner
from .parse_action_helpers import is_note_grounded
from .parsing import parse_action
from .prompts import ACTION_SCHEMA, build_summary_prompt, build_system_prompt, observation_text
from .request import RequestError, parse_request
from .trace import Trace, TraceStore


def _json(data: Any, limit: int = 1200) -> str:
    text = json.dumps(data, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


class TravelAgent:
    def __init__(
        self,
        llm: OllamaClient | None = None,
        mcp: MCPManager | None = None,
        registry: ToolRegistry | None = None,
        store: TraceStore | None = None,
    ) -> None:
        self.llm = llm or OllamaClient()
        self.mcp = mcp or MCPManager()
        self.registry = registry or default_registry
        self.store = store or TraceStore()

    # ---------------- 工具执行 ----------------
    async def _execute(self, tool: Tool, args: dict[str, Any], trace: Trace) -> dict:
        """统一入口：内置工具丢线程池执行，MCP 工具异步调用。"""
        started = time.perf_counter()
        if tool.source == "mcp":
            data = await self.mcp.call(tool.name, args)
            trace.bump("mcp_calls")
        else:
            data = await asyncio.to_thread(tool.handler, **args)
        trace.bump("tool_calls")
        return data

    def _trace_tool(self, trace: Trace, tool: Tool, args: dict, data: dict | None,
                    error: str | None, duration_ms: int) -> None:
        source = f"MCP · {tool.server}" if tool.source == "mcp" else "本地工具"
        trace.add(
            "tool_call",
            f"调用 {tool.name}",
            detail=_json(args, 400),
            data={"tool": tool.name, "args": args, "source": source, "label": tool.display_name},
        )
        if error:
            trace.add("tool_error", f"{tool.name} 执行失败", detail=error[:300],
                      data={"tool": tool.name, "error": error}, duration_ms=duration_ms)
            return
        trace.add(
            "tool_result",
            f"{tool.name} 返回结果",
            detail=observation_text(tool.name, data or {}),
            data=data,
            duration_ms=duration_ms,
        )

    # ---------------- 主流程 ----------------
    async def run(self, question: str, emit=None, trace: Trace | None = None) -> Trace:
        trace = trace or Trace(question=question)
        self.store.attach(trace, emit)
        trace.model = self.llm.model

        try:
            await self._run(question, trace)
        except Exception as exc:  # noqa: BLE001 - 任务失败也要留下完整轨迹
            message = f"{type(exc).__name__}: {exc}"
            trace.add("error", "任务异常终止", detail=message)
            # 失败也要给用户一个能看懂的结果，而不是空白会话
            trace.result = planner.compose_error_result(
                f"任务执行中出现问题：{message}。可以稍后重试，或换一种说法重新描述需求。"
            )
            trace.finish("error", message)
        finally:
            trace.save()
        return trace

    async def _run(self, question: str, trace: Trace) -> None:
        # 1) 解析需求
        try:
            req = parse_request(question)
        except RequestError as exc:
            message = str(exc)
            trace.add("error", "需求解析失败", detail=message)
            trace.result = planner.compose_error_result(message)
            trace.finish("error", message)
            return

        trace.title = req.title
        trace.add("parse", f"需求解析：{req.title}", detail="；".join(req.notes) or "槽位齐全",
                  data=req.to_dict())
        if emit := trace._emit:  # noqa: SLF001
            emit({"type": "task", "task_id": trace.task_id, "title": trace.title,
                  "status": "running", "request": req.to_dict()})
        trace.add("plan", "生成待办清单",
                  detail=" → ".join(t.tool for t in planner.build_tasks(req, self.registry)),
                  data=[{"tool": t.tool, "why": t.why} for t in planner.build_tasks(req, self.registry)])

        mcp_tools = self.registry.by_source("mcp", enabled_only=True)
        if mcp_tools:
            trace.add("mcp", "MCP 工具已就绪",
                      detail=f"{len(mcp_tools)} 个工具来自 MCP 服务 {', '.join(sorted({t.server or '' for t in mcp_tools}))}",
                      data=[t.signature() for t in mcp_tools])

        tasks = planner.build_tasks(req, self.registry)
        if not tasks:
            message = ("当前没有启用任何工具，暂时无法规划行程。"
                       "请先在「工具与 MCP」面板里开启至少一个工具，再重新发送需求。")
            trace.add("guard", "没有可用工具", detail=message)
            trace.result = planner.compose_error_result(message)
            trace.finish("error", message)
            return
        results: dict[str, dict] = {}
        nudges = 0
        last_nudge = ""

        # 2) 模型驱动的循环
        for turn in range(1, config.MAX_STEPS + 1):
            remaining = [t for t in tasks if not t.done]
            if not remaining:
                break

            completed_lines = [observation_text(t.tool, t.args["_result"])
                               for t in tasks if t.done and "_result" in t.args]
            todo = [
                {"tool": t.tool, "why": t.why,
                 "args": {k: v for k, v in t.args.items() if not k.startswith("_")}}
                for t in remaining
            ]
            system = build_system_prompt(req, self.registry, completed_lines, todo)
            if last_nudge:
                system += f"\n【注意】{last_nudge}\n"

            try:
                resp = await self.llm.chat(
                    [{"role": "system", "content": system},
                     {"role": "user", "content": req.question}],
                    schema=ACTION_SCHEMA,
                )
            except LLMError as exc:
                trace.add("error", "本地模型调用失败，转为规则规划器", detail=str(exc))
                break

            trace.bump("llm_calls")
            trace.stats["prompt_tokens"] += resp.prompt_tokens
            trace.stats["completion_tokens"] += resp.completion_tokens
            trace.add("llm_call", f"第 {turn} 轮：模型决策",
                      detail=f"{resp.completion_tokens} tokens · {resp.latency_ms}ms",
                      data={"content": resp.content, "prompt_tokens": resp.prompt_tokens,
                            "completion_tokens": resp.completion_tokens, "system_prompt": system},
                      duration_ms=resp.latency_ms)

            action = parse_action(resp.content, self.registry.available_names())
            trace.add("decision", f"决策：{action.action or '（未识别）'}",
                      detail=action.thought or "（无思考）",
                      data={"action": action.action, "args": action.args,
                            "repaired": action.repaired})

            # —— 时机不对的 finish ——
            if action.is_finish:
                if remaining:
                    nudges += 1
                    trace.bump("nudges")
                    last_nudge = ("还没完成：" + "、".join(t.tool for t in remaining)
                                  + "。请继续调用工具，全部完成再 finish。")
                else:
                    break
            else:
                tool = self.registry.get(action.action)
                if tool is None:
                    nudges += 1
                    trace.bump("nudges")
                    last_nudge = (f"没有工具「{action.action}」。只能从这些工具里选："
                                  f"{'、'.join(t.tool for t in remaining)}")
                else:
                    target = next((t for t in remaining if t.tool == tool.name), None)
                    if target is None:
                        nudges += 1
                        trace.bump("nudges")
                        done_tool = any(t.tool == tool.name and t.done for t in tasks)
                        last_nudge = (f"{tool.name} 已经查过了，不要重复调用。"
                                      if done_tool else f"现在不需要 {tool.name}，请继续完成清单。")
                    else:
                        # 目的地校验：模型经常把"出发城市"填进 city 参数
                        mismatch = self._arg_mismatch(target, action.args, req)
                        if mismatch:
                            nudges += 1
                            trace.bump("nudges")
                            last_nudge = mismatch
                        else:
                            executed = await self._try_execute(tool, action.args, trace, target, req)
                            if executed is not None:
                                data, args_used = executed
                                results[tool.name] = data
                                planner.mark_done(tasks, tool.name, data)
                                planner.refresh_dependent_args(tasks, req)
                                last_nudge = ""
                            else:
                                nudges += 1
                                trace.bump("nudges")
                                last_nudge = f"{tool.name} 参数有误，请按建议参数重新调用。"

            if nudges > config.MAX_NUDGES:
                trace.add("guard", "模型连续跑偏，切换到规则规划器",
                          detail=f"连续 {nudges} 次无效动作")
                break

        # 3) 降级规划器：补齐剩余工具
        remaining = [t for t in tasks if not t.done]
        if remaining:
            trace.add("planner", "规则规划器补齐剩余信息",
                      detail=" → ".join(t.tool for t in remaining))
            for task in remaining:
                tool = self.registry.get(task.tool)
                if tool is None:
                    continue
                planner.refresh_dependent_args(tasks, req)
                args = {k: v for k, v in task.args.items() if not k.startswith("_")}
                try:
                    cleaned = self.registry.coerce_args(tool, args)
                    started = time.perf_counter()
                    data = await self._execute(tool, cleaned, trace)
                    duration = int((time.perf_counter() - started) * 1000)
                    self._trace_tool(trace, tool, cleaned, data, None, duration)
                    results[tool.name] = data
                    planner.mark_done(tasks, tool.name, data)
                    planner.refresh_dependent_args(tasks, req)
                except Exception as exc:  # noqa: BLE001
                    self._trace_tool(trace, tool, args, None, f"{type(exc).__name__}: {exc}", 0)

        # 4) 摘要由模板生成（数字全部来自工具），模型只写不带数字的补充建议
        base_summary = planner.build_summary(req, results)
        note = ""
        note_source = "none"
        if results:
            try:
                resp = await self.llm.chat(build_summary_prompt(req, results), schema=ACTION_SCHEMA)
                trace.bump("llm_calls")
                trace.stats["prompt_tokens"] += resp.prompt_tokens
                trace.stats["completion_tokens"] += resp.completion_tokens
                candidate = parse_action(resp.content, ["finish"]).answer
                ok = is_note_grounded(candidate)
                trace.add("summary", "生成补充建议",
                          detail=("采用模型补充建议" if ok else "补充建议含数字或格式不合格，已丢弃"),
                          data={"content": resp.content, "accepted": ok},
                          duration_ms=resp.latency_ms)
                if ok:
                    note = candidate.strip()
                    note_source = "model"
            except LLMError as exc:
                trace.add("error", "补充建议生成失败", detail=str(exc))

        result = planner.compose_result(req, results, note, note_source)
        trace.result = result
        trace.add("compose", "组装行程卡片",
                  detail=f"{len(result['sections'])} 个板块 · 摘要：模板 · 补充建议：{note_source}",
                  data={"types": [s["type"] for s in result["sections"]],
                        "highlights": result["highlights"]})
        trace.add("final", "任务完成", detail=base_summary + (f"\n\n补充建议：{note}" if note else ""))
        trace.finish("done")

    # ---------------- 参数校验 ----------------
    @staticmethod
    def _arg_mismatch(task: planner.Task, args: dict, req) -> str | None:
        expected_city = task.args.get("city")
        if expected_city and args.get("city"):
            from ..tools.data import normalize_city
            got = normalize_city(args.get("city"))
            if got and got != expected_city:
                return f"本次目的地是{expected_city}，city 参数应为「{expected_city}」，请重新调用。"
        if task.tool == "search_trains":
            if args.get("from_city") and args.get("to_city"):
                from ..tools.data import normalize_city
                a, b = normalize_city(args["from_city"]), normalize_city(args["to_city"])
                if a and b and (a != req.from_city or b != req.to_city):
                    return (f"本次路线是{req.from_city}→{req.to_city}，"
                            f"请把 from_city/to_city 改成这两个城市。")
        return None

    async def _try_execute(self, tool: Tool, raw_args: dict, trace: Trace,
                           task: planner.Task, req) -> tuple[dict, dict] | None:
        """带重试的工具调用：参数错误时把工具的提示写进轨迹，由模型下一轮修正。"""
        try:
            cleaned = self.registry.coerce_args(tool, raw_args)
        except ToolError as exc:
            trace.add("tool_error", f"{tool.name} 参数校验未通过", detail=str(exc),
                      data={"tool": tool.name, "args": raw_args, "error": str(exc)})
            return None

        started = time.perf_counter()
        try:
            data = await self._execute(tool, cleaned, trace)
            duration = int((time.perf_counter() - started) * 1000)
            self._trace_tool(trace, tool, cleaned, data, None, duration)
            return data, cleaned
        except ToolError as exc:
            duration = int((time.perf_counter() - started) * 1000)
            self._trace_tool(trace, tool, cleaned, None, str(exc), duration)
            return None
        except Exception as exc:  # noqa: BLE001
            duration = int((time.perf_counter() - started) * 1000)
            self._trace_tool(trace, tool, cleaned, None, f"{type(exc).__name__}: {exc}", duration)
            return None
