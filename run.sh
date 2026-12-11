#!/usr/bin/env bash
# 一键启动：检查依赖 → 检查 Ollama 与模型 → 启动 Web 服务
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
HOST="${TRAVEL_HOST:-127.0.0.1}"
PORT="${TRAVEL_PORT:-7860}"
MODEL="${TRAVEL_MODEL:-qwen3:0.6b}"

echo "==> 检查 Python 依赖"
if ! "$PY" -c "import fastapi, uvicorn, httpx" >/dev/null 2>&1; then
  echo "    缺少依赖，正在安装 requirements.txt"
  "$PY" -m pip install -q -r requirements.txt
fi

echo "==> 检查 Ollama 服务"
if ! curl -s --noproxy '*' "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1; then
  if command -v ollama >/dev/null 2>&1; then
    echo "    Ollama 未运行，尝试后台启动 ollama serve"
    (ollama serve >/tmp/travel-agent-ollama.log 2>&1 &) || true
    sleep 3
  else
    echo "    未安装 Ollama，页面将回退到规则规划器（无模型也能跑通流程）"
  fi
fi

if command -v ollama >/dev/null 2>&1 && curl -s --noproxy '*' "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1; then
  # 用 ollama show 判断模型是否存在：grep -q 会提前退出，pipefail 下会被误判为失败
  if ! ollama show "$MODEL" >/dev/null 2>&1; then
    echo "==> 拉取模型 ${MODEL}（约 520MB，仅首次需要）"
    ollama pull "$MODEL" || echo "    模型拉取失败，请检查网络后手动执行 ollama pull ${MODEL}"
  fi
fi

URL="http://${HOST}:${PORT}"
echo "==> 启动服务：$URL"
( sleep 2; command -v open >/dev/null 2>&1 && open "$URL" >/dev/null 2>&1 || true ) &

exec "$PY" -m uvicorn backend.app:app --host "$HOST" --port "$PORT"
