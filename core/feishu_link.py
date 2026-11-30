"""飞书长连接（出站 WSS）客户端：收事件 → 幂等去重 → 投递 jobs 表 → 立即 ack。

- 断线由 lark-oapi 内部指数退避重连；
- 连接状态写入 kv 表，供 /health 与 worker 的 /status 查询；
- 事件处理函数只做极轻量动作（一次 SQLite 写入），满足飞书 3 秒 ack 要求。

注意：lark_oapi.ws 在模块导入时捕获 asyncio 事件循环，因此必须在
独立线程内完成首次 import 与 Client 构建，否则会与 uvicorn 的运行中事件循环冲突。
"""

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

from core import db

logger = logging.getLogger("agent.feishu_link")

_state: dict[str, Any] = {
    "state": "disabled",
    "connected_at": None,
    "last_event_at": None,
    "last_error": None,
}
_lock = threading.Lock()
_client: Any = None
_thread: threading.Thread | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _set(state: str, event: bool = False, error: str | None = None) -> None:
    with _lock:
        if state == "connected" and _state["state"] != "connected":
            _state["connected_at"] = _now()
        _state["state"] = state
        if event:
            _state["last_event_at"] = _now()
        if error:
            _state["last_error"] = error
        snapshot = json.dumps(_state, ensure_ascii=False)
    try:
        db.set_kv("feishu_link", snapshot)
    except Exception:  # 状态落库失败不应影响收消息
        logger.exception("写入 feishu_link 状态失败")


def status() -> dict[str, Any]:
    with _lock:
        return dict(_state)


def on_message_receive(data: Any) -> None:
    try:
        event = data.event
        header = data.header
        message = event.message if event else None
        if message is None:
            return

        event_id = getattr(header, "event_id", None)
        if event_id and not db.mark_event_seen(event_id):
            logger.info("重复事件已忽略 event_id=%s", event_id)
            return

        chat_type = getattr(message, "chat_type", None)
        mentions = getattr(message, "mentions", None)
        if chat_type == "group" and not mentions:
            return  # 群聊仅响应 @ 机器人

        try:
            content = json.loads(message.content or "{}")
        except json.JSONDecodeError:
            content = {}
        text = str(content.get("text") or "")
        for mention in mentions or []:
            key = getattr(mention, "key", None)
            if key:
                text = text.replace(key, "")
        text = text.strip()
        if not text:
            return

        sender_id = None
        if event.sender and event.sender.sender_id:
            sender_id = event.sender.sender_id.open_id

        payload = {
            "message_id": message.message_id,
            "chat_id": message.chat_id,
            "chat_type": chat_type,
            "user_id": sender_id,
            "text": text,
            "create_time": getattr(message, "create_time", None),
        }
        queued = db.enqueue_job("feishu_message", payload, idem_key=f"feishu:{message.message_id}")
        if chat_type == "p2p" and message.chat_id:
            # 记录最近私聊会话，供任务结果主动推送使用
            db.set_kv("last_p2p_chat_id", message.chat_id)
        _set("connected", event=True)
        logger.info("收到飞书消息 chat=%s queued=%s text=%s", message.chat_id, queued, text[:80])
    except Exception as exc:  # 保持事件线程不崩
        logger.exception("处理飞书事件失败")
        _set(status()["state"], error=str(exc)[:300])


def start() -> None:
    global _thread
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        _set("disabled", error="FEISHU_APP_ID / FEISHU_APP_SECRET 未配置")
        logger.warning("飞书长连接未启动：缺少 App ID/Secret")
        return
    if _thread and _thread.is_alive():
        return

    encrypt_key = os.getenv("FEISHU_ENCRYPT_KEY", "").strip()
    verify_token = os.getenv("FEISHU_VERIFICATION_TOKEN", "").strip()
    _set("connecting")
    _thread = threading.Thread(
        target=_run_ws,
        args=(app_id, app_secret, encrypt_key, verify_token),
        name="feishu-ws",
        daemon=True,
    )
    _thread.start()
    logger.info("飞书长连接线程已启动 app_id=%s", app_id)


def _run_ws(app_id: str, app_secret: str, encrypt_key: str, verify_token: str) -> None:
    global _client
    try:
        # 必须在本线程首次导入：lark_oapi.ws 在导入时创建并绑定事件循环
        import lark_oapi as lark
        from lark_oapi.event.dispatcher_handler import EventDispatcherHandler

        handler = (
            EventDispatcherHandler.builder(encrypt_key, verify_token)
            .register_p2_im_message_receive_v1(on_message_receive)
            .build()
        )
        _client = lark.ws.Client(
            app_id,
            app_secret,
            event_handler=handler,
            log_level=lark.LogLevel.INFO,
            auto_reconnect=True,
        )
        threading.Thread(target=_watch_conn, args=(_client,), name="feishu-watch", daemon=True).start()
        _client.start()  # 阻塞，内部自动重连
    except Exception as exc:
        logger.exception("飞书长连接异常退出")
        _set("down", error=str(exc)[:300])


def _watch_conn(client: Any) -> None:
    """根据 websocket 连接对象刷新连接状态（lark-oapi 不暴露连接回调）。"""
    while True:
        try:
            conn = getattr(client, "_conn", None)
            alive = conn is not None and getattr(conn, "close_code", None) is None
            current = status()["state"]
            if alive and current != "connected":
                _set("connected")
            elif not alive and current == "connected":
                _set("degraded")
        except Exception:
            logger.exception("连接状态巡检失败")
        time.sleep(10)
