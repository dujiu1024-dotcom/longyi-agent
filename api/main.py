"""agent-api：HTTP 健康检查 + 飞书长连接常驻协程。

监听 127.0.0.1:8100，不占 nginx 的 80 与 iterwave 的 8000。
"""

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from core import db, feishu_link

logging.basicConfig(
    level=os.getenv("AGENT_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("agent.api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    feishu_link.start()
    logger.info("agent-api 启动完成")
    yield


app = FastAPI(title="agent-api", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "service": "agent-api",
        "feishu_link": feishu_link.status(),
        "db": db.counts(),
    }
