"""按口径自检：数据是否真、来源是否在、有无重复、是否外推。

每轮自主巡视结束调用一次；结果写 kv(last_selfcheck) 并落盘证据文件，
不合格时给出可复查的明细，而不是一句“正常”。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from core import db

ARTIFACT_DIR = Path(os.getenv("AGENT_ARTIFACT_DIR", "/var/lib/agent/artifacts/agent"))


def _conn_rows(sql: str, args: tuple = ()) -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def _one(sql: str, args: tuple = ()) -> int:
    with db.connect() as conn:
        row = conn.execute(sql, args).fetchone()
        return int(list(row)[0]) if row else 0


def _structural() -> tuple[list[dict], dict]:
    checks: list[dict] = []
    total = _one("SELECT COUNT(1) FROM contacts")
    ok = _one("SELECT COUNT(1) FROM contacts WHERE status='ok'")

    def add(name: str, value, good: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(good), "value": value, "detail": detail})

    dup = _one("SELECT COUNT(1) FROM (SELECT dedupe_key FROM contacts "
               "GROUP BY dedupe_key HAVING COUNT(1) > 1)")
    add("去重（重复 dedupe_key 组数）", dup, dup == 0, "应恒为 0")

    empty_key = _one("SELECT COUNT(1) FROM contacts WHERE dedupe_key IS NULL OR dedupe_key=''")
    add("身份键缺失", empty_key, empty_key == 0)

    ok_no_card = _one("SELECT COUNT(1) FROM contacts WHERE status='ok' "
                      "AND (card_url IS NULL OR card_url='')")
    add("成功但无 card_url（来源缺失）", ok_no_card, ok_no_card == 0)

    ok_no_ep = _one("SELECT COUNT(1) FROM contacts WHERE status='ok' "
                    "AND (endpoint IS NULL OR endpoint='')")
    add("成功但无 endpoint（握手证据缺失）", ok_no_ep, ok_no_ep == 0)

    no_seen = _one("SELECT COUNT(1) FROM contacts WHERE first_seen IS NULL OR first_seen=''")
    add("首次发现时间缺失", no_seen, no_seen == 0)

    counts = {"total": total, "ok": ok, "fail": max(0, total - ok)}
    return checks, counts


def _extrapolation() -> dict:
    """检查最近探索产物是否带了“样本口径”说明，避免把样本当全网。"""
    path = ARTIFACT_DIR / "explore-coverage.json"
    if not path.is_file():
        return {"check": "探索产物存在", "ok": False, "detail": "缺少 explore-coverage.json"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"check": "探索产物可解析", "ok": False, "detail": f"{type(exc).__name__}"}
    note = str(data.get("note") or "")
    has_sample = ("样本" in note) or ("sample" in note.lower())
    return {"check": "样本口径声明", "ok": has_sample,
            "detail": (note[:120] if note else "note 为空")}


async def _deep(limit: int) -> list[dict]:
    """抽样重抓 card_url，确认“成功”名片确实来自真实可解析的 JSON 卡。"""
    if limit <= 0:
        return []
    rows = _conn_rows(
        "SELECT domain,name,card_url FROM contacts WHERE status='ok' "
        "AND card_url<>'' ORDER BY last_checked DESC LIMIT ?", (limit,))
    import httpx

    out = []
    async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
        for row in rows:
            item = {"domain": row["domain"], "card_url": row["card_url"], "real": False}
            try:
                r = await client.get(row["card_url"], headers={"Accept": "application/json"})
                item["http"] = r.status_code
                ctype = r.headers.get("content-type", "")
                item["content_type"] = ctype
                if 200 <= r.status_code < 300 and "json" in ctype.lower():
                    data = r.json()
                    item["real"] = isinstance(data, dict) and bool(
                        data.get("name") or data.get("url") or data.get("supportedInterfaces"))
                elif 200 <= r.status_code < 300:
                    item["real"] = r.text.lstrip()[:1] in ("{", "[")
            except Exception as exc:
                item["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            out.append(item)
    return out


async def run(deep: int = 0) -> dict:
    checks, counts = _structural()
    checks.append(_extrapolation())
    deep_samples = await _deep(deep)
    if deep_samples:
        bad = [s for s in deep_samples if not s.get("real")]
        checks.append({"check": f"抽样重抓 card_url（{len(deep_samples)} 个）",
                       "ok": not bad, "value": len(bad), "detail": "非真实 JSON 卡的数量"})
    ok = all(c.get("ok") for c in checks)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    evidence = {"at": at, "ok": ok, "counts": counts, "checks": checks,
                "deep_samples": deep_samples}
    try:
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        (ARTIFACT_DIR / f"selfcheck-{stamp}.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=1), encoding="utf-8")
        latest = ARTIFACT_DIR / "selfcheck.json"
        latest.write_text(json.dumps(evidence, ensure_ascii=False, indent=1), encoding="utf-8")
        evidence["evidence_path"] = str(latest)
    except Exception:
        evidence["evidence_path"] = ""
    db.set_kv("last_selfcheck", json.dumps(
        {"at": at, "ok": ok, "failed": [c["check"] for c in checks if not c.get("ok")],
         "counts": counts}, ensure_ascii=False))
    return evidence
