"""对模型生成的文字做一次轻量校验。

0.6B 模型很容易在总结里"顺口编"一个车次号，或者把人均/总价写串。
这里采取最保守的策略：模型只允许写不带数字的补充建议，任何数字、金额、
车次都会导致整段建议被丢弃，页面回退到后端模板生成的摘要。
"""

from __future__ import annotations

import re

# G7331 / D2288 / Z19 / CA1234 / MU5678
_CODE_RE = re.compile(r"\b([GDCZTK]\d{2,4}|(?:CA|MU|CZ|HU|MF|HO)\d{3,4})\b")
_PRICE_RE = re.compile(r"[¥￥]\s*([\d][\d,]*)")


def is_note_grounded(text: str) -> bool:
    """校验模型的"补充建议"：只接受纯定性文字，任何数字/金额/车次都拒绝。

    不做"数字是否存在"的比对——小模型很容易把人均和总价、天数写串，
    与其容错不如直接要求它不谈数字。
    """
    text = (text or "").strip()
    if not (15 <= len(text) <= 220):
        return False
    if re.search(r"\d", text):
        return False
    if _CODE_RE.search(text) or _PRICE_RE.search(text) or "¥" in text or "￥" in text:
        return False
    # 中文数字金额同样不收，例如"五百元"
    if re.search(r"[一二三四五六七八九十百千万零两]+\s*(元|块|人民币)", text):
        return False
    if re.search(r"第[一二三四五六七八九十]天|Day\s*\d", text, re.IGNORECASE):
        return False
    return True
