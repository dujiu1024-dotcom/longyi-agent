"""递归探索前沿：不依赖外部清单，从已抓到的页面/名片里继续跟进新入口。

设计要点：
- frontier（待访）、visited（已访）、deadends（死路）三份状态持久化在 kv，
  重启不丢；死路记下原因，后续不再重复撞。
- 只做有界广度优先：每轮给预算，默认同域跟进，跨域需显式开启。
- 对陌生域名先取首页标题/描述建立基本理解，命中 agent/agent-card/openapi/llms
  等信号才判定“值得深挖”，再读正文并记录。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from core import db

MAX_FRONTIER = 2000
MAX_VISITED = 6000
UA = "atlas-explorer/1.0 (+agent-card discovery)"
RELEVANT = re.compile(
    r"(agent|assistant|avatar|分身|智能体|数字人|digital twin|companion|autonomous|"
    r"personal ai|persona|mcp|a2a|llm|openapi|rag|workflow)", re.I)
SKIP_EXT = re.compile(r"\.(png|jpe?g|gif|svg|webp|ico|css|js|woff2?|ttf|mp4|mp3|zip|gz|"
                      r"pdf|exe|dmg)(\?|$)", re.I)
HIGH_VALUE = ("/agent-card", "/.well-known/", "/llms.txt", "/openapi", "/swagger",
              "/mcp", "/a2a", "/api/", "/docs")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load(key: str, default):
    try:
        return json.loads(db.get_kv(key, "") or "")
    except Exception:
        return default


def _save(key: str, value) -> None:
    db.set_kv(key, json.dumps(value, ensure_ascii=False))


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _norm(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}{p.path.rstrip('/')}"[:300]


def enqueue(items: list, depth: int = 0, source: str = "") -> int:
    """把候选 URL 加入前沿；跳过已访/死路/非 http/重复。返回新增数。"""
    frontier = _load("explore_frontier", {})
    visited = set(_load("explore_visited", []))
    dead = _load("explore_deadends", {})
    if not isinstance(frontier, dict):
        frontier = {}
    added = 0
    for item in items or []:
        url = item.get("url") if isinstance(item, dict) else str(item)
        src = (item.get("source") if isinstance(item, dict) else source) or source
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        key = _norm(url)
        if key in visited or key in dead or key in frontier:
            continue
        if len(frontier) >= MAX_FRONTIER:
            break
        frontier[key] = {"source": str(src)[:120], "depth": int(depth or 0), "added_at": _now()}
        added += 1
    if added:
        _save("explore_frontier", frontier)
    return added


def take(n: int = 10) -> list[dict]:
    """取出最多 n 个待访 URL（不标记访问，访问后再 mark_visited/mark_dead）。"""
    frontier = _load("explore_frontier", {})
    if not isinstance(frontier, dict):
        return []
    out = [{"url": url, **meta} for url, meta in frontier.items()][:max(1, n)]
    return out


def pending_domains(n: int = 20) -> list[str]:
    """把前沿 URL 的主机名去重返回，供 discover_agent_cards 的 extra_domains 使用。"""
    hosts, seen = [], set()
    for item in take(n):
        h = _host(item["url"])
        if h and h not in seen:
            seen.add(h)
            hosts.append(h)
    return hosts


def mark_visited(url: str) -> None:
    frontier = _load("explore_frontier", {})
    if isinstance(frontier, dict):
        frontier.pop(_norm(url), None)
        _save("explore_frontier", frontier)
    visited = _load("explore_visited", [])
    if not isinstance(visited, list):
        visited = []
    key = _norm(url)
    if key not in visited:
        visited.append(key)
        _save("explore_visited", visited[-MAX_VISITED:])


def mark_dead(url: str, reason: str) -> None:
    frontier = _load("explore_frontier", {})
    if isinstance(frontier, dict):
        frontier.pop(_norm(url), None)
        _save("explore_frontier", frontier)
    dead = _load("explore_deadends", {})
    if not isinstance(dead, dict):
        dead = {}
    dead[_norm(url)] = {"reason": str(reason)[:200], "at": _now()}
    if len(dead) > MAX_VISITED:
        for k in list(dead)[:len(dead) - MAX_VISITED]:
            dead.pop(k, None)
    _save("explore_deadends", dead)


def is_dead(url: str) -> bool:
    return _norm(url) in _load("explore_deadends", {})


def harvest_links(base_url: str, html: str, same_domain_only: bool = True) -> list[str]:
    """从页面里抽取可跟进的入口；优先高价值（agent-card/openapi/llms/api/docs）。"""
    base_host = _host(base_url)
    found: list[str] = []
    seen: set[str] = set()
    for raw in re.findall(r"""(?:href|src|action)\s*=\s*["']([^"'#]+)["']""", html or "", re.I):
        url = urljoin(base_url, raw.strip())
        if not url.startswith("http") or SKIP_EXT.search(url):
            continue
        if same_domain_only and _host(url) != base_host:
            continue
        key = _norm(url)
        if key in seen:
            continue
        seen.add(key)
        found.append(url)
    # 高价值链接排前面
    found.sort(key=lambda u: 0 if any(h in u.lower() for h in HIGH_VALUE) else 1)
    return found[:80]


def _worth(url: str, title: str, desc: str, text: str, links: list[str]) -> bool:
    blob = f"{url} {title} {desc} {text[:800]}"
    if RELEVANT.search(blob):
        return True
    return any(any(h in l.lower() for h in HIGH_VALUE) for l in links)


def stats() -> dict:
    frontier = _load("explore_frontier", {})
    dead = _load("explore_deadends", {})
    visited = _load("explore_visited", [])
    return {"frontier": len(frontier) if isinstance(frontier, dict) else 0,
            "visited": len(visited) if isinstance(visited, list) else 0,
            "deadends": len(dead) if isinstance(dead, dict) else 0}


async def expand(seed_urls: list | None = None, depth: int = 1, budget: int = 12,
                 same_domain_only: bool = True, read_chars: int = 1500) -> dict:
    """有界广度探索：抓前沿页面→建立理解→判断是否值得深挖→抽取新入口入队。"""
    import httpx

    from tools.extract import page_meta, visible_text

    enqueue(seed_urls or [], depth=0, source="seed")
    depth = max(0, min(int(depth or 1), 3))
    budget = max(1, min(int(budget or 12), 40))
    batch = take(budget)
    result = {"requested": len(batch), "visited": 0, "worth": 0, "dead": 0,
              "enqueued": 0, "understanding": [], "deadends": [], "stats_before": stats()}
    if not batch:
        result["note"] = "前沿为空：可先用 discover_agent_cards 的结果或直接给 seed_urls"
        return result
    async with httpx.AsyncClient(timeout=15, follow_redirects=True,
                                 headers={"User-Agent": UA}) as client:
        for item in batch:
            url = item["url"]
            level = int(item.get("depth") or 0)
            try:
                r = await client.get(url)
            except Exception as exc:
                mark_dead(url, f"{type(exc).__name__}: {str(exc)[:120]}")
                result["dead"] += 1
                result["deadends"].append({"url": url, "reason": str(exc)[:120]})
                continue
            ct = (r.headers.get("content-type") or "").lower()
            is_doc = (not ct) or any(x in ct for x in ("html", "text", "json", "xml"))
            if r.status_code >= 400 or not is_doc:
                mark_dead(url, f"HTTP {r.status_code}")
                result["dead"] += 1
                result["deadends"].append({"url": url, "reason": f"HTTP {r.status_code}"})
                continue
            html = r.text or ""
            meta = page_meta(html) if html else {"title": "", "description": ""}
            text = visible_text(html, read_chars) if html else ""
            links = harvest_links(str(r.url), html, same_domain_only)
            if "json" in ct:
                # JSON 目录/API 也是有效线索：抽出其中的 http 地址继续入队
                extra_urls = re.findall(r"https?://[^\s\"'<>\\]+", html)[:60]
                links = list(dict.fromkeys(links + extra_urls))
            mark_visited(url)
            result["visited"] += 1
            # JSON 没有可见正文，用原始响应参与“是否值得深挖”判断
            judge_text = text or html[:read_chars]
            worth = _worth(str(r.url), meta.get("title", ""), meta.get("description", ""),
                           judge_text, links)
            if worth:
                result["worth"] += 1
                result["understanding"].append({
                    "url": str(r.url), "host": _host(str(r.url)),
                    "title": (meta.get("title") or "")[:120],
                    "description": (meta.get("description") or "")[:200],
                    "signals": [l for l in links if any(h in l.lower() for h in HIGH_VALUE)][:5],
                })
            if level < depth and links:
                result["enqueued"] += enqueue(links[:40], depth=level + 1,
                                              source=f"from:{_host(url)}")
    result["stats_after"] = stats()
    return result
