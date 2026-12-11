"""全局配置：模型、端口、路径、Agent 运行参数。

所有可调项集中在这里，方便替换本地模型或调整循环预算。
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
TASK_DIR = DATA_DIR / "tasks"
WEB_DIR = BASE_DIR / "web"
MCP_CONFIG = BASE_DIR / "mcp_servers.json"
TOOL_STATE = DATA_DIR / "tool_states.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
TASK_DIR.mkdir(parents=True, exist_ok=True)

# ---- 本地大模型（Ollama 服务） ----
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
MODEL_NAME = os.environ.get("TRAVEL_MODEL", "qwen3:0.6b")
LLM_TEMPERATURE = float(os.environ.get("TRAVEL_TEMPERATURE", "0.2"))
LLM_TIMEOUT = float(os.environ.get("TRAVEL_LLM_TIMEOUT", "120"))
LLM_NUM_PREDICT = int(os.environ.get("TRAVEL_MAX_TOKENS", "512"))

# ---- Agent 循环预算 ----
MAX_STEPS = int(os.environ.get("TRAVEL_MAX_STEPS", "10"))
MAX_NUDGES = 3          # 模型选错/过早结束时的纠偏次数
MAX_TOOL_RETRIES = 2    # 同一工具参数错误的重试次数

# ---- HTTP 服务 ----
HOST = os.environ.get("TRAVEL_HOST", "127.0.0.1")
PORT = int(os.environ.get("TRAVEL_PORT", "7860"))

# 让 httpx 忽略系统代理（本机 11434 不需要走代理，也避免代理变量写错导致请求失败）
HTTP_TRUST_ENV = False
