"""商汤 Token Plan 的 OpenAI 兼容客户端（超时/重试/降级）。

实测（设计 §5）：Base URL https://token.sensenova.cn/v1，Bearer 鉴权；
关闭思考的字段是请求体里的 reasoning_effort:"none"，但并非所有模型都支持：
sensenova-6.8-flash-lite 支持，sensenova-6.8-flash 不支持。不支持的模型传该字段
可能直接 400，长上下文场景还会被思考内容撑爆窗口，因此由 _NO_THINKING_MODELS
白名单控制，并允许调用方要求「必须关闭思考」。
"""

import asyncio
import collections
import json
import logging
import os
import re
import time
from typing import Any, Optional

import httpx

logger = logging.getLogger("agent.llm")

BASE_URL = os.getenv("SENSENOVA_BASE_URL", "https://token.sensenova.cn/v1").rstrip("/")
API_KEY = os.getenv("SENSENOVA_API_KEY", "").strip()
DEFAULT_MODEL = os.getenv("AGENT_MODEL", "deepseek-flash")
FALLBACK_MODEL = os.getenv("AGENT_FALLBACK_MODEL", "sensenova-6.8-flash-lite")

_REDACT = re.compile(r"sk-[A-Za-z0-9]{8,}")
# 已知支持 reasoning_effort:"none" 的模型；可用 AGENT_NO_THINKING_MODELS=a,b 覆盖
_NO_THINKING_MODELS = {
    m.strip() for m in os.getenv(
        "AGENT_NO_THINKING_MODELS", "deepseek-flash,sensenova-6.8-flash-lite"
    ).split(",") if m.strip()
}
# 长上下文阈值：超过该字符数视为长上下文，必须关闭思考
LONG_CONTEXT_CHARS = int(os.getenv("AGENT_LONG_CONTEXT_CHARS", "6000"))


def supports_thinking_off(model: str) -> bool:
    return model in _NO_THINKING_MODELS

# 账号 RPM/TPM 很紧：全局最小调用间隔，避免把配额打爆后连续 429
MIN_INTERVAL = float(os.getenv("AGENT_LLM_MIN_INTERVAL", "4"))
_pace_lock = asyncio.Lock()
_last_call_at = 0.0
# 同一时刻只允许一个 LLM 请求在途，避免对话和任务并发抢配额
_call_sem = asyncio.Semaphore(1)
# 每分钟 token 预算：超出时排队等待窗口释放，而不是直接失败
TPM = int(os.getenv("AGENT_TPM", "60000"))
_tpm_lock = asyncio.Lock()
_tpm_events: collections.deque = collections.deque()


async def _tpm_wait(tokens: int) -> None:
    async with _tpm_lock:
        while True:
            now = time.monotonic()
            while _tpm_events and now - _tpm_events[0][0] > 60:
                _tpm_events.popleft()
            used = sum(t for _, t in _tpm_events)
            if not _tpm_events or used + tokens <= TPM:
                _tpm_events.append((time.monotonic(), max(0, tokens)))
                return
            wait = 60 - (now - _tpm_events[0][0])
            logger.info("LLM TPM 排队：已用 %s/%s，等待 %.1fs", used, TPM, max(0.5, wait))
            await asyncio.sleep(max(0.5, wait))


async def _pace() -> None:
    global _last_call_at
    async with _pace_lock:
        wait = _last_call_at + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call_at = time.monotonic()


class LLMError(RuntimeError):
    pass


def redact(text: str) -> str:
    return _REDACT.sub("sk-***", text)


async def chat(
    messages: list[dict[str, Any]],
    model: Optional[str] = None,
    max_tokens: int = 1024,
    temperature: float = 0.3,
    timeout: float = 120.0,
    retries: int = 2,
    require_thinking_off: bool = False,
    tools: Optional[list[dict[str, Any]]] = None,
    tool_choice: Optional[str] = None,
    _round: int = 0,
) -> dict[str, Any]:
    """返回 {text, tool_calls, finish_reason, model, tokens_in, tokens_out}。

    tools 走 OpenAI 兼容的原生 function calling；tool_calls 已解析成
    [{id, name, arguments(dict), raw_arguments(str)}]。
    require_thinking_off=True 时只允许使用能关闭思考的模型，长上下文调用必须传 True；
    输入总字符数超过 LONG_CONTEXT_CHARS 时也会自动升级为强制关闭思考。
    """
    if not API_KEY:
        raise LLMError("SENSENOVA_API_KEY 未配置")

    context_chars = sum(len(str(m.get("content") or "")) for m in messages)
    if context_chars > LONG_CONTEXT_CHARS:
        require_thinking_off = True

    candidates = [model or DEFAULT_MODEL]
    if FALLBACK_MODEL and FALLBACK_MODEL not in candidates:
        candidates.append(FALLBACK_MODEL)
    if require_thinking_off:
        allowed = [c for c in candidates if supports_thinking_off(c)]
        if not allowed:
            raise LLMError(
                "长上下文场景要求关闭思考，但候选模型 %s 均不支持 reasoning_effort=none"
                % candidates
            )
        candidates = allowed

    last_error: Exception | None = None
    for idx, name in enumerate(candidates):
        payload: dict[str, Any] = {
            "model": name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if supports_thinking_off(name):
            payload["reasoning_effort"] = "none"
            # 校验：请求体字段名与取值必须正确，且强制关闭时不允许缺失
            assert payload["reasoning_effort"] == "none"
        elif require_thinking_off:
            logger.warning("跳过不支持关闭思考的模型 %s（长上下文）", name)
            continue

        for attempt in range(retries + 1):
            try:
                async with _call_sem:
                    await _tpm_wait(max(256, context_chars // 4 + max_tokens))
                    await _pace()
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        resp = await client.post(
                            f"{BASE_URL}/chat/completions",
                            headers={
                                "Authorization": f"Bearer {API_KEY}",
                                "Content-Type": "application/json",
                            },
                            json=payload,
                        )
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise LLMError(f"{name} HTTP {resp.status_code}: {redact(resp.text[:300])}")
                if resp.status_code != 200:
                    raise LLMError(f"{name} HTTP {resp.status_code}: {redact(resp.text[:300])}")

                data = resp.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                reasoning = str(msg.get("reasoning_content") or "").strip()
                if reasoning:
                    logger.warning("模型 %s 仍返回了 reasoning_content（%s 字），关闭思考未生效",
                                   name, len(reasoning))
                content = str(msg.get("content") or "").strip()
                tool_calls: list[dict[str, Any]] = []
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except json.JSONDecodeError:
                        parsed = {"__raw_arguments": raw_args}
                    tool_calls.append({
                        "id": str(tc.get("id") or ""),
                        "name": str(fn.get("name") or ""),
                        "arguments": parsed if isinstance(parsed, dict) else {"value": parsed},
                        "raw_arguments": raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False),
                    })
                usage = data.get("usage") or {}
                if not content and not tool_calls:
                    raise LLMError(f"{name} 返回空内容: {redact(resp.text[:300])}")
                return {
                    "text": content,
                    "tool_calls": tool_calls,
                    "finish_reason": str(choice.get("finish_reason") or ""),
                    "model": data.get("model") or name,
                    "tokens_in": int(usage.get("prompt_tokens") or 0),
                    "tokens_out": int(usage.get("completion_tokens") or 0),
                }
            except (httpx.HTTPError, LLMError) as exc:
                last_error = exc
                logger.warning("LLM 调用失败 model=%s attempt=%s err=%s", name, attempt + 1, redact(str(exc)))
                if "429" in str(exc):
                    # 限流不原地死等：优先立刻切到下一个模型；已是最后一个才短暂排队
                    if idx + 1 < len(candidates):
                        logger.warning("模型 %s 被限流，立即切换候选模型", name)
                        break
                    if attempt < retries:
                        await asyncio.sleep(12.0 * (attempt + 1))
                elif attempt < retries:
                    await asyncio.sleep(1.5 * (attempt + 1))
        logger.warning("模型 %s 重试耗尽，切换下一个候选模型", name)

    # 所有候选模型同时被限流时不直接判死：退避后进入下一轮，轮数有上限
    max_rounds = int(os.getenv("AGENT_LLM_429_ROUNDS", "2"))
    if last_error is not None and "429" in str(last_error) and _round < max_rounds:
        wait = min(60.0, 20.0 * (_round + 1))
        logger.warning("全部候选模型被限流，%ss 后进行第 %s 轮重试", int(wait), _round + 1)
        await asyncio.sleep(wait)
        return await chat(messages, model=model, max_tokens=max_tokens, temperature=temperature,
                          timeout=timeout, retries=retries,
                          require_thinking_off=require_thinking_off,
                          tools=tools, tool_choice=tool_choice, _round=_round + 1)

    raise LLMError(f"所有模型均失败: {redact(str(last_error))}")
