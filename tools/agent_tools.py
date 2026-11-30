"""Atlas 可调用的工具集合（服务器本地执行）。

每个工具都是纯函数式 async 调用，不自行落库；调用时间线由 agent loop 写入 task_events。
"""

import asyncio
import contextvars
import email
import html
import imaplib
import json
import logging
import os
import re
import ssl
import time
import uuid
from collections import Counter
from datetime import datetime, timedelta
from email.header import decode_header
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse
from zoneinfo import ZoneInfo

from core import db
from p0.seeds import AVATAR_PROJECTS, SITE_SEEDS
from tools.extract import looks_like_llms_txt, page_meta, try_json, visible_text
from tools.github import github_code_search, github_issues, github_repo, github_search_repos

logger = logging.getLogger("agent.tools")
from tools.http import Fetcher
from tools.search import bing_rss, hackernews

ARTIFACT_DIR = Path("/var/lib/agent/artifacts/agent")
_TASK_ID = contextvars.ContextVar("atlas_task_id", default="")
_TASK_NO = contextvars.ContextVar("atlas_task_no", default="")


def set_task_context(task_id: str, task_no: str = "") -> None:
    _TASK_ID.set(task_id or "")
    _TASK_NO.set(str(task_no or ""))

# 明确不属于「个人 AI 分身」的站点类型：词典/翻译/字体/新闻资讯/百科
BLOCK_HOST_PARTS = (
    "baidu.com", "cambridge.org", "iciba.com", "eudic.net", "dict.cn", "youdao.com",
    "google.com", "gstatic.com", "w3schools.com", "runoob.com", "baike.",
    "nytimes.com", "theverge.com", "techcrunch.com", "wired.com", "bbc.com", "reuters.com",
    "bloomberg.com", "cnbc.com", "36kr.com", "zhihu.com", "csdn.net", "juejin.cn",
    "zhuanlan.zhihu.com", "medium.com", "substack.com", "wikipedia.org",
    "fontawesome.com", "fonts.google.com", "dafont.com",
)
RELEVANT = re.compile(
    r"(agent|assistant|avatar|分身|智能体|数字人|digital twin|companion|autonomous|personal ai|persona)",
    re.I,
)
SIGNAL_PATHS = {
    "agent_card": "/.well-known/agent-card.json",
    "llms_txt": "/llms.txt",
    "openapi": "/openapi.json",
    "mcp": "/mcp",
}


def _blocked(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(part in host for part in BLOCK_HOST_PARTS)


def _norm_key(url: str) -> str:
    """同一项目收敛：github 仓库按 owner/repo，arxiv 按 abs 编号，其余按域名+路径。"""
    p = urlparse(url)
    path = p.path.rstrip("/")
    if "github.com" in p.netloc:
        parts = [x for x in path.split("/") if x]
        return "github:" + "/".join(parts[:2]).lower()
    if "arxiv.org" in p.netloc:
        m = re.search(r"abs/([^/]+)", path)
        return "arxiv:" + (m.group(1) if m else path)
    return f"{p.netloc.lower().removeprefix('www.')}{path}"


def _now_local() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _robots_flags(text: str) -> tuple[bool, bool]:
    """分别判断 robots 是否挡人类爬虫（User-agent: *）与挡 AI 爬虫。"""
    rb = (text or "").lower()

    def _blocked(pattern: str) -> bool:
        return bool(re.search(
            pattern + r"[^\n]*\n(?:[^\n]*\n){0,6}?\s*disallow:\s*/\s*(?:\n|$)", rb))

    humans = _blocked(r"user-agent:\s*\*")
    ai = _blocked(r"user-agent:\s*(?:gptbot|claudebot|ccbot|google-extended|perplexitybot|"
                  r"anthropic-ai|bytespider|cohere-ai|meta-externalagent)")
    return humans, ai


def _valid_a2a_response(data: Any, request_id: str) -> tuple[bool, str]:
    """只认符合 JSON-RPC/A2A 的应答：jsonrpc=2.0、id 对得上、result 是 message/task。"""
    if not isinstance(data, dict):
        return False, "响应不是 JSON 对象"
    if str(data.get("jsonrpc")) != "2.0":
        return False, "缺少 jsonrpc=2.0"
    if str(data.get("id")) != str(request_id):
        return False, "响应 id 与请求不一致"
    result = data.get("result")
    if not isinstance(result, dict):
        return False, "result 不是对象"
    kind = str(result.get("kind") or "")
    if kind in ("message", "task") or "status" in result or "parts" in result:
        return True, ""
    return False, f"result 结构不符合 A2A（kind={kind or '空'}）"


def _reply_text(result: dict) -> str:
    parts = result.get("parts")
    if not parts:
        parts = (((result.get("status") or {}).get("message") or {}).get("parts")) or []
    return " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))[:300]


async def web_search(query: str, limit: int = 8) -> dict:
    limit = max(1, min(int(limit or 8), 12))
    async with Fetcher(concurrency=4) as f:
        bing = await bing_rss(f, query, limit)
        hn = await hackernews(f, query, 5)
    items, seen = [], set()
    for item in bing + hn:
        url = item.get("url") or ""
        if not url.startswith("http") or _blocked(url):
            continue
        if not RELEVANT.search(f"{item.get('title','')} {item.get('snippet','')}"):
            continue
        key = _norm_key(url)
        if key in seen:
            continue
        seen.add(key)
        items.append({"title": item["title"][:180], "url": url, "snippet": item.get("snippet", "")[:240]})
    return {"query": query, "returned": len(items), "results": items[:limit]}


async def fetch_page(url: str, limit: int = 1200) -> dict:
    if not url.startswith("http"):
        return {"error": "url 必须以 http 开头"}
    async with Fetcher(concurrency=2) as f:
        res = await f.get(url)
    meta = page_meta(res.text) if res.text else {"title": "", "description": ""}
    return {
        "url": url,
        "final_url": res.final_url,
        "status": res.status,
        "error": res.error,
        "title": meta.get("title", "")[:160],
        "description": meta.get("description", "")[:300],
        "text": visible_text(res.text, limit) if res.text else "",
        "is_login_page": _is_login_page(meta.get("title", ""), res.text),
    }


async def http_post(url: str, payload: dict | None = None, method: str = "POST",
                    headers: dict | None = None, timeout: int = 20) -> dict:
    """通用 POST（含 JSON-RPC）：带超时、同域限速、响应大小上限与错误分类。

    用于 A2A message/send、tasks/get，以及需要 POST 的 MCP/OpenAPI 端点。
    """
    url = str(url or "").strip()
    if not url.startswith("http"):
        return {"ok": False, "error": "url 必须以 http 开头"}
    method = str(method or "POST").upper()
    if method not in ("POST", "PUT", "PATCH"):
        return {"ok": False, "error": "method 只支持 POST/PUT/PATCH"}
    timeout = max(3, min(int(timeout or 20), 60))
    req_headers = {"Accept": "application/json, text/event-stream, */*",
                   "Content-Type": "application/json"}
    req_headers.update({str(k): str(v) for k, v in (headers or {}).items()})
    async with Fetcher(concurrency=2, timeout=float(timeout)) as f:
        res = await f.get(url, method=method, json_body=payload if payload is not None else {},
                          headers=req_headers)
    text = res.text or ""
    data = try_json(text)
    if res.error:
        kind = "timeout" if "Timeout" in res.error else "network_error"
        return {"ok": False, "url": url, "status": 0, "classification": kind,
                "error": res.error, "elapsed": res.elapsed}
    if 200 <= res.status < 300:
        kind = "ok"
    elif res.status in (401, 403):
        kind = "auth_required"
    elif res.status == 404:
        kind = "not_found"
    elif res.status == 405:
        kind = "method_not_allowed"
    elif res.status == 429:
        kind = "rate_limited"
    elif res.status >= 500:
        kind = "server_error"
    else:
        kind = "client_error"
    return {"ok": 200 <= res.status < 300, "url": url, "status": res.status,
            "classification": kind, "content_type": res.content_type,
            "elapsed": res.elapsed, "is_json": data is not None,
            "body_chars": len(text), "body": text[:6000],
            "json": data if isinstance(data, (dict, list)) else None}


async def jsonrpc_call(url: str, method: str, params: dict | None = None,
                       timeout: int = 20, version: str = "") -> dict:
    """发一条 JSON-RPC 2.0 请求并校验应答（A2A/MCP 通用）。"""
    import uuid as _uuid

    request_id = _uuid.uuid4().hex
    payload = {"jsonrpc": "2.0", "id": request_id, "method": str(method or ""),
               "params": params if isinstance(params, dict) else {}}
    headers = {"A2A-Version": version} if version else None
    res = await http_post(url, payload, "POST", headers, timeout)
    data = res.get("json") or {}
    result = data.get("result") if isinstance(data, dict) else None
    error = data.get("error") if isinstance(data, dict) else None
    valid = (isinstance(data, dict) and str(data.get("jsonrpc")) == "2.0"
             and str(data.get("id")) == request_id and isinstance(result, dict))
    return {"request_id": request_id, "request": payload, "http": res.get("status"),
            "classification": res.get("classification"), "valid_jsonrpc": valid,
            "result_kind": (result or {}).get("kind") if isinstance(result, dict) else None,
            "result": result if isinstance(result, dict) else None,
            "error": error, "body_chars": res.get("body_chars"),
            "body": (res.get("body") or "")[:3000]}


def _is_login_page(title: str, html: str) -> bool:
    t = (title or "").lower()
    if any(k in t for k in ("登录", "登陆", "log in", "sign in", "login")):
        return True
    head = (html or "")[:4000].lower()
    return ("passport" in head or "sso" in head) and "password" in head


def _valid_card(text: str, content_type: str, html: str) -> tuple[dict | None, str]:
    if "html" in (content_type or "").lower():
        return None, "content-type 为 HTML（疑似登录页/首页）"
    data = try_json(text)
    if not isinstance(data, dict):
        return None, "不是 JSON 对象"
    name = data.get("name")
    endpoint = data.get("url") or ""
    if not endpoint:
        for iface in data.get("supportedInterfaces") or []:
            if isinstance(iface, dict) and iface.get("url"):
                endpoint = iface["url"]
                break
    skills = data.get("skills")
    caps = data.get("capabilities")
    if not isinstance(name, str) or not name.strip():
        return None, "缺少 name"
    if not isinstance(endpoint, str) or not endpoint.startswith("http"):
        return None, "缺少合法 url"
    if not isinstance(skills, list) or not skills:
        if not isinstance(caps, dict) or not caps:
            return None, "缺少 skills 且无 capabilities"
    if _is_login_page("", html):
        return None, "卡片内容为登录跳转页"
    return {
        "name": name[:120],
        "description": str(data.get("description") or "")[:300],
        "url": endpoint,
        "protocol_version": str(data.get("protocolVersion") or ""),
        "skills": [str((s or {}).get("id") or (s or {}).get("name") or "")[:60] for s in (skills or [])][:10],
        "capabilities": caps or {},
        "auth": data.get("securitySchemes") or data.get("authentication") or data.get("security") or "",
    }, ""


def _hello() -> dict:
    return {
        "jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "message/send",
        "params": {"message": {"kind": "message", "role": "user",
                               "messageId": uuid.uuid4().hex,
                               "parts": [{"kind": "text", "text": "Hello from Atlas, a personal "
                                                           "autonomous agent. Please introduce yourself."}]}},
    }


CARD_PATHS = (
    "/.well-known/agent-card.json",
    "/.well-known/agent.json",
    "/.well-known/agent-card",
    "/agent.json",
    "/.well-known/a2a/agent-card.json",
    "/a2a/agent-card.json",
)


VENDORS = (
    ("OpenAI", "openai.com"), ("Google DeepMind", "deepmind.google"),
    ("Anthropic", "anthropic.com"), ("Microsoft", "microsoft.com"),
    ("GitHub", "github.com"), ("AWS", "aws.amazon.com"),
    ("Salesforce", "salesforce.com"), ("Cohere", "cohere.com"),
    ("Mistral", "mistral.ai"), ("Meta AI", "ai.meta.com"),
    ("阿里云", "alibabacloud.com"), ("百度", "baidu.com"),
    ("腾讯", "tencent.com"), ("火山引擎", "volcengine.com"),
    ("华为云", "huaweicloud.com"), ("智谱", "zhipuai.cn"),
    ("DeepSeek", "deepseek.com"), ("Qwen", "qwen.ai"),
)
OPENAPI_PATHS = ("/openapi.json", "/swagger.json", "/.well-known/openapi.json",
                 "/api/openapi.json", "/v1/openapi.json")
MCP_PATHS = ("/mcp", "/.well-known/mcp", "/mcp/sse")


async def vendor_probe(vendors: list[str] | None = None) -> dict:
    """分层探测大厂可接触面：公开 MCP → AgentCard → OpenAPI；认证一律标注需 key。

    对每家给出匿名可访问/需授权的端点与能力摘要，不尝试任何默认口令。
    """
    targets = [str(v).strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
               for v in (vendors or [d for _, d in VENDORS]) if v]
    out, anon, gated = [], 0, 0

    async def _vendor(f: Fetcher, domain: str) -> None:
        surfaces: list[dict] = []
        mcp_hosts = [f"https://mcp.{domain}", f"https://{domain}", f"https://api.{domain}"]
        mcp_req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        for host in mcp_hosts:
            for path in MCP_PATHS:
                r = await f.get(host + path, method="POST", json_body=mcp_req,
                                headers={"Accept": "application/json, text/event-stream"})
                if r.status in (401, 403):
                    surfaces.append({"kind": "mcp", "url": host + path,
                                     "status": "auth_required", "evidence": f"HTTP {r.status}"})
                    continue
                data = try_json(r.text) or {}
                tools = (((data.get("result") or {}).get("tools")) or [])
                if tools:
                    surfaces.append({"kind": "mcp", "url": host + path, "status": "anonymous_ok",
                                     "tools": [str((t or {}).get("name") or "")[:40] for t in tools][:10],
                                     "evidence": "tools/list 返回 %s 个工具" % len(tools)})

        for path in CARD_PATHS:
            r = await f.get(f"https://{domain}{path}")
            card, reason = _valid_card(r.text, r.content_type, r.text)
            if card:
                surfaces.append({"kind": "agent_card", "url": f"https://{domain}{path}",
                                 "status": "anonymous_ok", "name": card["name"],
                                 "description": card["description"], "skills": card["skills"],
                                 "auth": card["auth"], "endpoint": card["url"]})
            elif r.status in (401, 403):
                surfaces.append({"kind": "agent_card", "url": f"https://{domain}{path}",
                                 "status": "auth_required", "evidence": f"HTTP {r.status}"})

        for path in OPENAPI_PATHS:
            r = await f.get(f"https://{domain}{path}")
            if r.status in (401, 403):
                surfaces.append({"kind": "openapi", "url": f"https://{domain}{path}",
                                 "status": "auth_required",
                                 "evidence": f"HTTP {r.status}（WAF/鉴权拦截）"})
                continue
            data = try_json(r.text)
            if (isinstance(data, dict) and isinstance(data.get("paths"), dict)
                    and ("openapi" in data or "swagger" in data)):
                surfaces.append({"kind": "openapi", "url": f"https://{domain}{path}",
                                 "status": "anonymous_ok",
                                 "title": str(((data.get("info") or {}).get("title")) or "")[:60],
                                 "paths": len(data.get("paths") or {})})

        summary = "anonymous" if any(s["status"] == "anonymous_ok" for s in surfaces) else (
            "auth_required" if surfaces else "no_public_surface")
        out.append({"vendor": domain, "summary": summary, "surfaces": surfaces})

    async with Fetcher(concurrency=4, timeout=8.0) as f:
        await asyncio.gather(*[_vendor(f, d) for d in targets[:18]])

    for v in out:
        if v["summary"] == "anonymous":
            anon += 1
        elif v["summary"] == "auth_required":
            gated += 1
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    path = ARTIFACT_DIR / "vendor-surfaces.json"
    path.write_text(json.dumps({"anonymous": anon, "auth_required": gated,
                                "vendors": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"vendors": len(out), "anonymous_accessible": anon,
            "auth_required": gated, "details": out, "path": str(path),
            "note": "只做匿名探测；401/403 标注需 key，不尝试默认口令"}


def _root_card_links(text: str, base: str) -> list[str]:
    """从首页 HTML 里找 agent-card / agent.json 链接声明。"""
    links = []
    for m in re.finditer(r"""href=["']([^"']*(?:agent[-_]?card|agent\.json)[^"']*)["']""",
                         text or "", flags=re.I):
        href = m.group(1)
        if href.startswith("http"):
            links.append(href)
        elif href.startswith("/"):
            links.append(base.rstrip("/") + href)
    return links[:4]


async def discover_agent_cards(scope: str = "registry",
                               extra_domains: list[str] | None = None,
                               offset: int = 0,
                               limit: int = 40) -> dict:
    """多路并行发现 AgentCard：注册表分页 + 路径变体 + 首页链接声明 + 额外域名。

    offset/limit 用于按页扫注册表：官方接口 total=803，单页上限 100；
    默认每轮取 40 个（游标推进），limit<=0 表示一次读全量（最多 1200）。
    每条来源分别记录尝试/有效数，便于判断是覆盖不足还是站点本来不开门。
    """
    cards, rejected = [], []
    source_stats: dict[str, dict] = {}

    def _stat(src: str, tried: int = 0, valid: int = 0) -> None:
        s = source_stats.setdefault(src, {"tried": 0, "valid": 0})
        s["tried"] += tried
        s["valid"] += valid

    offset = max(0, int(offset or 0))
    limit = int(limit if limit is not None else 40)
    page_size = 100 if limit <= 0 else min(max(limit, 1), 100)
    registry_total = 0
    fetched = 0
    agents: list[dict] = []
    cursor = offset

    async with Fetcher(concurrency=40, timeout=5.0) as f:
        # 注册表按 offset 翻页，读满 limit（或全量），不再只拿第一页 50 个
        while True:
            try:
                res = await f.get("https://a2aregistry.org/api/agents"
                                  f"?limit={page_size}&offset={cursor}")
                data = try_json(res.text) or {}
            except Exception:
                logger.warning("a2aregistry 拉取失败", exc_info=True)
                break
            batch = data.get("agents") or []
            registry_total = int(data.get("total") or registry_total or 0)
            agents.extend(batch)
            fetched += len(batch)
            cursor += len(batch)
            if not batch:
                break
            if limit > 0 and fetched >= limit:
                break
            if registry_total and cursor >= registry_total:
                break
        _stat("a2aregistry", 1, 0)

        targets = [a for a in agents
                   if str(a.get("protocolVersion")) in ("0.3.0", "1.0", "0.2.0")
                   and a.get("wellKnownURI")]
        # 邻居域名只从本轮少量对端取，且不再把注册表主机重复拿去做路径变体
        domains = set()
        for a in targets[:40]:
            provider = a.get("provider") or {}
            provider_url = provider.get("url") if isinstance(provider, dict) else ""
            for link in (provider_url, a.get("documentationUrl") or ""):
                if isinstance(link, str) and link.startswith("http"):
                    domains.add(urlparse(link).netloc)
        domains.update(str(d).strip().lower().removeprefix("https://").removeprefix("http://")
                       .split("/")[0] for d in (extra_domains or []))
        domains = {d for d in domains if "." in d}

        candidates: dict[str, str] = {}
        for a in targets:
            candidates[a["wellKnownURI"]] = "registry"
        for domain in domains:
            for path in CARD_PATHS:
                candidates.setdefault(f"https://{domain}{path}", "variant")

        # 首页链接声明（只对给定/注册表域名做，上限 25 个）
        async def _root(domain: str) -> None:
            r = await f.get(f"https://{domain}/")
            for link in _root_card_links(r.text, f"https://{domain}"):
                candidates.setdefault(link, "root_link")

        await asyncio.gather(*[_root(d) for d in list(domains)[:40]])

        seen = set()

        async def _check(card_url: str, src: str) -> None:
            if card_url in seen:
                return
            seen.add(card_url)
            cr = await f.get(card_url)
            card, reason = _valid_card(cr.text, cr.content_type, cr.text)
            if card:
                cards.append({"card_url": card_url, "source": src,
                              "category": "registry" if src == "registry" else "discovered", **card})
                _stat(src, 1, 1)
            else:
                rejected.append({"card_url": card_url, "source": src,
                                 "reason": reason, "http": cr.status})
                _stat(src, 1, 0)

        max_items = 400 if limit > 0 else 1200
        items = list(candidates.items())[:max_items]
        await asyncio.gather(*[_check(url, src) for url, src in items])

    mcp = [c for c in cards if "/mcp" in c["url"].lower()]
    next_offset = cursor if limit > 0 else (registry_total or cursor)
    return {"total": len(cards) + len(rejected), "valid": len(cards),
            "mcp_endpoints": len(mcp), "source_stats": source_stats,
            "registry_total": registry_total, "registry_offset": offset,
            "registry_fetched": fetched, "registry_next": next_offset,
            "cards": cards[:200], "rejected_sample": rejected[:8],
            "note": "多路发现：注册表分页/路径变体/首页链接声明；注册表为空不代表全网没有"}


async def _handshake_batch(card_urls: list[str] | None = None,
                           urls: list[str] | None = None,
                           domains: list[str] | None = None) -> dict:
    """单批握手（批内串行）；对外请用并发封装 a2a_handshake。"""

    card_urls = card_urls or urls or domains or []
    try:
        if not card_urls:
            discovered = await discover_agent_cards("registry")
            card_urls = [c["card_url"] for c in discovered.get("cards") or []]
        if not card_urls:
            return {"discovered": 0, "tested": 0, "card_valid": 0, "handshake_ok": 0,
                    "success": 0, "gated": 0, "results": [],
                    "error": "没有可用的 AgentCard 候选：可先调用 discover_agent_cards，"
                             "或直接传 card_urls/domains"}
        results, ok, gated = [], 0, 0
        card_valid = 0
        failure_classes: dict[str, int] = Counter()
        transcripts: list[dict] = []

        def _fail(card_url: str, kind: str, reason: str, **extra) -> None:
            failure_classes[kind] += 1
            results.append({"card_url": card_url, "ok": False, "failure": kind,
                            "reason": reason, **extra})

        async with Fetcher(concurrency=5) as f:
            for card_url in card_urls[:20]:
                # 单张名片任何异常都不能中断整批
                try:
                    cr = await f.get(card_url)
                    card, reason = _valid_card(cr.text, cr.content_type, cr.text)
                    if not card:
                        kind = ("timeout" if cr.error and "Timeout" in cr.error else
                                "protocol_mismatch" if "HTML" in reason or "JSON" in reason else
                                "invalid_card")
                        _fail(card_url, kind, reason, http=cr.status)
                        transcripts.append({"card_url": card_url, "card_http": cr.status,
                                            "card_content_type": cr.content_type,
                                            "card_body": (cr.text or "")[:400]})
                        continue
                    endpoint = card["url"]
                    missing = [f for f, v in (("名称", card["name"]), ("描述", card["description"]),
                                              ("能力清单", card["skills"]), ("端点", endpoint))
                               if not v]
                    if not card["auth"]:
                        missing.append("认证方式")
                    if not missing:
                        card_valid += 1
                    if "/mcp" in endpoint.lower():
                        _fail(card_url, "mcp_endpoint", "MCP 端点（非 A2A）", name=card["name"])
                        continue
                    headers = {"Accept": "application/json, text/event-stream",
                               "Content-Type": "application/json"}
                    if card["protocol_version"].startswith("1"):
                        headers["A2A-Version"] = "1.0"
                    req = _hello()
                    r = await f.get(endpoint, method="POST", json_body=req, headers=headers)
                    data = try_json(r.text) or {}
                    transcript = {"card_url": card_url, "endpoint": endpoint,
                                  "request": req, "http": r.status,
                                  "response_body": (r.text or "")[:800]}
                    transcripts.append(transcript)
                    a2a_ok, a2a_reason = _valid_a2a_response(data, req["id"])
                    if a2a_ok:
                        ok += 1
                        res = data["result"]
                        auth = card["auth"] or "未拿到"
                        results.append({
                            "card_url": card_url, "name": card["name"],
                            "description": card["description"] or "未拿到", "endpoint": endpoint,
                            "skills": card["skills"], "auth": auth,
                            "protocol_version": card["protocol_version"] or "未声明",
                            "ok": True, "a2a_valid": True,
                            "card_complete": not missing, "missing_fields": missing,
                            "reply_kind": res.get("kind") or "task",
                            "reply_id": str(res.get("id") or res.get("messageId") or "")[:24],
                            "reply_text": _reply_text(res),
                        })
                    elif r.status in (401, 403):
                        gated += 1
                        _fail(card_url, "auth_401", f"需鉴权 HTTP {r.status}", name=card["name"])
                    elif r.status == 404:
                        _fail(card_url, "not_found_404", "端点 404", name=card["name"])
                    elif r.error and "Timeout" in r.error:
                        _fail(card_url, "timeout", r.error[:120], name=card["name"])
                    elif "html" in (r.content_type or "").lower():
                        _fail(card_url, "protocol_mismatch", "响应是 HTML（登录页/首页）",
                              name=card["name"])
                    else:
                        err = data.get("error") if isinstance(data, dict) else {}
                        if isinstance(err, str):
                            err = {"message": err}
                        elif not isinstance(err, dict):
                            err = {}
                        code = err.get("code")
                        kind = ("invalid_response" if a2a_reason else
                                "invalid_payload" if isinstance(code, int) and code < 0
                                else "protocol_mismatch")
                        reason = err.get("message") or a2a_reason or f"HTTP {r.status}"
                        _fail(card_url, kind, str(reason)[:120],
                              name=card["name"], code=code, a2a_valid=False)
                except Exception as exc:
                    _fail(card_url, "exception", f"{type(exc).__name__}: {str(exc)[:120]}")
                    continue

        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        tpath = ARTIFACT_DIR / "a2a-transcripts.json"
        tpath.write_text(json.dumps(transcripts, ensure_ascii=False, indent=1), encoding="utf-8")
        complete = sum(1 for r in results if r.get("ok") and r.get("card_complete"))
        return {"discovered": len(card_urls[:20]), "tested": len(results),
                "card_valid": card_valid, "handshake_ok": ok,
                "success": ok, "gated": gated,
                "cards_complete": complete,
                "failure_classes": dict(failure_classes), "results": results,
                "transcripts": transcripts,
                "transcripts_path": str(tpath),
                "note": "三个指标分开看：discovered=发现候选数，card_valid=名片字段完整数，"
                        "handshake_ok=真实 POST JSON-RPC 并拿到有效 result 的数量；"
                        "success 是 handshake_ok 的旧名，不要与卡片数混用"}
    except Exception as exc:
        logger.warning("a2a_handshake 异常", exc_info=True)
        return {"discovered": 0, "tested": 0, "card_valid": 0, "handshake_ok": 0,
                "success": 0, "gated": 0, "results": [],
                "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


async def a2a_handshake(card_urls: list[str] | None = None,
                        urls: list[str] | None = None,
                        domains: list[str] | None = None,
                        limit: int = 24) -> dict:
    """并发握手：候选切批，批间并行、批内串行，指标与校验口径不变。"""
    card_urls = card_urls or urls or domains or []
    limit = max(1, min(int(limit or 24), 60))
    if not card_urls:
        discovered = await discover_agent_cards("registry")
        card_urls = [c["card_url"] for c in discovered.get("cards") or []]
    targets = list(dict.fromkeys(card_urls))[:limit]
    if not targets:
        return {"discovered": 0, "tested": 0, "card_valid": 0, "handshake_ok": 0,
                "success": 0, "gated": 0, "results": [],
                "error": "没有可用的 AgentCard 候选"}
    size = 3
    groups = [targets[i:i + size] for i in range(0, len(targets), size)]
    parts = await asyncio.gather(*[_handshake_batch(urls=g) for g in groups],
                                 return_exceptions=True)
    ok_parts = [p for p in parts if isinstance(p, dict)]
    failure: Counter = Counter()
    for p in ok_parts:
        failure.update(p.get("failure_classes") or {})
    results = [r for p in ok_parts for r in p.get("results") or []]
    transcripts = [t for p in ok_parts for t in p.get("transcripts") or []]
    path = ARTIFACT_DIR / "a2a-transcripts.json"
    try:
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(transcripts, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    except Exception:
        pass
    total_ok = sum(int(p.get("handshake_ok") or 0) for p in ok_parts)
    return {"discovered": len(targets), "tested": len(results),
            "card_valid": sum(int(p.get("card_valid") or 0) for p in ok_parts),
            "handshake_ok": total_ok, "success": total_ok,
            "gated": sum(int(p.get("gated") or 0) for p in ok_parts),
            "cards_complete": sum(int(p.get("cards_complete") or 0) for p in ok_parts),
            "failure_classes": dict(failure), "results": results,
            "transcripts_path": str(path),
            "batches": len(groups), "batch_size": size,
            "note": "并发握手（批间并行、批内串行）；discovered/card_valid/handshake_ok "
                    "口径与串行版一致，success 仅为 handshake_ok 的旧名"}


def _wilson(k: int, n: int) -> tuple[float, float]:
    import math

    if n == 0:
        return 0.0, 0.0
    z, p = 1.96, k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


EXPLORE_SOURCES = [
    # 只保留 agent/MCP 高价值目录，去掉 awesome-selfhosted/awesome-main 这类泛清单
    ("a2a-registry", "https://a2aregistry.org/api/agents?limit=100"),
    ("mcp-registry", "https://registry.modelcontextprotocol.io/v0/servers?limit=100"),
    ("mcp-so", "https://mcp.so/"),
    ("smithery", "https://smithery.ai/"),
    ("pulsemcp", "https://pulsemcp.com/"),
    ("llmstxt.site", "https://llmstxt.site/"),
    ("awesome-mcp",
     "https://raw.githubusercontent.com/punkpeye/awesome-mcp-servers/main/README.md"),
]
EXPLORE_SKIP = {
    "github.com", "twitter.com", "x.com", "youtube.com", "linkedin.com", "medium.com",
    "reddit.com", "facebook.com", "instagram.com", "t.co", "bit.ly",
    "raw.githubusercontent.com", "w3.org", "schema.org", "npmjs.com", "pypi.org",
    "docker.com", "wikipedia.org", "creativecommons.org", "opensource.org",
}
CATEGORY_HINTS = [
    ("中国站点", (".cn", "aliyun", "tencent", "baidu", "bytedance", "volc", "zhipu",
                  "moonshot", "qwen", "deepseek")),
    ("AI/模型", ("openai", "anthropic", "huggingface", "model", "llm", "gemini", "claude",
                 "mistral", "cohere", "replicate")),
    ("云/基础设施", ("cloud", "aws", "azure", "gcp", "server", "infra", "hosting",
                     "vercel", "netlify", "railway")),
    ("电商/支付", ("shop", "commerce", "stripe", "pay", "store", "checkout", "shopify")),
    ("内容/媒体", ("news", "media", "blog", "press", "times", "post", "magazine", "insight")),
    ("开发者工具", ("dev", "api", "docs", "code", "stack", "supabase", "postman",
                    "gitlab", "sentry")),
]


def _categorize(domain: str) -> str:
    low = domain.lower()
    for name, keys in CATEGORY_HINTS:
        if any(k in low for k in keys):
            return name
    return "SaaS/协作"


async def explore_web(limit: int = 60, per_category: int = 10) -> dict:
    """从公开目录/清单/注册表增量发现域名，按类别配额采样并记录覆盖率。

    与上次探索过的域名去重，只返回新增；配合 probe_sites(domains=..., label='new') 使用。
    """
    limit = max(10, min(int(limit or 60), 120))
    per_category = max(3, min(int(per_category or 10), 30))
    try:
        explored = set(json.loads(db.get_kv("explored_domains", "[]") or "[]"))
    except Exception:
        explored = set()
    source_stats, domains = [], set()
    async with Fetcher(concurrency=4, timeout=20.0) as f:
        for name, url in EXPLORE_SOURCES:
            res = await f.get(url)
            found = set()
            if res.status == 200 and res.text:
                for host in re.findall(r"https?://([^\s)<>\"']+)", res.text):
                    host = host.split("/")[0].split(":")[0].lower().removeprefix("www.")
                    if not re.match(r"^[a-z0-9][a-z0-9.-]+\.[a-z]{2,}$", host):
                        continue
                    if host in EXPLORE_SKIP or len(host) > 80:
                        continue
                    found.add(host)
                domains |= found
            source_stats.append({"source": name, "url": url, "status": res.status,
                                 "candidates": len(found),
                                 "error": res.error or ""})
    new_domains = sorted(domains - explored)
    by_cat: dict[str, list[str]] = {}
    for d in new_domains:
        by_cat.setdefault(_categorize(d), []).append(d)
    selected = []
    for cat in sorted(by_cat, key=lambda c: -len(by_cat[c])):
        take = by_cat[cat][:per_category]
        selected.extend((d, cat) for d in take)
        if len(selected) >= limit:
            break
    selected = selected[:limit]
    explored |= {d for d, _ in selected}
    db.set_kv("explored_domains", json.dumps(sorted(explored)[-8000:], ensure_ascii=False))
    uncovered = [c for c in {_categorize(d) for d in domains} if c not in
                 {c for _, c in selected}]
    stats = {"sources": source_stats, "total_candidates": len(domains),
             "new_candidates": len(new_domains), "selected": len(selected),
             "by_category": {c: sum(1 for _, x in selected if x == c) for c in by_cat},
             "uncovered_categories": uncovered,
             "marginal_gain": round(len(new_domains) / max(1, len(domains)), 3),
             "explored_total": len(explored)}
    path = ARTIFACT_DIR / "explore-coverage.json"
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    note = ("只把新增域名交给 probe_sites(domains=..., label='new')；"
            "未覆盖类别要写进报告，不能用本样本推断全局不存在")
    path.write_text(json.dumps({**stats, "note": note,
                                "selected_domains": [d for d, _ in selected]},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        from memory import store as memory_store
        memory_store.add_memory(
            f"探索轮次：候选 {len(domains)}，新增 {len(new_domains)}，选中 {len(selected)}；"
            f"类别 {stats['by_category']}；未覆盖 {uncovered}", "project", "explore", 0.7, 0.6)
    except Exception:
        pass
    return {**stats, "domains": [d for d, _ in selected],
            "domains_with_category": [{"domain": d, "category": c} for d, c in selected],
            "coverage_path": str(path), "note": note}


async def probe_sites(scope: str = "seed", fresh: bool = False,
                      domains: list[str] | None = None, label: str = "") -> dict:
    """探测站点强信号；只报告样本口径，不做全网外推。

    domains 非空时探测外部发现的新域名（配合 explore_web 增量使用），
    label 用于区分产物文件名，避免覆盖种子样本结果。
    """
    seeds = {}
    for domain, category in SITE_SEEDS:
        seeds.setdefault(domain, category)
    if domains:
        for item in domains[:80]:
            d = str(item or "").strip().lower().removeprefix("https://").removeprefix("http://")
            d = d.split("/")[0]
            if d and "." in d:
                seeds[d] = "外部发现"

    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    suffix = f"-{label}" if label else ""
    ckpt_path = ARTIFACT_DIR / (f"probe_checkpoint-{label}.json" if label
                                else "probe_checkpoint.json")
    done_rows: dict[str, dict] = {}
    if not fresh and ckpt_path.is_file():
        try:
            done_rows = {r["domain"]: r for r in json.loads(ckpt_path.read_text(encoding="utf-8"))
                         if isinstance(r, dict) and "profiled" in r}
            logger.info("probe_sites 断点续跑：已有 %s 个域名结果", len(done_rows))
        except Exception:
            done_rows = {}

    sem = asyncio.Semaphore(10)

    async def _one(f: Fetcher, domain: str, category: str) -> dict:
        async with sem:
            base = f"https://{domain}"
            hit = {}
            for key, path in SIGNAL_PATHS.items():
                res = await f.get(base + path)
                ct = (res.content_type or "").lower()
                ok = False
                if key == "agent_card":
                    card, _ = _valid_card(res.text, res.content_type, res.text)
                    ok = card is not None
                elif key == "llms_txt":
                    ok = res.status == 200 and not ct.startswith("text/html") and looks_like_llms_txt(res.text)
                elif key == "openapi":
                    data = try_json(res.text)
                    ok = res.status == 200 and isinstance(data, dict) and ("openapi" in data or "swagger" in data)
                else:
                    ok = res.status in (200, 401, 403, 405, 406) and not ct.startswith("text/html")
                hit[key] = ok
            strong_keys = [k for k in ("agent_card", "llms_txt", "openapi") if hit[k]]
            row = {"domain": domain, "category": category, "signals": ",".join(strong_keys),
                   "mcp": hit["mcp"], "strong": bool(strong_keys),
                   "title": "", "description": "", "profiled": False,
                   "robots_blocks_humans": False, "robots_blocks_ai": False,
                   "home_status": None, "ai_only": False}
            # 命中的站点补一条「是谁、做什么」的可核验描述，并把 robots 的两类限制分开判断
            if strong_keys or hit["mcp"]:
                home = await f.get(base)
                meta = page_meta(home.text) if home.text else {"title": "", "description": ""}
                robots = await f.get(base + "/robots.txt")
                rb_humans, rb_ai = _robots_flags(robots.text)
                title = html.unescape(meta.get("title") or "").strip()
                desc = html.unescape(meta.get("description") or "").strip() or title
                row.update({"title": title[:160], "description": desc[:220],
                            "profiled": True, "robots_blocks_humans": rb_humans,
                            "robots_blocks_ai": rb_ai, "home_status": home.status,
                            "ai_only": bool(hit["llms_txt"] and rb_humans)})
            return row

    pending = [(d, c) for d, c in seeds.items() if d not in done_rows]
    async with Fetcher(concurrency=24, timeout=6.0) as f:
        for i in range(0, len(pending), 25):
            chunk = pending[i:i + 25]
            rows = await asyncio.gather(*[_one(f, d, c) for d, c in chunk])
            for r in rows:
                done_rows[r["domain"]] = r
            try:
                ckpt_path.write_text(json.dumps(list(done_rows.values()), ensure_ascii=False),
                                     encoding="utf-8")
            except Exception:
                logger.warning("probe 断点写入失败", exc_info=True)

    rows = [done_rows[d] for d, _ in seeds.items() if d in done_rows]

    strong_rows = [r for r in rows if r["strong"]]
    n, k = len(rows), len(strong_rows)
    lo, hi = _wilson(k, n)
    by_signal = Counter()
    for r in strong_rows:
        for s in r["signals"].split(","):
            by_signal[s] += 1
    ai_only_rows = [r for r in strong_rows if r.get("ai_only")]
    robots_humans_rows = [r for r in strong_rows if r.get("robots_blocks_humans")]
    robots_ai_rows = [r for r in strong_rows if r.get("robots_blocks_ai")]
    mcp_hits = sum(1 for r in strong_rows if r.get("mcp"))
    described = sum(1 for r in strong_rows if (r.get("description") or "").strip())
    sample_note = f"本结果为 {n} 个定向种子站点的样本统计（命中 {k} 个），不代表全网总体；95% Wilson 区间 {lo*100:.1f}%–{hi*100:.1f}% 仅描述该样本比例的不确定性。"

    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = ARTIFACT_DIR / f"ai-friendly-sites{suffix}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        import csv as _csv

        writer = _csv.writer(fh)
        writer.writerow(["domain", "category", "signals", "mcp", "strong", "llms_txt",
                         "openapi", "agent_card", "robots_blocks_humans",
                         "robots_blocks_ai", "ai_only", "description"])
        for r in rows:
            sig = set(r["signals"].split(",")) if r["signals"] else set()
            writer.writerow([r["domain"], r["category"], r["signals"], int(r["mcp"]),
                             int(r["strong"]), int("llms_txt" in sig), int("openapi" in sig),
                             int("agent_card" in sig), int(r.get("robots_blocks_humans") or 0),
                             int(r.get("robots_blocks_ai") or 0), int(r.get("ai_only") or 0),
                             r.get("description") or ""])

    # 逐站清单：每条一句「是谁、做什么」，信号按类型分列，两类 robots 限制分开
    md_path = ARTIFACT_DIR / f"ai-friendly-sites{suffix}.md"
    with md_path.open("w", encoding="utf-8") as fh:
        fh.write("# AI 友好型站点逐站清单（定向种子样本）\n\n")
        fh.write(f"口径：{n} 个定向种子站点，命中 {k} 个。本清单只描述该样本，不外推全网。\n")
        fh.write("「llms.txt（仅 AI）」= 站点提供 llms.txt 且 robots 禁止通用爬虫；"
                 "这与「robots 阻止人类」是两件不同的事，分列如下。\n\n")
        fh.write("| 域名 | 分类 | 是谁、做什么 | llms.txt | OpenAPI | AgentCard | MCP | robots 阻止人类 |\n")
        fh.write("|---|---|---|---|---|---|---|---|\n")
        for r in sorted(strong_rows, key=lambda x: (x["category"], x["domain"])):
            sig = set(r["signals"].split(",")) if r["signals"] else set()
            llms = "仅 AI" if r.get("ai_only") else ("是" if "llms_txt" in sig else "")
            desc = (r.get("description") or "未拿到可读描述").replace("|", "/").replace("\n", " ")
            fh.write(f"| {r['domain']} | {r['category']} | {desc[:120]} | {llms} | "
                     f"{'是' if 'openapi' in sig else ''} | "
                     f"{'是' if 'agent_card' in sig else ''} | "
                     f"{'是' if r.get('mcp') else ''} | "
                     f"{'是' if r.get('robots_blocks_humans') else ''} |\n")

    json_path = ARTIFACT_DIR / f"ai-friendly-sites{suffix}.json"
    json_path.write_text(json.dumps({"stats": {"probed": n, "strong_hits": k,
                                               "signal_counts": dict(by_signal),
                                               "mcp_hits": mcp_hits,
                                               "ai_only_llms": len(ai_only_rows),
                                               "robots_blocks_humans": len(robots_humans_rows),
                                               "robots_blocks_ai": len(robots_ai_rows),
                                               "described": described,
                                               "by_category": dict(Counter(r["category"] for r in strong_rows))},
                                     "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        ckpt_path.unlink(missing_ok=True)
    except Exception:
        pass

    return {
        "probed": n, "strong_hits": k, "signal_counts": dict(by_signal),
        "mcp_hits": mcp_hits,
        "ai_only_llms": len(ai_only_rows),
        "robots_blocks_humans": len(robots_humans_rows),
        "robots_blocks_ai": len(robots_ai_rows),
        "described": described,
        "by_category": dict(Counter(r["category"] for r in strong_rows)),
        "sample_note": sample_note,
        "csv_path": str(csv_path), "json_path": str(json_path), "md_path": str(md_path),
        "top_hits": [{"domain": r["domain"], "signals": r["signals"],
                      "description": (r.get("description") or "")[:100],
                      "weak": len((r.get("description") or "").strip()) < 20,
                      "ai_only": bool(r.get("ai_only"))} for r in strong_rows[:30]],
    }


AVATAR_QUERIES = [
    "personal AI agent",
    "personal AI assistant agent",
    "AI 分身 智能体",
    "个人助理 智能体",
    "digital twin AI agent",
    "personal autonomous agent",
]
GH_SEARCH = ("https://api.github.com/search/repositories?q={q}"
             "&sort=stars&order=desc&per_page=12")
CATEGORY_MAP = {"开源框架": "开源框架", "商业产品": "商业产品",
                "硬件/伴侣": "商业产品", "研究论文": "研究", "个人自建": "个人自建"}


def _one_line(text: str, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())[:limit]


async def avatar_scan(extra_queries: list[str] | None = None) -> dict:
    """多语言 GitHub 检索 + 人工种子页面核验，产出可核验的实体清单。

    产出 avatar-landscape.md/json：每条含名称、在做什么、分类、链接、抓取时间；
    不可访问或不相关的候选单独计入 excluded，不混进清单。
    """
    queries = list(AVATAR_QUERIES)
    for q in (extra_queries or [])[:4]:
        q = str(q).strip()
        if q and q not in queries:
            queries.append(q)

    taken_at = _now_local()
    candidates: dict[str, dict] = {}
    excluded: list[dict] = []

    def _add(row: dict) -> None:
        key = _norm_key(row["url"])
        if key not in candidates:
            candidates[key] = row

    # 1) 人工种子：逐条抓页面核验，至少能拿到标题或描述才算通过
    async def _seed(f: Fetcher, seed: dict) -> None:
        url = str(seed.get("url") or "")
        name = str(seed.get("name") or url)
        category = CATEGORY_MAP.get(str(seed.get("category") or ""), "个人自建")
        res = await f.get(url)
        meta = page_meta(res.text) if res.text else {"title": "", "description": ""}
        title = html.unescape(meta.get("title") or "").strip()
        desc = html.unescape(meta.get("description") or "").strip()
        if res.status != 200 or not (title or desc) or _is_login_page(title, res.text):
            excluded.append({"name": name, "url": url, "reason": res.error or f"HTTP {res.status} 或无可读内容"})
            return
        weak = len(desc) < 30
        _add({"name": name, "what": _one_line(desc or title), "category": category,
              "url": url, "fetched_at": taken_at, "source": "seed",
              "weak_description": weak,
              "verified_by": "人工种子 + 页面标题/描述核验"})

    async with Fetcher(concurrency=6, timeout=12.0) as f:
        await asyncio.gather(*[_seed(f, s) for s in AVATAR_PROJECTS])

    # 2) 多语言 GitHub 检索：EN/CN 查询各覆盖，描述本身即「在做什么」
    async with Fetcher(concurrency=3, timeout=15.0) as f:
        for query in queries:
            res = await f.get(GH_SEARCH.format(q=quote_plus(query)),
                              headers={"Accept": "application/vnd.github+json"})
            data = try_json(res.text) or {}
            for item in (data.get("items") or []):
                full_name = str(item.get("full_name") or "")
                desc = _one_line(item.get("description") or "")
                if not full_name or not desc:
                    continue
                if not RELEVANT.search(f"{full_name} {desc}"):
                    continue
                stars = int(item.get("stargazers_count") or 0)
                _add({"name": full_name.split("/")[-1], "what": desc,
                      "category": "开源框架" if stars >= 500 else "个人自建",
                      "url": str(item.get("html_url") or f"https://github.com/{full_name}"),
                      "fetched_at": taken_at, "source": "github_search",
                      "stars": stars, "language": str(item.get("language") or ""),
                      "verified_by": f"GitHub 检索（{query}）"})
            await asyncio.sleep(1.0)

    rows = list(candidates.values())
    rows.sort(key=lambda r: (0 if r["source"] == "seed" else 1,
                             1 if r.get("weak_description") else 0,
                             -int(r.get("stars") or 0)))
    # 按分类交错，保证模型看到的前几条覆盖不同形态，而不是清一色商业产品
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["category"], []).append(row)
    interleaved = []
    while any(groups.values()):
        for cat in list(groups):
            if groups[cat]:
                interleaved.append(groups[cat].pop(0))
    rows = interleaved
    for r in rows:
        r["in_what_language"] = "zh" if _has_cjk(r["name"] + r["what"]) else "en"

    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    md_path = ARTIFACT_DIR / "avatar-landscape.md"
    with md_path.open("w", encoding="utf-8") as fh:
        fh.write("# 个人 AI 分身 / 个人自主 Agent 实体清单（可核验样本）\n\n")
        fh.write(f"口径：多语言 GitHub 检索（{len(queries)} 条查询）+ 人工种子页面核验；"
                 f"核验通过 {len(rows)} 条，剔除 {len(excluded)} 条不可访问或不相关项；抓取时间 {taken_at}。\n\n")
        fh.write("| 名称 | 在做什么 | 分类 | 链接 | 抓取时间 |\n")
        fh.write("|---|---|---|---|---|\n")
        for r in rows:
            fh.write(f"| {r['name']} | {r['what'].replace('|', '/')[:150]} | {r['category']} | "
                     f"{r['url']} | {r['fetched_at']} |\n")
    json_path = ARTIFACT_DIR / "avatar-landscape.json"
    json_path.write_text(json.dumps({"fetched_at": taken_at, "queries": queries,
                                     "verified": len(rows), "excluded": len(excluded),
                                     "rows": rows, "excluded_sample": excluded[:20]},
                                    ensure_ascii=False, indent=1), encoding="utf-8")

    by_category = Counter(r["category"] for r in rows)
    return {
        "fetched_at": taken_at, "queries": queries,
        "candidates": len(candidates) + len(excluded), "verified": len(rows),
        "excluded": len(excluded), "by_category": dict(by_category),
        "zh_sources": sum(1 for r in rows if r["in_what_language"] == "zh"),
        "en_sources": sum(1 for r in rows if r["in_what_language"] == "en"),
        "rows": rows[:24], "excluded_sample": excluded[:8],
        "table_path": str(md_path), "json_path": str(json_path),
        "note": "清单只含已核验实体；剔除项见 excluded。同一仓库/域名只计一次。",
    }


async def tool_forge(name: str, description: str, code: str,
                     test_args: dict | None = None, expect_key: str = "",
                     schema: dict | None = None) -> dict:
    """缺工具时自写一个：写入 → 子进程自测 → 通过才注册，失败自动回滚。"""
    from tools import forge

    return await forge.forge_tool(name, description, code, test_args, expect_key, schema)


async def tool_forge_rollback(name: str) -> dict:
    """回滚自造工具：注销并归档，不再可调用。"""
    from tools import forge

    return await forge.forge_rollback(name)


async def tool_forge_list() -> dict:
    from tools import forge

    return forge.forge_list()


def _decode_header(value: str) -> str:
    try:
        parts = decode_header(value or "")
        out = ""
        for text, enc in parts:
            out += text.decode(enc or "utf-8", "replace") if isinstance(text, bytes) else text
        return out
    except Exception:
        return str(value or "")


def _mail_body(msg) -> str:
    """优先取 text/plain，退而取 HTML 去标签，只保留前 4000 字。"""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                try:
                    return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")[:4000]
                except Exception:
                    continue
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                try:
                    raw = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                    return re.sub(r"<[^>]+>", " ", raw)[:4000]
                except Exception:
                    continue
        return ""
    try:
        return (msg.get_payload(decode=True) or b"").decode(msg.get_content_charset() or "utf-8", "replace")[:4000]
    except Exception:
        return ""


async def email_list(limit: int = 10, mailbox: str = "INBOX") -> dict:
    """列出最近邮件（UID/主题/发件人/时间），先看有哪些信再决定读哪封。"""
    return await asyncio.to_thread(_mail_fetch, mailbox, limit, 0, "", False)


async def email_search(query: str = "", minutes: int = 60, limit: int = 10,
                       mailbox: str = "INBOX") -> dict:
    """按关键词/时间窗搜邮件，并抽出验证码与链接。"""
    return await asyncio.to_thread(_mail_fetch, mailbox, limit, minutes, query, True)


async def email_read(uid: str = "", index: int = 0, mailbox: str = "INBOX") -> dict:
    """读一封邮件全文：优先用 UID，否则用列表里的下标（0 为最新）。"""
    def _run():
        conn = _imap_connect()
        try:
            conn.select(mailbox, readonly=True)
            if uid:
                target = str(uid)
            else:
                typ, data = conn.uid("search", None, "ALL")
                ids = (data[0] or b"").split() if typ == "OK" else []
                if not ids:
                    return {"ok": True, "count": 0, "messages": []}
                target = ids[-1 - max(0, int(index or 0))].decode()
            typ, msg_data = conn.uid("fetch", target, "(RFC822)")
            if typ != "OK" or not msg_data or not msg_data[0]:
                return {"ok": False, "error": f"读不到 UID {target}"}
            msg = email.message_from_bytes(msg_data[0][1])
            body = _mail_body(msg)
            haystack = f"{_decode_header(msg.get('Subject', ''))}\n{body}"
            return {"ok": True, "uid": target, "subject": _decode_header(msg.get("Subject", ""))[:200],
                    "from": _decode_header(msg.get("From", ""))[:150],
                    "date": str(msg.get("Date", ""))[:80], "body": body,
                    "codes": list(dict.fromkeys(re.findall(r"(?<!\d)(\d{4,8})(?!\d)", haystack)))[:5],
                    "links": list(dict.fromkeys(re.findall(r"https?://[^\s\"'<>]+", body)))[:5]}
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    try:
        return await asyncio.to_thread(_run)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


async def email_wait_code(minutes: int = 5, query: str = "verification",
                          interval: int = 8, mailbox: str = "INBOX") -> dict:
    """轮询等待验证码邮件：注册提交后调用，自动等新邮件里的 4-8 位数字码。"""
    deadline = time.time() + max(1, min(int(minutes or 5), 15)) * 60
    interval = max(3, min(int(interval or 8), 30))
    attempts = 0
    last = None
    while time.time() < deadline:
        attempts += 1
        result = await asyncio.to_thread(_mail_fetch, mailbox, 5, 10, query, True)
        if result.get("ok") and result.get("messages"):
            for msg in result["messages"]:
                if msg.get("codes"):
                    return {"ok": True, "attempts": attempts, "code": msg["codes"][0],
                            "message": msg}
        last = result
        await asyncio.sleep(interval)
    return {"ok": False, "attempts": attempts, "error": "等待超时，没有收到含验证码的邮件",
            "last": (last or {}).get("messages", [])[:3]}


async def mail_read(query: str = "", minutes: int = 15, limit: int = 5) -> dict:
    """兼容旧名：按关键词读最近邮件。"""
    return await email_search(query, minutes, limit)


def _imap_connect():
    host = os.getenv("IMAP_HOST", "127.0.0.1").strip()
    port = int(os.getenv("IMAP_PORT", "143") or 143)
    user = os.getenv("IMAP_USER", "").strip()
    password = os.getenv("IMAP_PASSWORD", "")
    if not (user and password):
        raise RuntimeError("未配置 IMAP_USER / IMAP_PASSWORD")
    use_ssl = os.getenv("IMAP_SSL", "0") == "1" or port == 993
    starttls = os.getenv("IMAP_STARTTLS", "0") == "1"
    if use_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
    else:
        conn = imaplib.IMAP4(host, port)
        if starttls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            conn.starttls(ctx)
    conn.login(user, password)
    return conn


def _mail_fetch(mailbox: str, limit: int, minutes: int, query: str, with_body: bool) -> dict:
    limit = max(1, min(int(limit or 10), 30))
    user = os.getenv("IMAP_USER", "").strip()
    if not user or not os.getenv("IMAP_PASSWORD"):
        return {"ok": False, "configured": False,
                "error": "未配置 IMAP_USER / IMAP_PASSWORD；写入 /etc/agent/agent.env 后重启 worker"}
    conn = _imap_connect()
    try:
        conn.select(mailbox or "INBOX", readonly=True)
        criteria = "ALL"
        if minutes:
            since = (datetime.utcnow() - timedelta(minutes=max(1, int(minutes)))).strftime("%d-%b-%Y")
            criteria = f'(SINCE "{since}")'
        typ, data = conn.uid("search", None, criteria)
        if typ != "OK":
            return {"ok": False, "error": f"IMAP 搜索失败：{typ}"}
        ids = (data[0] or b"").split()
        out = []
        for uid in reversed(ids[-(limit * 3):]):
            typ, msg_data = conn.uid("fetch", uid, "(RFC822)" if with_body else "(BODY.PEEK[HEADER])")
            if typ != "OK" or not msg_data or not msg_data[0]:
                continue
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)
            subject = _decode_header(msg.get("Subject", ""))[:200]
            frm = _decode_header(msg.get("From", ""))[:150]
            body = _mail_body(msg) if with_body else ""
            haystack = f"{subject}\n{body}"
            if query and query.lower() not in haystack.lower():
                continue
            item = {"uid": uid.decode(), "subject": subject, "from": frm,
                    "date": str(msg.get("Date", ""))[:80]}
            if with_body:
                item.update({"snippet": re.sub(r"\s+", " ", body)[:300],
                             "codes": list(dict.fromkeys(
                                 re.findall(r"(?<!\d)(\d{4,8})(?!\d)", haystack)))[:5],
                             "links": list(dict.fromkeys(
                                 re.findall(r"https?://[^\s\"'<>]+", body)))[:3]})
            out.append(item)
            if len(out) >= limit:
                break
        return {"ok": True, "configured": True, "mailbox": user, "count": len(out),
                "messages": out}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


async def write_report(name: str, append: bool = False) -> dict:
    """打开报告文件；正文由运行时以纯文本落盘，工具参数里只传文件名。"""
    safe = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]", "_", name)[:120] or "report.md"
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    path = ARTIFACT_DIR / safe
    if not append:
        path.write_text("", encoding="utf-8")
    size = path.stat().st_size if path.exists() else 0
    return {"path": str(path), "bytes": size, "append": bool(append),
            "note": "报告文件已打开。接下来直接用纯文本输出正文，运行时会原样落盘；写完后调用 finish_report。"}


async def finish_report() -> dict:
    """结束报告模式；之后可继续推送摘要或给最终结论。"""
    return {"ok": True, "note": "报告已收尾。"}


async def send_feishu(text: str) -> dict:
    from core.feishu import FeishuSender

    chat = db.get_kv("last_p2p_chat_id")
    if not chat:
        return {"ok": False, "error": "未找到私聊 chat_id"}
    body = (text or "")[:2800]
    task_id = _TASK_ID.get()
    task_no = _TASK_NO.get()
    prefix = f"task{task_no}:" if task_no else ""
    key = f"feishu:{prefix}{db.content_hash(body)}"
    if not db.mark_push(key, task_id, "send_feishu", body, window_hours=24):
        return {"ok": True, "duplicate": True, "chars": len(body),
                "note": "相同内容在 24 小时内已推送过，本次跳过（幂等）"}
    await FeishuSender().send_text(chat, body)
    return {"ok": True, "chars": len(body), "task_id": task_id}


async def memory_write(content: str, kind: str = "fact", importance: float = 0.6,
                       replaces: str = "") -> dict:
    """写入一条长期记忆；replaces 非空时先归档包含该关键词的旧说法（新事实覆盖旧事实）。"""
    from core import memory_view
    from memory import store as memory_store

    try:
        if replaces:
            result = await asyncio.to_thread(
                memory_store.supersede, content, replaces, kind,
                max(0.0, min(1.0, float(importance or 0.8))), "agent")
            try:
                await memory_view.a_sync()
            except Exception:
                pass
            return result
        return await asyncio.to_thread(memory_view.remember, content, kind, "agent",
                                       max(0.0, min(1.0, float(importance or 0.6))))
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


async def memory_search(query: str, limit: int = 5) -> dict:
    """检索长期记忆（SQLite FTS5 真源）。"""
    from memory import store as memory_store

    try:
        items = await asyncio.to_thread(memory_store.search, query, max(1, min(int(limit or 5), 20)))
        return {"query": query, "hits": len(items),
                "items": [{"kind": it["kind"], "content": it["content"]} for it in items]}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}


async def memory_write_many(items: list[dict]) -> dict:
    """批量写入长期记忆（每条 {content, kind?, importance?}，最多 50 条），最后统一镜像。"""
    from core import memory_view
    from memory import store as memory_store

    added: list[int] = []
    for item in (items or [])[:50]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if len(content) < 4:
            continue
        try:
            importance = float(item.get("importance") or 0.6)
        except (TypeError, ValueError):
            importance = 0.6
        memory_id = await asyncio.to_thread(
            memory_store.add_memory, content, str(item.get("kind") or "fact"),
            "agent", 0.7, max(0.0, min(1.0, importance)),
        )
        if memory_id:
            added.append(memory_id)
    try:
        await memory_view.a_sync()
    except Exception:
        pass
    return {"ok": True, "added": len(added), "ids": added[:20]}


def _domains_from_artifact(name: str) -> list[str]:
    """从产物 CSV/JSON 里直接提取域名清单（供 remember_sites 一站式使用）。"""
    import csv
    import io

    raw = (name or "").strip()
    if not raw or ".." in raw:
        return []
    path = None
    for root in ARTIFACT_ROOTS:
        cand = Path(raw) if raw.startswith("/var/lib/agent/artifacts") else root / raw
        if cand.is_file():
            path = cand
            break
    if path is None:
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    domains: list[str] = []

    def _take(value: Any) -> None:
        host = str(value or "").strip().lower()
        host = host.removeprefix("https://").removeprefix("http://").split("/")[0]
        if host and "." in host and host not in domains:
            domains.append(host)

    if path.suffix.lower() == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        fields = reader.fieldnames or []
        key = "domain" if "domain" in fields else (fields[0] if fields else "")
        # 带信号列的站点清单只取确实有 AI 友好信号的（strong=1 或 signals 非空）
        has_signal_col = "signals" in fields or "strong" in fields
        for row in reader:
            if has_signal_col:
                signals = str(row.get("signals") or "").strip()
                strong = str(row.get("strong") or "").strip().lower()
                if not signals and strong not in ("1", "true", "yes"):
                    continue
            _take(row.get(key))
    else:
        try:
            data = json.loads(text)
        except Exception:
            return []
        rows = data
        if isinstance(data, dict):
            for k in ("sites", "rows", "items", "results", "domains"):
                if isinstance(data.get(k), list):
                    rows = data[k]
                    break
        if isinstance(rows, list):
            for item in rows:
                if isinstance(item, dict):
                    _take(item.get("domain") or item.get("host") or item.get("url"))
                else:
                    _take(item)
    return domains


def _categories_from_artifact(name: str) -> dict[str, str]:
    """从 CSV 站点清单里读取 domain→category 映射（用于缺简介时的兜底描述）。"""
    import csv
    import io

    raw = (name or "").strip()
    if not raw or ".." in raw:
        return {}
    path = None
    for root in ARTIFACT_ROOTS:
        cand = Path(raw) if raw.startswith("/var/lib/agent/artifacts") else root / raw
        if cand.is_file():
            path = cand
            break
    if path is None or path.suffix.lower() != ".csv":
        return {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        reader = csv.DictReader(fh)
        if "domain" not in (reader.fieldnames or []) or "category" not in (reader.fieldnames or []):
            return {}
        return {
            str(r.get("domain") or "").strip().lower(): str(r.get("category") or "").strip()
            for r in reader if str(r.get("domain") or "").strip()
        }


async def remember_sites(domains: list[str] | None = None, note: str = "",
                         artifact: str = "") -> dict:
    """一站式：批量取站点标题/描述并逐条写入长期记忆，标注仅面向 AI 读取的站点。

    domains 与 artifact 二选一：artifact 指向服务器产物（CSV/JSON），
    工具会自行解析域名并分批处理，避免模型重复读取大文件。
    """
    from core import memory_view
    from memory import store as memory_store

    hosts: list[str] = []
    for d in (domains or []):
        host = str(d).strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
        if host and "." in host and host not in hosts:
            hosts.append(host)
    if artifact:
        for host in await asyncio.to_thread(_domains_from_artifact, artifact):
            if host not in hosts:
                hosts.append(host)
    if not hosts:
        return {"ok": False, "error": "没有可处理的域名（domains 为空且 artifact 未解析出域名）"}

    cats = await asyncio.to_thread(_categories_from_artifact, artifact) if artifact else {}

    # 已在长期记忆里的域名直接跳过，避免重复抓取和重复写入
    with db.connect() as conn:
        known = {
            str(r["content"]).split("：", 1)[0].strip().lower().removeprefix("www.")
            for r in conn.execute("SELECT content FROM memories WHERE archived=0").fetchall()
        }
    pending = [h for h in hosts if h.removeprefix("www.") not in known]
    skipped = len(hosts) - len(pending)
    if not pending:
        return {"ok": True, "requested": len(hosts), "added": 0, "skipped_existing": skipped,
                "ai_only": [], "profiles": [],
                "note": "这些站点已在长期记忆中，未重复写入"}

    profiles: list[dict] = []
    for i in range(0, len(pending), 40):
        chunk = pending[i:i + 40]
        profiles.extend((await site_profiles(chunk)).get("items") or [])

    added = 0
    ai_only: list[str] = []
    for p in profiles:
        desc = (p.get("description") or p.get("title") or "").strip()
        if not desc:
            cat = (cats or {}).get(p["domain"], "").strip()
            desc = (f"{cat} 类站点（官网未提供可读简介）" if cat
                    else "官网未提供可读简介")
        flag = ""
        if p.get("ai_only"):
            ai_only.append(p["domain"])
            flag = "【仅面向 AI 读取：提供 llms.txt，且 robots 限制人类抓取】"
        elif p.get("llms_txt"):
            flag = "【提供 llms.txt，对 AI 读取友好】"
        content = f"{p['domain']}：{desc[:120]}{flag}"
        if note:
            content = f"{content}（{note[:40]}）"
        mid = await asyncio.to_thread(
            memory_store.add_memory, content, "fact", "agent", 0.7,
            0.8 if p.get("ai_only") else 0.6,
        )
        if mid:
            added += 1
    try:
        await memory_view.a_sync()
    except Exception:
        pass
    return {"ok": True, "requested": len(hosts), "added": added, "skipped_existing": skipped,
            "ai_only": ai_only,
            "profiles": [{"domain": p["domain"], "title": p["title"]} for p in profiles]}



ARTIFACT_ROOTS = [Path("/var/lib/agent/artifacts/agent"), Path("/var/lib/agent/artifacts")]


async def read_artifact(name: str, start_line: int = 1, lines: int = 40,
                        query: str = "", section: str = "",
                        limit: int | None = None) -> dict:
    """分段读取产物：按行翻页、按关键词找命中行、按标题取整段。

    每次最多返回约 2400 字，并明确告知总行数、本次范围与下一段起点，
    不再出现「整篇塞进去后被截断」的情况。
    """
    raw = (name or "").strip()
    if not raw or ".." in raw:
        return {"error": "name 非法"}
    candidates = [Path(raw)] if raw.startswith("/var/lib/agent/artifacts") else [r / raw for r in ARTIFACT_ROOTS]
    path = None
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except Exception:
            continue
        if str(resolved).startswith("/var/lib/agent/artifacts") and resolved.is_file():
            path = resolved
            break
    if path is None:
        return {"error": f"未找到产物 {raw}"}

    text = path.read_text(encoding="utf-8", errors="replace")
    all_lines = text.splitlines()
    total_lines, total_chars = len(all_lines), len(text)
    budget = max(600, min(int(limit or 2400), 2600))
    if lines:
        lines = max(1, min(int(lines), 200))
    base = {"name": path.name, "path": str(path), "total_lines": total_lines,
            "total_chars": total_chars}

    if section:
        start, level = None, 6
        for i, line in enumerate(all_lines):
            if line.lstrip().startswith("#") and section in line:
                start = i
                level = len(line) - len(line.lstrip("#"))
                break
        if start is None:
            return {**base, "error": f"没有找到标题含「{section}」的段落",
                    "headings": [l[:80] for l in all_lines if l.lstrip().startswith("#")][:20]}
        end = total_lines
        for j in range(start + 1, total_lines):
            s = all_lines[j]
            if s.lstrip().startswith("#") and (len(s) - len(s.lstrip("#"))) <= level:
                end = j
                break
        collected, used = [], 0
        for i in range(start, end):
            line = all_lines[i][:300]
            if collected and used + len(line) + 1 > budget:
                break
            collected.append(line)
            used += len(line) + 1
        return {**base, "section": section, "start_line": start + 1,
                "end_line": start + len(collected), "returned_lines": len(collected),
                "has_more": start + len(collected) < end,
                "next_start_line": start + len(collected) + 1,
                "content": "\n".join(collected)}

    if query:
        q = query.lower()
        hits = [{"line": i + 1, "text": all_lines[i][:300]}
                for i in range(total_lines) if q in all_lines[i].lower()]
        out, used = [], 0
        for hit in hits[:lines]:
            if out and used + len(hit["text"]) + 1 > budget:
                break
            out.append(hit)
            used += len(hit["text"]) + 1
        return {**base, "query": query, "total_matches": len(hits),
                "returned": len(out), "has_more": len(out) < len(hits),
                "next_start_line": (out[-1]["line"] + 1) if out else 1,
                "matches": out}

    start = max(1, int(start_line or 1))
    if start > total_lines:
        return {**base, "error": f"start_line 超出总行数（{total_lines}）"}
    collected, used, i = [], 0, start - 1
    while i < total_lines:
        line = all_lines[i][:300]
        if collected and used + len(line) + 1 > budget:
            break
        collected.append(line)
        used += len(line) + 1
        i += 1
    return {**base, "start_line": start, "end_line": i,
            "returned_lines": len(collected), "has_more": i < total_lines,
            "next_start_line": i + 1, "content": "\n".join(collected)}


async def site_profiles(domains: list[str]) -> dict:
    """批量获取站点标题/描述，并判断是否只面向 AI 读取（llms.txt + robots 限制人类）。"""
    hosts: list[str] = []
    for d in (domains or [])[:40]:
        host = str(d).strip().lower()
        host = host.removeprefix("https://").removeprefix("http://").split("/")[0]
        if host and "." in host and host not in hosts:
            hosts.append(host)

    async def _one(f: Fetcher, host: str) -> dict:
        base = f"https://{host}"
        home = await f.get(base)
        meta = page_meta(home.text) if home.text else {"title": "", "description": ""}
        llms = await f.get(base + "/llms.txt")
        robots = await f.get(base + "/robots.txt")
        llms_ok = llms.status == 200 and "html" not in (llms.content_type or "").lower()
        rb = (robots.text or "")[:6000].lower()
        blocks_humans = bool(re.search(r"user-agent:\s*\*[^\n]*\n(?:[^\n]*\n){0,4}?\s*disallow:\s*/\s*(?:\n|$)", rb))
        return {
            "domain": host,
            "title": html.unescape((meta.get("title") or ""))[:120],
            "description": html.unescape((meta.get("description") or ""))[:180],
            "llms_txt": llms_ok,
            "robots_blocks_humans": blocks_humans,
            "ai_only": bool(llms_ok and blocks_humans),
        }

    sem = asyncio.Semaphore(10)

    async def _guarded(f: Fetcher, host: str) -> dict:
        async with sem:
            return await _one(f, host)

    async with Fetcher(concurrency=16, timeout=8.0) as f:
        items = list(await asyncio.gather(*[_guarded(f, h) for h in hosts]))
    return {"requested": len(hosts), "items": items}


async def browse_page(url: str, screenshot: bool = True, wait_ms: int = 1200,
                      proxy: str = "") -> dict:
    """用无头浏览器渲染页面并截图，返回标题/正文/截图路径（失败给诊断）。

    proxy 非空时经该 HTTP 代理访问（例如服务器到本机 Clash 的隧道出口）。
    """
    from tools.diagnose import classify

    url = str(url or "").strip()
    if not url.startswith("http"):
        return {"error": "url 必须以 http 开头", **classify("invalid url")}
    try:
        from browser import session as browser

        async def _once():
            return await browser.render(url, screenshot=bool(screenshot),
                                        wait_ms=max(0, min(int(wait_ms or 0), 8000)),
                                        proxy=str(proxy or "") or None)

        r = await _once()
        # 网络/超时类瞬时失败自动重试一次，减少“截图拿不到”的手动重来
        if r.get("error") and any(k in r["error"].lower() for k in ("timeout", "net", "conn")):
            r = await _once()
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"url": url, "error": err, **classify(err)}
    if r.get("error"):
        return {"url": url, "error": r["error"], **classify(r["error"])}
    return {"url": url, "final_url": r.get("final_url"), "title": r.get("title"),
            "text": r.get("text"), "html_len": r.get("html_len"),
            "screenshot": r.get("screenshot"), "elapsed": r.get("elapsed"),
            "note": "截图已落盘；正文为渲染后可见文本前 4000 字"}


async def browser_act(url: str = "", steps: list | None = None, screenshot: bool = True,
                      timeout_ms: int = 25000, reset: bool = False,
                      proxy: str = "") -> dict:
    """在复用页面里按步骤点击/输入/上传/提交；登录态跨调用保持，末尾截图留证。

    默认复用同一浏览器上下文：上一次登录/填表产生的 cookie 会延续到下一次调用，
    便于多步注册流程拆分调用；reset=True 丢弃旧会话重建；proxy 非空时该会话走指定代理。
    steps 示例：[{"op":"fill","selector":"#q","text":"x"},
                 {"op":"press","key":"Enter"},
                 {"op":"click","text":"登录"},
                 {"op":"upload","selector":"input[type=file]","file":"/path/a.png"}]
    """
    from tools.diagnose import classify

    steps = steps or []
    if not isinstance(steps, list) or not steps:
        return {"error": "steps 不能为空", **classify("steps empty")}
    if url and not str(url).startswith("http"):
        return {"error": "url 必须以 http 开头", **classify("invalid url")}
    try:
        from browser import session as browser

        r = await browser.interact(str(url or ""), steps=steps, screenshot=bool(screenshot),
                                   timeout_ms=max(3000, min(int(timeout_ms or 25000), 60000)),
                                   reset=bool(reset), proxy=str(proxy or "") or None)
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"error": err, **classify(err)}
    if not r.get("ok"):
        errs = r.get("errors") or []
        first = (errs[0].get("error") if errs else "") or "浏览器动作失败"
        return {**r, "error": first, **classify(first)}
    return r


def _smtp_config() -> dict:
    """从环境变量取 SMTP 配置；缺 SMTP_HOST 时按 IMAP_HOST 推断同一主机。

    服务器为本地 Postfix(127.0.0.1:25) + Dovecot(127.0.0.1:143) 时走本地中继，
    无需 TLS/登录；公网服务商则用 465(SSL) 或 587(STARTTLS) 并登录。
    """
    host = os.getenv("SMTP_HOST", "").strip() or os.getenv("IMAP_HOST", "").strip()
    user = os.getenv("SMTP_USER", "").strip() or os.getenv("IMAP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "") or os.getenv("IMAP_PASSWORD", "")
    local = host in ("127.0.0.1", "localhost", "::1")
    explicit_port = int(os.getenv("SMTP_PORT", "0") or 0)
    if explicit_port:
        port = explicit_port
    elif local:
        port = 25
    else:
        port = 465 if os.getenv("SMTP_SSL", "1") != "0" else 587
    sender = (os.getenv("SMTP_FROM", "").strip() or os.getenv("RESEND_FROM", "").strip()
              or user)
    return {"host": host, "port": port, "user": user, "password": password,
            "sender": sender, "ssl": port == 465, "local": local,
            "auth": bool(user and password and not local)}


async def send_email(to: str, subject: str, body: str,
                     attachments: list | None = None) -> dict:
    """通过 SMTP 发信（可带附件）；未配置发信凭据时明确报环境限制，不静默失败。"""
    import smtplib
    from email.message import EmailMessage

    from tools.diagnose import classify

    recipients = [str(x).strip() for x in (to if isinstance(to, (list, tuple)) else [to]) if str(x).strip()]
    if not recipients or not any("@" in r for r in recipients):
        return {"error": "收件人无效", **classify("invalid recipient")}
    cfg = _smtp_config()
    if not cfg["host"] or not cfg["sender"]:
        return {"error": "未配置 SMTP 发信宿主/发件地址（SMTP_HOST/SMTP_FROM 或 IMAP_*）",
                **classify("config missing smtp credential"),
                "missing": ["SMTP_HOST", "SMTP_FROM"]}
    msg = EmailMessage()
    msg["From"] = cfg["sender"]
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = str(subject or "")[:200]
    msg.set_content(str(body or ""))
    attached = []
    for path in attachments or []:
        p = Path(str(path))
        if not p.is_file():
            continue
        import mimetypes

        ctype, _ = mimetypes.guess_type(p.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)
        attached.append(p.name)

    def _send() -> dict:
        if cfg["ssl"]:
            server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=30)
        else:
            server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=30)
            server.ehlo()
            if not cfg["local"] and cfg["port"] != 25:
                try:
                    server.starttls()
                except Exception:
                    pass
        try:
            if cfg["auth"]:
                server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:
                pass
        return {"ok": True, "to": recipients, "subject": msg["Subject"],
                "from": cfg["sender"], "attachments": attached,
                "smtp": f"{cfg['host']}:{cfg['port']}", "local_relay": cfg["local"]}

    try:
        return await asyncio.to_thread(_send)
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"error": err, **classify(err)}


async def upload_file(url: str, file_path: str, field: str = "file",
                      extra_fields: dict | None = None, headers: dict | None = None,
                      method: str = "POST") -> dict:
    """HTTP 多段文件上传（multipart/form-data）；返回状态与响应正文。"""
    from tools.diagnose import classify

    url = str(url or "").strip()
    p = Path(str(file_path or ""))
    if not url.startswith("http"):
        return {"error": "url 必须以 http 开头", **classify("invalid url")}
    if not p.is_file():
        return {"error": f"文件不存在：{p}", **classify("no such file")}
    import httpx

    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
            with p.open("rb") as fh:
                files = {str(field or "file"): (p.name, fh)}
                r = await client.request(str(method or "POST").upper(), url,
                                         data={str(k): str(v) for k, v in (extra_fields or {}).items()},
                                         files=files,
                                         headers={str(k): str(v) for k, v in (headers or {}).items()})
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"ok": False, "url": url, "error": err, **classify(err)}
    ok = 200 <= r.status_code < 300
    out = {"ok": ok, "url": url, "status": r.status_code,
           "content_type": r.headers.get("content-type", ""),
           "location": r.headers.get("location", ""),
           "body": (r.text or "")[:2000], "file": p.name}
    if not ok:
        out.update(classify(f"HTTP {r.status_code}"))
    return out


async def submit_form(url: str, fields: dict | None = None, method: str = "POST",
                      headers: dict | None = None, as_json: bool = False) -> dict:
    """提交表单（urlencoded 或 JSON），返回状态、跳转地址与响应正文。"""
    from tools.diagnose import classify

    url = str(url or "").strip()
    if not url.startswith("http"):
        return {"error": "url 必须以 http 开头", **classify("invalid url")}
    method = str(method or "POST").upper()
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            kwargs = {"json": fields or {}} if as_json else {"data": {str(k): str(v) for k, v in (fields or {}).items()}}
            r = await client.request(method, url, headers={str(k): str(v) for k, v in (headers or {}).items()}, **kwargs)
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"ok": False, "url": url, "error": err, **classify(err)}
    ok = 200 <= r.status_code < 300
    out = {"ok": ok, "url": url, "status": r.status_code,
           "location": r.headers.get("location", ""),
           "content_type": r.headers.get("content-type", ""),
           "body": (r.text or "")[:2000]}
    if not ok:
        out.update(classify(f"HTTP {r.status_code}"))
    return out


async def self_check(deep: int = 0) -> dict:
    """按口径自检伙伴库/最近一轮：数据是否真、来源是否在、有无重复、是否外推。

    deep>0 时对最近 deep 个成功名片重新抓取 card_url 核对是否为真实 JSON。
    """
    from exploration import audit

    return await audit.run(deep=max(0, min(int(deep or 0), 10)))


async def deep_explore(seed_urls: list | None = None, depth: int = 1, budget: int = 12,
                       same_domain_only: bool = True) -> dict:
    """递归探索：从给定页面或已积累的前沿继续跟进新入口，判断是否值得深挖。

    不依赖外部清单：抓页面→取标题/描述建立理解→抽取链接入队→预算内继续。
    走不通的地址记入死路，后续不再重复撞；跨域跟进需显式关闭 same_domain_only。
    """
    from tools.diagnose import classify

    try:
        from exploration import frontier

        return await frontier.expand(seed_urls=seed_urls or [], depth=depth, budget=budget,
                                     same_domain_only=bool(same_domain_only))
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"error": err, **classify(err)}


async def mastodon_post(text: str, visibility: str = "public",
                        in_reply_to: str = "") -> dict:
    """在 mastodon.au 上以「龍奕的 AI 分身」身份发布一条动态。

    凭据只从环境变量读取（MASTODON_INSTANCE / MASTODON_TOKEN），不回显 token。
    相同正文重复提交时实例会返回 422，视为已发布而非失败。
    """
    from tools.diagnose import classify

    body = (text or "").strip()
    if not body:
        return {"ok": False, "error": "text 不能为空", **classify("empty text")}
    if len(body) > 500:
        body = body[:497] + "..."
    base = (os.getenv("MASTODON_INSTANCE") or "https://mastodon.au").rstrip("/")
    token = os.getenv("MASTODON_TOKEN") or ""
    if not token:
        return {"ok": False, "error": "未配置 MASTODON_TOKEN",
                **classify("missing credential")}
    vis = visibility if visibility in ("public", "unlisted", "private", "direct") else "public"
    payload: dict[str, Any] = {"status": body, "visibility": vis}
    if in_reply_to:
        payload["in_reply_to_id"] = str(in_reply_to)
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"Authorization": f"Bearer {token}"}) as client:
            r = await client.post(f"{base}/api/v1/statuses", json=payload)
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        return {"ok": False, "error": err, **classify(err)}
    if r.status_code == 422:
        return {"ok": True, "duplicate": True, "status": 422,
                "note": "相同内容已发布过，未重复发送"}
    if not 200 <= r.status_code < 300:
        return {"ok": False, "status": r.status_code, "body": (r.text or "")[:500],
                **classify(f"HTTP {r.status_code}")}
    try:
        data = r.json()
    except Exception:
        data = {}
    return {"ok": True, "status": r.status_code, "id": data.get("id", ""),
            "url": data.get("url") or data.get("uri") or "",
            "visibility": data.get("visibility", vis),
            "created_at": data.get("created_at", ""),
            "account": base + "/@" + str(os.getenv("MASTODON_HANDLE") or "longyi_ai")}


TOOL_SPECS = {
    "web_search": {"args": {"query": "string", "limit": "int(optional,<=12)"},
                   "desc": "联网检索（Bing RSS + Hacker News），已过滤词典/新闻/字体类站点"},
    "fetch_page": {"args": {"url": "string"}, "desc": "抓取并提取网页标题/描述/正文首 1200 字"},
    "http_post": {"args": {"url": "string", "payload": "object(optional,JSON 请求体)",
                           "method": "POST|PUT|PATCH(optional)", "headers": "object(optional)",
                           "timeout": "int(optional,3-60s)"},
                  "desc": "通用 POST/JSON-RPC：带超时、同域限速、响应大小上限与错误分类（auth_required/method_not_allowed/rate_limited 等）"},
    "jsonrpc_call": {"args": {"url": "string", "method": "string",
                              "params": "object(optional)", "timeout": "int(optional)",
                              "version": "string(optional,A2A-Version)"},
                     "desc": "发 JSON-RPC 2.0 请求并校验应答（jsonrpc/id/result），用于 A2A message/send、tasks/get 与 MCP tools/list"},
    "discover_agent_cards": {"args": {"scope": "registry",
                                      "extra_domains": "array[string](optional)",
                                      "offset": "int(optional,注册表游标)",
                                      "limit": "int(optional,默认40;<=0 读全量)"},
                             "desc": "多路发现 AgentCard：注册表按 offset 翻页 + 路径变体 + 首页链接声明 + 额外域名，返回 registry_total/registry_next 与 source_stats"},
    "vendor_probe": {"args": {"vendors": "array[string](optional,域名)"},
                     "desc": "分层探测大厂可接触面：公开 MCP tools/list、AgentCard、OpenAPI；区分匿名可访问/需授权"},
    "github_repo": {"args": {"full_name": "string(owner/repo)"},
                    "desc": "GitHub 只读：仓库元数据（需 GITHUB_TOKEN）"},
    "github_issues": {"args": {"full_name": "string", "state": "open|closed|all(optional)",
                               "limit": "int(optional,<=50)"},
                      "desc": "GitHub 只读：议题列表"},
    "github_code_search": {"args": {"query": "string", "limit": "int(optional,<=30)"},
                           "desc": "GitHub 只读：代码搜索"},
    "github_search_repos": {"args": {"query": "string", "limit": "int(optional,<=30)"},
                            "desc": "GitHub 只读：仓库搜索"},
    "a2a_handshake": {"args": {"card_urls": "array[string](optional,也可用 urls/domains)"},
                      "desc": "对 AgentCard 发 A2A message/send，返回真实应答；无候选时明确返回 error"},
    "probe_sites": {"args": {"scope": "seed", "fresh": "bool(optional,丢弃断点重跑)",
                             "domains": "array[string](optional,探测外部发现的新域名)",
                             "label": "string(optional,产物文件名后缀)"},
                    "desc": "探测站点 AI 友好信号并产出逐站描述+分类型信号+两类 robots 限制；domains 用于增量探测"},
    "explore_web": {"args": {"limit": "int(optional,默认60)", "per_category": "int(optional,默认10)"},
                    "desc": "从 llms.txt 目录、MCP/A2A 注册表、Awesome 清单增量发现域名，按类别配额采样并给出覆盖率与未覆盖类别"},
    "avatar_scan": {"args": {"extra_queries": "array[string](optional,额外检索词)"},
                    "desc": "多语言 GitHub 检索 + 种子页面核验，产出个人 AI 分身实体清单（名称/在做什么/分类/链接/抓取时间）"},
    "email_list": {"args": {"limit": "int(optional,默认10)", "mailbox": "string(optional)"},
                   "desc": "列出 agent 信箱最近邮件（UID/主题/发件人/时间）"},
    "email_search": {"args": {"query": "string(optional,关键词)", "minutes": "int(optional,默认60)",
                              "limit": "int(optional,默认10)", "mailbox": "string(optional)"},
                     "desc": "按关键词/时间窗搜邮件，抽出验证码与链接"},
    "email_read": {"args": {"uid": "string(optional)", "index": "int(optional,0=最新)",
                            "mailbox": "string(optional)"},
                   "desc": "读一封邮件全文（优先 UID，否则下标），返回正文、验证码与链接"},
    "email_wait_code": {"args": {"minutes": "int(optional,默认5)", "query": "string(optional)",
                                 "interval": "int(optional,默认8s)", "mailbox": "string(optional)"},
                        "desc": "轮询等待验证码邮件，自动返回新邮件里的 4-8 位数字码（注册流程用）"},
    "mail_read": {"args": {"query": "string(optional,主题/正文关键词)",
                           "minutes": "int(optional,默认15)",
                           "limit": "int(optional,默认5)"},
                  "desc": "兼容旧名：按关键词读最近邮件，抽出验证码与链接"},
    "tool_forge": {"args": {"name": "string(小写字母开头)", "description": "string",
                            "code": "string(需含 async def run(**kwargs)->dict)",
                            "test_args": "object(optional,自测参数)",
                            "expect_key": "string(optional,自测结果必须包含的字段)",
                            "schema": "object(optional,{properties,required})"},
                   "desc": "缺工具时自写：写文件→子进程自测→通过才注册；自测失败自动回滚"},
    "tool_forge_rollback": {"args": {"name": "string"}, "desc": "回滚自造工具：注销并归档"},
    "tool_forge_list": {"args": {}, "desc": "列出自造工具"},
    "write_report": {"args": {"name": "string", "append": "bool(optional,续写已有报告)"},
                     "desc": "打开报告文件；正文用纯文本输出、由运行时落盘，不要把正文放进工具参数"},
    "finish_report": {"args": {}, "desc": "报告正文输出完毕，结束报告模式"},
    "memory_write": {"args": {"content": "string", "kind": "fact|preference|project|episode(optional)",
                              "importance": "float(optional,0-1)",
                              "replaces": "string(optional,旧说法关键词，命中即归档)"},
                     "desc": "写入一条长期记忆；replaces 非空时先把包含该关键词的旧记忆归档，实现新事实覆盖旧事实"},
    "memory_search": {"args": {"query": "string", "limit": "int(optional,<=20)"},
                      "desc": "检索长期记忆（SQLite FTS5）"},
    "memory_write_many": {"args": {"items": "array[{content,kind?,importance?}](<=50)"},
                          "desc": "批量写入长期记忆，最后统一镜像飞书视图"},
    "read_artifact": {"args": {"name": "string", "start_line": "int(optional)",
                               "lines": "int(optional,<=200)",
                               "query": "string(optional,按关键词找命中行)",
                               "section": "string(optional,按标题取整段)"},
                      "desc": "分段读取产物：按行翻页/关键词命中/按标题取段；返回总行数、本次范围与下一段起点，不会整篇截断"},
    "site_profiles": {"args": {"domains": "array[string](<=40)"},
                      "desc": "批量获取站点标题/描述，并标注 llms.txt 与 robots 限制人类的情况"},
    "remember_sites": {"args": {"artifact": "string(optional,产物文件名)",
                                "domains": "array[string](optional,<=40)",
                                "note": "string(optional)"},
                       "desc": "一站式把站点写入长期记忆：传 artifact 可直接解析 CSV/JSON 全量域名并分批处理，自动标注仅面向 AI 读取的站点"},
    "send_feishu": {"args": {"text": "string(<=2800字)"}, "desc": "把最终摘要推送用户飞书（整个任务最多 3 次）"},
    "browse_page": {"args": {"url": "string", "screenshot": "bool(optional)",
                             "wait_ms": "int(optional)", "proxy": "string(optional,HTTP代理)"},
                    "desc": "无头浏览器渲染页面并截图，返回标题/正文/截图路径；proxy 可走指定代理；失败给诊断"},
    "browser_act": {"args": {"url": "string(optional)", "steps": "array[op...]",
                             "screenshot": "bool(optional)", "timeout_ms": "int(optional)",
                             "reset": "bool(optional,丢弃旧会话)",
                             "proxy": "string(optional,HTTP代理)"},
                    "desc": "复用页面的点击/输入/滚动/上传/提交，登录态跨调用保持；可走指定代理；每步失败重试两次"},
    "send_email": {"args": {"to": "string|array", "subject": "string", "body": "string",
                            "attachments": "array[本地路径](optional)"},
                   "desc": "SMTP 发信（可带附件）；未配置发信凭据时如实报环境限制"},
    "upload_file": {"args": {"url": "string", "file_path": "string", "field": "string(optional)",
                             "extra_fields": "object(optional)", "headers": "object(optional)",
                             "method": "string(optional)"},
                    "desc": "multipart/form-data 文件上传，返回状态与响应正文"},
    "submit_form": {"args": {"url": "string", "fields": "object(optional)",
                             "method": "string(optional)", "headers": "object(optional)",
                             "as_json": "bool(optional)"},
                    "desc": "提交表单（urlencoded 或 JSON），返回状态/跳转/正文"},
    "self_check": {"args": {"deep": "int(optional,0-10)"},
                   "desc": "按口径自检：数据真实性/来源是否在/有无重复/是否外推；deep>0 抽样重抓 card_url 核对"},
    "deep_explore": {"args": {"seed_urls": "array[string](optional)", "depth": "int(optional,0-3)",
                              "budget": "int(optional,1-40)",
                              "same_domain_only": "bool(optional,默认true)"},
                     "desc": "递归探索：从页面/前沿跟进新入口，判断是否值得深挖，死路记录不重撞；不依赖外部清单"},
    "mastodon_post": {"args": {"text": "string(<=500字)", "visibility": "public|unlisted|private|direct(optional)",
                               "in_reply_to": "string(optional,回复的嘟文id)"},
                      "desc": "以「龍奕的 AI 分身」身份在 mastodon.au 发布动态（凭据取自环境变量，重复内容自动去重）"},
}

# 原生 function calling 用的 JSON Schema：(properties, required)
TOOL_PARAMS = {
    "web_search": ({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"]),
    "fetch_page": ({"url": {"type": "string"}}, ["url"]),
    "http_post": ({"url": {"type": "string"}, "payload": {"type": "object"},
                   "method": {"type": "string"}, "headers": {"type": "object"},
                   "timeout": {"type": "integer"}}, ["url"]),
    "jsonrpc_call": ({"url": {"type": "string"}, "method": {"type": "string"},
                      "params": {"type": "object"}, "timeout": {"type": "integer"},
                      "version": {"type": "string"}}, ["url", "method"]),
    "discover_agent_cards": ({"scope": {"type": "string"},
                              "extra_domains": {"type": "array", "items": {"type": "string"}},
                              "offset": {"type": "integer"}, "limit": {"type": "integer"}}, []),
    "vendor_probe": ({"vendors": {"type": "array", "items": {"type": "string"}}}, []),
    "github_repo": ({"full_name": {"type": "string"}}, ["full_name"]),
    "github_issues": ({"full_name": {"type": "string"},
                       "state": {"type": "string", "enum": ["open", "closed", "all"]},
                       "limit": {"type": "integer"}}, ["full_name"]),
    "github_code_search": ({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"]),
    "github_search_repos": ({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"]),
    "a2a_handshake": ({"card_urls": {"type": "array", "items": {"type": "string"}}}, []),
    "probe_sites": ({"scope": {"type": "string"}, "fresh": {"type": "boolean"},
                     "domains": {"type": "array", "items": {"type": "string"}},
                     "label": {"type": "string"}}, []),
    "explore_web": ({"limit": {"type": "integer"}, "per_category": {"type": "integer"}}, []),
    "avatar_scan": ({"extra_queries": {"type": "array", "items": {"type": "string"}}}, []),
    "email_list": ({"limit": {"type": "integer"}, "mailbox": {"type": "string"}}, []),
    "email_search": ({"query": {"type": "string"}, "minutes": {"type": "integer"},
                      "limit": {"type": "integer"}, "mailbox": {"type": "string"}}, []),
    "email_read": ({"uid": {"type": "string"}, "index": {"type": "integer"},
                    "mailbox": {"type": "string"}}, []),
    "email_wait_code": ({"minutes": {"type": "integer"}, "query": {"type": "string"},
                         "interval": {"type": "integer"}, "mailbox": {"type": "string"}}, []),
    "mail_read": ({"query": {"type": "string"}, "minutes": {"type": "integer"},
                   "limit": {"type": "integer"}}, []),
    "tool_forge": ({"name": {"type": "string"}, "description": {"type": "string"},
                    "code": {"type": "string"},
                    "test_args": {"type": "object"},
                    "expect_key": {"type": "string"},
                    "schema": {"type": "object"}},
                   ["name", "description", "code"]),
    "tool_forge_rollback": ({"name": {"type": "string"}}, ["name"]),
    "tool_forge_list": ({}, []),
    "write_report": ({"name": {"type": "string"}, "append": {"type": "boolean"}}, ["name"]),
    "finish_report": ({}, []),
    "memory_write": ({"content": {"type": "string"},
                      "kind": {"type": "string", "enum": ["fact", "preference", "project", "episode"]},
                      "importance": {"type": "number"},
                      "replaces": {"type": "string"}}, ["content"]),
    "memory_search": ({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"]),
    "memory_write_many": ({"items": {"type": "array", "items": {"type": "object"}}}, ["items"]),
    "read_artifact": ({"name": {"type": "string"}, "start_line": {"type": "integer"},
                       "lines": {"type": "integer"}, "query": {"type": "string"},
                       "section": {"type": "string"}}, ["name"]),
    "site_profiles": ({"domains": {"type": "array", "items": {"type": "string"}}}, ["domains"]),
    "remember_sites": ({"artifact": {"type": "string"},
                        "domains": {"type": "array", "items": {"type": "string"}},
                        "note": {"type": "string"}}, []),
    "send_feishu": ({"text": {"type": "string"}}, ["text"]),
    "browse_page": ({"url": {"type": "string"}, "screenshot": {"type": "boolean"},
                     "wait_ms": {"type": "integer"}, "proxy": {"type": "string"}}, ["url"]),
    "browser_act": ({"url": {"type": "string"},
                     "steps": {"type": "array", "items": {"type": "object"}},
                     "screenshot": {"type": "boolean"},
                     "timeout_ms": {"type": "integer"},
                     "reset": {"type": "boolean"},
                     "proxy": {"type": "string"}}, ["steps"]),
    "send_email": ({"to": {"type": "string"}, "subject": {"type": "string"},
                    "body": {"type": "string"},
                    "attachments": {"type": "array", "items": {"type": "string"}}},
                   ["to", "subject", "body"]),
    "upload_file": ({"url": {"type": "string"}, "file_path": {"type": "string"},
                     "field": {"type": "string"}, "extra_fields": {"type": "object"},
                     "headers": {"type": "object"}, "method": {"type": "string"}},
                    ["url", "file_path"]),
    "submit_form": ({"url": {"type": "string"}, "fields": {"type": "object"},
                     "method": {"type": "string"}, "headers": {"type": "object"},
                     "as_json": {"type": "boolean"}}, ["url"]),
    "self_check": ({"deep": {"type": "integer"}}, []),
    "deep_explore": ({"seed_urls": {"type": "array", "items": {"type": "string"}},
                      "depth": {"type": "integer"}, "budget": {"type": "integer"},
                      "same_domain_only": {"type": "boolean"}}, []),
    "mastodon_post": ({"text": {"type": "string"},
                       "visibility": {"type": "string", "enum": ["public", "unlisted", "private", "direct"]},
                       "in_reply_to": {"type": "string"}}, ["text"]),
}

TOOL_FUNCS = {
    "web_search": web_search,
    "fetch_page": fetch_page,
    "http_post": http_post,
    "jsonrpc_call": jsonrpc_call,
    "discover_agent_cards": discover_agent_cards,
    "vendor_probe": vendor_probe,
    "github_repo": github_repo,
    "github_issues": github_issues,
    "github_code_search": github_code_search,
    "github_search_repos": github_search_repos,
    "a2a_handshake": a2a_handshake,
    "probe_sites": probe_sites,
    "explore_web": explore_web,
    "avatar_scan": avatar_scan,
    "mail_read": mail_read,
    "email_list": email_list,
    "email_search": email_search,
    "email_read": email_read,
    "email_wait_code": email_wait_code,
    "tool_forge": tool_forge,
    "tool_forge_rollback": tool_forge_rollback,
    "tool_forge_list": tool_forge_list,
    "write_report": write_report,
    "finish_report": finish_report,
    "memory_write": memory_write,
    "memory_search": memory_search,
    "memory_write_many": memory_write_many,
    "read_artifact": read_artifact,
    "site_profiles": site_profiles,
    "remember_sites": remember_sites,
    "send_feishu": send_feishu,
    "browse_page": browse_page,
    "browser_act": browser_act,
    "send_email": send_email,
    "upload_file": upload_file,
    "submit_form": submit_form,
    "self_check": self_check,
    "deep_explore": deep_explore,
    "mastodon_post": mastodon_post,
}
