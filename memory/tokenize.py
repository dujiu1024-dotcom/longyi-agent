"""中文分词兜底：无 jieba 依赖时用「英文词 + 中文二元组」切分，供 FTS5 建索引与查询。

设计 §6.3 原计划用 jieba 预分词；为保持零额外依赖（服务器出网带宽有限、内存紧张），
这里用二元组切分实现等价的可检索性：中文连续串切成相邻两字组合，召回率足够。
"""

import re

_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-+.#]+|[\u4e00-\u9fff]+")


def tokens(text: str) -> list[str]:
    out: list[str] = []
    for match in _TOKEN_RE.finditer(text or ""):
        seg = match.group(0)
        if "\u4e00" <= seg[0] <= "\u9fff":
            if len(seg) == 1:
                out.append(seg)
            else:
                out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
        elif len(seg) >= 2:
            out.append(seg.lower())
    # 去重保序
    seen: set[str] = set()
    uniq: list[str] = []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def index_text(text: str, limit: int = 4000) -> str:
    return " ".join(tokens(text))[:limit]
