"""Prompt 与结构化输出 Schema。

对 0.6B 模型，Prompt 要满足三个条件：
1. 短——工具清单只给签名和一句话说明；
2. 具体——「还需要做什么」直接列出建议参数，别让它自己推理；
3. 强制 JSON——配合 Ollama 的 format 参数，输出必须符合 ACTION_SCHEMA。
"""

from __future__ import annotations

import json
from typing import Any

from ..tools.registry import ToolRegistry

# 模型每一步的输出结构：思考 + 一个动作 + 参数
ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        "action": {"type": "string"},
        "args": {"type": "object"},
    },
    "required": ["thought", "action", "args"],
}


def build_system_prompt(
    req,
    registry: ToolRegistry,
    completed: list[str],
    remaining: list[dict],
) -> str:
    tool_lines = []
    for tool in registry.available():
        tag = "[MCP] " if tool.source == "mcp" else ""
        tool_lines.append(f"- {tool.signature()} {tag}{tool.description}")

    done_block = "\n".join(f"- {line}" for line in completed) if completed else "- 无"
    todo_block = "\n".join(
        f"- {item['tool']}：{item['why']}；建议参数 {json.dumps(item['args'], ensure_ascii=False)}"
        for item in remaining
    ) if remaining else "- 无，可以收尾"

    # 对 0.6B 这种小模型，"下一步做什么"必须写成祈使句 + 现成参数，否则它会直接 finish
    if remaining:
        first = remaining[0]
        next_block = (f"【下一步】必须调用 {first['tool']}，"
                      f"args 直接用 {json.dumps(first['args'], ensure_ascii=False)}")
    else:
        next_block = "【下一步】信息已经齐了，请输出 action=finish 并写总结"

    return f"""你是「旅小行」，一个旅游攻略规划 Agent。你的所有事实必须来自工具返回结果，禁止编造票价、天气、景点信息。

【本次任务】从{req.from_city}到{req.to_city}，{req.date}（{req.weekday}）出发，玩{req.days}天，{req.travelers}人，偏好：{req.preference}。

【可用工具】
{chr(10).join(tool_lines)}

【已完成】
{done_block}

【还需要获取】
{todo_block}

{next_block}

【规则】
1. 每次只做一件事，只调用【下一步】里指定的工具。
2. 只输出 JSON 对象，不要解释，不要 markdown。
3. 输出格式：{{"thought":"一句话原因","action":"工具名","args":{{参数}}}}
4. 任务还没完成，禁止输出 finish 或结束语。
"""


def observation_text(tool_name: str, data: dict[str, Any]) -> str:
    """把工具结果压成一行"观察"，这是回喂给模型的内容。

    注意：完整数据不会丢——它会被 Composer 用于生成最终行程卡片。
    这里只保留模型判断下一步所需的最小信息。
    """
    if not isinstance(data, dict):
        return str(data)[:600]

    if tool_name == "get_weather":
        return (f"{data['city']} {data['date']} {data['weekday']} {data['condition']}，"
                f"{data['temp_low']}~{data['temp_high']}℃，降水概率{data['rain_prob']}%，"
                f"风{data['wind_level']}级，{data['advice']}")

    if tool_name == "search_trains":
        opts = "；".join(
            f"{o['no']} {o['depart']}→{o['arrive']} ¥{o['price']}({o['seats']})"
            for o in data.get("options", [])[:3]
        )
        return f"{data['from_city']}→{data['to_city']} {data['date']}：{opts}。{data.get('note', '')}"

    if tool_name == "search_attractions":
        items = "；".join(
            f"{i['name']}({i['rating']}分, 门票¥{i['ticket']}, {'/'.join(i['tags'])})"
            for i in data.get("items", [])[:6]
        )
        return f"{data['city']}景点（偏好{data['prefer']}）：{items}"

    if tool_name == "plan_route":
        days = "；".join(
            f"Day{d['day']}：" + "→".join(s["name"] for s in d["spots"]) for d in data.get("plan", [])
        )
        return f"{data['city']} {data['days']}天路线：{days}"

    if tool_name == "estimate_budget":
        detail = "，".join(f"{b['item']}¥{b['amount']}" for b in data.get("breakdown", []))
        return f"{data['city']} {data['days']}天{data['travelers']}人预算：合计¥{data['total']}（人均¥{data['per_person']}），{detail}"

    if tool_name == "food_recommend":
        foods = "、".join(f"{f['name']}¥{f['price']}" for f in data.get("foods", []))
        return f"{data['city']}美食：{foods}；{data['people'] if 'people' in data else ''}{data.get('tip', '')}"

    if tool_name == "travel_tips":
        return f"{data['city']}出行贴士：" + "；".join(data.get("tips", [])[:5])

    if tool_name == "packing_list":
        total = sum(len(v) for v in data.get("checklist", {}).values())
        return f"{data['city']} {data['days']}天行李清单共{total}项：{data.get('tip', '')}"

    return json.dumps(data, ensure_ascii=False)[:600]


def build_summary_prompt(req, results: dict[str, Any]) -> list[dict]:
    """让模型写一段"不带数字"的补充建议。

    行程摘要由后端模板从工具结果拼接，数字准确；模型只谈体验与取舍，
    避免 0.6B 在车次、金额、天数上编造或串行。
    """
    digest_lines = []
    for tool, data in results.items():
        line = observation_text(tool, data)
        digest_lines.append(f"- {line}")

    trip_note = ("这是一日游，不要建议住宿或订酒店。"
                 if req.days == 1 else f"这是一次 {req.days} 天的行程。")

    return [
        {"role": "system", "content": (
            "你是「旅小行」。行程细节已经由系统按真实数据生成，你只写一段 50~80 字的补充建议："
            "谈游玩节奏、室内外搭配或体力安排。" + trip_note
            + "不要重复具体信息，禁止出现任何数字、金额、车次、航班号，禁止写“第几天”或 Day。"
            '只输出 JSON：{"thought":"补充建议","action":"finish","args":{"answer":"你的建议"}}'
        )},
        {"role": "user", "content": f"任务：{req.title}\n\n资料：\n" + "\n".join(digest_lines)},
    ]
