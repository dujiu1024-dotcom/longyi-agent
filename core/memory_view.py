"""长期记忆的飞书视图（多维表格）。

主从关系：
- 真源：SQLite `memories` 表（FTS5 检索），所有写入/召回/巩固都在这里；
- 视图：飞书多维表格「Atlas 长期记忆」，只做可查阅镜像，可由真源完整重建。

本模块只负责把 memories 同步成表格行（新增/删除），不承载独立数据，
也不接受绕过 memories 的直接写入。
"""

import asyncio
import json
import logging
import os
import threading
import time
from typing import Any

import lark_oapi as lark
from lark_oapi import BaseRequest

from core import db
from memory import store as memory_store

logger = logging.getLogger("agent.memory_view")

VIEW_NAME = "Atlas 长期记忆"
TABLE_NAME = "记忆"
MAX_CONTENT = 20000

FIELD_SCHEMA = [
    {"field_name": "标题", "type": 1},
    {"field_name": "类型", "type": 3, "property": {"options": [
        {"name": "记忆"}, {"name": "笔记"}, {"name": "任务报告"}, {"name": "链接"}]}},
    {"field_name": "内容", "type": 1},
    {"field_name": "标签", "type": 1},
    {"field_name": "来源", "type": 1},
    {"field_name": "引用", "type": 15},
    {"field_name": "写入时间", "type": 5, "property": {"date_formatter": "yyyy/MM/dd HH:mm"}},
]

_client: Any = None
_lock = threading.Lock()
_sync_lock = threading.RLock()


def _get_client() -> Any:
    global _client
    if _client is None:
        app_id = os.getenv("FEISHU_APP_ID", "").strip()
        app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
        if not app_id or not app_secret:
            raise RuntimeError("FEISHU_APP_ID / FEISHU_APP_SECRET 未配置")
        _client = (lark.Client.builder().app_id(app_id).app_secret(app_secret)
                   .log_level(lark.LogLevel.WARNING).build())
    return _client


def _api(method: str, uri: str, body: dict | None = None,
         query: dict | None = None) -> dict:
    http_method = getattr(lark.HttpMethod, method.upper())
    req = (BaseRequest.builder().http_method(http_method).uri(uri)
           .token_types({lark.AccessTokenType.TENANT}).body(body or {}).build())
    for k, v in (query or {}).items():
        req.add_query(k, v)
    with _lock:
        resp = _get_client().request(req)
    content = b""
    if getattr(resp, "raw", None) is not None and getattr(resp.raw, "content", None):
        content = resp.raw.content
    try:
        data = json.loads(content.decode("utf-8")) if content else {}
    except Exception:
        data = {}
    if data.get("code", 0) != 0:
        raise RuntimeError(f"飞书 API 失败 code={data.get('code')} msg={data.get('msg')} uri={uri}")
    return data.get("data") or {}


# ---------- 视图初始化 ----------

def ensure() -> dict:
    """确保视图存在，返回 {app_token, table_id, url}。已有则复用。"""
    app_token = db.get_kv("mem_view_app_token") or db.get_kv("kb_app_token")
    table_id = db.get_kv("mem_view_table_id") or db.get_kv("kb_table_id")
    if app_token and table_id:
        _migrate_names(app_token, table_id)
        return _remember(app_token, table_id)

    created = False
    if app_token:
        try:
            _api("GET", f"/open-apis/bitable/v1/apps/{app_token}")
        except Exception:
            app_token = None
    if not app_token:
        data = _api("POST", "/open-apis/bitable/v1/apps", {"name": VIEW_NAME})
        app = data.get("app") or {}
        app_token = app.get("app_token") or ""
        if not app_token:
            raise RuntimeError("创建多维表格视图失败：未返回 app_token")
        db.set_kv("mem_view_app_token", app_token)
        created = True

    if not table_id:
        data = _api("POST", f"/open-apis/bitable/v1/apps/{app_token}/tables",
                    {"table": {"name": TABLE_NAME, "default_view_name": "全部记忆",
                               "fields": FIELD_SCHEMA}})
        table_id = (data.get("table_id") or (data.get("table") or {}).get("table_id") or "")
        if not table_id:
            raise RuntimeError("创建视图数据表失败：未返回 table_id")

    info = _remember(app_token, table_id)
    if created:
        logger.info("长期记忆视图已创建 app_token=%s", app_token)
    if db.get_kv("mem_view_granted") != "1" and _grant_owner(app_token):
        db.set_kv("mem_view_granted", "1")
    return info


def _remember(app_token: str, table_id: str) -> dict:
    url = f"https://feishu.cn/base/{app_token}?table={table_id}"
    db.set_kv("mem_view_app_token", app_token)
    db.set_kv("mem_view_table_id", table_id)
    db.set_kv("mem_view_url", url)
    return {"app_token": app_token, "table_id": table_id, "url": url}


def _migrate_names(app_token: str, table_id: str) -> None:
    """把早期「知识库」命名改成「长期记忆视图」（只做一次）。"""
    if db.get_kv("mem_view_renamed") == "1":
        return
    try:
        _api("PATCH", f"/open-apis/bitable/v1/apps/{app_token}", {"name": VIEW_NAME})
        _api("PATCH", f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}",
             {"name": TABLE_NAME})
        db.set_kv("mem_view_renamed", "1")
    except Exception as exc:
        logger.warning("视图重命名失败（不影响同步）：%s", str(exc)[:160])


def _grant_owner(app_token: str) -> bool:
    open_id = db.last_feishu_user()
    if not open_id:
        return False
    try:
        _api("POST", f"/open-apis/drive/v1/permissions/{app_token}/members",
             {"member_type": "openid", "member_id": open_id, "perm": "edit"},
             {"type": "bitable"})
        return True
    except Exception as exc:
        logger.warning("视图授权失败：%s", str(exc)[:160])
        return False


# ---------- 镜像同步（真源 = memories） ----------

def _load_map() -> dict:
    try:
        data = json.loads(db.get_kv("mem_view_map", "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_map(mapping: dict) -> None:
    db.set_kv("mem_view_map", json.dumps(mapping, ensure_ascii=False))


def _record_fields(mem: dict) -> dict:
    content = str(mem.get("content") or "")
    kind = str(mem.get("kind") or "fact")
    title = content[:80] or f"记忆#{mem.get('id')}"
    return {
        "标题": title[:200],
        "类型": "记忆",
        "内容": content[:MAX_CONTENT],
        "标签": kind,
        "来源": f"memory#{mem.get('id')}",
        "写入时间": _ts_ms(mem.get("created_at")),
    }


def _ts_ms(value: Any) -> int:
    if not value:
        return int(time.time() * 1000)
    try:
        from datetime import datetime, timezone

        dt = datetime.fromisoformat(str(value).replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return int(time.time() * 1000)


def _mirror_sync_impl() -> dict:
    """把当前有效记忆对齐到视图：缺的补、失效的删。真源仍是 memories。"""
    with _sync_lock:
        info = ensure()
        app, tbl = info["app_token"], info["table_id"]
        active = {str(m["id"]): m for m in db.active_memories(2000)}
        mapping = _load_map()
        added = removed = 0

        missing = [(mid, mem) for mid, mem in active.items() if mid not in mapping]
        for i in range(0, len(missing), 100):
            chunk = missing[i:i + 100]
            try:
                data = _api(
                    "POST",
                    f"/open-apis/bitable/v1/apps/{app}/tables/{tbl}/records/batch_create",
                    {"records": [{"fields": _record_fields(mem)} for _, mem in chunk]},
                )
                records = data.get("records") or data.get("items") or []
                for (mid, _), rec in zip(chunk, records):
                    mapping[mid] = (rec or {}).get("record_id", "")
                    added += 1
            except Exception:
                logger.exception("镜像批量写入失败（%s 条）", len(chunk))

        stale = [(mid, rid) for mid, rid in mapping.items() if mid not in active and rid]
        for i in range(0, len(stale), 500):
            chunk = stale[i:i + 500]
            try:
                _api("POST", f"/open-apis/bitable/v1/apps/{app}/tables/{tbl}/records/batch_delete",
                     {"records": [rid for _, rid in chunk]})
                removed += len(chunk)
            except Exception:
                logger.warning("镜像批量删除失败（%s 条）", len(chunk), exc_info=True)
        for mid, _ in stale:
            mapping.pop(mid, None)

        _save_map({k: v for k, v in mapping.items() if k in active})
        return {"view_records": len(mapping), "added": added, "removed": removed}


def mirror_sync() -> dict:
    """执行镜像同步并记录回执（成功/失败都落 kv，供 /kb status 和失败推送使用）。"""
    try:
        result = _mirror_sync_impl()
        db.set_kv("mem_view_last_sync", json.dumps(
            {"at": db.now(), "ok": True, **result}, ensure_ascii=False))
        return result
    except Exception as exc:
        db.set_kv("mem_view_last_sync", json.dumps(
            {"at": db.now(), "ok": False,
             "error": f"{type(exc).__name__}: {str(exc)[:300]}"}, ensure_ascii=False))
        raise


def stats() -> dict:
    info = ensure()
    mapping = _load_map()
    return {"url": info["url"], "view_records": len(mapping),
            "memories": db.counts()["memories"]}


def rebuild() -> dict:
    """清空视图后按真源重建（视图是纯镜像，可随时重建）。"""
    with _sync_lock:
        info = ensure()
        app, tbl = info["app_token"], info["table_id"]
        ids: list[str] = []
        page_token = ""
        while True:
            query = {"page_size": 500}
            if page_token:
                query["page_token"] = page_token
            data = _api("GET", f"/open-apis/bitable/v1/apps/{app}/tables/{tbl}/records",
                        None, query)
            ids.extend(r.get("record_id") for r in (data.get("items") or []) if r.get("record_id"))
            if not data.get("has_more") or not data.get("page_token"):
                break
            page_token = data["page_token"]
        for i in range(0, len(ids), 500):
            try:
                _api("POST", f"/open-apis/bitable/v1/apps/{app}/tables/{tbl}/records/batch_delete",
                     {"records": ids[i:i + 500]})
            except Exception:
                logger.warning("视图清理失败（继续重建）", exc_info=True)
        _save_map({})
        return mirror_sync()


def remember(content: str, kind: str = "fact", source: str = "agent",
             importance: float = 0.6) -> dict:
    """写入长期记忆（真源），随后增量同步到视图。"""
    mem_id = memory_store.add_memory(content, kind=kind, source=source,
                                     confidence=0.7, importance=importance)
    if not mem_id:
        return {"ok": False, "error": "内容过短或重复，未写入长期记忆"}
    try:
        mirror_sync()
    except Exception:
        logger.warning("记忆已写入真源，但视图同步失败", exc_info=True)
    return {"ok": True, "memory_id": mem_id}


# ---------- 异步封装（worker） ----------

async def a_ensure() -> dict:
    return await asyncio.to_thread(ensure)


async def a_sync() -> dict:
    return await asyncio.to_thread(mirror_sync)


async def a_stats() -> dict:
    return await asyncio.to_thread(stats)


async def a_rebuild() -> dict:
    return await asyncio.to_thread(rebuild)
