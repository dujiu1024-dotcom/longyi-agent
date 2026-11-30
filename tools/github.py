"""GitHub 只读接入。

凭证：只读 Personal Access Token，放 /etc/agent/agent.env 的 GITHUB_TOKEN，
由 systemd EnvironmentFile 注入，禁止出现在命令行参数里。
未配置时所有函数返回结构化错误，不抛异常。

预留官方 MCP 接入位：如后续配置 GITHUB_MCP_URL，可切到 MCP 的 tools/call；
当前先走 REST（repos / issues / code search）。
"""

import os
from typing import Any, Optional

import httpx

API = "https://api.github.com"


def configured() -> bool:
    return bool(os.getenv("GITHUB_TOKEN", "").strip())


async def _get(path: str, params: Optional[dict] = None) -> dict:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token:
        return {"ok": False, "error": "GITHUB_TOKEN 未配置：请把只读 PAT 写入 "
                                      "/etc/agent/agent.env 后重启 agent-worker"}
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(API + path, params=params, headers=headers)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"GitHub 请求失败：{type(exc).__name__}: {str(exc)[:150]}"}
    if resp.status_code == 401:
        return {"ok": False, "error": "GitHub 401：token 无效或已过期"}
    if resp.status_code == 403:
        return {"ok": False, "error": "GitHub 403：权限不足或触发限流",
                "rate_remaining": resp.headers.get("x-ratelimit-remaining")}
    if resp.status_code != 200:
        return {"ok": False, "error": f"GitHub HTTP {resp.status_code}"}
    return {"ok": True, "data": resp.json()}


def _slim_repo(item: dict) -> dict:
    return {
        "full_name": item.get("full_name"),
        "description": (item.get("description") or "")[:160],
        "stars": item.get("stargazers_count"),
        "language": item.get("language"),
        "url": item.get("html_url"),
        "updated_at": item.get("updated_at"),
    }


async def github_repo(full_name: str) -> dict:
    """仓库元数据：owner/repo。"""
    r = await _get(f"/repos/{full_name}")
    if not r["ok"]:
        return r
    return {"ok": True, "repo": _slim_repo(r["data"])}


async def github_issues(full_name: str, state: str = "open", limit: int = 20) -> dict:
    """议题列表（只读）。"""
    r = await _get(f"/repos/{full_name}/issues",
                   {"state": state if state in ("open", "closed", "all") else "open",
                    "per_page": max(1, min(int(limit or 20), 50))})
    if not r["ok"]:
        return r
    items = [{
        "number": i.get("number"),
        "title": (i.get("title") or "")[:120],
        "state": i.get("state"),
        "is_pr": "pull_request" in i,
        "comments": i.get("comments"),
        "url": i.get("html_url"),
        "created_at": i.get("created_at"),
    } for i in r["data"] if isinstance(i, dict)]
    return {"ok": True, "count": len(items), "items": items}


async def github_code_search(query: str, limit: int = 10) -> dict:
    """代码搜索（GitHub code search，只读）。"""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "query 为空"}
    r = await _get("/search/code",
                   {"q": q, "per_page": max(1, min(int(limit or 10), 30))})
    if not r["ok"]:
        return r
    data: Any = r["data"]
    items = [{
        "repo": (i.get("repository") or {}).get("full_name"),
        "path": i.get("path"),
        "url": i.get("html_url"),
    } for i in (data.get("items") or [])]
    return {"ok": True, "total": data.get("total_count"), "items": items}


async def github_search_repos(query: str, limit: int = 10) -> dict:
    """仓库搜索，便于先定位再读议题/代码。"""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "query 为空"}
    r = await _get("/search/repositories",
                   {"q": q, "per_page": max(1, min(int(limit or 10), 30)),
                    "sort": "stars", "order": "desc"})
    if not r["ok"]:
        return r
    data: Any = r["data"]
    return {"ok": True, "total": data.get("total_count"),
            "items": [_slim_repo(i) for i in (data.get("items") or [])]}
