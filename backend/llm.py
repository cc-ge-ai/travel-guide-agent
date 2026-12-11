"""Ollama 客户端：调用本地 qwen3 模型，支持 JSON Schema 结构化输出。

用 Ollama 的 `format` 参数把输出约束成 JSON，这对 0.6B 这种小模型非常关键——
否则它会自由发挥、夹带解释文字，解析器再健壮也会失败。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import config


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class OllamaClient:
    def __init__(self, base_url: str = config.OLLAMA_BASE_URL, model: str = config.MODEL_NAME) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            trust_env=config.HTTP_TRUST_ENV,  # 本机服务不走系统代理
        )

    async def health(self) -> dict[str, Any]:
        """检查 Ollama 是否在线、模型是否已下载。"""
        try:
            async with self._client(5) as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "model": self.model,
                "models": [],
                "error": f"无法连接 Ollama（{self.base_url}）：{exc}",
                "hint": "请先执行 `ollama serve`，并确认已 `ollama pull qwen3:0.6b`",
            }

        has_model = any(m == self.model or m.split(":")[0] == self.model.split(":")[0] for m in models)
        return {
            "ok": has_model,
            "model": self.model,
            "models": models,
            "error": None if has_model else f"本地未找到模型 {self.model}",
            "hint": None if has_model else f"执行 `ollama pull {self.model}` 下载模型",
        }

    async def chat(
        self,
        messages: list[dict[str, str]],
        schema: dict | None = None,
        temperature: float | None = None,
        num_predict: int | None = None,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,  # qwen3 的思考模式对 0.6B 只会拖慢速度
            "options": {
                "temperature": config.LLM_TEMPERATURE if temperature is None else temperature,
                "num_predict": num_predict or config.LLM_NUM_PREDICT,
            },
        }
        if schema:
            body["format"] = schema

        started = time.perf_counter()
        try:
            async with self._client(config.LLM_TIMEOUT) as client:
                resp = await client.post("/api/chat", json=body)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"模型返回错误 {exc.response.status_code}: {exc.response.text[:200]}") from None
        except httpx.HTTPError as exc:
            raise LLMError(f"调用本地模型失败：{exc}") from None

        latency_ms = int((time.perf_counter() - started) * 1000)
        message = data.get("message", {})
        return LLMResponse(
            content=message.get("content", "") or "",
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            latency_ms=latency_ms,
            model=data.get("model", self.model),
            raw={
                "done_reason": data.get("done_reason"),
                "total_duration_ms": int((data.get("total_duration") or 0) / 1e6),
            },
        )
