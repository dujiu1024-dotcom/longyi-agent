"""服务器端浏览器能力：Playwright + Chromium，按需启动、单实例、空闲 5 分钟回收。

内存策略（设计 §1.2/§6.6）：不常驻；一次只开一个浏览器实例与一个页面；
--disable-dev-shm-usage + --renderer-process-limit=2 控制内存；空闲自动 close。

若配置了 AGENT_BROWSER_CDP_URL（例如 WireGuard 隧道内的 http://10.66.66.2:9222），
则改为通过 CDP 连接本机 Chrome（独立 profile，不含用户默认登录态）；此时不负责
浏览器生命周期，空闲也不回收。
"""

import asyncio
import os
import time
from pathlib import Path
from typing import Optional

IDLE_SECONDS = int(os.getenv("AGENT_BROWSER_IDLE", "300"))
CDP_URL = os.getenv("AGENT_BROWSER_CDP_URL", "").strip()
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
LAUNCH_ARGS = [
    "--disable-dev-shm-usage",
    "--renderer-process-limit=2",
    "--disable-gpu",
    "--no-sandbox",
    "--disable-extensions",
    "--mute-audio",
]


class BrowserManager:
    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()
        self._last_used = 0.0
        self._reaper: Optional[asyncio.Task] = None
        # 跨调用保持的会话（登录态沿用同一 context + page）
        self._session_ctx = None
        self._session_page = None
        self._session_proxy = None

    async def _ensure_browser(self):
        if self._browser is not None:
            self._last_used = time.monotonic()
            return self._browser
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        if CDP_URL:
            # 连接本机 Chrome（经 WireGuard），仅借用其能力，不接管生命周期
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(CDP_URL)
            except Exception:
                # 本机 Chrome/CDP 不可达时回退到服务器本地无头 Chromium，保证工具可用
                self._browser = await self._pw.chromium.launch(headless=True, args=LAUNCH_ARGS)
                self._reaper = asyncio.create_task(self._reap_idle())
        else:
            self._browser = await self._pw.chromium.launch(headless=True, args=LAUNCH_ARGS)
            self._reaper = asyncio.create_task(self._reap_idle())
        self._last_used = time.monotonic()
        return self._browser

    async def _reap_idle(self) -> None:
        while True:
            await asyncio.sleep(30)
            if self._browser is not None and time.monotonic() - self._last_used > IDLE_SECONDS:
                await self.close()

    async def close(self) -> None:
        if self._session_ctx is not None:
            try:
                await self._session_ctx.close()
            except Exception:
                pass
            self._session_ctx = None
            self._session_page = None
        if self._browser is not None:
            # CDP 模式下浏览器属于用户本机，只断开连接，不关闭进程
            if not CDP_URL:
                try:
                    await self._browser.close()
                except Exception:
                    pass
            self._browser = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None

    async def _ensure_page(self, reset: bool = False, proxy: str | None = None):
        """返回跨调用复用的页面（同一 context 保留 cookie/登录态）。

        reset=True 时丢弃旧会话重建；proxy 变化时重建 context 以套用新代理。
        默认复用同一 page，让多步注册/登录流程能连起来。
        """
        proxy = (proxy or "").strip() or None
        if (self._session_page is not None and not self._session_page.is_closed()
                and not reset and proxy == self._session_proxy):
            return self._session_page
        if self._session_ctx is not None:
            try:
                await self._session_ctx.close()
            except Exception:
                pass
            self._session_ctx = None
            self._session_page = None
        browser = await self._ensure_browser()
        kwargs = {"viewport": {"width": 1280, "height": 800},
                  "user_agent": DEFAULT_UA, "locale": "zh-CN"}
        if proxy:
            kwargs["proxy"] = {"server": proxy}
        self._session_ctx = await browser.new_context(**kwargs)
        self._session_page = await self._session_ctx.new_page()
        self._session_proxy = proxy
        return self._session_page

    def _shot(self, page, prefix: str = "act") -> str:
        shot_dir = Path(os.getenv("AGENT_ARTIFACT_DIR", "/var/lib/agent/artifacts")).parent / "screenshots"
        shot_dir.mkdir(parents=True, exist_ok=True)
        path = shot_dir / f"{prefix}-{int(time.time() * 1000)}.png"
        return path

    async def _run_op(self, page, op: str, step: dict) -> str:
        """执行单个浏览器动作；抛异常由 interact 重试。"""
        if op == "goto":
            await page.goto(str(step.get("url") or ""), wait_until="domcontentloaded",
                            timeout=int(step.get("timeout_ms", 25000)))
            return page.url
        if op == "click":
            if step.get("selector"):
                await page.click(str(step["selector"]), timeout=8000)
            elif step.get("text"):
                await page.get_by_text(str(step["text"]), exact=False).first.click(timeout=8000)
            elif "x" in step and "y" in step:
                await page.mouse.click(int(step["x"]), int(step["y"]))
            else:
                raise ValueError("click 需要 selector / text / (x,y) 之一")
            return "clicked"
        if op in ("fill", "type"):
            if not step.get("selector"):
                raise ValueError(f"{op} 需要 selector")
            await page.fill(str(step["selector"]), str(step.get("text") or ""), timeout=8000)
            return "filled"
        if op == "press":
            await page.keyboard.press(str(step.get("key") or "Enter"))
            return "pressed"
        if op == "scroll":
            await page.mouse.wheel(0, int(step.get("dy", 800)))
            return "scrolled"
        if op == "wait":
            await page.wait_for_timeout(int(step.get("ms", 1000)))
            return "waited"
        if op == "wait_for":
            if not step.get("selector"):
                raise ValueError("wait_for 需要 selector")
            await page.wait_for_selector(str(step["selector"]),
                                         timeout=int(step.get("timeout_ms", 8000)))
            return "appeared"
        if op == "upload":
            if not (step.get("selector") and step.get("file")):
                raise ValueError("upload 需要 selector 和 file")
            await page.set_input_files(str(step["selector"]), str(step["file"]))
            return "uploaded"
        if op == "submit":
            if step.get("selector"):
                await page.click(str(step["selector"]), timeout=8000)
            else:
                await page.keyboard.press("Enter")
            return "submitted"
        if op == "text":
            return (await page.inner_text(str(step.get("selector") or "body")))[:1200]
        if op == "screenshot":
            path = self._shot(page, "act-step")
            await page.screenshot(path=str(path), full_page=bool(step.get("full", False)))
            return str(path)
        raise ValueError(f"未知操作 {op}")

    async def interact(self, url: str = "", steps: list | None = None, screenshot: bool = True,
                       timeout_ms: int = 25000, wait_ms: int = 600,
                       reset: bool = False, proxy: str | None = None) -> dict:
        """在复用页面里按步骤点击/输入/上传/提交，每步失败重试两次，末尾截图留证。

        默认复用同一 context+page，因此前一次调用建立的 cookie/登录态会延续到下一次；
        reset=True 时丢弃旧会话重建；proxy 非空时该会话走指定 HTTP 代理（如隧道出口）。
        """
        steps = steps or []
        result: dict = {"url": url, "final_url": url, "title": "", "ok": True,
                        "steps": [], "errors": [], "screenshot": None, "text": "",
                        "reused_session": not reset, "proxy": proxy or None}
        async with self._lock:
            started = time.monotonic()
            try:
                page = await self._ensure_page(reset, proxy)
            except Exception as exc:
                result["ok"] = False
                result["errors"].append({"step": "launch", "error": f"{type(exc).__name__}: {str(exc)[:240]}"})
                return result
            try:
                if url:
                    await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    await page.wait_for_timeout(wait_ms)
                for idx, step in enumerate(steps):
                    op = str((step or {}).get("op") or "")
                    label = f"{idx + 1}:{op}"
                    last_exc = None
                    detail = ""
                    for attempt in range(3):
                        try:
                            detail = await self._run_op(page, op, step)
                            last_exc = None
                            break
                        except Exception as exc:
                            last_exc = exc
                            if attempt < 2:
                                await asyncio.sleep(0.5 * (attempt + 1))
                    if last_exc is not None:
                        result["ok"] = False
                        result["errors"].append({"step": label,
                                                 "error": f"{type(last_exc).__name__}: {str(last_exc)[:220]}"})
                        break
                    result["steps"].append({"step": label, "ok": True, "detail": detail})
                result["final_url"] = page.url
                result["title"] = (await page.title())[:200]
                result["text"] = (await page.inner_text("body"))[:4000]
            except Exception as exc:
                result["ok"] = False
                result["errors"].append({"step": "session", "error": f"{type(exc).__name__}: {str(exc)[:240]}"})
            finally:
                if screenshot:
                    try:
                        path = self._shot(page, "act")
                        await page.screenshot(path=str(path))
                        result["screenshot"] = str(path)
                    except Exception:
                        pass
                # 不关闭页面：保留会话供下一次调用继续（reaper 空闲到时统一回收）
                self._last_used = time.monotonic()
            result["elapsed"] = round(time.monotonic() - started, 2)
        return result

    async def render(self, url: str, timeout_ms: int = 25000, screenshot: bool = True,
                     wait_ms: int = 1500, proxy: str | None = None) -> dict:
        """打开页面并返回渲染后的文本；失败抛异常由调用方处理。"""
        result: dict = {"url": url, "final_url": url, "title": "", "text": "",
                        "html_len": 0, "screenshot": None, "error": None}
        async with self._lock:
            started = time.monotonic()
            browser = await self._ensure_browser()
            kwargs = {"viewport": {"width": 1280, "height": 800},
                      "user_agent": DEFAULT_UA, "locale": "zh-CN"}
            if (proxy or "").strip():
                kwargs["proxy"] = {"server": proxy.strip()}
            context = await browser.new_context(**kwargs)
            page = await context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                await page.wait_for_timeout(wait_ms)
                result["final_url"] = page.url
                result["title"] = (await page.title())[:200]
                result["text"] = (await page.inner_text("body"))[:4000]
                result["html_len"] = len(await page.content())
                if screenshot:
                    shot_dir = Path(os.getenv("AGENT_ARTIFACT_DIR", "/var/lib/agent/artifacts")).parent / "screenshots"
                    shot_dir.mkdir(parents=True, exist_ok=True)
                    path = shot_dir / f"browse-{int(time.time())}.png"
                    await page.screenshot(path=str(path))
                    result["screenshot"] = str(path)
            except Exception as exc:
                result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            finally:
                await context.close()
                self._last_used = time.monotonic()
            result["elapsed"] = round(time.monotonic() - started, 2)
        return result


manager = BrowserManager()


async def render(url: str, **kwargs) -> dict:
    return await manager.render(url, **kwargs)


async def interact(url: str = "", **kwargs) -> dict:
    return await manager.interact(url, **kwargs)


async def shutdown() -> None:
    await manager.close()
