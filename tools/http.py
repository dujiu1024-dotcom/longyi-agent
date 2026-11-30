"""受限 HTTP 抓取器：统一 UA、超时、大小上限、同域限速（≤1 req/s）。"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import httpx

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
MAX_BODY = 800_000  # 字符上限，避免大页面吃内存


@dataclass
class FetchResult:
    url: str
    final_url: str = ""
    status: int = 0
    content_type: str = ""
    text: str = ""
    elapsed: float = 0.0
    error: Optional[str] = None
    headers: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status < 300


class Fetcher:
    def __init__(self, concurrency: int = 12, timeout: float = 10.0, per_host_interval: float = 1.0):
        self._sem = asyncio.Semaphore(concurrency)
        self._host_last: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._interval = per_host_interval
        self._timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "Fetcher":
        self._client = httpx.AsyncClient(
            headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            timeout=httpx.Timeout(self._timeout, connect=8.0),
            follow_redirects=True,
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _wait_host(self, host: str) -> None:
        while True:
            async with self._lock:
                last = self._host_last.get(host, 0.0)
                wait = last + self._interval - time.monotonic()
                if wait <= 0:
                    self._host_last[host] = time.monotonic()
                    return
                # 释放锁再睡，避免阻塞其他域
            await asyncio.sleep(min(wait, 0.5))

    async def get(self, url: str, method: str = "GET", json_body: Optional[dict] = None,
                  headers: Optional[dict] = None) -> FetchResult:
        assert self._client is not None, "Fetcher 必须在 async with 中使用"
        host = urlparse(url).netloc
        await self._wait_host(host)
        started = time.monotonic()
        try:
            req_headers = dict(headers or {})
            if json_body:
                req_headers.setdefault("Content-Type", "application/json")
            async with self._sem:
                resp = await self._client.request(
                    method,
                    url,
                    json=json_body,
                    headers=req_headers or None,
                )
            text = resp.text[:MAX_BODY]
            return FetchResult(
                url=url,
                final_url=str(resp.url),
                status=resp.status_code,
                content_type=resp.headers.get("content-type", ""),
                text=text,
                elapsed=round(time.monotonic() - started, 3),
                headers={k: v for k, v in resp.headers.items() if k.lower() in
                         ("server", "x-powered-by", "content-type", "x-ratelimit-limit")},
            )
        except Exception as exc:
            return FetchResult(
                url=url,
                error=f"{type(exc).__name__}: {str(exc)[:160]}",
                elapsed=round(time.monotonic() - started, 3),
            )
