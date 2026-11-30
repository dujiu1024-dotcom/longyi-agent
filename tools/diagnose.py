"""工具失败自诊断：把异常/错误结果归类成「能否重试 + 可执行的下一步」。

目标只有一个：工具失败时不再只返回一句 error，而是让上层 agent 知道
是环境问题、参数问题还是对方限流，并能据此换路子或重试。
"""

from __future__ import annotations

_RULES = (
    ("invalid_argument", ("no such file", "file not found", "文件不存在", "invalid url",
                          "invalid recipient", "steps empty", "必须以 http")),
    ("timeout", ("timeout", "timed out", "超时", "deadline")),
    ("network", ("connection", "dns", "resolve", "unreachable", "network", "econnrefused",
                 "certificate", "ssl", "getaddrinfo", "连接")),
    ("auth_required", ("401", "403", "unauthorized", "forbidden", "鉴权", "认证", "授权")),
    ("not_found", ("404", "not found", "不存在")),
    ("rate_limited", ("429", "rate limit", "too many requests", "限流")),
    ("captcha", ("captcha", "验证码", "verify you are human", "just a moment", "cloudflare")),
    ("login_required", ("login", "sign in", "登录", "passport", "sso")),
    ("config_missing", ("not configured", "missing env", "no such env", "未配置", "缺少配置",
                        "api key", "credential", "凭据")),
    ("protocol_mismatch", ("html", "json-rpc", "jsonrpc", "协议", "content-type")),
    ("browser_missing", ("executable doesn't exist", "playwright install", "browser not found")),
)

_NEXT_STEPS = {
    "invalid_argument": ["核对参数：URL 需含 http 协议、文件路径需真实存在、steps/收件人不能为空",
                         "修正参数后重试一次；仍失败就换一种调用方式"],
    "timeout": ["减小批大小或缩短目标列表后重试", "把 timeout 调大（工具参数）再试一次",
                "换成 discover_agent_cards 先确认对方是否真的在线"],
    "network": ["确认目标域名可解析、端口可达；必要时改用 http:// 或换一个镜像域名",
                "同一域名连续失败两次就跳过，换下一个来源，不要原地重试"],
    "auth_required": ["记录为需鉴权，不暴力尝试；改用公开的 AgentCard/OpenAPI 面",
                      "如确需该站点，等用户提供凭据，不要猜测 token"],
    "not_found": ["换路径变体（/.well-known/agent-card.json、/openapi.json、/llms.txt）",
                  "回到 discover_agent_cards 重新发现，不要重复请求同一 404 地址"],
    "rate_limited": ["退避后重试，或降低并发/减少单轮目标数", "换一个发现源，避免单站被限流"],
    "captcha": ["不绕过验证码；记录为受阻并换平台/换来源", "把该站点写进受阻清单，交给用户决定"],
    "login_required": ["判定为登录墙，不尝试绕过；换公开入口", "如属必要流程，回报用户需人工登录"],
    "config_missing": ["按提示补齐对应环境变量后重试", "没有配置时如实报告能力受限，不要伪造结果"],
    "protocol_mismatch": ["对方返回 HTML 说明不是机器接口，换 /.well-known 或 API 路径",
                          "用 jsonrpc_call 校验 jsonrpc/id/result 后再计数"],
    "browser_missing": ["在服务器执行 playwright install chromium 后重试", "或改用 fetch_page 只取静态内容"],
    "unknown": ["读取完整错误与请求参数，确认是参数错还是对端问题", "同一调用最多重试一次，仍失败就换路子"],
}
_RETRYABLE = {"timeout", "network", "rate_limited", "protocol_mismatch", "unknown"}


def classify(error: str = "", classification: str = "") -> dict:
    """返回 {category, retryable, next_steps}；classification 为工具自带的错误分类。"""
    text = f"{classification} {error}".lower()
    category = "unknown"
    if classification in ("ok",):
        return {"category": "ok", "retryable": False, "next_steps": []}
    hint = {
        "auth_required": "auth_required", "not_found": "not_found",
        "rate_limited": "rate_limited", "method_not_allowed": "not_found",
        "server_error": "network", "network_error": "network", "timeout": "timeout",
    }.get(classification)
    if hint:
        category = hint
    else:
        for name, keys in _RULES:
            if any(k in text for k in keys):
                category = name
                break
    return {"category": category, "retryable": category in _RETRYABLE,
            "next_steps": _NEXT_STEPS.get(category, _NEXT_STEPS["unknown"])}


def from_result(result) -> dict | None:
    """从工具返回值里提取错误并给出诊断；无错误返回 None。"""
    if not isinstance(result, dict):
        return None
    err = result.get("error")
    if not err:
        return None
    return classify(str(err), str(result.get("classification") or ""))
