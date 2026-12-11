"""解析模型的输出：把"不听话"的自由文本尽量还原成 {thought, action, args}。

即使开了结构化输出，仍然可能遇到：
- 外面包了 ```json 代码块；
- 参数里夹中文全角标点；
- action 写成 "get_weather(city='杭州')" 这种带括号的形式。
这里做一次"温和修复"，修复失败就把原文当成无效动作交回给主循环。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

FINISH_WORDS = {"finish", "done", "stop", "end", "complete", "完成", "结束", "收尾", "final", "final_answer"}


@dataclass
class Action:
    thought: str = ""
    action: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    repaired: bool = False

    @property
    def is_finish(self) -> bool:
        return self.action.lower() in FINISH_WORDS or self.action in FINISH_WORDS

    @property
    def answer(self) -> str:
        for key in ("answer", "final", "summary", "text", "reply"):
            value = self.args.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""


def _strip_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_json(text: str) -> str | None:
    """从字符串里截取第一个平衡的 {...}。"""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _soft_fix(blob: str) -> str:
    """修正常见的小模型输出问题。"""
    blob = blob.replace("：", ":")          # 全角冒号
    blob = blob.replace("，", ",")          # 全角逗号
    blob = blob.replace("“", '"').replace("”", '"')
    blob = re.sub(r",\s*([}\]])", r"\1", blob)  # 尾逗号
    return blob


def parse_action(text: str, known_tools: list[str]) -> Action:
    raw = text or ""
    cleaned = _strip_fences(raw)
    blob = _extract_json(cleaned) or cleaned

    obj: dict | None = None
    for candidate in (blob, _soft_fix(blob)):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                obj = parsed
                break
        except json.JSONDecodeError:
            continue

    if obj is None:
        # 退化处理：找出文本里出现的工具名，猜一个动作
        lowered = cleaned.lower()
        guess = next((t for t in known_tools if t in lowered), "")
        return Action(thought=cleaned[:200], action=guess, args={}, raw=raw)

    thought = str(obj.get("thought") or obj.get("reasoning") or "").strip()
    action_raw = obj.get("action", obj.get("tool", obj.get("name", "")))
    args = obj.get("args", obj.get("arguments", obj.get("parameters", {})))

    # action 有时是对象 {"name": "get_weather", "args": {...}}
    if isinstance(action_raw, dict):
        args = args or action_raw.get("args", action_raw.get("arguments", {}))
        action_raw = action_raw.get("name", action_raw.get("tool", ""))

    action = str(action_raw or "").strip()
    # 去掉 "get_weather(city=...)" 这类尾巴
    m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", action)
    if m:
        action = m.group(0)

    # 兼容 finish 语义
    if action.lower() in FINISH_WORDS:
        action = "finish"

    if action and action not in known_tools and action != "finish":
        # 模糊匹配：模型可能写 "weather" / "GET_WEATHER"
        lowered = action.lower()
        match = next((t for t in known_tools if t.lower() == lowered), None)
        if match is None:
            match = next((t for t in known_tools if lowered in t.lower() or t.lower() in lowered), None)
        action = match or action

    if not isinstance(args, dict):
        # 有时 args 直接就是答案字符串
        if isinstance(args, str) and action == "finish":
            args = {"answer": args}
        else:
            args = {}

    if action == "finish" and not any(isinstance(v, str) and v.strip() for v in args.values()):
        # 模型可能把总结写在 thought 里
        if thought:
            args = {"answer": thought}

    return Action(thought=thought, action=action, args=args, raw=raw, repaired=True)
