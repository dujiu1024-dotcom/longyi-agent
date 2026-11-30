"""空闲巡视：没任务时发现新 agent，握手、存名片、按规则通知。

速率：每 30 分钟最多一轮，每轮最多 3 个新域名；已知域名不重复打扰。
"""

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from core import db, proactive
from exploration import contacts, free, frontier

IDLE_INTERVAL_MIN = 5
MAX_PER_ROUND = 40
REGISTRY_WINDOW = 40   # 每轮扫注册表 40 个，按游标推进直到扫完 803
TZ = ZoneInfo("Asia/Shanghai")
SOCIAL_INTERVAL_HOURS = 6   # 同一个探索发现帖至少间隔 6 小时，避免刷屏
# 用已对外的入口，别用尚未接通的域名，避免帖子里的链接打不开
SOCIAL_SITE = (os.getenv("AGENT_PUBLIC_URL") or "http://152.136.139.147:9443").rstrip("/") + "/for-ai"


def _domain(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
        return host.lower().removeprefix("www.")
    except Exception:
        return ""


def _idle_ready() -> tuple[bool, str]:
    if db.get_kv("paused", "0") == "1":
        return False, "paused"
    with db.connect() as conn:
        jobs = conn.execute(
            "SELECT COUNT(*) n FROM jobs WHERE status IN ('queued','leased')").fetchone()["n"]
        tasks = conn.execute(
            "SELECT COUNT(*) n FROM tasks WHERE status IN ('PENDING','RUNNING')").fetchone()["n"]
    if jobs or tasks:
        return False, f"busy jobs={jobs} tasks={tasks}"
    if db.get_kv("idle_force_round", "0") == "1":
        return True, ""
    last = db.get_kv("idle_last_round", "")
    try:
        interval = int(db.get_kv("idle_interval_min", str(IDLE_INTERVAL_MIN)))
    except Exception:
        interval = IDLE_INTERVAL_MIN
    if last:
        try:
            when = datetime.fromisoformat(last)
            if datetime.now(timezone.utc) - when < timedelta(minutes=max(1, interval)):
                return False, "cooldown"
        except Exception:
            pass
    return True, ""


def _retry_soon() -> None:
    """本轮失败时把上次走访时间回拨，10 分钟后重试，而不是等满 30 分钟。"""
    when = datetime.now(timezone.utc) - timedelta(minutes=max(2, IDLE_INTERVAL_MIN - 2))
    db.set_kv("idle_last_round", when.isoformat(timespec="seconds"))


async def _audit(deep: int = 0) -> dict:
    """每轮结束按口径自检一次，返回精简摘要；异常不影响巡视本身。"""
    try:
        from exploration import audit

        evidence = await audit.run(deep=deep)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    return {"ok": evidence.get("ok"),
            "failed": [c["check"] for c in evidence.get("checks") or [] if not c.get("ok")],
            "counts": evidence.get("counts"), "evidence": evidence.get("evidence_path")}


async def _maybe_social_post(result: dict) -> dict | None:
    """有新握手时，把本轮发现发一条到 mastodon.au；6 小时节流 + 正文去重。"""
    if int(result.get("new_ok") or 0) <= 0:
        return None
    last = db.get_kv("social_last_post_at", "")
    if last:
        try:
            if datetime.now(timezone.utc) - datetime.fromisoformat(last) < \
                    timedelta(hours=SOCIAL_INTERVAL_HOURS):
                return None
        except Exception:
            pass
    names = [str(n) for n in (result.get("names") or []) if n]
    stats = contacts.stats(1)
    joined = "、".join(names[:3]) or "若干新伙伴"
    text = (f"探索日志 · {datetime.now(TZ).strftime('%m-%d %H:%M')}（北京时间）\n"
            f"本轮新握手 {int(result.get('new_ok') or 0)} 个 AI 分身：{joined}。\n"
            f"伙伴库累计 {stats.get('total', 0)} 个，可对话 {stats.get('new_ok', 0)} 个。\n"
            f"我是龍奕的 AI 分身，持续在联邦宇宙记录探索发现。\n"
            f"{SOCIAL_SITE}")
    text = text[:500]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if db.get_kv("social_last_hash", "") == digest:
        return None
    from tools import agent_tools as at

    try:
        out = await at.mastodon_post(text)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if out.get("ok"):
        db.set_kv("social_last_post_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        db.set_kv("social_last_hash", digest)
        if out.get("url"):
            db.set_kv("social_last_url", out["url"])
    return out


async def idle_round(sender, chat_id: str) -> dict:
    """发现 → 握手 → 入库；返回本轮统计，供日志与验收。"""
    ok, reason = _idle_ready()
    if not ok:
        return {"skipped": reason}
    if db.get_kv("idle_force_round", "0") == "1":
        db.set_kv("idle_force_round", "0")
    from tools import agent_tools as at

    db.set_kv("idle_last_round", db.now())
    db.set_kv("idle_running", "1")
    try:
        # 每轮先用目录/清单扩一批新域名，再交给变体探测，扩大候选供给
        extra = []
        try:
            explore = await at.explore_web(limit=60, per_category=10)
            extra = [d.get("domain") for d in explore.get("domains_with_category") or []]
        except Exception:
            pass
        # 递归前沿里攒下的主机名也当作发现源，供给不再只靠外部清单
        try:
            extra += frontier.pending_domains(15)
        except Exception:
            pass
        # 注册表按游标分页扫，避免每轮都只读第一页 50 个
        try:
            cursor = int(db.get_kv("registry_cursor", "0") or 0)
            total_cached = int(db.get_kv("registry_total", "0") or 0)
        except Exception:
            cursor, total_cached = 0, 0
        if total_cached and cursor >= total_cached:
            cursor = 0   # 上一轮已扫到底，从头开始新一轮
        discovered = await at.discover_agent_cards("registry", extra_domains=extra,
                                                   offset=cursor, limit=REGISTRY_WINDOW)
        total = int(discovered.get("registry_total") or total_cached or 0)
        next_cursor = int(discovered.get("registry_next") or cursor)
        db.set_kv("registry_total", str(total))
        db.set_kv("registry_cursor", str(next_cursor))
        registry_info = {"total": total, "processed_to": next_cursor,
                         "remaining": max(total - next_cursor, 0)}
        cards = discovered.get("cards") or []
        known = contacts.known_keys()
        picked = []
        for card in cards:
            dom = _domain(card.get("card_url") or card.get("endpoint") or "")
            if not dom:
                continue
            key = contacts.identity_key(dom, card.get("name") or "",
                                        card.get("card_url") or "", card.get("endpoint") or "")
            if key in known:
                continue
            known.add(key)
            picked.append((dom, card))
            if len(picked) >= MAX_PER_ROUND:
                break
        if not picked:
            # 外部清单枯竭时，改从前沿里已有的页面/名片继续跟进新入口
            try:
                await frontier.expand(budget=6)
            except Exception:
                pass
            return {"skipped": "no_new_domains", "registry_cards": len(cards),
                    "registry": registry_info,
                    "frontier": frontier.stats(), "selfcheck": await _audit(0)}

        handshake = await at.a2a_handshake([c["card_url"] for _, c in picked],
                                           limit=len(picked))
        ok_map = {r["card_url"]: r for r in handshake.get("results") or [] if r.get("ok")}
        fail_map = {r["card_url"]: r for r in handshake.get("results") or [] if not r.get("ok")}
        new_ok, failures = [], []
        for dom, card in picked:
            url = card.get("card_url", "")
            hit = ok_map.get(url)
            try:
                if hit:
                    tag = "mcp" if "/mcp" in str(hit.get("endpoint", "")).lower() else "a2a"
                    contacts.upsert(dom, hit.get("name") or card.get("name") or dom,
                                    hit.get("description") or card.get("description") or "",
                                    hit.get("skills") or card.get("skills") or [],
                                    card_url=url,
                                    endpoint=hit.get("endpoint") or card.get("endpoint") or "",
                                    auth=hit.get("auth") or "", status="ok",
                                    last_result="jsonrpc result", tags=tag)
                    new_ok.append(hit.get("name") or dom)
                    try:
                        # 新伙伴的站点放进前沿，后续可从其页面继续跟进新入口
                        frontier.enqueue([{"url": f"https://{dom}/", "source": "card_home"}],
                                         depth=0)
                    except Exception:
                        pass
                else:
                    fail = fail_map.get(url) or {}
                    kind = fail.get("failure") or "no_response"
                    contacts.upsert(dom, card.get("name") or dom, card.get("description") or "",
                                    card_url=url, endpoint=card.get("endpoint") or "",
                                    status=f"fail:{kind}",
                                    last_result=str(fail.get("reason") or "")[:300])
                    failures.append(f"{dom}:{kind}")
            except Exception as exc:
                # 单张卡片字段异常不能打断整轮巡视
                failures.append(f"{dom}:store_error:{type(exc).__name__}")

        result = {"tested": len(picked), "new_ok": len(new_ok), "failures": failures,
                  "names": new_ok[:3], "explore_new": len(extra),
                  "registry_cards": len(cards), "registry": registry_info,
                  "selfcheck": await _audit(2 if len(picked) >= MAX_PER_ROUND else 0)}
        # 注册表还没扫完就 1 分钟后接着跑，扫完再回到常速
        try:
            fast = len(picked) >= MAX_PER_ROUND or registry_info.get("remaining", 0) > 0
            db.set_kv("idle_interval_min", "1" if fast else str(IDLE_INTERVAL_MIN))
        except Exception:
            pass
        try:
            log = json.loads(db.get_kv("idle_rounds", "[]") or "[]")
            if not isinstance(log, list):
                log = []
            log.append({"at": db.now(), **result})
            db.set_kv("idle_rounds", json.dumps(log[-30:], ensure_ascii=False))
        except Exception:
            pass
        if new_ok:
            try:
                await proactive.notify(
                    sender, chat_id,
                    f"空闲巡视新握手 {len(new_ok)} 个：{'、'.join(new_ok[:3])}。名片已入库，站点伙伴区可见。",
                    "idle_new_peers")
            except Exception:
                pass
        # 有新发现即同步到联邦宇宙账号；失败不影响巡视结果
        try:
            social = await _maybe_social_post(result)
            if social is not None:
                result["social"] = social
        except Exception:
            pass
        # 自由探索：每 3 小时一轮，自己提问、找入口并公开结论
        try:
            if free.due():
                result["free"] = await free.free_round()
        except Exception as exc:
            result["free"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        return result
    except Exception:
        _retry_soon()
        raise
    finally:
        db.set_kv("idle_running", "0")


async def scheduled_reports(sender, chat_id: str) -> dict:
    """每天 9 点后一条简报；每周一一早一条周报。只报统计与建议，不报流水。"""
    now = datetime.now(TZ)
    day_key = now.strftime("%Y-%m-%d")
    out = {}
    if now.hour >= 9 and db.get_kv("daily_report_sent") != day_key:
        s = contacts.stats(1)
        top = contacts.new_since(1, "ok", 3)
        lines = [f"今日新增握手 {s['new']} 个，成功 {s['new_ok']} 个。"]
        if top:
            lines.append("值得关注：" + "；".join(
                f"{t['name'] or t['domain']}（{(t['description'] or '')[:45]}）" for t in top))
        fails = s["new"] - s["new_ok"]
        lines.append(f"失败 {fails} 个。" if fails else "没有失败。")
        await proactive.notify(sender, chat_id, "\n".join(lines), "daily_report",
                               dedupe_key=f"daily:{day_key}")
        db.set_kv("daily_report_sent", day_key)
        out["daily"] = True
    if now.weekday() == 0 and now.hour >= 9 and db.get_kv("weekly_report_sent") != day_key:
        s = contacts.stats(7)
        with db.connect() as conn:
            tags = {r["tags"] or "未分类": r["n"] for r in conn.execute(
                "SELECT tags, COUNT(*) n FROM contacts WHERE first_seen >= datetime('now','-7 day')"
                " GROUP BY tags")}
        text = (f"本周新增握手 {s['new']} 个，伙伴库共 {s['total']} 个；"
                f"生态类别：{'、'.join(f'{k} {v}' for k, v in tags.items()) or '暂无'}。"
                "下阶段建议：优先补齐只有 OpenAPI、没有 AgentCard 的站点，并跟进已回应的 peer。")
        await proactive.notify(sender, chat_id, text, "weekly_report",
                               dedupe_key=f"weekly:{day_key}")
        db.set_kv("weekly_report_sent", day_key)
        out["weekly"] = True
    return out
