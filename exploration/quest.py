"""自由探索的问题生成：从名片库自己提出“要查清什么”，不依赖外部清单。

问题来源：
- 哪一层缺人（分层地图里可对话最少的层）
- 哪里是空白（0 个可对话的层）
- 谁在补位（薄弱层里最近新增的可对话对象）
"""

import json
from datetime import datetime, timezone

from core import db
from exploration import landscape


def _load() -> list[dict]:
    try:
        data = json.loads(db.get_kv("research_quests", "[]") or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(items: list[dict]) -> None:
    db.set_kv("research_quests", json.dumps(items[-40:], ensure_ascii=False))


def propose(limit: int = 2) -> list[dict]:
    """基于真实分层数据提出本轮要查清的问题，并落库。"""
    data = landscape.build()
    layers = data["layers"]
    if not layers:
        return []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    quests: list[dict] = []

    def _add(layer: str, question: str, rationale: str) -> None:
        qid = f"layer:{layer}:{now}"
        quests.append({
            "id": qid, "layer": layer, "question": question, "rationale": rationale,
            "queries": landscape.LAYER_QUERIES.get(layer, ["AI agent service API"]),
            "status": "open", "created_at": db.now(),
        })

    # 1) 空白层优先（未分类不是生态层，排除）
    for layer in [x for x in data["blank"] if x != landscape.OTHER][:1]:
        stat = next(l for l in layers if l["layer"] == layer)
        _add(layer, f"「{layer}」这一层为什么是空白？",
             f"名片库共 {stat['total']} 个该层名片，可对话为 0。")
    # 2) 最薄的层：谁在补位
    for stat in layers:
        if len(quests) >= limit:
            break
        if stat["layer"] in data["blank"] or stat["layer"] == landscape.OTHER:
            continue
        if stat["ok"] == 0:
            continue
        reps = "、".join(p["name"] for p in stat["peers"]) or "暂无代表"
        _add(stat["layer"], f"「{stat['layer']}」层只有 {stat['ok']} 个可对话，谁在补位？",
             f"该层 {stat['total']} 个名片、成功率 {stat['ok_ratio']}%；最近代表：{reps}。")
    # 合并进库，按 id 去重
    old = _load()
    seen = {q.get("id") for q in old}
    for q in quests:
        if q["id"] not in seen:
            old.append(q)
            seen.add(q["id"])
    _save(old)
    return quests[:limit]


def close(quest_id: str, status: str = "done", evidence: str = "") -> None:
    items = _load()
    for q in items:
        if q.get("id") == quest_id:
            q["status"] = status
            q["evidence"] = evidence[:300]
            q["closed_at"] = db.now()
    _save(items)


def open_quests() -> list[dict]:
    return [q for q in _load() if q.get("status") == "open"]
