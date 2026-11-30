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


async def _remark_bad(samples: list[dict]) -> int:
    """抽样重抓发现非真实名片时，把对应 ok 记录降级为 fail:card_invalid。"""
    bad = [s for s in samples if not s.get("real")]
    n = 0
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for s in bad:
        try:
            with db.connect() as conn:
                conn.execute(
                    "UPDATE contacts SET status='fail:card_invalid', last_checked=? "
                    "WHERE card_url=? AND status='ok'", (now, s.get("card_url", "")))
                n += 1
        except Exception:
            pass
    return n


def _merge_duplicates() -> int:
    """把 dedupe_key 相同的多条合并成一条：成功优先、信息取全、首见取最早。"""
    try:
        with db.connect() as conn:
            keys = [r["dedupe_key"] for r in conn.execute(
                "SELECT dedupe_key FROM contacts GROUP BY dedupe_key HAVING COUNT(1) > 1")]
    except Exception:
        return 0
    merged = 0
    for key in keys:
        with db.connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM contacts WHERE dedupe_key=? ORDER BY (status='ok') DESC, "
                "COALESCE(last_checked,'') DESC", (key,))]
            if len(rows) < 2:
                continue

            def first(field: str):
                for row in rows:
                    if row.get(field):
                        return row[field]
                return rows[0].get(field)

            keep = rows[0]
            seen = [r.get("first_seen") for r in rows if r.get("first_seen")]
            checked = [r.get("last_checked") for r in rows if r.get("last_checked")]
            conn.execute(
                "UPDATE contacts SET name=?,description=?,capabilities=?,card_url=?,endpoint=?,"
                "auth=?,status=?,last_result=?,first_seen=?,last_checked=?,tags=? WHERE id=?",
                (first("name"), first("description"), first("capabilities"), first("card_url"),
                 first("endpoint"), first("auth"), keep.get("status") or first("status"),
                 first("last_result"), min(seen) if seen else keep.get("first_seen"),
                 max(checked) if checked else keep.get("last_checked"),
                 keep.get("tags") or first("tags"), keep["id"]))
            conn.execute("DELETE FROM contacts WHERE dedupe_key=? AND id<>?", (key, keep["id"]))
        merged += 1
    return merged


async def _regenerate_coverage() -> str:
    """产物口径缺失时重跑一次 explore_web，重写带样本声明的 coverage 文件。"""
    try:
        from tools import agent_tools as at

        r = await at.explore_web(limit=10)
        return f"regenerated_coverage selected={r.get('selected')}"
    except Exception as exc:
        return f"regenerate_failed {type(exc).__name__}: {str(exc)[:120]}"


async def run(deep: int = 0, remediate: bool = True) -> dict:
    checks: list[dict] = []
    counts: dict = {}
    deep_samples: list[dict] = []
    attempts: list[dict] = []
    for round_no in range(2):
        checks, counts = _structural()
        checks.append(_extrapolation())
        deep_samples = []
        if deep > 0:
            deep_samples = await _deep(deep)
            bad = [s for s in deep_samples if not s.get("real")]
            checks.append({"check": f"抽样重抓 card_url（{len(deep_samples)} 个）",
                           "ok": not bad, "value": len(bad), "detail": "非真实 JSON 卡的数量"})
        failed = [c["check"] for c in checks if not c.get("ok")]
        if not failed:
            attempts.append({"round": round_no + 1, "failed": [], "actions": []})
            break
        if not remediate or round_no == 1:
            attempts.append({"round": round_no + 1, "failed": failed, "actions": []})
            break
        actions: list[str] = []
        if any("去重" in f for f in failed):
            actions.append(f"merged_duplicate_groups={_merge_duplicates()}")
        if any(("样本口径" in f) or ("探索产物" in f) for f in failed):
            actions.append(await _regenerate_coverage())
        if deep > 0 and any("抽样重抓" in f for f in failed):
            actions.append(f"marked_invalid_cards={await _remark_bad(deep_samples)}")
        attempts.append({"round": round_no + 1, "failed": failed, "actions": actions})

    ok = all(c.get("ok") for c in checks)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    evidence = {"at": at, "ok": ok, "counts": counts, "checks": checks,
                "deep_samples": deep_samples, "attempts": attempts}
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
