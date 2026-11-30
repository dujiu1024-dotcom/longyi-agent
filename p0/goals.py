"""三个 P0 任务的目标定义（由 worker 调度，模型通过工具自主执行）。"""

TITLES = {
    "1": "盘点世界上有多少人/团队在做个人 AI 分身",
    "2": "A2A 握手与 AgentCard 采集",
    "3": "盘点 AI 友好型网站（定向样本）",
}

GOALS = {
    "1": """盘点世界上有多少人/团队在做「个人 AI 分身」，产出可核验报告。

验收标准（严格对齐）：
1. 第一步调用 avatar_scan()：它做多语言 GitHub 检索 + 种子页面核验，返回 verified/excluded/by_category/zh_sources/en_sources 和实体清单文件；不要自己臆造实体。
2. 按实体去重：一个团队/项目只算一条，同一仓库/论文/域名只算一次（工具已去重，不得重复添加）。
3. 每条必须包含：名称、在做什么（一句准确功能描述）、分类（商业产品/开源框架/个人自建/研究）、链接、抓取时间。报告表格至少 10 条已核验实体；weak=true（简介不足）的条目不要放进表格。
4. 中英文覆盖：报告写清检索了哪些中英文查询，并给出中英文来源数量（用工具的 zh_sources/en_sources）。
5. 剔除项：说明 excluded 的数量与原因；「URL 可访问」不等于「在做分身」，不可访问或无关项不得入表。
6. 量级与口径：只用可核验样本数（verified）与分类分布说明量级，禁止编造精确总数。
7. 如需补充，可再用 web_search 最多 2 次；只有能给出名称/功能/链接/抓取时间的条目才可入表，不得把搜索标题直接当结论。
8. 先 write_report("p0-1-avatar-landscape.md")，用纯文本输出完整报告正文（含证据表：名称|在做什么|分类|链接|抓取时间），finish_report 后再 send_feishu 发 800 字内摘要。""",

    "3": """盘点 AI 友好型网站（种子样本 + 增量发现）。

验收标准（严格对齐）：
1. 先调用 probe_sites(scope='seed') 得到基线样本；工具会生成逐站清单 ai-friendly-sites.md。
2. 再调用 explore_web(limit=60)：从 llms.txt 目录、MCP/A2A 注册表、Awesome 清单增量发现域名，返回新增域名、类别配额、覆盖率与未覆盖类别。
3. 把 explore_web 返回的新域名交给 probe_sites(domains=[...], label='new', fresh=True) 做增量探测，对比基线。
4. 报告必须给出覆盖率指标：候选来源与各自数量、总候选、新增候选、实际探测数、每类命中数、未覆盖类别、本轮新增域名的边际收益；数字必须来自工具返回。
5. 报告里的所有数字必须与工具返回完全一致（probed/strong_hits/signal_counts/mcp_hits/described/ai_only_llms/robots_blocks_humans），禁止写「约」或自行估算。
6. 信号按类型分列：llms.txt / OpenAPI / AgentCard / MCP，不能合并成一个笼统的「AI 友好」。
7. 「专供 AI 的 llms.txt」（ai_only_llms）与「robots 阻止人类」（robots_blocks_humans）必须分开表述；这两个数只统计命中站点，不得写成「所有站点」或全网。
8. 站点级清单：完整逐站清单在 ai-friendly-sites*.md；报告里至少列 15 个有可读描述的代表站点（跳过 weak/未拿到描述），每条一句「是谁、做什么」，并注明清单路径。
9. 结论必须区分「样本内没有」与「尚未覆盖」，禁止用有限样本推断全局不存在。
10. 先 write_report("p0-3-ai-friendly-sites.md")，用纯文本输出完整报告正文，finish_report 后再 send_feishu 发 800 字内摘要。""",

    "2": """A2A 握手与 AgentCard 采集。

验收标准（严格对齐）：
1. 大厂优先：先调用 vendor_probe() 对 OpenAI/Google/Anthropic/Microsoft/GitHub/AWS/阿里/百度/腾讯/火山/华为/智谱/DeepSeek 等做分层探测；报告分「公开可匿名访问」与「需要授权」两栏，需 key 的一律标注「需 key」，不硬闯、不试默认口令。
2. 多路发现：discover_agent_cards(scope='registry') 拉注册表并探常见路径；用 web_search 找「agent card」「a2a endpoint」「MCP directory」等目录；把搜到的域名传给 discover_agent_cards(extra_domains=[...]) 并行探测。discover 与 a2a_handshake 各最多 2 次，足够就收手写报告，不要反复重跑。
3. 可疑站点用 fetch_page 以人类方式打开，找「for agents」「API」「MCP」入口，再交给 a2a_handshake。
4. 成功判定只认对方真实响应，并把三类指标分开写：discovered（发现候选数）、card_valid（名片字段完整数）、handshake_ok（POST message/send 拿到有效 JSON-RPC result 数）。只回 200/HTML/登录页/JSON-RPC error（如 -32601）都算失败，不得计入 handshake_ok，也不得把 card_valid 说成握手成功。
5. 名片字段：名称、描述（这个智能体是做什么的）、能力清单、端点地址、认证方式；缺失标「未拿到」。
6. 报告必须写：成功 peer 表（域名|名称|做什么|能力|端点|认证）、失败分类统计、多路来源统计（用 discover 返回的 source_stats 精确数字）。成功数与工具返回值一致；至少 3 个真实响应，不足就如实说明。
7. 先 write_report("p0-2-handshake-report.md")，用纯文本输出完整报告正文，finish_report 后再 send_feishu 发摘要；务必留出最后一步推送，不要等到步数耗尽。""",
}

ORDER = ["1", "3", "2"]
