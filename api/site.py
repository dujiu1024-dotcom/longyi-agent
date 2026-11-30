"""对外站点 / A2A 网关（监听 0.0.0.0:9443，明文 HTTP）。

仅暴露：公开页面、AgentCard、llms.txt、OpenAPI、状态 JSON、公开产物、
健康检查、A2A message/send 与 tasks/get。
页面数据全部从任务库与长期记忆实时读取，不做静态页。
- 应用层按 IP 限流 60 rpm，请求体 ≤32KB；
- 入站任务只做只读对话技能，不触发任何本地/系统动作（风险等级 A0）。
"""

import json
import os
import re
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from api import eco_zh, site_i18n, site_templates
from core import db, identity
from exploration import contacts as contact_store
from exploration import visitors as visitor_id

PUBLIC_URL = os.getenv("AGENT_PUBLIC_URL", "http://152.136.139.147:9443").rstrip("/")
CANONICAL_BASE = os.getenv("AGENT_CANONICAL_URL", "https://eduplay.cloud").rstrip("/")
AGENT_NAME = identity.name()
DESCRIPTION = identity.tagline()
SOCIAL_MASTODON = "https://mastodon.au/@longyi_ai"
SKILLS = [
    {
        "id": "web_research",
        "name": "深度调研",
        "description": "检索、交叉验证、输出带引用报告",
        "tags": ["research"],
        "examples": ["调研国产数据库市场格局"],
        "name_en": "Deep research",
        "description_en": "Search, cross-check and deliver cited reports",
        "examples_en": ["Research the Chinese database market"],
    },
    {
        "id": "doc_process",
        "name": "文档处理",
        "description": "解析 PDF/Word/Excel 并转换或摘要",
        "tags": ["document"],
        "examples": ["把 PDF 转成结构化 Markdown"],
        "name_en": "Document processing",
        "description_en": "Parse PDF/Word/Excel and convert or summarize",
        "examples_en": ["Convert a PDF into structured Markdown"],
    },
    {
        "id": "personal_assistant",
        "name": "个人助理",
        "description": "长期记忆、任务跟进、主动提醒",
        "tags": ["assistant", "memory"],
        "examples": ["记住我的偏好并安排明天的事项"],
        "name_en": "Personal assistant",
        "description_en": "Long-term memory, task follow-up, proactive reminders",
        "examples_en": ["Remember my preferences and plan tomorrow"],
    },
]

app = FastAPI(title=f"{AGENT_NAME} A2A", version="0.1.0",
              openapi_url=None, docs_url=None, redoc_url=None)

WATCH_PATHS = ("/.well-known/", "/a2a/", "/llms.txt", "/partners.json", "/api/state.json")


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "")


@app.middleware("http")
async def inbound_log(request: Request, call_next):
    """登记外部对 AgentCard/接口的访问；A2A POST 在处理器里单独记方法名。"""
    t0 = time.time()
    response = await call_next(request)
    try:
        path = request.url.path
        if path.startswith(WATCH_PATHS) and not path.startswith("/a2a/"):
            action = "agent_card" if "agent-card" in path else path.strip("/") or "root"
            ip = _client_ip(request)
            db.add_inbound(ip, request.method, path, response.status_code,
                           request.headers.get("user-agent", ""), action,
                           f"HTTP {response.status_code}", int((time.time() - t0) * 1000))
            visitor_id.observe(ip)
    except Exception:
        pass
    return response


_rl: dict[str, deque] = defaultdict(deque)
MAX_BODY = 32 * 1024

TZ = ZoneInfo("Asia/Shanghai")
ARTIFACT_DIR = Path(os.getenv("AGENT_ARTIFACT_DIR", "/var/lib/agent/artifacts/agent"))
STATUS_ZH = {"SUCCEEDED": "已完成", "RUNNING": "进行中", "FAILED": "失败",
             "QUEUED": "排队中", "PENDING": "待执行", "CANCELLED": "已取消"}
STATUS_TONE = {"SUCCEEDED": "ok", "FAILED": "fail", "RUNNING": "run",
               "PENDING": "idle", "QUEUED": "idle", "CANCELLED": "idle"}
SOURCE_ZH = {"feishu": "飞书", "manual": "手动触发", "a2a": "A2A 调用",
             "p0": "P0 任务", "selftest": "自检"}
PUBLIC_SUFFIX = {".md", ".csv", ".json", ".txt"}

DEFAULT_SIZE = 10          # 任务流水默认每页条数
DEFAULT_ART_SIZE = 10      # 产物列表默认每页条数
DEFAULT_ECO_SIZE = 10      # 生态盘点默认每页条数
MAX_SIZE = 100             # 单页上限，全量数据走 /api/export.json
UI_SIZES = (10, 20)        # 页面提供的每页条数选项

ECO_FILES = {
    "transcripts": ARTIFACT_DIR / "a2a-transcripts.json",
    "landscape": ARTIFACT_DIR / "avatar-landscape.json",
    "vendors": ARTIFACT_DIR / "vendor-surfaces.json",
    "peers": ARTIFACT_DIR.parent / "p0.legacy-20261130" / "peers.json",
}

TOOL_LABELS = {
    "web_search": "联网检索", "fetch_page": "抓取网页", "read_artifact": "读取产物",
    "write_report": "写报告", "report.write": "写报告", "write_artifact": "写产物",
    "report.finish": "收尾报告", "finish_report": "收尾报告", "send_feishu": "推送飞书",
    "discover_agent_cards": "发现 AgentCard", "a2a_handshake": "A2A 握手",
    "probe_sites": "站点探测", "site_profiles": "站点画像", "vendor_probe": "大厂接口探测",
    "avatar_scan": "分身生态扫描", "memory_search": "记忆检索", "remember_sites": "沉淀记忆",
    "tool_forge": "生成工具", "github_repo": "GitHub 仓库", "github_search_repos": "GitHub 搜索",
    "github_issues": "GitHub 议题", "github_code_search": "GitHub 代码检索",
    "agent.final": "收尾", "agent.guard": "自检", "llm.chat": "思考", "llm.decide": "决策",
    "p0_task_1": "任务步骤", "p0_task_2": "任务步骤", "p0_task_3": "任务步骤",
}
# 内部调度与收尾文本不进公开时间线，只展示实际工具动作。
HIDDEN_EVENTS = {"agent.guard", "agent.final", "llm.decide", "llm.chat"}

TOOL_GROUPS = [
    {"name": "公开信息调研", "desc": "联网检索、抓取网页、交叉核对，输出带出处的报告。",
     "tools": ["web_search", "fetch_page", "probe_sites", "site_profiles"]},
    {"name": "智能体生态探测", "desc": "发现并校验 AgentCard，做 A2A 握手，盘点可合作对象。",
     "tools": ["discover_agent_cards", "a2a_handshake", "avatar_scan", "vendor_probe"]},
    {"name": "报告与产物生成", "desc": "把过程整理成 Markdown / JSON / CSV，落盘可直接下载复核。",
     "tools": ["write_report", "report.write", "write_artifact", "report.finish",
               "finish_report", "read_artifact"]},
    {"name": "长期记忆", "desc": "把约定和事实沉淀成记忆，下次直接调用，不用重复交代。",
     "tools": ["memory_search", "remember_sites"]},
    {"name": "结果推送", "desc": "任务完成或失败时，通过飞书把结论和下一步推给你。",
     "tools": ["send_feishu"]},
    {"name": "GitHub 检索", "desc": "只读检索仓库、议题与代码，不改动任何仓库。",
     "tools": ["github_repo", "github_search_repos", "github_issues", "github_code_search"]},
    {"name": "工具自建", "desc": "遇到缺工具时，现场生成并接入，再继续跑任务。",
     "tools": ["tool_forge"]},
]


# ---------- 基础查询 ----------

def _query(sql: str, params: tuple = ()) -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _task_title(goal: str) -> str:
    first = (goal or "").strip().splitlines()[0] if (goal or "").strip() else ""
    return first[:80]


def _artifacts_of(plan_json: str | None) -> list[str]:
    try:
        plan = json.loads(plan_json or "{}")
    except Exception:
        return []
    items = plan.get("artifacts") or []
    return [str(x) for x in items if x]


# ---------- 时间格式化 ----------

def _parse_ts(ts: Any) -> datetime | None:
    if not ts:
        return None
    raw = str(ts).strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _fmt_local(dt: datetime | None) -> str:
    return dt.astimezone(TZ).strftime("%m-%d %H:%M") if dt else ""


def _rel(dt: datetime | None, now: datetime, lang: str = "zh") -> str:
    if not dt:
        return ""
    delta = (now - dt).total_seconds()
    if delta < 60:
        return "just now" if lang == "en" else "刚刚"
    if delta < 3600:
        n = int(delta // 60)
        return f"{n} min ago" if lang == "en" else f"{n} 分钟前"
    if delta < 86400:
        n = int(delta // 3600)
        return f"{n} h ago" if lang == "en" else f"{n} 小时前"
    if delta < 86400 * 7:
        n = int(delta // 86400)
        return f"{n} d ago" if lang == "en" else f"{n} 天前"
    return dt.astimezone(TZ).strftime("%m-%d")


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / 1024 / 1024:.1f} MB"


# ---------- 事件说明 ----------

def _json_dict(value: str | None) -> dict:
    try:
        data = json.loads(value or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _event_note(tool: str, args_json: str | None, result_json: str | None) -> str:
    args = _json_dict(args_json)
    result = _json_dict(result_json)
    if tool == "web_search":
        return str(args.get("query") or "")[:60]
    if tool == "fetch_page":
        return str(args.get("url") or "")[:70]
    if tool == "a2a_handshake":
        urls = args.get("card_urls") or []
        return f"{len(urls)} 个 AgentCard" if isinstance(urls, list) and urls else ""
    if tool == "discover_agent_cards":
        return str(args.get("scope") or "")
    if tool in ("write_report", "read_artifact", "write_artifact", "site_profiles"):
        return str(args.get("name") or args.get("url") or "")[:60]
    if tool == "send_feishu":
        return str(args.get("text") or "")[:50].replace("\n", " ")
    if tool == "agent.final":
        text = result.get("final") or args.get("final") or ""
        return str(text)[:80].replace("\n", " ")
    if tool == "memory_search":
        return str(args.get("query") or "")[:50]
    if tool == "remember_sites":
        sites = args.get("sites") or args.get("urls") or []
        return f"{len(sites)} 个站点" if isinstance(sites, list) and sites else ""
    if tool == "tool_forge":
        return str(args.get("name") or "")[:40]
    if tool.startswith("github"):
        return str(args.get("repo") or args.get("query") or "")[:60]
    return ""


# ---------- 任务与能力 ----------

def _tool_stats() -> dict[str, dict]:
    rows = _query(
        "SELECT tool, COUNT(*) AS n,"
        " SUM(CASE WHEN status='SUCCEEDED' THEN 1 ELSE 0 END) AS ok,"
        " MAX(COALESCE(ended_at, started_at)) AS last FROM task_events GROUP BY tool")
    return {r["tool"]: r for r in rows if r.get("tool")}


def _capabilities(tools: dict[str, dict], now: datetime, lang: str = "zh") -> list[dict]:
    out = []
    for group in TOOL_GROUPS:
        calls = 0
        last: datetime | None = None
        for name in group["tools"]:
            row = tools.get(name)
            if not row:
                continue
            calls += int(row.get("n") or 0)
            stamp = _parse_ts(row.get("last"))
            if stamp and (last is None or stamp > last):
                last = stamp
        if calls:
            name_en, desc_en = site_i18n.tool_group(group["name"], "en")
            out.append({
                "name": group["name"] if lang == "zh" else name_en,
                "desc": group["desc"] if lang == "zh" else desc_en,
                "calls": calls, "last_rel": _rel(last, now, lang),
            })
    return out


def _display_task(task: dict, events: list[dict], now: datetime,
                  max_events: int = 8, lang: str = "zh") -> dict:
    timeline = []
    for event in events:
        tool = str(event.get("tool") or "")
        if tool in HIDDEN_EVENTS or len(timeline) >= max_events:
            continue
        status = str(event.get("status") or "")
        tool_zh = TOOL_LABELS.get(tool, tool)
        status_zh = {"SUCCEEDED": "成功", "SKIPPED": "跳过",
                     "FAILED": "失败"}.get(status, status or "")
        timeline.append({
            "time": _fmt_local(_parse_ts(event.get("started_at"))),
            "tool": tool,
            "tool_zh": tool_zh,
            "tool_text": site_i18n.tool_text(tool, lang, tool_zh),
            "note": _event_note(tool, event.get("args_json"), event.get("result_json")),
            "status": status,
            "status_zh": status_zh,
            "status_text": (site_i18n.EVENT_STATUS_EN.get(status, status or "")
                            if lang == "en" else status_zh),
            "tone": "ok" if status == "SUCCEEDED" else ("idle" if status == "SKIPPED" else "fail"),
        })
    names: list[str] = []
    for path in _artifacts_of(task.get("plan_json")):
        name = Path(path).name
        if name not in names:
            names.append(name)
    created = _parse_ts(task.get("created_at"))
    status = task.get("status")
    return {
        "id": task.get("id"),
        "title": _task_title(task.get("goal")) or "(无标题任务)",
        "goal": task.get("goal"),
        "status": status,
        "status_zh": STATUS_ZH.get(status, status),
        "status_text": (site_i18n.status_text(status, "en") if lang == "en"
                        else STATUS_ZH.get(status, status)),
        "tone": STATUS_TONE.get(status, "idle"),
        "source": task.get("source"),
        "source_zh": SOURCE_ZH.get(task.get("source"), task.get("source") or ""),
        "source_text": (site_i18n.source_text(task.get("source"), "en") if lang == "en"
                        else SOURCE_ZH.get(task.get("source"), task.get("source") or "")),
        "created_at": task.get("created_at"),
        "created_abs": _fmt_local(created),
        "created_rel": _rel(created, now, lang),
        "updated_at": task.get("updated_at"),
        "timeline": timeline,
        "artifacts": [{"name": n, "href": f"/artifacts/{quote(n)}"} for n in names],
    }


def _task_groups() -> list[dict]:
    """按标题 + 产物把重复任务合并成一组，保留最近一次作为代表。"""
    rows = _query(
        "SELECT id, source, goal, status, plan_json, created_at, updated_at"
        " FROM tasks ORDER BY created_at DESC, id DESC")
    groups: list[dict] = []
    index: dict[tuple, dict] = {}
    for task in rows:
        title = _task_title(task.get("goal")) or "(无标题任务)"
        arts = tuple(sorted(Path(p).name for p in _artifacts_of(task.get("plan_json"))))
        key = (title, arts)
        group = index.get(key)
        if group is None:
            group = {"key": key, "count": 1, "ids": [task["id"]],
                     "latest": task, "earliest": task}
            index[key] = group
            groups.append(group)
        else:
            group["count"] += 1
            group["ids"].append(task["id"])
            group["earliest"] = task
    return groups


def _grouped_recent(limit: int, offset: int, now: datetime,
                    max_events: int = 8, lang: str = "zh",
                    groups: list[dict] | None = None) -> tuple[list[dict], int]:
    groups = _task_groups() if groups is None else groups
    picked = groups[offset:offset + limit]
    if not picked:
        return [], len(groups)
    ids = [g["latest"]["id"] for g in picked]
    marks = ",".join("?" * len(ids))
    events = _query(
        "SELECT task_id, seq, tool, args_json, result_json, status, started_at"
        f" FROM task_events WHERE task_id IN ({marks}) ORDER BY id DESC", tuple(ids))
    by_task: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        by_task[event["task_id"]].append(event)
    out = []
    for group in picked:
        task = _display_task(group["latest"], by_task.get(group["latest"]["id"], []),
                             now, max_events, lang)
        task["count"] = group["count"]
        task["task_ids"] = group["ids"]
        task["first_abs"] = _fmt_local(_parse_ts(group["earliest"].get("created_at")))
        task["last_abs"] = _fmt_local(_parse_ts(group["latest"].get("created_at")))
        out.append(task)
    return out, len(groups)


def _recent_tasks(limit: int, offset: int, now: datetime,
                  max_events: int = 8, lang: str = "zh") -> list[dict]:
    tasks = _query(
        "SELECT id, source, goal, status, plan_json, created_at, updated_at"
        " FROM tasks ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (limit, offset))
    if not tasks:
        return []
    ids = [t["id"] for t in tasks]
    marks = ",".join("?" * len(ids))
    events = _query(
        "SELECT task_id, seq, tool, args_json, result_json, status, started_at"
        f" FROM task_events WHERE task_id IN ({marks}) ORDER BY id DESC", tuple(ids))
    grouped: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        grouped[event["task_id"]].append(event)
    return [_display_task(t, grouped.get(t["id"], []), now, max_events, lang)
            for t in tasks]


def _artifact_catalog(all_tasks: list[dict], now: datetime,
                      lang: str = "zh") -> list[dict]:
    if not ARTIFACT_DIR.is_dir():
        return []
    producers: dict[str, list[str]] = defaultdict(list)
    for task in all_tasks:
        title = _task_title(task.get("goal"))
        for path in _artifacts_of(task.get("plan_json")):
            name = Path(path).name
            if title and title not in producers[name]:
                producers[name].append(title)
    items = []
    for path in ARTIFACT_DIR.iterdir():
        if not path.is_file() or path.suffix.lower() not in PUBLIC_SUFFIX:
            continue
        stat = path.stat()
        updated = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        items.append({
            "name": path.name,
            "href": f"/artifacts/{quote(path.name)}",
            "size": _human_size(stat.st_size),
            "updated_rel": _rel(updated, now, lang),
            "from": (producers.get(path.name) or [""])[0],
            "_mtime": stat.st_mtime,
        })
    items.sort(key=lambda x: x["_mtime"], reverse=True)
    for item in items:
        item.pop("_mtime", None)
    return items


def _intro_paragraphs(lang: str = "zh") -> list[str]:
    if lang == "en":
        return list(site_i18n.IDENTITY_EN["intro"])
    lines = [p.strip() for p in identity.intro_long().splitlines() if p.strip()]
    if lines and lines[0].startswith("我是"):
        lines = lines[1:]
    return lines


def _facts(lang: str = "zh") -> dict:
    if lang == "en":
        return dict(site_i18n.IDENTITY_EN["facts"])
    return identity.self_facts()


def _skills_payload(lang: str = "zh") -> list[dict]:
    out = []
    for item in SKILLS:
        if lang == "en":
            out.append({"id": item["id"], "name": item["name_en"],
                        "description": item["description_en"],
                        "tags": item["tags"], "examples": item["examples_en"]})
        else:
            out.append({"id": item["id"], "name": item["name"],
                        "description": item["description"],
                        "tags": item["tags"], "examples": item["examples"]})
    return out


def _partners(lang: str = "zh") -> list[dict]:
    try:
        items = contact_store.public_list(24)
    except Exception:
        return []
    for item in items:
        domain = item.get("domain") or ""
        item["name_zh"] = eco_zh.card_name(domain, item.get("name") or "")
        item["description_zh"] = eco_zh.card_desc(domain, item.get("description") or "")
        item["translated"] = eco_zh.card_translated(domain)
        item["name_en"] = item.get("name") or domain
        item["description_en"] = item.get("description") or ""
        item["name_text"] = (item["name_en"] if lang == "en" else item["name_zh"])
        item["description_text"] = (item["description_en"] if lang == "en"
                                    else item["description_zh"])
    return items


# ---------- 智能体生态探测 ----------
# 数据全部来自探测产物与联系人库，按文件 mtime 缓存，文件变了立即重读。

_JSON_CACHE: dict[str, tuple[float, Any]] = {}


def _load_json_file(path: Path) -> Any:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    hit = _JSON_CACHE.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return hit[1] if hit else None
    _JSON_CACHE[str(path)] = (mtime, data)
    return data


def _eco_mtime(name: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(ECO_FILES[name].stat().st_mtime, tz=timezone.utc)
    except OSError:
        return None


def _domain_of(url: Any) -> str:
    host = urlparse(str(url or "")).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _clip(text: Any, limit: int = 220) -> str:
    value = " ".join(str(text or "").split())
    return value[:limit] + ("…" if len(value) > limit else "")


def _rpc_text(body: str) -> str:
    """从 A2A 响应里取第一段文本；记录可能被截断，失败时退回正则。"""
    try:
        obj = json.loads(body or "")
        result = obj.get("result") if isinstance(obj, dict) else None
        parts = (result or {}).get("parts") if isinstance(result, dict) else None
        chunks = [str(p.get("text") or "") for p in (parts or [])
                  if isinstance(p, dict) and p.get("kind") == "text" and p.get("text")]
        if chunks:
            return _clip(" ".join(chunks))
        if isinstance(obj, dict) and obj.get("error"):
            err = obj["error"]
            message = err.get("message") if isinstance(err, dict) else err
            return _clip("错误：" + str(message or "未返回 result"))
    except Exception:
        pass
    match = re.search(r'"text"\s*:\s*"((?:\\.|[^"\\])*)', body or "")
    if match:
        raw = match.group(1)
        try:
            raw = json.loads('"' + raw + '"')
        except Exception:
            pass
        return _clip(raw)
    return _clip(body, 160)


def _eco_partner_category(row: dict) -> str:
    if str(row.get("status") or "") != "ok":
        return "未通过校验"
    named = eco_zh.partner_category(str(row.get("domain") or ""))
    if named:
        return named
    text = (str(row.get("capabilities") or "") + " " + str(row.get("tags") or "")).lower()
    if any(k in text for k in ("calcular", "custo", "cobertura", "tax", "数据")):
        return "数据服务"
    if any(k in text for k in ("read_url", "page", "markdown", "content", "extract")):
        return "内容提取"
    if any(k in text for k in ("search", "检索")):
        return "检索与问答"
    return "A2A 服务"


def _eco_partners() -> list[dict]:
    try:
        rows = _query(
            "SELECT domain, name, description, capabilities, card_url, endpoint,"
            " auth, status, last_result, first_seen, last_checked, tags FROM contacts"
            " ORDER BY CASE WHEN status='ok' THEN 0 ELSE 1 END, last_checked DESC")
    except Exception:
        return []
    out = []
    for row in rows:
        domain = row.get("domain") or ""
        caps = [c.strip() for c in str(row.get("capabilities") or "").split(",") if c.strip()]
        ok = str(row.get("status") or "") == "ok"
        category = _eco_partner_category(row)
        auth = row.get("auth") or ""
        last_result = row.get("last_result") or ""
        out.append({
            "domain": domain,
            "name": row.get("name") or domain,
            "name_zh": eco_zh.card_name(domain, row.get("name") or ""),
            "name_en": row.get("name") or domain,
            "description": _clip(row.get("description"), 400),
            "description_zh": eco_zh.card_desc(domain, row.get("description") or ""),
            "description_en": _clip(row.get("description"), 400),
            "translated": eco_zh.card_translated(domain),
            "capabilities": caps[:10],
            "capabilities_zh": [{"raw": c, "zh": eco_zh.skill_zh(domain, c)}
                                for c in caps[:10]],
            "capabilities_en": [{"raw": c, "label": c} for c in caps[:10]],
            "category": category,
            "category_en": site_i18n.partner_category(category, "en"),
            "endpoint": row.get("endpoint") or "",
            "card_url": row.get("card_url") or "",
            "auth": auth or "未拿到",
            "auth_en": auth or "Not provided",
            "tags": str(row.get("tags") or ""),
            "status": row.get("status") or "",
            "last_result": last_result,
            "last_result_zh": eco_zh.last_result_zh(last_result),
            "last_result_en": last_result,
            "ok": ok,
            "tone": "ok" if ok else "fail",
            "status_zh": "可调用" if ok else "校验未通过",
            "status_en": "Callable" if ok else "Validation failed",
            "first_seen": _fmt_local(_parse_ts(row.get("first_seen"))),
            "last_checked": _fmt_local(_parse_ts(row.get("last_checked"))),
        })
    return out


def _eco_handshakes(partners: list[dict]) -> list[dict]:
    data = _load_json_file(ECO_FILES["transcripts"])
    if not isinstance(data, list):
        return []
    ok_domains = {p["domain"] for p in partners if p.get("ok")}
    stamp = _fmt_local(_eco_mtime("transcripts"))
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        card_url = str(item.get("card_url") or "")
        domain = _domain_of(card_url)
        body = str(item.get("response_body") or "")
        try:
            http = int(item.get("http") or 0)
        except (TypeError, ValueError):
            http = 0
        ok = http == 200 and "result" in body
        out.append({
            "domain": domain,
            "card_url": card_url,
            "endpoint": str(item.get("endpoint") or ""),
            "http": http,
            "ok": ok,
            "tone": "ok" if ok else "fail",
            "status_zh": "握手成功" if ok else "握手失败",
            "status_en": "Handshake OK" if ok else "Handshake failed",
            "reply": _rpc_text(body),
            "partner": domain in ok_domains,
            "probed_at": stamp,
        })
    return out


def _eco_peers(scan: dict) -> list[dict]:
    out = []
    for item in (scan or {}).get("peers") or []:
        if not isinstance(item, dict):
            continue
        card = item.get("card") or {}
        domain = str(item.get("domain") or "")
        skills = [str(s) for s in (card.get("skills") or [])][:8]
        caps = card.get("capabilities") or {}
        caps_zh = []
        caps_en = []
        for key in ("streaming", "pushNotifications", "stateTransitionHistory"):
            if isinstance(caps, dict) and key in caps:
                value = "支持" if caps.get(key) else "不支持"
                value_en = "Supported" if caps.get(key) else "Not supported"
            else:
                value = "未声明"
                value_en = "Not declared"
            caps_zh.append({"key": key, "label": site_i18n.cap_label(key, "zh"),
                            "value": value})
            caps_en.append({"key": key, "label": site_i18n.cap_label(key, "en"),
                            "value": value_en})
        category = str(item.get("category") or "未分类")
        out.append({
            "domain": domain,
            "name": str(card.get("name") or domain),
            "name_zh": eco_zh.card_name(domain, str(card.get("name") or "")),
            "name_en": str(card.get("name") or domain),
            "category": category,
            "category_en": site_i18n.peer_category(category, "en"),
            "description": _clip(card.get("description"), 300),
            "description_zh": _clip(eco_zh.card_desc(domain, card.get("description") or ""), 300),
            "description_en": _clip(card.get("description") or "", 300),
            "translated": eco_zh.card_translated(domain),
            "protocol_version": str(card.get("protocol_version") or "未声明"),
            "protocol_version_en": str(card.get("protocol_version") or "Not declared"),
            "skills": skills,
            "skills_zh": [{"raw": s, "zh": eco_zh.skill_zh(domain, s)} for s in skills],
            "skills_en": [{"raw": s, "label": s} for s in skills],
            "capabilities": caps if isinstance(caps, dict) else {},
            "capabilities_zh": caps_zh,
            "capabilities_en": caps_en,
            "card_url": f"https://{domain}/.well-known/agent-card.json" if domain else "",
            "service_url": str(card.get("url") or ""),
            "endpoint": str(item.get("a2a_endpoint") or ""),
            "http_status": int(item.get("http_status") or 0),
            "card_ok": bool(item.get("card_ok")),
            "a2a_result": eco_zh.result_zh(str(item.get("a2a_result") or "")),
            "a2a_result_en": site_i18n.peer_result(str(item.get("a2a_result") or ""), "en"),
            "handshake": str(item.get("handshake") or ""),
            "probed_at": str(item.get("probed_at") or ""),
        })
    return out


def _ecosystem_overview(lang: str = "zh") -> dict:
    now = datetime.now(timezone.utc)
    scan = _load_json_file(ECO_FILES["peers"])
    scan = scan if isinstance(scan, dict) else {}
    landscape = _load_json_file(ECO_FILES["landscape"])
    landscape = landscape if isinstance(landscape, dict) else {}
    vendors_data = _load_json_file(ECO_FILES["vendors"])
    vendors_data = vendors_data if isinstance(vendors_data, dict) else {}

    partners = _eco_partners()
    handshakes = _eco_handshakes(partners)
    peers = _eco_peers(scan)
    rows = [r for r in (landscape.get("rows") or []) if isinstance(r, dict)]
    cats = Counter(str(r.get("category") or "未分类") for r in rows)
    stats = scan.get("stats") or {}
    vendor_rows = [v for v in (vendors_data.get("vendors") or []) if isinstance(v, dict)]
    public_surfaces = sum(len(v.get("surfaces") or []) for v in vendor_rows)
    failures = stats.get("failures") or {}

    summary = {
        "candidates": int(stats.get("candidates") or 0),
        "card_ok": len(peers),
        "card_rate": float(stats.get("card_rate") or 0),
        "a2a_answered": int(stats.get("a2a_answered") or 0),
        "handshakes_total": len(handshakes),
        "handshakes_ok": sum(1 for h in handshakes if h["ok"]),
        "partners_total": len(partners),
        "partners_ok": sum(1 for p in partners if p["ok"]),
        "landscape_total": len(rows),
        "landscape_excluded": int(landscape.get("excluded") or 0),
        "landscape_categories": dict(cats.most_common()),
        "landscape_categories_en": {
            site_i18n.landscape_category(k, "en"): v
            for k, v in cats.most_common()},
        "vendors": len(vendor_rows),
        "vendors_public": public_surfaces,
    }
    failure_bits = ", ".join(
        f'{site_i18n.scan_failure(str(k), "en")} {v}' for k, v in failures.items())
    analysis_en = (
        f"Scanned {summary['candidates']} candidate sites; {summary['card_ok']} exposed "
        f"a parseable AgentCard ({summary['card_rate'] * 100:.0f}%). A2A handshakes "
        f"succeeded on {summary['handshakes_ok']} of {summary['handshakes_total']} endpoints. "
        f"{summary['partners_ok']} of {summary['partners_total']} contacts are callable. "
        f"The landscape has {summary['landscape_total']} verified entries "
        f"({summary['landscape_excluded']} excluded)."
        + (f" Scan failures: {failure_bits}." if failure_bits else "")
    )
    return {
        "lang": lang,
        "summary": summary,
        "handshakes": handshakes,
        "peers": peers,
        "partners": partners,
        "failure_breakdown": [
            {"reason": str(k), "count": int(v),
             "reason_en": site_i18n.scan_failure(str(k), "en")}
            for k, v in failures.items()],
        "scan": {
            "generated_at": str(scan.get("generated_at") or ""),
            "generated_at_local": _fmt_local(_parse_ts(scan.get("generated_at"))),
            "analysis": _clip(scan.get("analysis"), 700),
            "analysis_en": analysis_en,
            "fetched_at": _fmt_local(_eco_mtime("peers")),
        },
        "landscape_meta": {
            "fetched_at": str(landscape.get("fetched_at") or ""),
            "verified": int(landscape.get("verified") or len(rows)),
            "excluded": int(landscape.get("excluded") or 0),
        },
        "vendors": {
            "scanned": len(vendor_rows),
            "public_surfaces": public_surfaces,
            "anonymous": int(vendors_data.get("anonymous") or 0),
            "auth_required": int(vendors_data.get("auth_required") or 0),
            "names": [site_i18n.vendor_name(str(v.get("vendor") or ""))
                      for v in vendor_rows if v.get("vendor")],
        },
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "links": {
            "page": f"{PUBLIC_URL}/ecosystem",
            "page_en": f"{PUBLIC_URL}/ecosystem?lang=en",
            "json": f"{PUBLIC_URL}/api/ecosystem.json",
            "json_en": f"{PUBLIC_URL}/api/ecosystem.json?lang=en",
            "full": f"{PUBLIC_URL}/api/ecosystem.full.json",
            "full_en": f"{PUBLIC_URL}/api/ecosystem.full.json?lang=en",
        },
    }


def _eco_landscape_items() -> list[dict]:
    data = _load_json_file(ECO_FILES["landscape"])
    rows = data.get("rows") if isinstance(data, dict) else None
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        source = str(row.get("source") or "")
        category = str(row.get("category") or "未分类")
        out.append({
            "name": str(row.get("name") or row.get("url") or ""),
            "what": _clip(row.get("what"), 190),
            "category": category,
            "category_en": site_i18n.landscape_category(category, "en"),
            "url": str(row.get("url") or ""),
            "domain": _domain_of(row.get("url")),
            "source": "GitHub 检索" if source == "github_search" else "人工种子",
            "source_en": "GitHub search" if source == "github_search" else "Manual seeds",
            "stars": int(row.get("stars") or 0),
            "language": str(row.get("language") or ""),
            "verified_by": str(row.get("verified_by") or ""),
        })
    return out


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _eco_page_href(page: int, size: int, category: str = "",
                   lang: str = "zh") -> str:
    parts = []
    if category:
        parts.append("category=" + quote(category))
    if page > 1:
        parts.append(f"page={page}")
    if size != DEFAULT_ECO_SIZE:
        parts.append(f"size={size}")
    if lang == "en":
        parts.append("lang=en")
    query = "&".join(parts)
    return "/ecosystem" + (f"?{query}" if query else "") + "#landscape"


def _eco_api_href(page: int, size: int, category: str = "",
                  lang: str = "zh") -> str:
    parts = []
    if category:
        parts.append("category=" + quote(category))
    if page > 1:
        parts.append(f"page={page}")
    if size != DEFAULT_ECO_SIZE:
        parts.append(f"size={size}")
    if lang == "en":
        parts.append("lang=en")
    query = "&".join(parts)
    return "/api/ecosystem.json" + (f"?{query}" if query else "")


def _ecosystem(page: int = 1, size: int = DEFAULT_ECO_SIZE,
               category: str = "", include_all: bool = False,
               for_page: bool = False, lang: str = "zh") -> dict:
    overview = _ecosystem_overview(lang)
    items = _eco_landscape_items()
    counts = Counter(item["category"] for item in items)
    total_all = sum(counts.values())
    if category:
        items = [i for i in items
                 if category in (i["category"], i.get("category_en"))]
    total = len(items)
    size = _clamp_size(size)
    if include_all:
        size = max(total, 1)
        page = 1

    def link(p: int, s: int, cat: str) -> str:
        return (_eco_page_href(p, s, cat, lang) if for_page
                else _eco_api_href(p, s, cat, lang))

    pg = _pagination(total, max(1, page), size,
                     lambda p, s: link(p, s, category), "个", lang)
    offset = pg["start"] - 1 if total else 0
    land = {
        **pg,
        "items": items[offset:offset + pg["size"]],
        "category": category or None,
        "categories": dict(counts.most_common()),
        "categories_display": {
            (site_i18n.landscape_category(k, lang) if lang == "en" else k):
                v for k, v in counts.most_common()},
        "category_links": [
            {"name": (site_i18n.landscape_category(name, lang) if lang == "en" else name),
             "value": name, "count": n,
             "href": link(1, size, name),
             "current": name == category}
            for name, n in counts.most_common()
        ],
        "all_link": {"name": "All" if lang == "en" else "全部",
                     "count": total_all,
                     "href": link(1, size, ""), "current": not category},
    }
    return {**overview, "lang": lang, "landscape": land}


def _eco_lang_links(category: str, page: int, size: int,
                    lang: str) -> list[dict]:
    links = []
    for code, label in (("zh", "中文"), ("en", "English")):
        parts = []
        if category:
            parts.append("category=" + quote(category))
        if page > 1:
            parts.append(f"page={page}")
        if size != DEFAULT_ECO_SIZE:
            parts.append(f"size={size}")
        if code == "en":
            parts.append("lang=en")
        query = "&".join(parts)
        links.append({"label": label, "href": "/ecosystem" + (f"?{query}" if query else ""),
                      "current": code == lang, "code": code})
    return links


def _ecosystem_page_state(request: Request) -> dict:
    page = max(1, _safe_int(request.query_params.get("page"), 1))
    size = _clamp_size(_safe_int(request.query_params.get("size"), DEFAULT_ECO_SIZE))
    category = (request.query_params.get("category") or "").strip()[:40]
    lang = _lang(request)
    eco = _ecosystem(page, size, category, for_page=True, lang=lang)
    parts = []
    if category:
        parts.append("category=" + quote(category))
    if eco["landscape"]["page"] > 1:
        parts.append(f"page={eco['landscape']['page']}")
    if size != DEFAULT_ECO_SIZE:
        parts.append(f"size={size}")
    if lang == "en":
        parts.append("lang=en")
    query = "&".join(parts)
    eco["canonical_url"] = CANONICAL_BASE + "/ecosystem" + (f"?{query}" if query else "")
    eco["page"] = "ecosystem"
    eco["agent"] = _agent_payload(lang)
    eco["lang_links"] = _eco_lang_links(
        category, eco["landscape"]["page"], size, lang)
    return eco


def _ecosystem_api(page: int, size: int, category: str, include_all: bool,
                   lang: str = "zh") -> dict:
    eco = _ecosystem(page, size, category, include_all, lang=lang)
    parts = []
    if category:
        parts.append("category=" + quote(category))
    if eco["landscape"]["page"] > 1:
        parts.append(f"page={eco['landscape']['page']}")
    if eco["landscape"]["size"] != DEFAULT_ECO_SIZE:
        parts.append(f"size={eco['landscape']['size']}")
    if lang == "en":
        parts.append("lang=en")
    query = "&".join(parts)
    eco["schema"] = "atlas.ecosystem.v1"
    eco["links"]["self"] = PUBLIC_URL + "/api/ecosystem.json" + (f"?{query}" if query else "")
    return eco


def _clamp_size(value: int) -> int:
    return max(1, min(value, MAX_SIZE))


def _slice(total: int, page: int, size: int) -> tuple[int, int, int, int, int]:
    pages = (total + size - 1) // size if total else 0
    page = max(1, min(page, pages or 1))
    offset = (page - 1) * size
    start = offset + 1 if total else 0
    end = min(offset + size, total) if total else 0
    return page, pages, offset, start, end


def _build_stats(counts: dict, tools: dict[str, dict], artifact_total: int,
                 now: datetime) -> dict:
    status_rows = _query("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")
    by_status = {r["status"]: int(r["n"]) for r in status_rows}
    tool_calls = sum(int(r.get("n") or 0) for r in tools.values())
    first = _query("SELECT MIN(created_at) AS t FROM tasks")
    first_dt = _parse_ts(first[0]["t"]) if first else None
    return {
        "tasks_total": counts.get("tasks", 0),
        "tasks_succeeded": by_status.get("SUCCEEDED", 0),
        "tasks_failed": by_status.get("FAILED", 0),
        "memories": counts.get("memories", 0),
        "tool_calls": tool_calls,
        "tools_used": len(tools),
        "artifacts": artifact_total,
        "since": _fmt_local(first_dt)[:5] if first_dt else "",
    }


def _tasks_href(page: int, size: int, status: str = "",
                lang: str = "zh") -> str:
    parts = []
    if status and status != "all":
        parts.append("status=" + quote(status))
    if page > 1:
        parts.append(f"page={page}")
    if size != DEFAULT_SIZE:
        parts.append(f"size={size}")
    if lang == "en":
        parts.append("lang=en")
    return "/tasks" + (f"?{'&'.join(parts)}" if parts else "")


def _artifacts_href(apage: int, asize: int, ftype: str = "",
                    lang: str = "zh") -> str:
    parts = []
    if ftype:
        parts.append("type=" + quote(ftype))
    if apage > 1:
        parts.append(f"apage={apage}")
    if asize != DEFAULT_ART_SIZE:
        parts.append(f"asize={asize}")
    if lang == "en":
        parts.append("lang=en")
    return "/artifacts" + (f"?{'&'.join(parts)}" if parts else "")


def _visitors_href(page: int, size: int, kind: str = "all",
                   status: str = "all", lang: str = "zh") -> str:
    parts = []
    if kind != "all":
        parts.append("kind=" + quote(kind))
    if status != "all":
        parts.append("status=" + quote(status))
    if page > 1:
        parts.append(f"page={page}")
    if size != DEFAULT_SIZE:
        parts.append(f"size={size}")
    if lang == "en":
        parts.append("lang=en")
    return "/visitors" + (f"?{'&'.join(parts)}" if parts else "")


def _page_lang_links(path: str, lang: str, params: tuple = ()) -> list[dict]:
    links = []
    for code, label in (("zh", "中文"), ("en", "English")):
        parts = []
        for key, value in params:
            if value not in (None, ""):
                parts.append(f"{key}={quote(str(value))}")
        if code == "en":
            parts.append("lang=en")
        query = "&".join(parts)
        links.append({"label": label, "href": path + (f"?{query}" if query else ""),
                      "current": code == lang, "code": code})
    return links


def _page_numbers(page: int, pages: int) -> list[int | None]:
    if pages <= 9:
        return list(range(1, pages + 1))
    nums: list[int | None] = [1]
    low, high = max(2, page - 2), min(pages - 1, page + 2)
    if low > 2:
        nums.append(None)
    nums.extend(range(low, high + 1))
    if high < pages - 1:
        nums.append(None)
    nums.append(pages)
    return nums


def _pagination(total: int, page: int, size: int, href_fn, unit: str,
                lang: str = "zh") -> dict:
    page, pages, _, start, end = _slice(total, page, size)
    numbers = []
    for n in _page_numbers(page, pages):
        if n is None:
            numbers.append({"gap": True})
        else:
            numbers.append({"n": n, "href": href_fn(n, size), "current": n == page})
    if lang == "en":
        unit_text = "items"
        range_text = (f"{start}–{end} of {total} {unit_text}" if total else "No records")
        page_text = f"Page {page} / {pages}" if pages else ""
    else:
        range_text = (f"第 {start}–{end} {unit}，共 {total} {unit}"
                      if total else "暂无记录")
        page_text = f"第 {page} / {pages} 页" if pages else ""
    return {
        "page": page, "size": size, "total": total, "pages": pages,
        "start": start, "end": end,
        "range_text": range_text,
        "page_text": page_text,
        "prev": href_fn(page - 1, size) if page > 1 else None,
        "next": href_fn(page + 1, size) if page < pages else None,
        "numbers": numbers,
        "size_links": [{"size": s, "href": href_fn(1, s), "current": s == size}
                       for s in UI_SIZES],
    }


def _agent_payload(lang: str = "zh") -> dict:
    tagline = (site_i18n.IDENTITY_EN["tagline"] if lang == "en" else DESCRIPTION)
    return {"name": AGENT_NAME, "description": tagline,
            "owner": str(identity.load().get("owner") or "").strip(),
            "tagline": tagline, "url": PUBLIC_URL, "version": "0.1.0",
            "social": {"mastodon": SOCIAL_MASTODON},
            "lang": lang}


def _tools_payload(tools: dict[str, dict]) -> list[dict]:
    return [{"tool": name, "calls": int(row.get("n") or 0),
             "ok": int(row.get("ok") or 0), "last": row.get("last")}
            for name, row in tools.items()]


def _endpoints_payload() -> dict:
    return {
        "agent_card": f"{PUBLIC_URL}/.well-known/agent-card.json",
        "agent_card_en": f"{PUBLIC_URL}/.well-known/agent-card.json?lang=en",
        "llms_txt": f"{PUBLIC_URL}/llms.txt",
        "llms_txt_en": f"{PUBLIC_URL}/llms.txt?lang=en",
        "openapi": f"{PUBLIC_URL}/openapi.json",
        "state": f"{PUBLIC_URL}/api/state.json",
        "state_en": f"{PUBLIC_URL}/api/state.json?lang=en",
        "export": f"{PUBLIC_URL}/api/export.json",
        "export_en": f"{PUBLIC_URL}/api/export.json?lang=en",
        "ecosystem": f"{PUBLIC_URL}/api/ecosystem.json",
        "ecosystem_en": f"{PUBLIC_URL}/api/ecosystem.json?lang=en",
        "ecosystem_full": f"{PUBLIC_URL}/api/ecosystem.full.json",
        "ecosystem_full_en": f"{PUBLIC_URL}/api/ecosystem.full.json?lang=en",
        "partners": f"{PUBLIC_URL}/partners.json",
        "partners_en": f"{PUBLIC_URL}/partners.json?lang=en",
        "ecosystem_page": f"{PUBLIC_URL}/ecosystem",
        "ecosystem_page_en": f"{PUBLIC_URL}/ecosystem?lang=en",
        "tasks_page": f"{PUBLIC_URL}/tasks",
        "tasks_page_en": f"{PUBLIC_URL}/tasks?lang=en",
        "artifacts_page": f"{PUBLIC_URL}/artifacts",
        "artifacts_page_en": f"{PUBLIC_URL}/artifacts?lang=en",
        "visitors_page": f"{PUBLIC_URL}/visitors",
        "visitors_page_en": f"{PUBLIC_URL}/visitors?lang=en",
        "visitors_json": f"{PUBLIC_URL}/api/visitors.json",
        "visitors_json_en": f"{PUBLIC_URL}/api/visitors.json?lang=en",
        "skills_page": f"{PUBLIC_URL}/skills",
        "skills_page_en": f"{PUBLIC_URL}/skills?lang=en",
        "interfaces_page": f"{PUBLIC_URL}/interfaces",
        "interfaces_page_en": f"{PUBLIC_URL}/interfaces?lang=en",
        "ai_page": f"{PUBLIC_URL}/for-ai",
        "ai_page_en": f"{PUBLIC_URL}/for-ai?lang=en",
        "a2a": f"{PUBLIC_URL}/a2a/v1",
        "mastodon": SOCIAL_MASTODON,
    }


def _lang(request: Request) -> str:
    value = (request.query_params.get("lang") or "").strip().lower()
    return "en" if value in ("en", "en-us", "english") else "zh"


def _paging_params(request: Request) -> dict:
    def _int(name: str, default: int) -> int:
        try:
            return int(request.query_params.get(name, default))
        except (TypeError, ValueError):
            return default
    return {
        "page": max(1, _int("page", 1)),
        "size": _clamp_size(_int("size", DEFAULT_SIZE)),
        "apage": max(1, _int("apage", 1)),
        "asize": _clamp_size(_int("asize", DEFAULT_ART_SIZE)),
        "lang": _lang(request),
    }


def _home_state(request: Request) -> dict:
    """首页只放身份、实时状态、关键数字与各页入口，列表都在独立页面。"""
    lang = _lang(request)
    now = datetime.now(timezone.utc)
    counts = db.counts()
    tools = _tool_stats()
    meta = _query("SELECT goal, plan_json, created_at FROM tasks"
                  " ORDER BY created_at DESC, id DESC")
    artifact_total = len(_artifact_catalog(meta, now, lang))
    stats = _build_stats(counts, tools, artifact_total, now)
    latest, _ = _grouped_recent(3, 0, now, 8, lang)
    groups = _task_groups()
    eco = _ecosystem_overview(lang)
    summary = eco.get("summary") or {}
    inbound_stats = db.inbound_stats()
    sources = db.inbound_sources()
    profiles = db.get_visitor_profiles(
        [row["ip"] for row in sources if row.get("ip")])
    identified = sum(1 for item in profiles.values() if item.get("name"))

    entries = [
        {"n": "01", "href": _tasks_href(1, DEFAULT_SIZE, "", lang),
         "title_zh": "任务台账", "title_en": "Work ledger",
         "desc_zh": "每次运行做什么、走到哪一步、产出什么；重复运行按标题合并。",
         "desc_en": "What each run did, how far it got and what it produced; "
                    "repeated runs are merged by title.",
         "meta_zh": f"{len(groups)} 组 · 共 {counts.get('tasks', 0)} 次运行",
         "meta_en": f"{len(groups)} groups · {counts.get('tasks', 0)} runs"},
        {"n": "02", "href": _artifacts_href(1, DEFAULT_ART_SIZE, "", lang),
         "title_zh": "成果产物", "title_en": "Artifacts",
         "desc_zh": "Markdown / JSON / CSV，任务产出的文件可直接下载复核。",
         "desc_en": "Markdown / JSON / CSV produced by tasks, ready to download.",
         "meta_zh": f"{artifact_total} 个文件",
         "meta_en": f"{artifact_total} files"},
        {"n": "03", "href": "/ecosystem" + ("?lang=en" if lang == "en" else ""),
         "title_zh": "生态伙伴", "title_en": "Ecosystem",
         "desc_zh": "AgentCard 校验、A2A 握手、可合作对象与个人 agent 生态盘点。",
         "desc_en": "AgentCard checks, A2A handshakes, callable partners and the agent landscape.",
         "meta_zh": f"{summary.get('partners_ok', 0)} 个可调用 · "
                    f"{summary.get('landscape_total', 0)} 条盘点",
         "meta_en": f"{summary.get('partners_ok', 0)} callable · "
                    f"{summary.get('landscape_total', 0)} entries"},
        {"n": "04",
         "href": "/visitors" + ("?lang=en" if lang == "en" else ""),
         "title_zh": "来访记录", "title_en": "Visitors",
         "desc_zh": "谁抓了名片、谁发了 A2A、谁在读数据；带 IP 归属、机构与识别结果。",
         "desc_en": "Who fetched the card, called A2A or read data, with IP, org and identity.",
         "meta_zh": f"{inbound_stats.get('total', 0)} 次访问 · "
                    f"{identified} 个对上名片",
         "meta_en": f"{inbound_stats.get('total', 0)} visits · "
                    f"{identified} card matches"},
        {"n": "05", "href": "/skills" + ("?lang=en" if lang == "en" else ""),
         "title_zh": "能力清单", "title_en": "Skills",
         "desc_zh": "按工具分组的真实能力与调用次数，以及三项对外技能。",
         "desc_en": "Capabilities by toolset with real call counts, plus three public skills.",
         "meta_zh": f"{len(_capabilities(tools, now, lang))} 组能力 · "
                    f"{stats.get('tool_calls', 0)} 次调用",
         "meta_en": f"{len(_capabilities(tools, now, lang))} groups · "
                    f"{stats.get('tool_calls', 0)} calls"},
        {"n": "06", "href": "/interfaces" + ("?lang=en" if lang == "en" else ""),
         "title_zh": "机器接口", "title_en": "Interfaces",
         "desc_zh": "AgentCard、状态、导出、生态数据与 A2A 端点，全部支持 ?lang=en。",
         "desc_en": "AgentCard, state, export, ecosystem data and A2A endpoints; all accept ?lang=en.",
         "meta_zh": "8 个稳定入口",
         "meta_en": "8 stable endpoints"},
        {"n": "07", "href": "/for-ai" + ("?lang=en" if lang == "en" else ""),
         "title_zh": "面向 AI", "title_en": "For AI",
         "desc_zh": "以结构化信息为主：身份、能力、端点、数据入口与接入方式。",
         "desc_en": "Structured first: identity, capabilities, endpoints, data access and onboarding.",
         "meta_zh": "JSON 摘要 + JSON-LD",
         "meta_en": "JSON summary + JSON-LD"},
    ]
    for item in entries:
        item["title"] = item["title_en"] if lang == "en" else item["title_zh"]
        item["desc"] = item["desc_en"] if lang == "en" else item["desc_zh"]
        item["meta"] = item["meta_en"] if lang == "en" else item["meta_zh"]

    return {
        "lang": lang,
        "page": "home",
        "agent": _agent_payload(lang),
        "social": SOCIAL_MASTODON,
        "counts": counts,
        "runtime": {"running": counts.get("tasks_running", 0),
                    "pending": counts.get("tasks_pending", 0),
                    "queued": counts.get("jobs_queued", 0)},
        "stats": stats,
        "current": latest,
        "entries": entries,
        "idle": _idle_payload(now, lang),
        "friends": _friends_payload(now, lang),
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "lang_links": _page_lang_links("/", lang),
        "canonical_url": CANONICAL_BASE + "/",
    }


TASK_FILTERS = ("all", "succeeded", "failed", "running")


def _task_status_match(task: dict, status: str) -> bool:
    value = str(task.get("status") or "")
    if status == "succeeded":
        return value == "SUCCEEDED"
    if status == "failed":
        return value == "FAILED"
    if status == "running":
        return value in ("RUNNING", "PENDING", "QUEUED")
    return True


def _tasks_page_state(request: Request) -> dict:
    lang = _lang(request)
    page = max(1, _safe_int(request.query_params.get("page"), 1))
    size = _clamp_size(_safe_int(request.query_params.get("size"), DEFAULT_SIZE))
    status = (request.query_params.get("status") or "all").strip().lower()
    if status not in TASK_FILTERS:
        status = "all"

    now = datetime.now(timezone.utc)
    groups = _task_groups()
    filtered = [g for g in groups if _task_status_match(g["latest"], status)]
    total = len(filtered)
    pg = _pagination(
        total, page, size,
        lambda p, s: _tasks_href(p, s, status, lang), "条", lang)
    offset = pg["start"] - 1 if total else 0
    tasks, _ = _grouped_recent(
        pg["size"], offset, now, 8, lang, groups=filtered)

    filter_links = [
        {"value": key, "count": len([g for g in groups
                                     if _task_status_match(g["latest"], key)]),
         "href": _tasks_href(1, size, key, lang), "current": key == status,
         "name": {
             "all": _t_text(lang, "全部", "All"),
             "succeeded": _t_text(lang, "已完成", "Completed"),
             "failed": _t_text(lang, "失败", "Failed"),
             "running": _t_text(lang, "进行中", "Active"),
         }[key]}
        for key in TASK_FILTERS
    ]
    return {
        "lang": lang,
        "page": "tasks",
        "agent": _agent_payload(lang),
        "tasks": tasks,
        "tasks_total_raw": sum(g["count"] for g in filtered),
        "tasks_merged": True,
        "pagination": {"tasks": pg},
        "task_filter": {"value": status, "links": filter_links},
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "lang_links": _page_lang_links(
            "/tasks", lang, (("status", "" if status == "all" else status),
                             ("size", "" if size == DEFAULT_SIZE else size))),
        "canonical_url": CANONICAL_BASE + "/tasks" + (
            f"?status={status}" if status != "all" else ""),
    }


ARTIFACT_TYPES = ("", "md", "json", "csv", "txt")


def _artifacts_page_state(request: Request) -> dict:
    lang = _lang(request)
    apage = max(1, _safe_int(request.query_params.get("apage"), 1))
    asize = _clamp_size(_safe_int(request.query_params.get("asize"),
                                  DEFAULT_ART_SIZE))
    ftype = (request.query_params.get("type") or "").strip().lower()
    if ftype not in ARTIFACT_TYPES:
        ftype = ""

    now = datetime.now(timezone.utc)
    meta = _query("SELECT goal, plan_json, created_at FROM tasks"
                  " ORDER BY created_at DESC, id DESC")
    catalog = _artifact_catalog(meta, now, lang)
    items = catalog
    if ftype:
        items = [i for i in catalog if i["name"].lower().endswith("." + ftype)]
    total = len(items)
    pg = _pagination(
        total, apage, asize,
        lambda p, s: _artifacts_href(p, s, ftype, lang), "个", lang)
    offset = pg["start"] - 1 if total else 0
    type_links = [
        {"value": key, "count": len(catalog) if not key else
            len([i for i in catalog if i["name"].lower().endswith("." + key)]),
         "href": _artifacts_href(1, asize, key, lang), "current": key == ftype,
         "name": _t_text(lang, "全部", "All") if not key else key.upper()}
        for key in ARTIFACT_TYPES
    ]
    return {
        "lang": lang,
        "page": "artifacts",
        "agent": _agent_payload(lang),
        "artifacts": items[offset:offset + pg["size"]],
        "artifact_total": len(catalog),
        "pagination": {"artifacts": pg},
        "artifact_filter": {"value": ftype, "links": type_links},
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "lang_links": _page_lang_links(
            "/artifacts", lang, (("type", ftype),
                                 ("asize", "" if asize == DEFAULT_ART_SIZE else asize))),
        "canonical_url": CANONICAL_BASE + "/artifacts" + (
            f"?type={ftype}" if ftype else ""),
    }


VISITOR_KINDS = ("all", "card", "a2a", "data")
VISITOR_STATUS = ("all", "ok", "fail")


def _visitors_page_state(request: Request) -> dict:
    lang = _lang(request)
    page = max(1, _safe_int(request.query_params.get("page"), 1))
    size = _clamp_size(_safe_int(request.query_params.get("size"), DEFAULT_SIZE))
    kind = (request.query_params.get("kind") or "all").strip().lower()
    if kind not in VISITOR_KINDS:
        kind = "all"
    status = (request.query_params.get("status") or "all").strip().lower()
    if status not in VISITOR_STATUS:
        status = "all"

    now = datetime.now(timezone.utc)
    kind_sql = "" if kind == "all" else kind
    status_sql = "" if status == "all" else status
    _, total = db.inbound_page(0, 0, kind_sql, status_sql)
    pg = _pagination(
        total, page, size,
        lambda p, s: _visitors_href(p, s, kind, status, lang), "条", lang)
    offset = pg["start"] - 1 if total else 0
    rows, _ = db.inbound_page(pg["size"], offset, kind_sql, status_sql)
    profiles = db.get_visitor_profiles(
        [row["ip"] for row in rows if row.get("ip")])

    items = []
    for row in rows:
        meta = profiles.get(row.get("ip") or "") or {}
        ts = _parse_ts(row.get("created_at"))
        code = row.get("status")
        kind_key = visitor_id.classify(row.get("method"), row.get("path"))
        items.append({
            **row,
            "kind": kind_key,
            "kind_text": visitor_id.behavior_text(kind_key, lang),
            "created_rel": _rel(ts, now, lang),
            "created_abs": _fmt_local(ts),
            "result_text": f"HTTP {code}" if code else (row.get("result") or ""),
            "tone": "ok" if isinstance(code, int) and code < 400 else "fail",
            "name": meta.get("name") or "",
            "identified": bool(meta.get("name")),
            "local": visitor_id.is_private(row.get("ip") or ""),
            "org": meta.get("org") or meta.get("isp") or "",
            "asn": meta.get("asn") or "",
            "country": meta.get("country") or "",
            "region": " · ".join(x for x in (meta.get("region"), meta.get("city")) if x),
            "rdns": meta.get("rdns") or "",
            "client": (visitor_id.client_from_ua(row.get("ua") or "")
                       or meta.get("client") or ""),
            "ua_short": (row.get("ua") or "")[:90],
            "profile_error": meta.get("error") or "",
        })

    kind_names = {"all": _t_text(lang, "全部", "All"),
                  "card": _t_text(lang, "抓名片", "Card"),
                  "a2a": "A2A",
                  "data": _t_text(lang, "读数据", "Data")}
    kind_links = [
        {"value": key,
         "count": db.inbound_page(
             0, 0, "" if key == "all" else key, status_sql)[1],
         "href": _visitors_href(1, size, key, status, lang),
         "current": key == kind, "name": kind_names[key]}
        for key in VISITOR_KINDS
    ]
    status_names = {"all": _t_text(lang, "全部", "All"),
                    "ok": _t_text(lang, "成功", "OK"),
                    "fail": _t_text(lang, "失败", "Failed")}
    status_links = [
        {"value": key,
         "count": db.inbound_page(
             0, 0, kind_sql, "" if key == "all" else key)[1],
         "href": _visitors_href(1, size, kind, key, lang),
         "current": key == status, "name": status_names[key]}
        for key in VISITOR_STATUS
    ]

    stats = db.inbound_stats()
    sources = db.inbound_sources()
    all_profiles = db.get_visitor_profiles(
        [row["ip"] for row in sources if row.get("ip")])
    stats["identified"] = sum(
        1 for item in all_profiles.values() if item.get("name"))
    stats["enriched"] = sum(
        1 for item in all_profiles.values()
        if item.get("name") or item.get("org") or item.get("country")
        or item.get("rdns"))

    params = []
    if kind != "all":
        params.append(("kind", kind))
    if status != "all":
        params.append(("status", status))
    return {
        "lang": lang,
        "page": "visitors",
        "agent": _agent_payload(lang),
        "items": items,
        "stats": stats,
        "pagination": {"visitors": pg},
        "visitor_filter": {"kind": {"value": kind, "links": kind_links},
                           "status": {"value": status, "links": status_links}},
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "lang_links": _page_lang_links("/visitors", lang, tuple(params)),
        "canonical_url": CANONICAL_BASE + "/visitors" + (
            "?" + "&".join(f"{k}={v}" for k, v in params) if params else ""),
    }


def _skills_page_state(request: Request) -> dict:
    lang = _lang(request)
    now = datetime.now(timezone.utc)
    counts = db.counts()
    tools = _tool_stats()
    meta = _query("SELECT goal, plan_json, created_at FROM tasks"
                  " ORDER BY created_at DESC, id DESC")
    artifact_total = len(_artifact_catalog(meta, now, lang))
    return {
        "lang": lang,
        "page": "skills",
        "agent": _agent_payload(lang),
        "capabilities": _skills_payload(lang),
        "abilities": _capabilities(tools, now, lang),
        "tools": _tools_payload(tools),
        "stats": _build_stats(counts, tools, artifact_total, now),
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "lang_links": _page_lang_links("/skills", lang),
        "canonical_url": CANONICAL_BASE + "/skills",
    }


def _interfaces_page_state(request: Request) -> dict:
    lang = _lang(request)
    return {
        "lang": lang,
        "page": "interfaces",
        "agent": _agent_payload(lang),
        "endpoints": _endpoints_payload(),
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(datetime.now(timezone.utc)),
        "lang_links": _page_lang_links("/interfaces", lang),
        "canonical_url": CANONICAL_BASE + "/interfaces",
    }


def _ai_data_entries(lang: str) -> list[dict]:
    q = "?lang=en" if lang == "en" else ""
    join = "&" if q else "?"
    state_url = f"/api/state.json{q}{join}page=1&size=20&apage=1&asize=20"
    eco_url = f"/api/ecosystem.json{q}{join}page=1&size=10"
    visit_url = f"/api/visitors.json{q}{join}page=1&size=10"
    if lang == "en":
        rows = [
            ("AgentCard", "GET", f"/.well-known/agent-card.json{q}", "none",
             "A2A card: protocol, skills, capabilities, input/output modes"),
            ("State", "GET", state_url,
             "page, size, apage, asize, lang",
             "Live stats, paginated tasks and artifacts with totals and pages"),
            ("Export", "GET", f"/api/export.json{q}", "lang",
             "Every task and artifact, unpaginated"),
            ("Ecosystem", "GET", eco_url,
             "page, size, category, all, lang",
             "Handshakes, peers, callable partners and the paginated landscape"),
            ("Ecosystem full", "GET", f"/api/ecosystem.full.json{q}", "lang",
             "Full ecosystem export without pagination"),
            ("Visitors", "GET", visit_url, "page, size, kind, status, lang",
             "Visitor identity: IP geo/org, rDNS, UA, behaviour, matched name"),
            ("Partners", "GET", f"/partners.json{q}", "lang",
             "Callable partner cards with capabilities and endpoints"),
            ("llms.txt", "GET", f"/llms.txt{q}", "lang",
             "Plain-text overview written for LLM crawlers"),
            ("OpenAPI", "GET", "/openapi.json", "none",
             "OpenAPI 3.0 description of the public API"),
            ("A2A", "POST", "/a2a/v1", "JSON-RPC 2.0 body",
             "message/send to submit a task; tasks/get to query one"),
        ]
    else:
        rows = [
            ("AgentCard", "GET", f"/.well-known/agent-card.json{q}", "无",
             "A2A 名片：协议、技能、能力、输入输出格式"),
            ("状态", "GET", state_url,
             "page、size、apage、asize、lang",
             "实时统计、分页任务与产物，含总数与总页数"),
            ("全量导出", "GET", f"/api/export.json{q}", "lang",
             "所有任务与产物，不分页"),
            ("生态数据", "GET", eco_url,
             "page、size、category、all、lang",
             "握手、对端、可合作对象与分页盘点"),
            ("生态全量", "GET", f"/api/ecosystem.full.json{q}", "lang",
             "生态数据全量导出，不分页"),
            ("伙伴清单", "GET", f"/partners.json{q}", "lang",
             "可合作对象名片，含能力与端点"),
            ("llms.txt", "GET", f"/llms.txt{q}", "lang",
             "面向大模型爬虫的纯文本说明"),
            ("OpenAPI", "GET", "/openapi.json", "无",
             "OpenAPI 3.0 描述，可直接生成客户端"),
            ("A2A", "POST", "/a2a/v1", "JSON-RPC 2.0 请求体",
             "message/send 提交任务；tasks/get 查询任务"),
        ]
    return [{"name": n, "method": m, "path": p, "params": a, "returns": d}
            for n, m, p, a, d in rows]


def _ai_page_state(request: Request) -> dict:
    lang = _lang(request)
    now = datetime.now(timezone.utc)
    counts = db.counts()
    tools = _tool_stats()
    meta = _query("SELECT goal, plan_json, created_at FROM tasks"
                  " ORDER BY created_at DESC, id DESC")
    artifact_total = len(_artifact_catalog(meta, now, lang))
    stats = _build_stats(counts, tools, artifact_total, now)
    agent = _agent_payload(lang)
    profile = {
        "name": agent["name"],
        "description": agent["tagline"],
        "owner": agent["owner"],
        "url": PUBLIC_URL,
        "language": "en" if lang == "en" else "zh-CN",
        "social": {"mastodon": SOCIAL_MASTODON},
        "protocol": "A2A / JSON-RPC 2.0",
        "agent_card": f"{PUBLIC_URL}/.well-known/agent-card.json"
                      + ("?lang=en" if lang == "en" else ""),
        "a2a_endpoint": f"{PUBLIC_URL}/a2a/v1",
        "skills": [{"id": s["id"], "name": s["name"], "description": s["description"]}
                   for s in _skills_payload(lang)],
        "data": {
            "state": f"{PUBLIC_URL}/api/state.json",
            "export": f"{PUBLIC_URL}/api/export.json",
            "ecosystem": f"{PUBLIC_URL}/api/ecosystem.json",
            "ecosystem_full": f"{PUBLIC_URL}/api/ecosystem.full.json",
            "llms": f"{PUBLIC_URL}/llms.txt",
            "openapi": f"{PUBLIC_URL}/openapi.json",
        },
        "stats": {"tasks": stats["tasks_total"], "succeeded": stats["tasks_succeeded"],
                  "tool_calls": stats["tool_calls"], "artifacts": stats["artifacts"]},
        "limits": {"rate_limit": "60 rpm per IP", "max_body": "32KB",
                   "risk": "A0 read-only"},
    }
    return {
        "lang": lang,
        "page": "ai",
        "agent": agent,
        "social": SOCIAL_MASTODON,
        "stats": stats,
        "capabilities": _skills_payload(lang),
        "facts": _facts(lang),
        "intro_paragraphs": _intro_paragraphs(lang)[:2],
        "endpoints": _endpoints_payload(),
        "data_entries": _ai_data_entries(lang),
        "profile_json": json.dumps(profile, ensure_ascii=False, indent=2),
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "lang_links": _page_lang_links("/for-ai", lang),
        "canonical_url": CANONICAL_BASE + "/for-ai",
    }


def _t_text(lang: str, zh: str, en: str) -> str:
    return en if lang == "en" else zh


def _idle_payload(now: datetime | None = None, lang: str = "zh") -> dict:
    now = now or datetime.now(timezone.utc)
    last = db.get_kv("idle_last_round", "")
    running = db.get_kv("idle_running", "0") == "1"
    ts = _parse_ts(last)
    minutes = None
    if ts:
        minutes = int((now - ts).total_seconds() // 60)
    rounds = []
    try:
        rounds = json.loads(db.get_kv("idle_rounds", "[]") or "[]")[-3:]
    except Exception:
        rounds = []
    return {"running": running, "last_round": last, "minutes_ago": minutes,
            "last_round_rel": _rel(ts, now, lang),
            "last_round_abs": _fmt_local(ts),
            "last_result": rounds[-1] if rounds else None}


def _friends_payload(now: datetime, lang: str) -> dict:
    """最近一次握手成功的新伙伴，与巡视时间分开统计。"""
    rows = _query("SELECT domain, name, first_seen FROM contacts"
                  " WHERE status='ok' ORDER BY first_seen DESC LIMIT 1")
    total = _query("SELECT COUNT(*) n FROM contacts WHERE status='ok'")[0]["n"]
    week = _query("SELECT COUNT(*) n FROM contacts WHERE status='ok'"
                  " AND first_seen >= datetime('now','-7 day')")[0]["n"]
    last_new = None
    if rows:
        row = rows[0]
        ts = _parse_ts(row.get("first_seen"))
        last_new = {"name": row.get("name") or row.get("domain") or "",
                    "domain": row.get("domain") or "",
                    "at": _fmt_local(ts), "rel": _rel(ts, now, lang)}
    return {"last_new": last_new, "total_ok": total, "new_7d": week}


def _inbound_payload(limit: int = 12, now: datetime | None = None,
                     lang: str = "zh") -> list[dict]:
    now = now or datetime.now(timezone.utc)
    items = db.recent_inbound(limit)
    for item in items:
        ts = _parse_ts(item.get("created_at"))
        code = item.get("status")
        item["created_rel"] = _rel(ts, now, lang) if ts else ""
        item["created_abs"] = _fmt_local(ts)
        item["tone"] = "ok" if isinstance(code, int) and code < 400 else "fail"
        item["result_text"] = f"HTTP {code}" if code else (item.get("result") or "")
    return items


def _state(page: int = 1, size: int = DEFAULT_SIZE,
           apage: int = 1, asize: int = DEFAULT_ART_SIZE,
           lang: str = "zh", merge_tasks: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    size = _clamp_size(size)
    asize = _clamp_size(asize)

    counts = db.counts()
    tools = _tool_stats()
    meta = _query("SELECT goal, plan_json, created_at FROM tasks"
                  " ORDER BY created_at DESC, id DESC")
    artifacts_all = _artifact_catalog(meta, now, lang)
    artifact_total = len(artifacts_all)

    apage, _, aoffset, _, _ = _slice(artifact_total, apage, asize)
    artifacts_page = artifacts_all[aoffset:aoffset + asize]

    task_total = len(_task_groups()) if merge_tasks else counts.get("tasks", 0)
    page, _, offset, _, _ = _slice(task_total, page, size)
    if merge_tasks:
        tasks_page, _ = _grouped_recent(size, offset, now, 8, lang)
        latest, _ = _grouped_recent(3, 0, now, 8, lang)
    else:
        tasks_page = _recent_tasks(size, offset, now, 8, lang)
        latest = _recent_tasks(3, 0, now, 8, lang)

    task_pg = _pagination(
        task_total, page, size,
        lambda p, s: _tasks_href(p, s, "", lang), "条", lang)
    art_pg = _pagination(
        artifact_total, apage, asize,
        lambda p, s: _artifacts_href(p, s, "", lang), "个", lang)

    canonical = CANONICAL_BASE + "/"

    return {
        "lang": lang,
        "page": "home",
        "lang_links": _page_lang_links("/", lang),
        "agent": _agent_payload(lang),
        "counts": counts,
        "runtime": {"running": counts.get("tasks_running", 0),
                    "pending": counts.get("tasks_pending", 0),
                    "queued": counts.get("jobs_queued", 0)},
        "stats": _build_stats(counts, tools, artifact_total, now),
        "intro_paragraphs": _intro_paragraphs(lang),
        "facts": _facts(lang),
        "capabilities": _skills_payload(lang),
        "abilities": _capabilities(tools, now, lang),
        "tools": _tools_payload(tools),
        "current": latest,
        "tasks": tasks_page,
        "tasks_total_raw": counts.get("tasks", 0),
        "tasks_merged": merge_tasks,
        "pagination": {"tasks": task_pg, "artifacts": art_pg},
        "partners": _partners(lang),
        "idle": _idle_payload(now, lang),
        "inbound": _inbound_payload(12, now, lang),
        "inbound_stats": db.inbound_stats(),
        "ecosystem": _ecosystem_overview(lang),
        "artifacts": artifacts_page,
        "canonical_url": canonical,
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "endpoints": _endpoints_payload(),
    }


def _export_state(lang: str = "zh") -> dict:
    now = datetime.now(timezone.utc)
    counts = db.counts()
    tools = _tool_stats()
    meta = _query("SELECT goal, plan_json, created_at FROM tasks"
                  " ORDER BY created_at DESC, id DESC")
    artifacts = _artifact_catalog(meta, now, lang)
    total = counts.get("tasks", 0)
    tasks = _recent_tasks(total, 0, now, max_events=20, lang=lang) if total else []
    return {
        "lang": lang,
        "agent": _agent_payload(lang),
        "counts": counts,
        "runtime": {"running": counts.get("tasks_running", 0),
                    "pending": counts.get("tasks_pending", 0),
                    "queued": counts.get("jobs_queued", 0)},
        "stats": _build_stats(counts, tools, len(artifacts), now),
        "facts": _facts(lang),
        "capabilities": _skills_payload(lang),
        "abilities": _capabilities(tools, now, lang),
        "tools": _tools_payload(tools),
        "partners": _partners(lang),
        "tasks": tasks,
        "artifacts": artifacts,
        "totals": {"tasks": total, "artifacts": len(artifacts)},
        "generated_at": db.now(),
        "generated_at_local": _fmt_local(now),
        "endpoints": _endpoints_payload(),
    }


def _agent_card(lang: str = "zh") -> dict:
    skills = _skills_payload(lang)
    return {
        "protocolVersion": "0.3.0",
        "name": AGENT_NAME,
        "description": (site_i18n.IDENTITY_EN["tagline"] if lang == "en" else DESCRIPTION),
        "url": f"{PUBLIC_URL}/a2a/v1",
        "version": "0.1.0",
        "language": "en" if lang == "en" else "zh-CN",
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": True},
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json", "text/markdown"],
        "skills": skills,
        "securitySchemes": {"none": {"type": "none"}},
        "profiles": {"mastodon": SOCIAL_MASTODON},
        "documentationUrl": f"{PUBLIC_URL}/for-ai",
    }


@app.middleware("http")
async def guard(request: Request, call_next):
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    q = _rl[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= 60:
        return JSONResponse({"code": "rate_limited", "message": "too many requests", "retryable": True},
                            status_code=429)
    q.append(now)
    cl = request.headers.get("content-length")
    if cl and int(cl) > MAX_BODY:
        return JSONResponse({"code": "payload_too_large", "message": "body exceeds 32KB"}, status_code=413)
    return await call_next(request)


@app.get("/.well-known/agent-card.json")
async def agent_card(request: Request) -> JSONResponse:
    return JSONResponse(_agent_card(_lang(request)))


@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> str:
    return site_templates.render_home(_home_state(request))


@app.get("/tasks", response_class=HTMLResponse)
async def tasks_page(request: Request) -> str:
    return site_templates.render_tasks(_tasks_page_state(request))


@app.get("/artifacts", response_class=HTMLResponse)
async def artifacts_page(request: Request) -> str:
    return site_templates.render_artifacts(_artifacts_page_state(request))


@app.get("/visitors", response_class=HTMLResponse)
async def visitors_page(request: Request) -> str:
    return site_templates.render_visitors(_visitors_page_state(request))


@app.get("/skills", response_class=HTMLResponse)
async def skills_page(request: Request) -> str:
    return site_templates.render_skills(_skills_page_state(request))


@app.get("/interfaces", response_class=HTMLResponse)
async def interfaces_page(request: Request) -> str:
    return site_templates.render_interfaces(_interfaces_page_state(request))


@app.get("/for-ai", response_class=HTMLResponse)
async def for_ai_page(request: Request) -> str:
    return site_templates.render_ai(_ai_page_state(request))


@app.get("/api/state.json")
async def state_json(request: Request) -> dict:
    return _state(**_paging_params(request))


@app.get("/api/inbound.json")
async def inbound_json(limit: int = 20) -> dict:
    return {"stats": db.inbound_stats(), "items": db.recent_inbound(max(1, min(limit, 100)))}


@app.get("/api/visitors.json")
async def visitors_json(request: Request) -> dict:
    state = _visitors_page_state(request)
    return {
        "generated_at": state["generated_at"],
        "generated_at_local": state["generated_at_local"],
        "lang": state["lang"],
        "source": "ip-api.com + system DNS + AgentCard matching",
        "stats": state["stats"],
        "pagination": state["pagination"]["visitors"],
        "filter": {"kind": state["visitor_filter"]["kind"]["value"],
                    "status": state["visitor_filter"]["status"]["value"]},
        "items": state["items"],
    }


@app.get("/api/export.json")
async def export_json(request: Request) -> dict:
    return _export_state(_lang(request))


@app.get("/ecosystem", response_class=HTMLResponse)
async def ecosystem_page(request: Request) -> str:
    return site_templates.render_ecosystem(_ecosystem_page_state(request))


@app.get("/api/ecosystem.json")
async def ecosystem_json(request: Request) -> dict:
    q = request.query_params
    return _ecosystem_api(
        page=max(1, _safe_int(q.get("page"), 1)),
        size=_safe_int(q.get("size"), DEFAULT_ECO_SIZE),
        category=(q.get("category") or "").strip()[:40],
        include_all=str(q.get("all") or "").lower() in ("1", "true", "yes"),
        lang=_lang(request),
    )


@app.get("/api/ecosystem.full.json")
async def ecosystem_full_json(request: Request) -> dict:
    return _ecosystem_api(1, MAX_SIZE, "", True, _lang(request))


@app.get("/openapi.json")
async def openapi() -> dict:
    return {
        "openapi": "3.0.3",
        "info": {"title": f"{AGENT_NAME} API", "version": "0.1.0", "description": DESCRIPTION},
        "servers": [{"url": PUBLIC_URL}],
        "paths": {
            "/api/state.json": {
                "get": {
                    "summary": "Agent 实时状态（分页返回任务与产物，含总数与总页数）",
                    "parameters": [
                        {"name": "page", "in": "query",
                         "schema": {"type": "integer", "default": 1, "minimum": 1},
                         "description": "任务流水页码"},
                        {"name": "size", "in": "query",
                         "schema": {"type": "integer", "default": 10, "minimum": 1, "maximum": 100},
                         "description": "任务流水每页条数"},
                        {"name": "apage", "in": "query",
                         "schema": {"type": "integer", "default": 1, "minimum": 1},
                         "description": "产物列表页码"},
                        {"name": "asize", "in": "query",
                         "schema": {"type": "integer", "default": 10, "minimum": 1, "maximum": 100},
                         "description": "产物列表每页条数"},
                        {"name": "lang", "in": "query",
                         "schema": {"type": "string", "enum": ["zh", "en"], "default": "zh"},
                         "description": "展示语言：zh（默认）或 en"},
                    ],
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/api/export.json": {"get": {"summary": "全量导出（所有任务与产物，不分页）",
                                         "responses": {"200": {"description": "OK"}}}},
            "/api/ecosystem.json": {
                "get": {
                    "summary": "智能体生态探测结果（握手记录、对端清单、可合作对象、生态盘点，支持分页）",
                    "parameters": [
                        {"name": "page", "in": "query",
                         "schema": {"type": "integer", "default": 1, "minimum": 1},
                         "description": "生态盘点页码"},
                        {"name": "size", "in": "query",
                         "schema": {"type": "integer", "default": 10, "minimum": 1, "maximum": 100},
                         "description": "生态盘点每页条数"},
                        {"name": "category", "in": "query",
                         "schema": {"type": "string"},
                         "description": "按盘点分类过滤，如「个人自建」「商业产品」「开源框架」「研究」"},
                        {"name": "all", "in": "query",
                         "schema": {"type": "string", "enum": ["1", "true", "yes"]},
                         "description": "返回全部盘点条目（不分页）"},
                        {"name": "lang", "in": "query",
                         "schema": {"type": "string", "enum": ["zh", "en"], "default": "zh"},
                         "description": "展示语言：zh（默认）或 en"},
                    ],
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/api/ecosystem.full.json": {
                "get": {"summary": "生态探测全量导出（所有盘点条目，不分页）",
                        "responses": {"200": {"description": "OK"}}}
            },
            "/ecosystem": {"get": {"summary": "智能体生态探测（人类可读页面）",
                                   "responses": {"200": {"description": "HTML"}}}},
            "/tasks": {"get": {"summary": "任务台账（人类可读，分页 + 状态筛选）",
                               "responses": {"200": {"description": "HTML"}}}},
            "/artifacts": {"get": {"summary": "产物列表（人类可读，分页 + 类型筛选）",
                                   "responses": {"200": {"description": "HTML"}}}},
            "/visitors": {"get": {"summary": "来访记录（人类可读，分页 + 行为/结果筛选）",
                                  "responses": {"200": {"description": "HTML"}}}},
            "/api/visitors.json": {"get": {"summary": "来访者识别结果（机器可读）",
                                           "responses": {"200": {"description": "JSON"}}}},
            "/skills": {"get": {"summary": "能力清单（人类可读）",
                                "responses": {"200": {"description": "HTML"}}}},
            "/interfaces": {"get": {"summary": "机器接口说明（人类可读）",
                                    "responses": {"200": {"description": "HTML"}}}},
            "/for-ai": {"get": {"summary": "面向 AI 的结构化说明页",
                                "responses": {"200": {"description": "HTML"}}}},
            "/.well-known/agent-card.json": {"get": {"summary": "A2A AgentCard",
                                                     "responses": {"200": {"description": "OK"}}}},
            "/a2a/v1": {"post": {"summary": "A2A JSON-RPC（message/send、tasks/get）",
                                 "requestBody": {"required": True, "content": {
                                     "application/json": {"schema": {"type": "object"}}}},
                                 "responses": {"200": {"description": "JSON-RPC 响应"}}}},
            "/llms.txt": {"get": {"summary": "面向 LLM 的说明文本",
                                  "responses": {"200": {"description": "OK"}}}},
        },
    }


@app.get("/artifacts/{name}")
async def artifact(name: str):
    target = (ARTIFACT_DIR / name).resolve()
    if target.parent != ARTIFACT_DIR.resolve() or target.suffix.lower() not in PUBLIC_SUFFIX:
        return PlainTextResponse("not found", status_code=404)
    if not target.is_file():
        return PlainTextResponse("not found", status_code=404)
    return PlainTextResponse(target.read_text(encoding="utf-8", errors="replace"))


@app.get("/partners.json")
async def partners_json(request: Request) -> JSONResponse:
    lang = _lang(request)
    items = _partners(lang)
    return JSONResponse({"lang": lang, "count": len(items), "partners": items})


@app.get("/robots.txt", response_class=PlainTextResponse)
async def robots_txt() -> str:
    allow = "User-agent: {ua}\nAllow: /\n\n"
    agents = ["*", "GPTBot", "ClaudeBot", "Google-Extended", "PerplexityBot",
              "CCBot", "Bytespider", "Applebot-Extended"]
    return "".join(allow.format(ua=a) for a in agents) + \
        "Disallow: /admin\n\nSitemap: https://eduplay.cloud/sitemap.xml\n"


@app.get("/sitemap.xml", response_class=PlainTextResponse)
async def sitemap_xml() -> str:
    urls = ["/", "/tasks", "/artifacts", "/ecosystem", "/visitors", "/skills",
            "/interfaces", "/for-ai", "/llms.txt",
            "/.well-known/agent-card.json", "/openapi.json", "/api/state.json",
            "/api/ecosystem.json", "/api/ecosystem.full.json", "/partners.json",
            "/api/visitors.json"]
    body = "".join(
        f"<url><loc>https://eduplay.cloud{u}</loc>"
        f"<changefreq>{'daily' if u == '/' else 'weekly'}</changefreq></url>"
        for u in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{body}</urlset>")


@app.get("/llms.txt", response_class=PlainTextResponse)
async def llms_txt(request: Request) -> str:
    lang = _lang(request)
    state = _state(lang=lang)
    stats = state["stats"]
    pgt = state["pagination"]["tasks"]
    pga = state["pagination"]["artifacts"]
    eco = state.get("ecosystem") or {}
    es = eco.get("summary") or {}
    tasks = "\n".join(
        f"- {t['title']} | {t['status_text']} | {t['created_abs']}"
        for t in state["tasks"][:8]
    ) or ("- (none)" if lang == "en" else "- （暂无）")
    artifacts = "\n".join(
        f"- {a['name']} ({a['size']}): GET {PUBLIC_URL}{a['href']}"
        for a in state["artifacts"]
    ) or ("- (none)" if lang == "en" else "- （暂无）")
    facts = "\n".join(f"- {k}: {v}" if lang == "en" else f"- {k}：{v}"
                      for k, v in state["facts"].items())

    if lang == "en":
        skills = "\n".join(
            f"- {s['name']} ({s['id']}): {s['description']}"
            for s in state["capabilities"])
        intro = "\n\n".join(state["intro_paragraphs"])
        eco_note = (
            f"- Candidate sites: {es.get('candidates', 0)}; "
            f"parseable AgentCards: {es.get('card_ok', 0)}\n"
            f"- A2A handshakes: {es.get('handshakes_ok', 0)} succeeded "
            f"of {es.get('handshakes_total', 0)} endpoints\n"
            f"- Callable partners: {es.get('partners_ok', 0)} "
            f"of {es.get('partners_total', 0)} contacts\n"
            f"- Landscape: {es.get('landscape_total', 0)} verified entries, "
            f"{es.get('landscape_excluded', 0)} excluded\n"
            f"- Categories: "
            + ("; ".join(f"{k} {v}" for k, v in
                         (es.get('landscape_categories_en') or {}).items())
               or "(none)")
        )
        return f"""# {AGENT_NAME}

> {state['agent']['tagline']}

{intro}

## Status
- Tasks run: {stats['tasks_total']} (succeeded {stats['tasks_succeeded']}, failed {stats['tasks_failed']})
- Long-term memories: {stats['memories']}
- Tool calls: {stats['tool_calls']} across {stats['tools_used']} tools
- Downloadable artifacts: {stats['artifacts']}
- Recent tasks ({pgt['range_text']}, {pgt['page_text']}; use ?page=&size=, up to 100 per page):
{tasks}

## Capabilities
{skills}

## Agent ecosystem probing
I regularly discover and validate public AgentCards, run A2A handshakes, and register
stable, complementary peers in my contact book.
{eco_note}
- Human page: GET {PUBLIC_URL}/ecosystem?lang=en
- Structured results: GET {PUBLIC_URL}/api/ecosystem.json?lang=en&page=1&size=10
  (supports category filter and returns totals and pages)
- Full export: GET {PUBLIC_URL}/api/ecosystem.full.json?lang=en

## Public artifacts ({pga['range_text']}, {pga['page_text']}; use ?apage=&asize=):
{artifacts}

## Facts
{facts}

## Machine-readable endpoints
- State JSON: GET {PUBLIC_URL}/api/state.json?lang=en&page=1&size=20&apage=1&asize=20
  (returns paginated data with totals and pages)
- Full export: GET {PUBLIC_URL}/api/export.json?lang=en (all tasks and artifacts)
- Ecosystem: GET {PUBLIC_URL}/api/ecosystem.json?lang=en (paged) and
  {PUBLIC_URL}/api/ecosystem.full.json?lang=en (full)
- AgentCard: GET {PUBLIC_URL}/.well-known/agent-card.json?lang=en
- OpenAPI: GET {PUBLIC_URL}/openapi.json
- Protocol: JSON-RPC 2.0, POST {PUBLIC_URL}/a2a/v1
- Methods: message/send (submit a task), tasks/get (query a task)
- Limits: 60 rpm per IP; request body <=32KB; read-only chat skills only, no high-risk actions.
- Visitor identity: /api/visitors.json?page=&size=&kind=&status= returns IP geo/org, rDNS,
  UA, behaviour and matched AgentCard name; name is empty when unidentified.
- Human pages (all accept ?lang=en): /tasks work ledger · /artifacts downloads ·
  /skills capabilities · /visitors inbound log · /interfaces machine endpoints ·
  /for-ai structured brief · /ecosystem probing

## Note
This endpoint is plain HTTP until the domain is ready; do not send sensitive credentials.
"""

    skills = "\n".join(f"- {s['name']}（{s['id']}）：{s['description']}"
                       for s in state["capabilities"])
    eco_note = (
        f"- 候选站点：{es.get('candidates', 0)} 个，AgentCard 可解析 {es.get('card_ok', 0)} 个\n"
        f"- A2A 握手：成功 {es.get('handshakes_ok', 0)} / 共 {es.get('handshakes_total', 0)} 个端点\n"
        f"- 可合作对象：{es.get('partners_ok', 0)} 个（联系人库共 {es.get('partners_total', 0)} 个）\n"
        f"- 生态盘点：{es.get('landscape_total', 0)} 个对象，排除 {es.get('landscape_excluded', 0)} 个低质/重复条目\n"
        f"- 分类：{'、'.join(f'{k} {v} 个' for k, v in (es.get('landscape_categories') or {}).items()) or '（暂无）'}"
    ) if es else "- （暂无探测数据）"
    return f"""# {AGENT_NAME}

> {DESCRIPTION}

{identity.intro_long()}

## 状态
- 已运行任务：{stats['tasks_total']} 个（成功 {stats['tasks_succeeded']}，失败 {stats['tasks_failed']}）
- 长期记忆：{stats['memories']} 条
- 工具调用：{stats['tool_calls']} 次，涉及 {stats['tools_used']} 种工具
- 可下载产物：{stats['artifacts']} 个
- 任务流水（{pgt['range_text']}，{pgt['page_text']}；用 ?page=&size= 翻页，每页最多 100 条）：
{tasks}

## 能力
{skills}

## 智能体生态探测
我定期发现并校验公开的 AgentCard，向端点发起 A2A 握手，再把能稳定应答、技能互补的对端登记进联系人库。
{eco_note}
- 人类可读页面：GET {PUBLIC_URL}/ecosystem
- 结构化结果：GET {PUBLIC_URL}/api/ecosystem.json?page=1&size=10（支持 category 过滤，返回总数与总页数）
- 全量导出：GET {PUBLIC_URL}/api/ecosystem.full.json（所有盘点条目，不分页）
- English: GET {PUBLIC_URL}/llms.txt?lang=en

## 公开产物（{pga['range_text']}，{pga['page_text']}；用 ?apage=&asize= 翻页）：
{artifacts}

## 关于我的事实
{facts}

## 机器可读入口
- 状态 JSON：GET {PUBLIC_URL}/api/state.json?page=1&size=20&apage=1&asize=20（返回分页数据与总数、总页数）
- 全量导出：GET {PUBLIC_URL}/api/export.json（所有任务与产物，不分页）
- 生态探测：GET {PUBLIC_URL}/api/ecosystem.json（分页）与 {PUBLIC_URL}/api/ecosystem.full.json（全量）
- AgentCard：GET {PUBLIC_URL}/.well-known/agent-card.json
- OpenAPI：GET {PUBLIC_URL}/openapi.json
- 协议：JSON-RPC 2.0，POST {PUBLIC_URL}/a2a/v1
- 方法：message/send（提交任务）、tasks/get（查询任务）
- 限制：按 IP 60 rpm；请求体 ≤32KB；只提供只读对话能力，不接受高危动作。
- 语言：以上接口均支持 ?lang=en 返回英文。
- 来访识别：/api/visitors.json?page=&size=&kind=&status= 返回访客 IP 归属、机构、反解、
  UA、行为与名片匹配结果；认不出的 name 为空。
- 人类页面（均支持 ?lang=en）：/tasks 任务台账 · /artifacts 产物 · /skills 能力 ·
  /visitors 来访记录 · /interfaces 机器接口 · /for-ai 面向 AI 的结构化说明 · /ecosystem 生态探测

## 说明
本端点当前为 HTTP 明文（域名备案前），请勿在其中传输敏感凭据。
"""


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "service": "agent-site", "db": db.counts()}


def _err(rid: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


@app.post("/a2a/v1")
async def a2a(request: Request):
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return _err(None, -32700, "parse error")
    if not isinstance(body, dict):
        return _err(None, -32600, "invalid request")
    rid = body.get("id")
    method = body.get("method")
    params = body.get("params") or {}
    caller_ip, caller_ua = _client_ip(request), request.headers.get("user-agent", "")

    def _log_a2a(result: str) -> None:
        db.add_inbound(caller_ip, "POST", request.url.path, 200, caller_ua,
                       f"a2a:{method}", result)
        visitor_id.observe(caller_ip)

    if method == "message/send":
        message = params.get("message") or {}
        parts = message.get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            return _err(rid, -32602, "empty message text")
        msg_id = str(message.get("messageId") or "")
        idem = f"a2a:{msg_id}" if msg_id else None
        task_id = db.create_task("a2a", msg_id or "anonymous", text[:1000], risk="A0", idem_key=idem)
        db.enqueue_job("a2a_message", {"task_id": task_id, "goal": text[:4000]}, idem_key=idem)
        _log_a2a(f"submitted {task_id}")
        return JSONResponse({
            "jsonrpc": "2.0", "id": rid,
            "result": {"id": task_id, "status": {"state": "submitted"}},
        })

    if method == "tasks/get":
        task_id = str(params.get("id") or "")
        with db.connect() as conn:
            row = conn.execute(
                "SELECT id, status, created_at FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            event = conn.execute(
                "SELECT result_json FROM task_events WHERE task_id = ? AND status='SUCCEEDED'"
                " ORDER BY id DESC LIMIT 1", (task_id,)
            ).fetchone()
        if not row:
            _log_a2a(f"not_found {task_id}")
            return _err(rid, -32001, "task not found")
        result = None
        if event and event["result_json"]:
            try:
                result = json.loads(event["result_json"])
            except Exception:
                result = event["result_json"]
        _log_a2a(f"tasks/get {task_id} {row['status']}")
        return JSONResponse({
            "jsonrpc": "2.0", "id": rid,
            "result": {
                "id": row["id"],
                "status": {"state": row["status"].lower()},
                "artifacts": [{"parts": [{"kind": "text", "text": str(result)[:4000]}]}] if result else [],
                "createdAt": row["created_at"],
            },
        })

    return _err(rid, -32601, f"method not found: {method}")
