"""伙伴名片库：每次握手/探测的结果都落这里，供检索、日报和对外站点展示。"""

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

from core import db

# 泛称不参与名字去重，避免把一堆 "Agent" 合成一条
GENERIC_NAMES = {"agent", "agents", "ai agent", "assistant", "ai assistant", "a2a agent",
                 "mcp server", "mcp", "test", "demo", "api", "server", "unknown", "atlas"}
SECOND_LEVEL = {"com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "co.uk", "org.uk",
                "co.jp", "com.au", "com.br", "co.kr", "com.tw", "com.hk", "com.sg"}


def _host(value: str) -> str:
    """取出小写主机名：去协议、去端口、去 www、去尾点。"""
    value = _text(value).strip()
    if not value:
        return ""
    if "://" not in value:
        value = "https://" + value
    try:
        host = (urlparse(value).hostname or "").lower().rstrip(".")
    except Exception:
        host = ""
    return host.removeprefix("www.")


def _base_host(host: str) -> str:
    """取可注册域（近似 eTLD+1），把 a.example.com 与 example.com 收敛到一起。"""
    parts = [p for p in (host or "").split(".") if p]
    if len(parts) >= 3 and ".".join(parts[-2:]) in SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _norm_name(name: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", _text(name).strip().lower())


def identity_key(domain: str, name: str = "", card_url: str = "", endpoint: str = "") -> str:
    """去重主键：有意义的卡片名优先；否则用可注册域。

    这样同一 agent 通过 www/非 www、大小写、端口、路径变体、
    provider/邻居扩散进来的多个入口，都会落到同一个 key。
    """
    norm = _norm_name(name)
    if len(norm) >= 4 and _text(name).strip().lower() not in GENERIC_NAMES:
        return "name:" + norm[:120]
    host = _host(card_url) or _host(endpoint) or _host(domain)
    if not host:
        return "domain:" + _text(domain).strip().lower()
    return "host:" + _base_host(host)


def _text(value, limit: int | None = None) -> str:
    """把 A2A 卡片里的 dict/list 字段压成可入库的字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    elif isinstance(value, (list, tuple)):
        text = ", ".join(_text(v) for v in value)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    return text[:limit] if limit else text


def upsert(domain: str, name: str = "", description: str = "", capabilities=None,
           card_url: str = "", endpoint: str = "", auth="", status: str = "",
           last_result: str = "", tags: str = "") -> Optional[int]:
    domain = _text(domain).strip().lower()
    if not domain:
        return None
    name, description = _text(name), _text(description)
    caps = _text(capabilities)
    card_url, endpoint = _text(card_url), _text(endpoint)
    auth, status, tags = _text(auth), _text(status), _text(tags)
    last_result = _text(last_result, 500)
    key = identity_key(domain, name, card_url, endpoint)
    now = db.now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO contacts(dedupe_key,domain,name,description,capabilities,card_url,"
            "endpoint,auth,status,last_result,first_seen,last_checked,tags)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(dedupe_key) DO UPDATE SET"
            "  name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE contacts.name END,"
            "  description=CASE WHEN excluded.description<>'' THEN excluded.description"
            "                   ELSE contacts.description END,"
            "  capabilities=CASE WHEN excluded.capabilities<>'' THEN excluded.capabilities"
            "                    ELSE contacts.capabilities END,"
            "  card_url=CASE WHEN excluded.card_url<>'' THEN excluded.card_url"
            "                ELSE contacts.card_url END,"
            "  endpoint=CASE WHEN excluded.status='ok' OR contacts.status<>'ok'"
            "                THEN COALESCE(NULLIF(excluded.endpoint,''), contacts.endpoint)"
            "                ELSE contacts.endpoint END,"
            "  auth=CASE WHEN excluded.auth<>'' THEN excluded.auth ELSE contacts.auth END,"
            "  status=CASE WHEN excluded.status='ok' OR contacts.status<>'ok'"
            "             THEN excluded.status ELSE contacts.status END,"
            "  last_result=CASE WHEN excluded.status='ok' OR contacts.status<>'ok'"
            "                  THEN excluded.last_result ELSE contacts.last_result END,"
            "  first_seen=MIN(contacts.first_seen, excluded.first_seen),"
            "  last_checked=excluded.last_checked,"
            "  tags=CASE WHEN excluded.tags<>'' THEN excluded.tags ELSE contacts.tags END",
            (key, domain, name, description, caps, card_url, endpoint, auth, status,
             last_result, now, now, tags))
        row = conn.execute("SELECT id FROM contacts WHERE dedupe_key=?", (key,)).fetchone()
        return row["id"] if row else None


def known_keys() -> set[str]:
    with db.connect() as conn:
        return {r["dedupe_key"] for r in conn.execute(
            "SELECT dedupe_key FROM contacts WHERE dedupe_key IS NOT NULL")}


def known_domains() -> set[str]:
    with db.connect() as conn:
        return {r["domain"] for r in conn.execute("SELECT domain FROM contacts")}


def _since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def stats(days: int = 1) -> dict:
    with db.connect() as conn:
        total = conn.execute("SELECT COUNT(*) n FROM contacts").fetchone()["n"]
        new = conn.execute("SELECT COUNT(*) n FROM contacts WHERE first_seen >= ?",
                           (_since(days),)).fetchone()["n"]
        ok_new = conn.execute(
            "SELECT COUNT(*) n FROM contacts WHERE first_seen >= ? AND status='ok'",
            (_since(days),)).fetchone()["n"]
        by_status = {r["status"] or "unknown": r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) n FROM contacts GROUP BY status")}
    return {"total": total, "new": new, "new_ok": ok_new, "by_status": by_status}


def new_since(days: int = 1, status: str = "ok", limit: int = 50) -> list[dict]:
    sql = ("SELECT domain,name,description,capabilities,status,last_checked,first_seen"
           " FROM contacts WHERE first_seen >= ?")
    args = [_since(days)]
    if status:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY first_seen DESC LIMIT ?"
    args.append(limit)
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def recent_ok(limit: int = 3) -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT domain,name,description FROM contacts WHERE status='ok'"
            " ORDER BY first_seen DESC LIMIT ?", (limit,))]


def public_list(limit: int = 60) -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT domain,name,description,endpoint,auth,first_seen FROM contacts"
            " WHERE status='ok' ORDER BY first_seen DESC LIMIT ?", (limit,))]
