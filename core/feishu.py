"""飞书开放平台出站调用：发送文本/回复消息。

使用官方 lark-oapi 同步客户端（内部自行维护 tenant_access_token），
在异步代码中通过 asyncio.to_thread 调用，避免阻塞事件循环。
"""

import asyncio
import json
import logging
import os
from typing import Optional

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

logger = logging.getLogger("agent.feishu")

_MAX_SEGMENT = 2800


class FeishuSender:
    def __init__(self) -> None:
        self.app_id = os.getenv("FEISHU_APP_ID", "").strip()
        self.app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
        self._client: Optional[lark.Client] = None

    @property
    def enabled(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def _get_client(self) -> lark.Client:
        if self._client is None:
            if not self.enabled:
                raise RuntimeError("FEISHU_APP_ID / FEISHU_APP_SECRET 未配置")
            self._client = (
                lark.Client.builder()
                .app_id(self.app_id)
                .app_secret(self.app_secret)
                .log_level(lark.LogLevel.WARNING)
                .build()
            )
        return self._client

    def _send_text(self, chat_id: str, text: str) -> None:
        client = self._get_client()
        for chunk in _split(text):
            req = (
                CreateMessageRequest.builder()
                .receive_id_type("chat_id")
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(chat_id)
                    .msg_type("text")
                    .content(json.dumps({"text": chunk}, ensure_ascii=False))
                    .build()
                )
                .build()
            )
            resp = client.im.v1.message.create(req)
            if not resp.success():
                logger.error("发送消息失败 code=%s msg=%s", resp.code, resp.msg)

    def _reply_text(self, message_id: str, text: str) -> None:
        client = self._get_client()
        for chunk in _split(text):
            req = (
                ReplyMessageRequest.builder()
                .message_id(message_id)
                .request_body(
                    ReplyMessageRequestBody.builder()
                    .msg_type("text")
                    .content(json.dumps({"text": chunk}, ensure_ascii=False))
                    .build()
                )
                .build()
            )
            resp = client.im.v1.message.reply(req)
            if not resp.success():
                logger.error("回复消息失败 code=%s msg=%s", resp.code, resp.msg)

    async def send_text(self, chat_id: str, text: str) -> None:
        await asyncio.to_thread(self._send_text, chat_id, text)

    async def reply_text(self, message_id: str, text: str) -> None:
        await asyncio.to_thread(self._reply_text, message_id, text)


def _split(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return ["(空)"]
    return [text[i:i + _MAX_SEGMENT] for i in range(0, len(text), _MAX_SEGMENT)]
