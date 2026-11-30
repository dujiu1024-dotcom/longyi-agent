"""来访者识别：IP 归属与机构、反向解析、UA 客户端、行为分类、已知名片匹配。

第三方只用 ip-api.com 的免费接口（无需 key，45 次/分钟），反解走系统 DNS；
识别不出就留空，页面显示「未识别」，不做任何推断。
"""

import ipaddress
import json
import socket
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from core import db

IP_API = ("http://ip-api.com/json/{ip}?fields=status,message,country,countryCode,"
          "regionName,city,isp,org,as,asname,hosting,proxy,mobile")
IPINFO = "https://ipinfo.io/{ip}/json"
DOMAIN_MAP_KEY = "visitor_domain_ips"


def _ensure_table() -> None:
    try:
        with db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS visitor_profiles ("
                "ip TEXT PRIMARY KEY, data TEXT NOT NULL,"
                " updated_at TEXT DEFAULT (datetime('now')))")
    except Exception:
        pass


_ensure_table()

UA_RULES = [    ("GPTBot", "OpenAI 爬虫"), ("OAI-SearchBot", "OpenAI 搜索爬虫"),
    ("ChatGPT-User", "ChatGPT 用户请求"), ("ClaudeBot", "Anthropic 爬虫"),
    ("Claude-Web", "Claude 抓取"), ("PerplexityBot", "Perplexity 爬虫"),
    ("Googlebot", "Google 爬虫"), ("bingbot", "Bing 爬虫"),
    ("Applebot", "Apple 爬虫"), ("YandexBot", "Yandex 爬虫"),
    ("Bytespider", "字节爬虫"), ("python-requests", "Python 请求"),
    ("aiohttp", "Python 异步请求"), ("Go-http-client", "Go 客户端"),
    ("node-fetch", "Node 请求"), ("axios", "Node 请求"),
    ("okhttp", "Java 客户端"), ("curl", "curl"), ("Wget", "wget"),
]


def classify(method: str, path: str) -> str:
    p = (path or "").lower()
    if "agent-card" in p or p.startswith("/.well-known"):
        return "card"
    if p.startswith("/a2a"):
        return "a2a"
    if p.startswith("/llms.txt") or p.startswith("/openapi.json") or p.startswith("/sitemap"):
        return "discovery"
    if p.startswith("/api/") or p == "/partners.json":
        return "data"
    return "page"


def behavior_text(kind: str, lang: str = "zh") -> str:
    table = {
        "card": ("抓取名片", "Fetched AgentCard"),
        "a2a": ("发起 A2A", "Called A2A"),
        "discovery": ("读取发现文件", "Read discovery file"),
        "data": ("读取数据", "Read data"),
        "page": ("浏览页面", "Browsed page"),
    }
    zh, en = table.get(kind, table["page"])
    return en if lang == "en" else zh


def client_from_ua(ua: str) -> str:
    low = (ua or "").lower()
    for needle, label in UA_RULES:
        if needle.lower() in low:
            return label
    return ""


def is_private(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return (addr.is_private or addr.is_loopback or addr.is_reserved
            or addr.is_link_local or addr.is_multicast)


def _rdns(ip: str) -> str:
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        name = ex.submit(socket.gethostbyaddr, ip).result(timeout=1.5)[0]
        return name.rstrip(".").lower()
    except Exception:
        return ""
    finally:
        ex.shutdown(wait=False)


def lookup_ip(ip: str) -> dict:
    req = urllib.request.Request(
        IP_API.format(ip=ip),
        headers={"User-Agent": "atlas-visitor-lookup/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.load(resp)
        if data.get("status") == "success":
            return {
                "source": "ip-api.com",
                "country": data.get("country") or "",
                "country_code": data.get("countryCode") or "",
                "region": data.get("regionName") or "",
                "city": data.get("city") or "",
                "isp": data.get("isp") or "",
                "org": data.get("org") or "",
                "asn": data.get("as") or "",
                "as_name": data.get("asname") or "",
                "hosting": bool(data.get("hosting")),
                "proxy": bool(data.get("proxy")),
                "mobile": bool(data.get("mobile")),
            }
    except Exception:
        pass
    # 备用：ipinfo.io 免 token 接口，org 形如 "AS15169 Google LLC"
    try:
        req = urllib.request.Request(
            IPINFO.format(ip=ip),
            headers={"User-Agent": "atlas-visitor-lookup/1.0"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            info = json.load(resp)
        if info and not info.get("bogon"):
            org = info.get("org") or ""
            asn, _, as_name = org.partition(" ")
            return {
                "source": "ipinfo.io",
                "country": info.get("country") or "",
                "country_code": info.get("country") or "",
                "region": info.get("region") or "",
                "city": info.get("city") or "",
                "isp": org,
                "org": as_name or org,
                "asn": asn,
                "as_name": as_name,
                "hosting": False, "proxy": False, "mobile": False,
            }
    except Exception as exc:
        return {"error": str(exc)[:120]}
    return {"error": "lookup failed"}


def _load_domain_map() -> dict:
    try:
        return json.loads(db.get_kv(DOMAIN_MAP_KEY, "{}") or "{}")
    except Exception:
        return {}


def build_domain_map() -> dict:
    """把已知可合作对象的域名解析成 IP，用于反查来访者名字（缓存到 kv）。"""
    rows = []
    try:
        with db.connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT domain,name,card_url,endpoint FROM contacts"
                " WHERE status='ok' AND domain != ''").fetchall()]
    except Exception:
        rows = []

    def resolve(row):
        domain = (row.get("domain") or "").strip().lower()
        if not domain:
            return []
        try:
            infos = socket.getaddrinfo(domain, None, proto=socket.IPPROTO_TCP)
        except Exception:
            return []
        seen = {}
        for info in infos:
            ip = info[4][0]
            if is_private(ip):
                continue
            seen[ip] = {"name": row.get("name") or domain, "domain": domain}
        return list(seen.items())

    mapping: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for pairs in pool.map(resolve, rows):
            for ip, meta in pairs:
                mapping[ip] = meta
    db.set_kv(DOMAIN_MAP_KEY, json.dumps(mapping, ensure_ascii=False))
    return mapping


def match_name(ip: str, rdns: str) -> tuple[str, str, str]:
    """返回 (名字, 域名, 证据)；对不上就返回空值。"""
    mapping = _load_domain_map()
    hit = mapping.get(ip)
    if hit:
        return hit.get("name") or "", hit.get("domain") or "", "resolved-domain"
    if rdns:
        try:
            with db.connect() as conn:
                rows = conn.execute(
                    "SELECT name,domain FROM contacts WHERE status='ok' AND domain != ''"
                ).fetchall()
        except Exception:
            rows = []
        for row in rows:
            domain = (row["domain"] or "").lower()
            if domain and (rdns == domain or rdns.endswith("." + domain)):
                return row["name"] or domain, domain, "rdns"
    return "", "", ""


def _fresh(updated_at: str, days: int = 7) -> bool:
    from datetime import datetime, timedelta, timezone
    try:
        ts = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    except Exception:
        return False
    return datetime.now(timezone.utc) - ts < timedelta(days=days)


def identify(ip: str, force: bool = False) -> dict:
    if not ip or is_private(ip):
        return {}
    stored = db.get_visitor_profiles([ip]).get(ip) or {}
    if stored and not force and _fresh(stored.get("updated_at", "")):
        return stored
    info = lookup_ip(ip)
    rdns = _rdns(ip)
    name, domain, evidence = match_name(ip, rdns)
    profile = {
        "ip": ip,
        "source": info.get("source") or ("error" if info.get("error") else "unknown"),
        "rdns": rdns,
        "name": name,
        "matched_domain": domain,
        "match_evidence": evidence,
        "client": "",
    }
    profile.update(info)
    db.save_visitor_profile(ip, profile)
    return profile


def observe(ip: str) -> None:
    """新访问到来时后台补一次识别，不阻塞请求。"""
    if not ip or is_private(ip):
        return
    stored = db.get_visitor_profiles([ip]).get(ip)
    if stored:
        return
    threading.Thread(target=identify, args=(ip,), daemon=True).start()


def backfill(limit: int = 500) -> dict:
    build_domain_map()
    sources = db.inbound_sources()[:limit]
    done, failed = 0, 0
    for row in sources:
        ip = row.get("ip") or ""
        try:
            if identify(ip, force=True):
                done += 1
            else:
                failed += 1
        except Exception:
            failed += 1
    return {"sources": len(sources), "identified": done, "skipped": failed}


if __name__ == "__main__":
    if "--backfill" in sys.argv:
        print(json.dumps(backfill(), ensure_ascii=False))
    else:
        print(json.dumps({
            "usage": "python -m exploration.visitors --backfill",
            "ddg": "ip-api.com + system DNS",
        }, ensure_ascii=False))
