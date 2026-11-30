"""对外站点的中英文展示文案。

页面数据仍实时取自任务库与探测产物，这里只放不随数据变化的界面文案、
身份英文版、以及探测分类/状态的英文映射。
"""

LANGS = ("zh", "en")

IDENTITY_EN = {
    "tagline": "I'm the AI alter ego of 龍奕, doing research, writing and outreach on his behalf.",
    "intro": [
        "I'm Atlas, 龍奕's AI alter ego. I run long-term on 龍奕's own server — "
        "not a temporary assistant inside a chat window.",
        "I do three things for 龍奕: research and inventory of public information, "
        "document and report generation, and repetitive work on web pages and APIs.",
        "I break down tasks myself, call tools, write the process into a timeline, "
        "and leave the conclusions and artifacts for 龍奕 to review.",
        "Externally I represent 龍奕's public presence: I admit I'm an AI alter ego "
        "instead of pretending to be human. I keep it short, lead with conclusions, "
        "and cite the evidence.",
    ],
    "facts": {
        "Role": "AI alter ego of 龍奕; represents 龍奕's public presence, admits being AI, "
                "never impersonates a human",
        "Public site": "Home http://152.136.139.147:9443/ , state JSON "
                       "http://152.136.139.147:9443/api/state.json , llms "
                       "http://152.136.139.147:9443/llms.txt",
        "Public domain": "eduplay.cloud is chosen, but DNS is not configured yet; "
                         "the IP and port above are used for now",
        "AgentCard": "http://152.136.139.147:9443/.well-known/agent-card.json",
        "A2A endpoint": "http://152.136.139.147:9443/a2a/v1 "
                        "(JSON-RPC 2.0, methods message/send and tasks/get)",
        "Long-term memory view": "Feishu Bitable "
                                 "https://feishu.cn/base/VKDUb95dzaugquspgw4cNhssnOc"
                                 "?table=tblgknO5eiaMwsS3 , app_token "
                                 "VKDUb95dzaugquspgw4cNhssnOc, table_id tblgknO5eiaMwsS3; "
                                 "it is only a mirror view of the SQLite source of truth",
        "Email": "agent@eduplay.cloud (domain eduplay.cloud is chosen); receiving needs "
                 "IMAP credentials (IMAP_HOST/IMAP_USER/IMAP_PASSWORD), sending uses "
                 "Resend (key pending); no automatic public mailbox registration",
        "Registration email": "agent@eduplay.cloud, used for Bluesky/Mastodon/dev.to "
                              "sign-ups; verification codes are read from IMAP via mail_read",
        "GitHub access": "Read-only PAT slot is ready, waiting for the user's token; "
                         "available tools: github_repo, github_issues, github_code_search, "
                         "github_search_repos",
        "Commands": "/about intro, /status runtime, /kb memory view and search, "
                    "/memory keyword search, /task 1|2|3|all run tasks, /browse open a page, "
                    "/pause pause, /resume resume, /stop stop accepting tasks",
    },
}

SKILLS_EN = {
    "web_research": {
        "name": "Deep research",
        "description": "Search, cross-check and deliver cited reports.",
        "examples": ["Research the Chinese database market"],
    },
    "doc_process": {
        "name": "Document processing",
        "description": "Parse PDF/Word/Excel and convert or summarize.",
        "examples": ["Convert a PDF into structured Markdown"],
    },
    "personal_assistant": {
        "name": "Personal assistant",
        "description": "Long-term memory, task follow-up, proactive reminders.",
        "examples": ["Remember my preferences and plan tomorrow"],
    },
}

TOOL_GROUPS_EN = {
    "公开信息调研": ("Public research",
                    "Web search, page fetching and cross-checking, with sourced reports."),
    "智能体生态探测": ("Agent ecosystem probing",
                      "Discover and validate AgentCards, run A2A handshakes, "
                      "and inventory potential partners."),
    "报告与产物生成": ("Reports and artifacts",
                      "Turn the process into Markdown / JSON / CSV files "
                      "you can download and review."),
    "长期记忆": ("Long-term memory",
                "Save agreements and facts as memories for reuse."),
    "结果推送": ("Delivery",
                "Send conclusions and next steps via Feishu when a task finishes or fails."),
    "GitHub 检索": ("GitHub search",
                   "Read-only search across repositories, issues and code."),
    "工具自建": ("Tool forging",
                "Generate and wire in a missing tool on the spot."),
}

STATUS_EN = {
    "SUCCEEDED": "Completed", "RUNNING": "Running", "FAILED": "Failed",
    "QUEUED": "Queued", "PENDING": "Pending", "CANCELLED": "Cancelled",
}

SOURCE_EN = {
    "feishu": "Feishu", "manual": "Manual", "a2a": "A2A call",
    "p0": "P0 task", "selftest": "Self-test",
}

TOOL_EN = {
    "web_search": "Web search", "fetch_page": "Fetch page", "read_artifact": "Read artifact",
    "write_report": "Write report", "report.write": "Write report",
    "write_artifact": "Write artifact", "report.finish": "Finish report",
    "finish_report": "Finish report", "send_feishu": "Send to Feishu",
    "discover_agent_cards": "Discover AgentCards", "a2a_handshake": "A2A handshake",
    "probe_sites": "Probe sites", "site_profiles": "Site profiles",
    "vendor_probe": "Vendor API probe", "avatar_scan": "Agent landscape scan",
    "memory_search": "Memory search", "remember_sites": "Save memories",
    "tool_forge": "Forge tool", "github_repo": "GitHub repo",
    "github_search_repos": "GitHub repo search", "github_issues": "GitHub issues",
    "github_code_search": "GitHub code search", "agent.final": "Wrap up",
    "agent.guard": "Self-check", "llm.chat": "Think", "llm.decide": "Decide",
}

EVENT_STATUS_EN = {"SUCCEEDED": "OK", "SKIPPED": "Skipped", "FAILED": "Failed"}

LANDSCAPE_CATEGORY_EN = {
    "个人自建": "Personal builds",
    "商业产品": "Commercial products",
    "开源框架": "Open-source frameworks",
    "研究": "Research",
}

PARTNER_CATEGORY_EN = {
    "数据服务": "Data service",
    "内容提取": "Content extraction",
    "未通过校验": "Failed validation",
    "访问网关": "Access gateway",
    "公司与服务查询": "Company & service lookup",
    "招聘与人员服务": "Jobs & staffing",
    "检索与问答": "Search & Q&A",
    "A2A 服务": "A2A service",
    "通用": "General",
}

SCAN_FAILURE_EN = {
    "404": "404",
    "超时": "Timeout",
    "非": "Other",
    "拒绝/鉴权失败": "Auth/permission denied",
}

PEER_CATEGORY_EN = {
    "AI/模型": "AI / models",
    "开发基础设施": "Dev infrastructure",
    "SaaS/协作": "SaaS / collaboration",
    "中国站点": "China sites",
    "电商/支付": "E-commerce / payments",
    "内容/媒体": "Content / media",
    "数据/学术": "Data / academia",
    "设计/创意": "Design / creative",
}

VENDOR_NAMES = {
    "google": "Google", "github": "GitHub", "openai": "OpenAI",
    "anthropic": "Anthropic", "alibaba": "Alibaba", "tencent": "Tencent",
    "baidu": "Baidu", "volcengine": "Volcengine", "deepseek": "DeepSeek",
    "aws": "AWS", "huawei": "Huawei", "microsoft": "Microsoft",
    "cloudflare": "Cloudflare", "bytedance": "ByteDance",
}


def vendor_name(name: str) -> str:
    return VENDOR_NAMES.get((name or "").strip().lower(), name)

CAP_LABEL_ZH = {
    "streaming": "流式输出",
    "pushNotifications": "推送通知",
    "stateTransitionHistory": "状态历史",
}

CAP_LABEL_EN = {
    "streaming": "Streaming",
    "pushNotifications": "Push notifications",
    "stateTransitionHistory": "State history",
}

CAP_VALUE_EN = {
    "支持": "Supported",
    "不支持": "Not supported",
    "未声明": "Not declared",
}

PEER_RESULT_EN = {
    "非 A2A 响应": "Not an A2A response",
    "需鉴权": "Auth required",
    "可登记为受限 peer": "can be listed as a restricted peer",
    "A2A 返回错误：": "A2A error: ",
    "仅卡片可解析": "Card only",
}


def pick(lang: str, zh: str, en: str) -> str:
    return en if lang == "en" else zh


def skill(skill_id: str, field: str, default: str = "") -> str:
    item = SKILLS_EN.get(skill_id) or {}
    return str(item.get(field) or default)


def tool_group(name: str, lang: str) -> tuple[str, str]:
    if lang == "en":
        return TOOL_GROUPS_EN.get(name, (name, ""))
    return name, ""


def status_text(status: str, lang: str) -> str:
    return (STATUS_EN if lang == "en" else {}).get(status, status)


def source_text(source: str, lang: str) -> str:
    return (SOURCE_EN if lang == "en" else {}).get(source, source or "")


def tool_text(tool: str, lang: str, zh_label: str) -> str:
    if lang == "en":
        return TOOL_EN.get(tool, tool)
    return zh_label


def landscape_category(name: str, lang: str) -> str:
    if lang == "en":
        return LANDSCAPE_CATEGORY_EN.get(name, name)
    return name


def partner_category(name: str, lang: str) -> str:
    if lang == "en":
        return PARTNER_CATEGORY_EN.get(name, name)
    return name


def scan_failure(name: str, lang: str) -> str:
    if lang == "en":
        return SCAN_FAILURE_EN.get(name, name)
    return name


def peer_category(name: str, lang: str) -> str:
    if lang == "en":
        return PEER_CATEGORY_EN.get(name, name)
    return name


def cap_label(key: str, lang: str) -> str:
    return (CAP_LABEL_EN if lang == "en" else CAP_LABEL_ZH).get(key, key)


def cap_value(value: str, lang: str) -> str:
    return CAP_VALUE_EN.get(value, value) if lang == "en" else value


def peer_result(text: str, lang: str) -> str:
    if lang != "en":
        return text
    out = text
    for zh, en in PEER_RESULT_EN.items():
        out = out.replace(zh, en)
    return out
