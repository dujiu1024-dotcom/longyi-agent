"""自由探索：自己提问 → 自己找入口 → 判断是否值得深挖 → 给出可公开的结论。

入口不依赖白名单，来自四个方向：
1) 社交时间线：Mastodon 搜索（别人聊到的链接）
2) 联网搜索：按问题生成查询
3) 对方名片：已握手 agent 的 AgentCard 里提到的其他地址
4) 递归前沿：此前抓到但还没消化的链接

每轮必须落一份公开结论（产物 + Mastodon），否则问题不关闭。
"""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from core import db
from exploration import contacts, followup, frontier, landscape, quest
from tools import agent_tools as at

ARTIFACT_DIR = Path("/var/lib/agent/artifacts/agent")
PUBLIC_URL = (os.getenv("AGENT_PUBLIC_URL") or "http://152.136.139.147:9443").rstrip("/")
FREE_INTERVAL_MIN = 180
MAX_HOSTS = 20
MAX_HANDSHAKE = 15
URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+", re.I)
RELEVANT_URL = re.compile(r"(agent|a2a|mcp|llm|assistant|avatar|agent-card|well-known)", re.I)
SOCIAL_TAGS = ("A2A", "AIAgent", "MCP")
NOISE_SUFFIX = (
    "github.com", "github.io", "gitlab.com", "bsky.app", "x.com", "twitter.com",
    "youtube.com", "youtu.be", "reddit.com", "medium.com", "substack.com", "arxiv.org",
    "wikipedia.org", "gizmodo.com", "arstechnica.com", "theverge.com", "techcrunch.com",
    "hachyderm.io", "fosstodon.org", "defcon.social", "framapiaf.org", "kolektiva.social",
    "ieji.de", "mastodon.social", "mstdn.social", "channels.im", "flipboard.com",
    "all3dp.com",
)
SOCIAL_SKIP = {"mastodon.au", "eduplay.cloud"}
CST = ZoneInfo("Asia/Shanghai")


def due() -> bool:
    last = db.get_kv("free_last_at", "")
    if not last:
        return True
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(last) >= \
            timedelta(minutes=FREE_INTERVAL_MIN)
    except Exception:
        return True


def _base(host: str) -> str:
    return contacts._base_host((host or "").lower().removeprefix("www."))


def _urls(text: str) -> list[str]:
    out = []
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(".,;:!?)]}\"'")
        if u.startswith("http"):
            out.append(u)
    return out


async def _social_urls(queries: list[str]) -> tuple[list[str], str]:
    base = (os.getenv("MASTODON_INSTANCE") or "https://mastodon.au").rstrip("/")
    token = os.getenv("MASTODON_TOKEN") or ""
    urls, note = [], ""
    if not token:
        return urls, "no_token"
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                     headers={"Authorization": f"Bearer {token}"}) as c:
            # 1) 搜索：把别人帖子里聊到的外链捞出来
            for q in queries[:2]:
                r = await c.get(f"{base}/api/v2/search",
                                params={"q": q, "type": "statuses", "limit": 20})
                if r.status_code != 200:
                    note = f"search_http_{r.status_code}"
                    continue
                for st in (r.json() or {}).get("statuses") or []:
                    urls += _urls(st.get("content") or "")
                    if st.get("url"):
                        urls.append(st["url"])
            # 2) 话题时间线：A2A / AIAgent / MCP（本实例搜索索引很小，标签更可靠）
            for tag in SOCIAL_TAGS:
                r = await c.get(f"{base}/api/v1/timelines/tag/{tag}",
                                params={"limit": 20, "local": "false"})
                if r.status_code != 200 or not isinstance(r.json(), list):
                    continue
                for st in r.json():
                    urls += _urls(st.get("content") or "")
    except Exception as exc:
        note = f"{type(exc).__name__}"
    return urls, note


async def _search_urls(queries: list[str]) -> list[str]:
    urls = []
    for q in queries[:2]:
        try:
            res = await at.web_search(q, limit=8)
            urls += [x.get("url", "") for x in res.get("results") or []]
        except Exception:
            continue
    return [u for u in urls if u]


async def _peer_card_urls() -> list[str]:
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT card_url FROM contacts WHERE status='ok' AND card_url LIKE 'http%'"
            " ORDER BY first_seen DESC LIMIT 10")]
    urls = []
    if not rows:
        return urls
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=True) as c:
            for row in rows:
                try:
                    r = await c.get(row["card_url"])
                    if r.status_code == 200:
                        urls += _urls(r.text[:20000])
                except Exception:
                    continue
    except Exception:
        pass
    return urls


def _filter_hosts(urls: list[str], known: set[str]) -> list[str]:
    hosts, seen = [], set()
    for u in urls:
        try:
            host = (urlparse(u).hostname or "").lower().removeprefix("www.")
        except Exception:
            continue
        if not host or "." not in host or host in SOCIAL_SKIP:
            continue
        if any(host == s or host.endswith("." + s) for s in NOISE_SUFFIX):
            continue
        if not RELEVANT_URL.search(u):
            continue
        if at._blocked(u):
            continue
        base = _base(host)
        if base in known or base in seen:
            continue
        seen.add(base)
        hosts.append(base)
        if len(hosts) >= MAX_HOSTS:
            break
    return hosts


def _verdict(layer: str, new_ok: list[str], hosts: int, cards: int) -> str:
    if new_ok:
        return (f"「{layer}」不是空白：从 {hosts} 个新入口里挖到 {len(new_ok)} 个可对话对象"
                f"（{'、'.join(new_ok[:3])}），缺口在发现入口而不是供给。")
    if cards:
        return (f"「{layer}」有 {cards} 张名片但都没有通过握手，供给存在但可对话性差，"
                f"值得继续深挖的是协议兼容而不是数量。")
    return (f"「{layer}」本轮 {hosts} 个新入口没有产出有效名片，判断该层公开供给确实稀薄。")


async def free_round() -> dict:
    t0 = time.time()
    map_data = landscape.write_artifacts()
    quests = quest.propose(2)
    last_layer = db.get_kv("free_last_layer", "")
    picked = next((q for q in quests if q["layer"] != last_layer), quests[0] if quests else None)
    if not picked:
        return {"ok": False, "error": "no_quest"}

    known = contacts.known_domains()
    social, social_note = await _social_urls(picked["queries"])
    search = await _search_urls(picked["queries"])
    peers = await _peer_card_urls()
    front = [item["url"] for item in frontier.take(10)]
    hosts = _filter_hosts(peers + social + search + front, known)

    cards, fresh, new_ok, failed = [], [], [], []
    if hosts:
        disc = await at.discover_agent_cards("registry", extra_domains=hosts,
                                             offset=0, limit=1)
        cards = disc.get("cards") or []
        known_keys = contacts.known_keys()
        for c in cards:
            key = contacts.identity_key(c.get("card_url") or "", c.get("name") or "",
                                        c.get("card_url") or "", c.get("endpoint") or "")
            if key not in known_keys:
                fresh.append(c)
        hs = await at.a2a_handshake([c["card_url"] for c in fresh], limit=MAX_HANDSHAKE) \
            if fresh else {}
        ok_map = {r["card_url"]: r for r in hs.get("results") or [] if r.get("ok")}
        for c in fresh:
            hit = ok_map.get(c.get("card_url", ""))
            host = (urlparse(c.get("card_url") or "").hostname or "").lower()
            if not host:
                continue
            if hit:
                contacts.upsert(_base(host), hit.get("name") or c.get("name") or host,
                                hit.get("description") or c.get("description") or "",
                                hit.get("skills") or c.get("skills") or [],
                                card_url=c.get("card_url") or "",
                                endpoint=hit.get("endpoint") or c.get("endpoint") or "",
                                auth=hit.get("auth") or "", status="ok",
                                last_result="free exploration", tags="a2a,free")
                new_ok.append(hit.get("name") or host)
            else:
                failed.append(host)

    second = await followup.followup_round(2)
    verdict = _verdict(picked["layer"], new_ok, len(hosts), len(fresh))
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M")

    post_text = "\n".join([
        f"自由探索 · {now.astimezone(CST).strftime('%m-%d %H:%M')}",
        f"问题：{picked['question']}",
        f"入口：社交 {len(social)} / 搜索 {len(search)} / 名片 {len(peers)} / 前沿 {len(front)}，"
        f"去重新入口 {len(hosts)} 个。",
        f"结果：新可对话 {len(new_ok)} 个"
        + (f"：{'、'.join(new_ok[:3])}" if new_ok else "；失败 " + str(len(failed))),
        f"判断：{verdict}",
        f"地图：{PUBLIC_URL}/artifacts/ecosystem-map.md",
    ])[:500]

    published, post_url, post_note = False, "", ""
    try:
        out = await at.mastodon_post(post_text)
        published = bool(out.get("ok"))
        post_url = out.get("url") or db.get_kv("free_last_post_url", "")
        post_note = "duplicate" if out.get("duplicate") else str(out.get("error") or "")
    except Exception as exc:
        post_note = f"{type(exc).__name__}: {str(exc)[:100]}"

    body = [
        "# 自由探索结论",
        "",
        f"- 时间：{now.isoformat(timespec='seconds')}",
        f"- 问题：{picked['question']}",
        f"- 依据：{picked['rationale']}",
        f"- 入口：社交 {len(social)}（{social_note or 'ok'}）/ 搜索 {len(search)} / "
        f"名片 {len(peers)} / 前沿 {len(front)}",
        f"- 去重新入口：{len(hosts)} 个；有效新名片 {len(fresh)} 张；新增可对话 {len(new_ok)} 个；失败 {len(failed)} 个",
        f"- 二次接触：{second.get('tested', 0)} 个，回复 {second.get('replied', 0)} 个",
        f"- 判断：{verdict}",
        f"- 公开：{post_url or '未发布'}",
        "",
        "## 数据",
        f"名片 {map_data['totals']['total']}，可对话 {map_data['totals']['ok']}，"
        f"失败 {map_data['totals']['fail']}；空白层：{'、'.join(map_data['blank']) or '无'}；"
        f"薄弱层：{'、'.join(map_data['weak']) or '无'}。",
    ]
    if new_ok:
        body += ["", "## 新伙伴", *[f"- {n}" for n in new_ok]]
    if second.get("replies"):
        body += ["", "## 二次接触回复", *[
            f"- {r['name'] or r['domain']}：{r['reply']}" for r in second["replies"]]]
    text = "\n".join(body) + "\n"
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    (ARTIFACT_DIR / "free-latest.md").write_text(text, encoding="utf-8")
    (ARTIFACT_DIR / f"free-{stamp}.md").write_text(text, encoding="utf-8")

    quest.close(picked["id"], "done" if published else "open",
                f"{verdict} 公开：{post_url}")
    db.set_kv("free_last_at", now.isoformat(timespec="seconds"))
    db.set_kv("free_last_layer", picked["layer"])
    if post_url:
        db.set_kv("free_last_post_url", post_url)
        db.set_kv("free_last_post_at", now.isoformat(timespec="seconds"))
    try:
        log = json.loads(db.get_kv("free_rounds", "[]") or "[]")
        if not isinstance(log, list):
            log = []
        log.append({"at": now.isoformat(timespec="seconds"), "quest": picked["id"],
                    "hosts": len(hosts), "new_ok": len(new_ok), "published": published,
                    "post": post_url, "note": post_note})
        db.set_kv("free_rounds", json.dumps(log[-20:], ensure_ascii=False))
    except Exception:
        pass

    return {"ok": True, "quest": picked, "entry": {"social": len(social),
                                                   "search": len(search),
                                                   "peers": len(peers),
                                                   "frontier": len(front)},
            "hosts": len(hosts), "cards": len(fresh), "new_ok": new_ok,
            "failed": failed[:8], "followup": second, "verdict": verdict,
            "published": published, "post_url": post_url, "post_note": post_note,
            "artifact": f"{PUBLIC_URL}/artifacts/free-latest.md",
            "seconds": round(time.time() - t0, 1)}
