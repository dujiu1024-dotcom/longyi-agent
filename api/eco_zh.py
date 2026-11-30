"""智能体生态探测的中文展示层。

只做「英文名片字段 -> 中文展示」的本地化，不改动探测产物和联系人库。
未收录的对端会回退到原始字段，并在页面上标明「原文」。
"""

CARD_ZH = {
    "pinecone.io": {
        "name": "Pinecone",
        "desc": "Pinecone 是面向 AI 的知识平台。这张名片声明的是官网营销站的 MCP，"
                "只提供站点内容的只读浏览；API 与 SDK 文档另见 docs.pinecone.io/mcp。",
        "skills": {"browse-marketing": "浏览营销站点"},
    },
    "tavily.com": {
        "name": "Tavily",
        "desc": "面向 AI agent 与 RAG 工作流的实时搜索引擎，提供网页搜索、内容提取、"
                "站点地图、整站抓取，以及面向大模型消费的深度调研。",
        "skills": {
            "web-search": "网页搜索", "content-extract": "内容提取",
            "web-crawl": "网页抓取", "site-map": "站点地图",
            "deep-research": "深度调研",
        },
    },
    "fly.io": {
        "name": "Fly.io",
        "desc": "面向全栈与 AI 应用的全球公有云，客户负载做硬件隔离，"
                "支持横向与纵向扩容。",
        "skills": {"fly-machines-api": "虚拟机 API", "sprites-quickstart": "快速入门"},
    },
    "monday.com": {
        "name": "monday.com MCP 服务",
        "desc": "通过 GraphQL API 操作 monday.com 的看板、条目、列与工作流。",
        "skills": {"monday-api": "monday.com 接口"},
    },
    "amplitude.com": {
        "name": "Amplitude 资源发现 agent",
        "desc": "Amplitude 公开 agent 资源的只读目录：发一条文本消息即可获取资源清单，"
                "以及文档、API、MCP 服务与接入技能的链接；不查询账户数据，也不执行分析操作。",
        "skills": {"discover_amplitude_resources": "发现 Amplitude 资源"},
    },
    "weibo.com": {
        "name": "微博（weibo.com）",
        "desc": "这张名片未提供名称、描述与技能字段，端点只返回登录页；"
                "当前不具备可用的 A2A 信息，仅登记为候选对端。",
        "skills": {},
    },
    "cloudflare.com": {
        "name": "Cloudflare 站点 agent",
        "desc": "为 AI 助手提供 Cloudflare 官网内容的机器可读上下文与端点。",
        "skills": {"site-context": "站点上下文", "page-markdown": "页面转 Markdown"},
    },
    "jeroen-janssen.com": {
        "name": "Jeroen Janssen · 住房策略、居民体验与演讲",
        "desc": "住房领域场所策略顾问 Jeroen Janssen 的接待型 agent：把客户问题匹配到四条业务线"
                "（Liven World、REDE、XD 与演讲），用一句话说明匹配原因，并返回服务页与联系路径，"
                "支持荷兰语和英语。",
        "skills": {},
    },
    "api.emmiudos.com.br": {
        "name": "Em Miúdos · 巴西 ITCMD、诉讼费与遗产认证成本",
        "desc": "面向 agent 的确定性数据服务，不做自由对话。可计算巴西 18 个州的 ITCMD"
                "（遗产与赠与税）、9 个州法院的初审诉讼费，以及圣保罗和米纳斯吉拉斯州"
                "庭外遗产认证的总成本，每个答案都附出处。",
        "skills": {},
    },
    "manhourplan.com": {
        "name": "PageMD",
        "desc": "把公开网页转成干净的 Markdown，并提供页面链接与元数据、域名情报（DNS + RDAP）、"
                "HTTP 安全响应头评分，以及启发式的提示注入检查。",
        "skills": {},
    },
    "gateway.nexlorin.com": {
        "name": "内部系统网关",
        "desc": "内部系统的网关 agent，处理其他 agent 发来的访问申请。目录参考号 NX-OBT4AL3X。",
        "skills": {},
    },
    "a2a.strataigize.com": {
        "name": "Strataigize",
        "desc": "效果营销、开发与 AI 自动化机构，擅长移动应用营销；对外提供只读的公司介绍、"
                "服务清单、案例成果、免费诊断工具与合作方式，回答实时从官网解析。",
        "skills": {},
    },
    "heydavidmorales.com": {
        "name": "ShyftOff 远程客服岗位与呼叫中心人员配置 · David Morales",
        "desc": "通过 ShyftOff 提供远程客服岗位与呼叫中心人员配置，同时展示运营经理"
                " David Morales 的作品集；可查询招聘信息、收益估算、合作方与常见问题。",
        "skills": {},
    },
}

SKILL_ZH = {
    "browse-marketing": "浏览营销站点",
    "web-search": "网页搜索", "content-extract": "内容提取", "web-crawl": "网页抓取",
    "site-map": "站点地图", "deep-research": "深度调研",
    "fly-machines-api": "虚拟机 API", "sprites-quickstart": "快速入门",
    "monday-api": "monday.com 接口",
    "discover_amplitude_resources": "发现 Amplitude 资源",
    "site-context": "站点上下文", "page-markdown": "页面转 Markdown",
    "read_url": "读取网页内容", "page_links": "页面链接",
    "domain_intel": "域名情报（DNS + RDAP）", "security_headers": "安全响应头评分",
    "prompt_injection_check": "提示注入检查",
    "cobertura": "覆盖范围", "aliquotas_itcmd": "ITCMD 税率",
    "calcular_itcmd": "计算 ITCMD", "calcular_custas": "计算诉讼费",
    "custo_inventario": "估算遗产认证成本",
    "access-request": "访问申请",
    "company_profile": "公司简介", "list_services": "服务清单",
    "list_case_studies": "案例成果", "list_free_tools": "免费工具",
    "search_content": "内容检索", "get_page": "读取页面",
    "how_to_engage": "合作方式",
    "listing_info": "招聘信息", "agreement": "协议说明",
    "find_work_agents": "求职 agent", "message_david": "联系 David",
    "a2a_test": "A2A 自测", "validate_jobs_data": "校验岗位数据",
    "partners": "合作方", "standard": "标准说明",
    "shyftoff_faq": "常见问题", "estimate_earnings": "收益估算",
}

CAP_ZH = {
    "streaming": "流式输出",
    "pushNotifications": "推送通知",
    "stateTransitionHistory": "状态历史",
}

RESULT_ZH = {
    "A2A 返回错误：Expected a user message with non-empty text parts and messageId.":
        "A2A 返回错误：消息需要非空文本段和 messageId。",
}

LAST_RESULT_ZH = {
    "Method not found": "方法不存在",
    "jsonrpc result": "返回 JSON-RPC 结果",
}

PARTNER_CATEGORY = {
    "api.emmiudos.com.br": "数据服务",
    "manhourplan.com": "内容提取",
    "jeroen-janssen.com": "未通过校验",
    "gateway.nexlorin.com": "访问网关",
    "a2a.strataigize.com": "公司与服务查询",
    "heydavidmorales.com": "招聘与人员服务",
}


def partner_category(domain: str) -> str:
    return PARTNER_CATEGORY.get((domain or "").strip().lower(), "")


def _entry(domain: str) -> dict:
    return CARD_ZH.get((domain or "").strip().lower(), {})


def card_name(domain: str, name: str = "") -> str:
    entry = _entry(domain)
    return entry.get("name") or name or domain


def card_desc(domain: str, desc: str = "") -> str:
    entry = _entry(domain)
    return entry.get("desc") or desc or "这张名片没有填写描述。"


def card_translated(domain: str) -> bool:
    return bool(_entry(domain).get("desc"))


def skill_zh(domain: str, skill: str) -> str:
    entry = _entry(domain)
    return (entry.get("skills") or {}).get(skill) or SKILL_ZH.get(skill) or skill


def cap_zh(key: str) -> str:
    return CAP_ZH.get(key, key)


def result_zh(text: str) -> str:
    return RESULT_ZH.get(text, text)


def last_result_zh(text: str) -> str:
    return LAST_RESULT_ZH.get(text, text)
