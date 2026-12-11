# 旅小行 · 用一个小项目学 Agent

> 一句话描述需求 → 模型自己查天气、查车次、挑景点、排路线、算预算 → 行程卡片 + 全链路轨迹。

**这个仓库的重点不是“旅游”，而是把 Agent 拆开给你看**：工具怎么定义、模型怎么选工具、ReAct 循环怎么写、小模型跑偏怎么办、MCP 怎么接。后端约 4700 行 Python，不依赖 LangChain 之类的框架，每一层都能直接读懂。

![旅小行运行界面](docs/screenshot.png)

上图来自一次真实运行：中间是按工具返回值生成的行程卡片，右侧是模型每一步的决策、工具入参与返回，左侧是历史任务。

## 为什么适合拿来学 Agent

| | |
| --- | --- |
| **小** | 后端约 4700 行 Python，结构扁平，没有框架魔法 |
| **完整** | 需求解析 → 任务计划 → 多轮工具调用 → 失败兜底 → 结果组装 → Web 展示 |
| **看得见** | 每次模型调用、工具调用、纠偏都通过 SSE 实时推送到页面轨迹，不是黑盒 |
| **可动手** | 加一个工具只需写一个函数 + 一条注册；关掉工具立刻能观察模型行为变化 |
| **真模型** | 默认跑本地 Ollama `qwen3:0.6b`，故意用很小的模型，把“模型不靠谱时 Agent 怎么办”摆到台面上 |

## 三个概念，三处代码

| 概念 | 一句话 | 在这个项目里 |
| --- | --- | --- |
| **Tool**（模型工具） | 把函数包装成“名字 + 参数 Schema + 说明”，让模型输出“调哪个、传什么” | `backend/tools/registry.py`、`backend/tools/__init__.py` |
| **ReAct** | Thought → Action → Observation：想一步、做一步、看结果再想 | `backend/agent/agent.py` 的 `_run()` |
| **Agent** | 模型 + 工具 + 循环 + 计划 + 护栏 + 结果组装，能独立完成多步任务 | `backend/` 整个目录 |

### 1. Tool：模型眼里的工具是一张“说明书”

注册一个工具，本质上就是填一张这样的说明书（`backend/tools/__init__.py`）：

```python
Tool(
    name="get_weather",
    description="查询某个城市某一天的天气、气温和出行建议",
    params={
        "city": {"type": "string", "required": True, "desc": "城市名，如 杭州"},
        "date": {"type": "string", "required": False, "desc": "日期 YYYY-MM-DD"},
    },
    handler=get_weather,
)
```

`signature()` 会把它压成一行 `get_weather(city:str, date:str?) 查询某个城市……` 塞进 Prompt。模型因此知道：有哪些工具、每个工具要什么参数、能干什么。

本地工具和 MCP 工具注册进**同一个** `ToolRegistry`（`backend/tools/registry.py`），所以模型面前只有一张统一的能力清单。`enabled=False` 的工具根本不会进入 Prompt、候选动作和规划清单——相当于“不给模型加载”。

> 这和 OpenAI / Anthropic 的 function calling 是同一件事，只是这里没有 SDK：直接把工具描述写进 Prompt，再用 Ollama 的 `format` 参数强制模型按 JSON Schema 输出，原理一眼可见。

### 2. ReAct：一轮循环只做四件事

主循环在 `agent.py` 的 `_run()` 里，每一轮：

```
1. 组装 Prompt：可用工具 + 已完成结果的压缩摘要 + 还没做的事（附带建议参数）
2. 调模型：要求输出 {"thought": "...", "action": "工具名或 finish", "args": {...}}
3. 执行动作：校验工具名与参数 → 调用本地函数或 MCP 工具 → 结果写入轨迹
4. 回填观察：把结果压成一行文字喂回下一轮
   同时把结果回填给依赖它的待办（车票价格 → 预算、景点列表 → 路线、天气 → 行李）
```

三个容易被忽略的细节：

- **结构化输出**：`ACTION_SCHEMA`（`agent/prompts.py`）配合 Ollama 的 `format` 参数，0.6B 模型也不能自由发挥夹带解释文字。
- **观察要压缩**：`prompts.observation_text()` 只保留模型判断下一步所需的最小信息，完整数据留给最终卡片，避免 Prompt 越滚越长。
- **工具之间要串起来**：`planner.refresh_dependent_args()` 把前一个工具的结果填进后一个工具的参数，这就是“多步任务”的串联方式。

### 3. Agent：循环之外还得有这些

只有 ReAct 循环还不够，一个能用的 Agent 还需要：

- **需求解析**（`agent/request.py`）：把“本周末从南京到苏州一日游，两个人，喜欢古镇”拆成出发地、目的地、日期、天数、人数、偏好，缺失项补默认值。
- **任务计划**（`agent/planner.py` 的 `build_tasks`）：按依赖顺序生成待办清单（天气 → 车票 → 景点 → 路线 → 美食/贴士/行李 → 预算）。它既写进 Prompt 指导模型，也在模型跑偏时兜底。
- **三层护栏**：
  1. 计划校验：提前 `finish` 会被提醒继续，重复调用已完成的工具会被拒绝；
  2. 参数纠偏：城市/日期不合法时，把工具报错原文回喂给模型让它改；
  3. 降级规划器：连续 3 次无效动作或模型掉线，按清单顺序用规则把剩余工具跑完。
- **结果组装**（`planner.compose_result`）：把工具返回值拼成天气、交通、景点、路线、美食、贴士、预算卡片。摘要里的数字全部来自工具；模型只写一段**不含数字**的补充建议（`parse_action_helpers.is_note_grounded` 校验），避免小模型编造票价和车次。
- **轨迹**（`agent/trace.py`）：每一步落盘并经 SSE 推送，支持时间线 / 原始 JSON 查看和导出。

## 全链路

```mermaid
flowchart LR
    Q[用户一句话] --> R[解析需求<br/>request.py]
    R --> P[生成待办清单<br/>planner.build_tasks]
    P --> L{ReAct 循环<br/>agent._run}

    L -->|thought / action / args| M[Ollama<br/>qwen3:0.6b]
    M --> L
    L -->|action| T[ToolRegistry]
    T --> B[本地 Python 工具]
    T --> C[MCP 客户端]
    C --> S1[stdio MCP 服务]
    C --> S2[HTTP MCP 服务]
    B --> O[观察结果压缩]
    S1 --> O
    S2 --> O
    O --> L

    L -->|完成 / 超出步数| G[规则规划器兜底]
    L --> F[组装行程卡片]
    G --> F
    F --> W[Web 页面 + SSE 轨迹]
```

纯文本版：

```
用户一句话
  → 解析需求（城市 / 日期 / 天数 / 人数 / 偏好）
  → 生成待办清单
  → ReAct 循环（模型决策 → 调工具 → 看结果 → 再决策）
  → 规则规划器兜底
  → 组装行程卡片 + 全链路轨迹
```

## 快速开始

前置条件：Python 3.10+、已安装 [Ollama](https://ollama.com/)。

```bash
# 1. 启动 Ollama 并准备模型（首次约 520MB）
ollama serve
ollama pull qwen3:0.6b

# 2. 安装依赖
python3 -m pip install -r requirements.txt

# 3. 一键启动（自动检查依赖 / Ollama / 模型，并打开浏览器）
./run.sh
```

打开 <http://127.0.0.1:7860>，输入例如：

> 本周末从南京到苏州一日游，两个人，喜欢古镇和园林

也可以手动启动：

```bash
python3 -m uvicorn backend.app:app --host 127.0.0.1 --port 7860
```

**没有装 Ollama 也能跑。** 模型调用失败会被捕获，Agent 自动降级到规则规划器，页面照常输出完整行程，只是没有“模型决策”这一环——这本身也是一个值得观察的对照实验。

## 建议的阅读顺序

按这个顺序读，概念不会打架：

1. `backend/tools/__init__.py` — 看 5 个工具怎么声明；
2. `backend/tools/registry.py` — 看 `Tool` 结构、参数校验、模型能看到哪些工具；
3. `backend/agent/prompts.py` — 看 `ACTION_SCHEMA` 和系统 Prompt 怎么把工具讲给模型；
4. `backend/llm.py` — 看 `format=schema` 如何强约束模型输出；
5. `backend/agent/agent.py` — 从 `_run()` 读主循环，对照上面“一轮四件事”；
6. `backend/agent/planner.py` — 看待办依赖怎么回填、结果怎么组装；
7. `backend/mcp/client.py` + `server_travel.py` — 看 MCP 工具如何变成和本地工具一样的存在；
8. `backend/app.py` — 看 Agent 如何被 HTTP / SSE 包成 Web 服务。

## 三个动手实验

**实验 1：加一个工具（约 30 行）**

在 `backend/tools/` 写一个 `search_hotels(city, nights, travelers)` 函数，在 `tools/__init__.py` 里 `register`，再在 `planner.build_tasks` 加一条待办。重启后打开「工具与 MCP」面板就能看到它，模型也会开始在决策里调用它。做完这个实验，你就掌握了 Tool 的完整生命周期。

**实验 2：让 ReAct 多走一步**

现在每轮只执行一个动作、观察一次。试着加入“连续调用两次工具”或“失败后先自省再重试”，观察轨迹里的 `decision` / `tool_result` 如何变化。这是理解 ReAct 与普通问答区别最快的方式。

**实验 3：把本地工具换成 MCP**

`backend/mcp/server_travel.py` 已经用 stdio MCP 暴露了美食、贴士、行李三个工具。照着它写一个新服务，在 `mcp_servers.json` 注册，就能验证：工具来自本机还是远端，对 Agent 没有区别。

## 一次任务的完整过程

1. **解析需求**（`request.py`）：抽取出发地、目的地、日期、天数、人数、偏好。缺失项用默认值补齐（如“本周末 / 下周末”、默认 2 人）；把 `12月20日` 这类日期和 `3天` 这类天数区分开。
2. **生成计划**（`planner.build_tasks`）：按依赖顺序列出待办，例如先天气 → 车票 → 景点 → 路线 → 美食/贴士/行李 → 预算。计划同时写进 Prompt，也作为模型跑偏时的兜底顺序。
3. **ReAct 循环**（`agent.py`）：每轮把「已完成结果的压缩摘要 + 还需要做什么 + 建议参数」发给模型，要求输出 `{"thought","action","args"}`。
4. **执行与回填**：本地工具在线程池执行，MCP 工具异步调用；结果既写入轨迹，也用于补齐后续参数。
5. **收尾**：模板摘要逐项拼接工具返回值；模型只写一段**不含数字**的补充建议，含数字/金额/车次则整段丢弃。
6. **组装与展示**：`compose_result` 生成概览、天气、交通、景点、路线、美食、贴士、预算 8 类卡片；轨迹通过 SSE 实时推送并可持久化。

## 能力速览

- **对话式 Web 页面**：左侧历史任务、中间行程卡片、右侧任务轨迹，纯原生 HTML/CSS/JS，无需前端构建。
- **11 个工具**：5 个本地 Python 工具 + 6 个通过 MCP 协议接入的工具。
- **工具单项启停**：每个工具独立开关，停用后不进入 Prompt、候选动作和规划清单；状态持久化在 `data/tool_states.json`。
- **标准 MCP 配置**：兼容 Claude Desktop / Qwen Code 的 `mcpServers` 写法，支持 `stdio` 与 `streamablehttp`；页面可导入、增删改、测试连接、查看工具 Schema 并直接调用。
- **报错不中断**：城市不认识、没有可用工具、模型或 MCP 异常，都会返回一张说明卡片并保留完整轨迹，页面不会白屏或卡死。
- **内置数据可复现**：气候、铁路时刻、景点、美食、预算全部内置；用 `(城市, 日期)` 做种子确定性生成，同一天查询两次结果完全一致。
- **真实天气可选**：接入 Open-Meteo MCP 后可以拿到真实天气，并映射到同一张天气卡片，无需改代码。
- **可替换模型**：改一个环境变量即可换成同机其他 Ollama 模型。

### 工具清单

| 工具 | 来源 | 参数 | 作用 |
| --- | --- | --- | --- |
| `get_weather` | 本地 | `city, date` | 天气、温度、降水概率、风力、AQI、出行建议、未来三天 |
| `search_trains` | 本地 | `from_city, to_city, date` | 高铁/卧铺/航班班次、时刻、耗时、票价、余票 |
| `search_attractions` | 本地 | `city, prefer, limit` | 按偏好与评分返回景点、门票、建议游玩时长 |
| `plan_route` | 本地 | `city, spots, days` | 容量裁剪、最近邻排序、分天、通勤耗时 |
| `estimate_budget` | 本地 | `city, days, travelers, transport_price, ticket_total` | 交通/住宿/餐饮/市内交通/门票分项与人均 |
| `food_recommend` | MCP · travel-extra | `city, people` | 当地美食与参考人均 |
| `travel_tips` | MCP · travel-extra | `city, month, weather` | 季节、预约、天气相关贴士 |
| `packing_list` | MCP · travel-extra | `city, days, rain, cold` | 分天行李清单 |
| `geocode_city` | MCP · open-meteo | `city, count` | 城市名转经纬度（真实数据） |
| `weather_now` | MCP · open-meteo | `city` | 当前温度、体感、湿度、风力 |
| `weather_forecast` | MCP · open-meteo | `city, days` | 未来 1~16 天预报 |

## MCP 集成

支持两种传输，配置都写在 `mcp_servers.json`：

| 类型 | 通信方式 | 关键字段 |
| --- | --- | --- |
| `stdio` | 本地子进程，stdin/stdout 换行分隔的 JSON-RPC 2.0，协议 `2024-11-05` | `command`、`args`、`cwd`、`env` |
| `streamablehttp` | JSON-RPC over HTTP POST，响应可为 `application/json` 或 `text/event-stream`，协议 `2025-03-26` | `url`、`headers` |

HTTP 传输会自动维护 `Mcp-Session-Id` 与 `MCP-Protocol-Version`，`tools/list` 支持 `nextCursor` 分页。两种传输都走同一套 `initialize → notifications/initialized → tools/list → tools/call` 流程。

仓库里的 `mcp_servers.json` 已预置三个示例：

- `travel-extra`（stdio）：美食、贴士、行李；
- `weather-openmeteo`（stdio）：Open-Meteo 真实天气，无需 API Key，但调用工具时需要联网；
- `mcd-mcp`（streamablehttp）：麦当劳 MCP 示例，默认停用，需要把 `YOUR_MCP_TOKEN` 换成真实 Token。

也支持直接粘贴标准 `mcpServers` 配置导入：

```json
{
  "mcpServers": {
    "weather-openmeteo": {
      "command": "python3",
      "args": ["-m", "backend.mcp.server_weather"],
      "env": {"DEMO": "1"}
    },
    "mcd-mcp": {
      "type": "streamablehttp",
      "url": "https://mcp.mcd.cn",
      "headers": {"Authorization": "Bearer YOUR_MCP_TOKEN"}
    }
  }
}
```

所有字符串字段支持 `${ENV_VAR}` 环境变量展开，便于把 Token 放在环境变量里。页面上「工具与 MCP → MCP 服务」可以完成导入、编辑、启停、连接测试、查看工具参数和直接调用；配置写入采用临时文件 + 原子替换，保存失败不会破坏原文件。

## 目录结构

```
.
├── backend/
│   ├── app.py                  FastAPI 入口、任务 API、SSE 事件流、静态页面
│   ├── config.py               模型 / 端口 / 循环预算等集中配置
│   ├── llm.py                  Ollama /api/chat 客户端（JSON Schema、健康检查）
│   ├── agent/
│   │   ├── request.py          自然语言 → 结构化需求
│   │   ├── planner.py          待办清单、参数依赖补全、模板摘要、卡片组装
│   │   ├── prompts.py          系统 Prompt、观察压缩、补充建议 Prompt
│   │   ├── parsing.py          模型 JSON 输出解析与容错
│   │   ├── parse_action_helpers.py  补充建议的“无数字”校验
│   │   ├── agent.py            ReAct 主循环与三层护栏
│   │   └── trace.py            轨迹模型、事件推送、JSON 持久化
│   ├── tools/
│   │   ├── data.py             城市 / 气候 / 景点 / 铁路 / 美食的硬编码数据
│   │   ├── registry.py         工具注册表、参数校验、启停状态
│   │   ├── state_store.py      工具启停状态的持久化（data/tool_states.json）
│   │   ├── weather.py          天气判断
│   │   ├── trains.py           车票 / 航班查询
│   │   ├── attractions.py      景点推荐
│   │   ├── route.py            路线规划（容量裁剪 + 最近邻 + 分天）
│   │   └── budget.py           预算估算
│   └── mcp/
│       ├── client.py           手写 MCP 客户端（stdio + streamablehttp）
│       ├── server_travel.py    本地 MCP 服务：美食 / 贴士 / 行李清单
│       ├── server_weather.py   Open-Meteo 天气 MCP 服务
│       ├── config_store.py     标准 mcpServers 解析、校验与原子保存
│       └── registration.py     把 MCP 工具注册进 Agent
├── web/                        index.html / styles.css / app.js
├── docs/screenshot.png         README 用的运行截图
├── mcp_servers.json            MCP 服务清单
├── run.sh                      一键启动脚本
├── requirements.txt
└── tests/smoke_test.py         离线冒烟测试
```

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/tasks` | 创建任务，body `{"question": "..."}` |
| `GET` | `/api/tasks` | 最近任务列表 |
| `GET` | `/api/tasks/{id}` | 任务详情（含完整轨迹与结果） |
| `DELETE` | `/api/tasks/{id}` | 删除任务记录 |
| `GET` | `/api/tasks/{id}/stream` | SSE 实时事件流 |
| `GET` | `/api/toolbox` | 工具、MCP 服务、城市与示例 |
| `GET` | `/api/health` | Ollama 与 MCP 健康状态 |

工具与 MCP 管理接口：`/api/mcp/servers`（增删改查）、`/api/mcp/{test,import,call,reload}`、`/api/mcp/servers/{name}/toggle`、`/api/tools/{name}/{toggle,test}`。

## 常用配置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TRAVEL_MODEL` | `qwen3:0.6b` | Ollama 模型名 |
| `TRAVEL_TEMPERATURE` | `0.2` | 采样温度 |
| `TRAVEL_MAX_STEPS` | `10` | 单任务最多模型决策轮数 |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama 地址 |
| `TRAVEL_HOST` / `TRAVEL_PORT` | `127.0.0.1` / `7860` | Web 服务监听地址 |

更多配置在 `backend/config.py`，循环预算（`MAX_STEPS`）、纠偏次数（`MAX_NUDGES`）、模型超时等都集中在这里。

## 测试

```bash
python3 tests/smoke_test.py
```

离线冒烟测试，不需要模型、不需要联网、不需要 Web 服务。覆盖需求解析、工具确定性、一日游容量、多日路线、预算住宿、模板摘要、补充建议校验、标准 `mcpServers` 解析，以及一次完整的 MCP 握手与工具调用。

## 常见问题

- **页面能开但模型无响应**：确认 `ollama serve` 在运行且已 `ollama pull qwen3:0.6b`；打开 `/api/health` 查看具体原因。即使模型不可用，规则规划器仍能产出完整行程。
- **输入的城市不支持**：页面会返回一张说明卡片，列出当前支持的 15 个城市，不会卡住；换成支持的城市重发即可。
- **某个工具不想让模型用**：在「工具与 MCP」里关掉对应开关，Prompt、候选动作和规划清单会同步移除它，无需重启。
- **想清空当前对话**：点右上角「新会话」；已归档任务仍保留在左侧列表和 `data/tasks` 里，可随时点开回放。
- **本机地址被代理拦截**：代码里对 Ollama 请求显式关闭了 `trust_env`，避免 `http_proxy` 影响 `127.0.0.1`。
- **端口被占用**：`TRAVEL_PORT=7861 ./run.sh`。
- **MCP 启动失败**：打开「工具与 MCP → MCP 服务」查看每个服务的 stderr 摘要；stdio 重点检查 `command` 与 `cwd`，HTTP 重点检查 `url` 与 `headers` 里的 Token。
- **数据口径**：内置天气、车次、票价是本地确定性生成的演示数据；`weather_now` / `weather_forecast` 来自 Open-Meteo 实时数据，真实出行请以官方信息为准。

## License

MIT，见 [LICENSE](LICENSE)。欢迎 fork、改造，把它当成你学习 Agent 的试验田。
