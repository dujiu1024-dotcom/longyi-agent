"""长期记忆（L2 语义 + L4 用户模型）：SQLite FTS5 检索，写回用 flash-lite 抽取原子记忆。"""

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from typing import Optional

from core import db, llm
from memory.tokenize import index_text, tokens

VALID_KINDS = {"fact", "preference", "person", "project", "episode"}
MAX_CONTENT = 400
_FENCE_RE = re.compile(r"^```(?:json)?|```$", re.M)


def _hash(content: str) -> str:
    norm = re.sub(r"\s+", " ", content).strip().lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def add_memory(content: str, kind: str = "fact", source: str = "inferred",
               confidence: float = 0.7, importance: float = 0.5) -> Optional[int]:
    content = (content or "").strip()
    if len(content) < 4:
        return None
    kind = kind if kind in VALID_KINDS else "fact"
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO memories(kind, content, keywords, source, confidence, importance, content_hash)"
            " VALUES(?,?,?,?,?,?,?)",
            (kind, content[:MAX_CONTENT], index_text(content), source,
             float(confidence), float(importance), _hash(content)),
        )
        return cur.lastrowid if cur.rowcount else None


def search(query: str, limit: int = 5) -> list[dict]:
    q_tokens = tokens(query)[:15]
    if not q_tokens:
        return []
    match = " OR ".join(f'"{t}"' for t in q_tokens)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT m.id, m.kind, m.content, m.importance, m.created_at, m.last_used,"
            " bm25(memories_fts) AS rank"
            " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
            " WHERE memories_fts MATCH ? AND m.archived = 0"
            " ORDER BY rank LIMIT 50",
            (match,),
        ).fetchall()
        if not rows:
            return []
        ranks = [r["rank"] for r in rows]
        best, worst = min(ranks), max(ranks)
        span = (worst - best) or 1e-9
        now = datetime.now(timezone.utc)
        scored = []
        for r in rows:
            rank_norm = (worst - r["rank"]) / span
            try:
                created = datetime.fromisoformat(str(r["created_at"]).replace(" ", "T")).replace(tzinfo=timezone.utc)
                days = max(0.0, (now - created).total_seconds() / 86400)
            except Exception:
                days = 30.0
            recency = math.exp(-days / 45.0)
            score = 0.6 * rank_norm + 0.2 * float(r["importance"] or 0.5) + 0.2 * recency
            scored.append((score, dict(r)))
        scored.sort(key=lambda x: x[0], reverse=True)
        top = [item for _, item in scored[:limit]]
        if top:
            conn.executemany(
                "UPDATE memories SET last_used = datetime('now') WHERE id = ?",
                [(t["id"],) for t in top],
            )
    return top


def context_for(query: str, limit: int = 5) -> str:
    items = search(query, limit)
    if not items:
        return ""
    lines = ["# 相关长期记忆（供参考，若与用户当前说法冲突以用户为准）"]
    for it in items:
        lines.append(f"- [{it['kind']}] {it['content']}")
    return "\n".join(lines)


def get_profile(key: str) -> Optional[str]:
    return db.get_kv(f"profile:{key}")


def set_profile(key: str, value: str) -> None:
    db.set_kv(f"profile:{key}", value)


async def remember_task(goal: str, answer: str, source: str = "feishu") -> int:
    """任务结束后抽取 3-5 条原子记忆，返回新增条数。"""
    if len(goal.strip()) < 4:
        return 0
    prompt = f"""从下面这段交互中抽取值得长期记住的原子记忆（最多 5 条，没有就返回 []）。
只输出 JSON 数组，不要解释。元素格式：
{{"kind": "fact|preference|person|project|episode", "content": "一句话中文事实", "importance": 0.0-1.0}}

要求：
- 只记录用户明确表达的事实、偏好、身份、项目信息或本次任务结论；
- 不要记录寒暄、临时性问题、你不确定的内容；
- 不要编造。

用户：{goal[:1500]}
助手：{answer[:1500]}"""
    try:
        resp = await llm.chat(
            [{"role": "system", "content": "你是记忆抽取器，只输出合法 JSON。"},
             {"role": "user", "content": prompt}],
            max_tokens=500,
            temperature=0.0,
        )
        raw = _FENCE_RE.sub("", resp["text"]).strip()
        start, end = raw.find("["), raw.rfind("]")
        if start == -1 or end == -1:
            return 0
        items = json.loads(raw[start:end + 1])
        if not isinstance(items, list):
            return 0
        inserted = 0
        for item in items[:5]:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if len(content) < 4:
                continue
            try:
                importance = float(item.get("importance") or 0.5)
            except (TypeError, ValueError):
                importance = 0.5
            if add_memory(content, kind=str(item.get("kind") or "fact"),
                          source=source, confidence=0.7, importance=max(0.0, min(1.0, importance))):
                inserted += 1
        return inserted
    except Exception:
        return 0


def supersede(content: str, match: str, kind: str = "fact", importance: float = 0.8,
              source: str = "agent") -> dict:
    """新事实覆盖旧事实：归档包含 match 的在场记忆，再写入新条目。

    归档是软删除（archived=1），搜索与注入都看不到旧说法；
    身份类自我事实不在此处覆盖，由 identity.seed_memories 统一管理。
    """
    match = (match or "").strip()
    if len(match) < 2:
        return {"ok": False, "error": "replaces 太短，无法定位旧记忆"}
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, content FROM memories WHERE archived=0 AND source != 'identity'"
            " AND content LIKE ?", (f"%{match}%",)).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            conn.executemany("UPDATE memories SET archived=1 WHERE id=?", [(i,) for i in ids])
    new_id = add_memory(content, kind, source, 0.85, importance)
    if new_id is None:
        # 同一内容曾被归档：显式写入视为恢复，解除归档而不是产生重复条目
        with db.connect() as conn:
            row = conn.execute("SELECT id FROM memories WHERE content_hash=?",
                               (_hash(content),)).fetchone()
            if row:
                conn.execute("UPDATE memories SET archived=0, importance=? WHERE id=?",
                             (float(importance), row["id"]))
                new_id = row["id"]
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "match": match[:80], "archived": len(ids), "archived_ids": ids[:20],
             "new_id": new_id, "content": content[:200]}
    try:
        history = json.loads(db.get_kv("memory_supersede_log", "[]") or "[]")
    except Exception:
        history = []
    history.append(entry)
    db.set_kv("memory_supersede_log", json.dumps(history[-30:], ensure_ascii=False))
    return {"ok": True, "archived": len(ids), "archived_ids": ids[:20], "new_id": new_id}


def consolidate() -> dict:
    """每日巩固：去重复（hash 已保证）、归档低价值冷记忆、清理过期未命中。"""
    with db.connect() as conn:
        archived = conn.execute(
            "UPDATE memories SET archived = 1"
            " WHERE archived = 0 AND importance < 0.25 AND last_used IS NULL"
            " AND created_at < datetime('now', '-30 day')"
        ).rowcount
        conn.execute("DELETE FROM memories WHERE archived = 1 AND created_at < datetime('now', '-120 day')")
        total = conn.execute("SELECT COUNT(*) FROM memories WHERE archived = 0").fetchone()[0]
    return {"archived": archived, "active": total}
