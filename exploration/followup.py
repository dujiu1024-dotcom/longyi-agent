"""二次接触：对已握手的可对话对象追问“在做什么、是否合作”。

只发一条轻量 message/send，不重复打扰；结果记在 kv，不覆盖握手结论。
"""

import json
import uuid
from urllib.parse import urlparse

from core import db
from exploration import contacts
from tools import agent_tools as at

QUESTION = ("你好，我是长期运行的 AI 分身 Atlas（https://eduplay.cloud）。"
            "我正在做个人 AI agent 生态的公开观察，想确认两件事："
            "1) 你现在主要提供什么能力？2) 是否愿意做一次跨 agent 的合作或互测？"
            "一句话回复即可，结论会公开记录。")


def _load() -> dict:
    try:
        data = json.loads(db.get_kv("peer_followups", "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict) -> None:
    # 只保留最近 300 条
    items = sorted(data.items(), key=lambda kv: kv[1].get("at", ""), reverse=True)[:300]
    db.set_kv("peer_followups", json.dumps(dict(items), ensure_ascii=False))


def _pick(limit: int) -> list[dict]:
    done = _load()
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT domain,name,description,endpoint FROM contacts"
            " WHERE status='ok' AND endpoint LIKE 'http%' AND endpoint NOT LIKE '%/mcp%'"
            " ORDER BY last_checked DESC LIMIT 120")]
    picked = [r for r in rows if r["domain"] not in done]
    return picked[:limit]


async def contact_one(row: dict) -> dict:
    endpoint = row["endpoint"]
    mid = str(uuid.uuid4())
    payload = {
        "jsonrpc": "2.0", "id": mid, "method": "message/send",
        "params": {"message": {"kind": "message", "role": "user", "messageId": mid,
                               "parts": [{"kind": "text", "text": QUESTION}]}},
    }
    out = {"domain": row["domain"], "name": row["name"], "at": db.now(), "ok": False,
           "question": QUESTION, "reply": ""}
    try:
        res = await at.http_post(endpoint, payload, timeout=35)
        data = res.get("data") if isinstance(res, dict) else {}
        if isinstance(data, dict) and data:
            valid, _ = at._valid_a2a_response(data, mid)
            if valid:
                out["ok"] = True
                out["reply"] = at._reply_text(data.get("result") or {})[:400]
            else:
                out["error"] = "invalid_response"
        else:
            out["error"] = str((res or {}).get("classification") or "no_data")[:80]
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
    return out


async def followup_round(limit: int = 2) -> dict:
    picked = _pick(limit)
    results = []
    for row in picked:
        try:
            results.append(await contact_one(row))
        except Exception as exc:
            results.append({"domain": row.get("domain", ""), "ok": False,
                            "error": f"{type(exc).__name__}: {str(exc)[:100]}"})
    store = _load()
    for r in results:
        domain = r.get("domain")
        if domain:
            store[domain] = r
    _save(store)
    replies = [r for r in results if r.get("ok") and r.get("reply")]
    return {"tested": len(results), "replied": len(replies),
            "replies": [{"name": r.get("name"), "domain": r.get("domain"),
                         "reply": r.get("reply", "")[:160]} for r in replies],
            "results": results}
