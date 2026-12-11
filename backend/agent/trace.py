"""轨迹（Trace）：记录 Agent 每一步在干什么，落盘成 JSON，供 Web 时间线展示。

一条任务 = 一个 Trace；Trace 里是一串 Step。
Step 设计成"人类可读 + 机器可查"：既有给人看的 title/summary，
也有完整的 data（工具入参出参、模型原始输出），方便排错。
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .. import config

EmitFn = Callable[[dict], None] | None


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass
class Trace:
    question: str
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str = "未命名任务"
    model: str = config.MODEL_NAME
    status: str = "running"          # running / done / error
    created_at: str = field(default_factory=_now_iso)
    finished_at: str | None = None
    steps: list[dict] = field(default_factory=list)
    result: dict | None = None
    error: str | None = None
    stats: dict[str, Any] = field(default_factory=lambda: {
        "llm_calls": 0, "tool_calls": 0, "mcp_calls": 0,
        "prompt_tokens": 0, "completion_tokens": 0, "nudges": 0,
    })
    _t0: float = field(default_factory=time.perf_counter)
    _emit: EmitFn = None

    # ---------------- 事件记录 ----------------
    def add(self, kind: str, title: str, *, detail: Any = None, data: Any = None,
            duration_ms: int | None = None) -> dict:
        step = {
            "index": len(self.steps) + 1,
            "kind": kind,
            "title": title,
            "detail": detail,
            "data": data,
            "duration_ms": duration_ms,
            "ts": _now_iso(),
            "t_ms": int((time.perf_counter() - self._t0) * 1000),
        }
        self.steps.append(step)
        if self._emit:
            try:
                self._emit({"type": "step", "task_id": self.task_id, "step": step,
                            "stats": self.stats})
            except Exception:  # noqa: BLE001 - 推送失败不能影响 Agent
                pass
        return step

    def bump(self, key: str, amount: int = 1) -> None:
        self.stats[key] = int(self.stats.get(key, 0)) + amount

    def finish(self, status: str = "done", error: str | None = None) -> None:
        self.status = status
        self.error = error
        self.finished_at = _now_iso()
        self.stats["duration_ms"] = int((time.perf_counter() - self._t0) * 1000)
        if self._emit:
            try:
                self._emit({"type": "done", "task_id": self.task_id, "status": status,
                            "error": error, "stats": self.stats})
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 序列化 ----------------
    def to_dict(self, with_steps: bool = True) -> dict:
        payload = {
            "id": self.task_id,
            "title": self.title,
            "question": self.question,
            "model": self.model,
            "status": self.status,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "stats": self.stats,
            "result": self.result,
            "step_count": len(self.steps),
        }
        if with_steps:
            payload["steps"] = self.steps
        return payload

    def summary(self) -> dict:
        return self.to_dict(with_steps=False)

    def save(self) -> None:
        path = config.TASK_DIR / f"{self.task_id}.json"
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


class TraceStore:
    """简单的文件型任务存储（data/tasks/*.json）。"""

    def __init__(self, directory: Path | None = None) -> None:
        self.dir = directory or config.TASK_DIR
        self.live: dict[str, Trace] = {}

    def attach(self, trace: Trace, emit: EmitFn = None) -> Trace:
        trace._emit = emit  # noqa: SLF001
        self.live[trace.task_id] = trace
        return trace

    def save(self, trace: Trace) -> None:
        trace.save()

    def get(self, task_id: str) -> dict | None:
        if task_id in self.live:
            return self.live[task_id].to_dict()
        path = self.dir / f"{task_id}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None

    def list(self, limit: int = 40) -> list[dict]:
        items: dict[str, dict] = {}
        for path in self.dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            items[data.get("id", path.stem)] = {
                "id": data.get("id", path.stem),
                "title": data.get("title"),
                "question": data.get("question"),
                "status": data.get("status"),
                "created_at": data.get("created_at"),
                "finished_at": data.get("finished_at"),
                "step_count": data.get("step_count", len(data.get("steps", []))),
                "stats": data.get("stats", {}),
                "error": data.get("error"),
            }
        # 内存中的任务可能比磁盘新（还没落盘）
        for tid, trace in self.live.items():
            items[tid] = trace.summary()
        return sorted(items.values(), key=lambda x: x.get("created_at") or "", reverse=True)[:limit]

    def delete(self, task_id: str) -> bool:
        self.live.pop(task_id, None)
        path = self.dir / f"{task_id}.json"
        if path.exists():
            path.unlink()
            return True
        return False
