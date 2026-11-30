# 自主 Agent 分身系统 · 完整方案设计

> 版本：**v1.2**（按未备案域名与首批验收场景收敛）
> 日期：2026-11-30
>
> **v1.1 → v1.2 变更**：① 域名未备案 ⇒ 飞书改为 **长连接（WSS 出站）为主**，回调代码保留、备案后一键切换；② 站点改为 **`http://<公网 IP>:9443` 明文对外**，并补充签名/令牌等补偿措施；③ 写入首批 3 个真实任务作为 **P0 验收剧本**及其依赖关系；④ 明确商汤 Key 的**轮换建议与操作步骤**。
>
> **v1.0 → v1.1 变更**：① 部署从 Docker Compose 全量改为 **裸机 systemd + SQLite 单机轻量架构**（适配 4C/3.6G/40G 且无 Docker）；② **不改动现有 nginx:80 与 `~/iterwave`:8000**；③ 模型层全部改为**商汤 Token Plan**，并已实测端点与模型；④ 因该平台**无 embedding 接口**，记忆检索改为 **FTS5+关键词+LLM 重排**，向量方案降级为可选项。

---

## 0. 一页纸结论（TL;DR）

| 问题 | 结论 |
|---|---|
| 大脑放哪 | 腾讯云服务器是**唯一大脑**；Windows 上的 OpenClaw 降级为**纯执行节点** |
| 飞书怎么接 | 域名未备案 ⇒ **长连接（WSS 出站）为主**，无需公网入口；备案后再切 HTTP 回调（双通道已预留） |
| 服务器↔电脑 | **自建 WireGuard**，服务器作 Hub，只开 UDP 51820，OpenClaw 端口不出公网 |
| 部署形态 | **不用 Docker**：systemd 托管 2 个 Python 进程 + Caddy；**SQLite(WAL)** 做状态库/队列/记忆；不装 PG/Redis/MinIO |
| 现有业务 | `~/iterwave`(127.0.0.1:8000) 与 nginx:80 **零改动**；新服务监听 `127.0.0.1:8100` |
| 站点对外 | 未备案 ⇒ `http://<公网IP>:9443`（明文 HTTP）；用 HMAC 签名 + 短期令牌补偿，备案后切 HTTPS 域名 |
| 复用 IterWave | **只读快照 + vendor 复制**，绝不 import 运行实例；详见 §9.10 |
| 模型 | 商汤 Token Plan，OpenAI 兼容，`https://token.sensenova.cn/v1`；**无 embedding、无 rerank** |
| 记忆 | FTS5 全文（jieba 预分词）+ 关键词 + 重要度/时间衰减 + LLM 重排；**不依赖向量** |
| 浏览器 | 默认走**本地电脑**（省服务器 500MB 内存）；服务器 Chromium 按需启动、单实例、空闲即杀 |
| 成本 | 公测期 ¥0，按**积分滚动窗口**（5h 12万 / 周 120万）计；需实测标定系数 |
| 起步 | P0 飞书闭环 → P1 本地桥+浏览器 → P2 工具工坊+A2A 站 → P3 调优 |

---

## 1. 实测环境与硬约束

### 1.1 服务器（已实测）

| 项 | 实测值 | 影响 |
|---|---|---|
| OS | Ubuntu 24.04.4 | 内核自带 WireGuard，无需额外装 |
| CPU | 4 vCPU | 足够；瓶颈在内存与 LLM 并发 |
| 内存 | **3.6 GB** | **不能用 Docker/PG/Redis/MinIO/监控全家桶** |
| 磁盘 | **40 GB** | 需严格预算；产物保留期要短；不装 Docker 镜像 |
| 已装 | git / Node 20 / Python 3.12 / nginx | 直接用系统 Python + venv（或 uv） |
| 现有业务 | `~/iterwave` FastAPI，systemd，127.0.0.1:8000 | **不可动、不在 git 管理** |
| 端口 | nginx 占用 80 | 新站走 **9443**（Caddy），不占用 80/443 |
| 公网 IP | 有 | WireGuard 可直连；站点可用 `IP:端口` 对外（未备案） |

### 1.2 由此产生的五条硬性设计约束

1. **零 Docker**：全部用 systemd + venv，节省约 15GB 磁盘与 Docker daemon 的 ~200MB 内存。
2. **零共享依赖**：不引入 PostgreSQL/Redis/MinIO/Elasticsearch；用 **SQLite(WAL) + 本地文件** 替代。
3. **不碰现有业务**：不修改 nginx 配置、不 reload nginx、不进入 `~/iterwave` 目录；新服务用独立用户与独立端口。
4. **内存分级**：Python 常驻 ≤ 450MB；Chromium **不常驻**，按需拉起、空闲 5 分钟回收。
5. **磁盘预算**：装完系统与依赖后可用约 25GB，产物保留 14 天，>50MB 自动外置到本地电脑或 COS。

---

## 2. 需求拆解

| # | 原始需求 | 设计对应 | 关键点 |
|---|---|---|---|
| 1 | 通过飞书交流 | 飞书通道 | 长连接+卡片+私聊/群聊 |
| 2 | 主动完成任务 | 主动性引擎 | 定时/事件/目标三触发 |
| 3 | 主动接收消息 | 统一事件表 | 飞书/邮件/RSS/Webhook/A2A 归一化 |
| 4 | 主动沟通 | 说话策略器 | 打分+静默时段+打扰预算 |
| 5 | 操控本地电脑 | 本地桥 | WireGuard + OpenClaw + Node Agent |
| 6 | 自己造工具 | Tool Forge | 沙箱(bubblewrap)+风险分级 |
| 7 | 用浏览器 | 浏览器层 | 默认本机 CDP，服务器按需 |
| 8 | 跑不了的回本地 | 能力路由 | 软件/登录态/IP/算力四维决策 |
| 9 | AI 友好网站 | A2A 网关 | AgentCard+JSON-RPC+MCP+OpenAPI |

**非目标**：多租户、计费系统、高可用集群、移动 App。

---

## 3. 设计原则

1. **单一大脑**：服务器唯一决策；OpenClaw 关闭自主对话，只接受派单。
2. **决策与执行分离**：所有动作走工具层，可审计、可拦截、可回放。
3. **最小权限**：默认只读；可逆自动；不可逆必批。
4. **可恢复**：状态全落 SQLite，进程重启断点续跑。
5. **省内存优先**：能用一次 LLM 调用解决，绝不拆两次；能本地算，绝不上模型。
6. **失败要吵，成功要静**。
7. **不引入重依赖**：不为「以后可能」装中间件。

---

## 4. 总体架构

### 4.1 拓扑（裸机版）

```
┌──────────────────────────── 外部 ──────────────────────────────┐
│  你(飞书)        外部 Agent(A2A)       网页/站点        邮件/RSS  │
└──────┬──────────────────┬─────────────────┬──────────────┬─────┘
       │ WSS 长连接(出站)   │ HTTP JSON-RPC    │              │
       │  ← agent-api 主动连 open.feishu.cn  │              │
       ▼                  ▼                 ▼              ▼
┌──────────────── 腾讯云 Ubuntu 24.04 (公网 IP) ────────────────────┐
│  Caddy :9443 (HTTP, IP 直连；备案后再上 443/TLS)                    │
│    ├─ /a2a/* /mcp → 127.0.0.1:8100                                │
│    └─ /           → 静态站 + llms.txt + agent-card.json           │
│                                                                   │
│  agent-api 内建飞书长连接客户端（出站 WSS，无需公网入站）           │
│                                                                   │
│  ┌────────── agent-api (uvicorn ×1, :8100, ~180MB) ──────────┐    │
│  │ A2A / MCP / 站点 / 健康检查                                  │    │
│  └───────────────────────────┬───────────────────────────────┘    │
│                              │ 写 jobs 表（SQLite WAL）            │
│  ┌───────────────────────────▼───────────────┐                    │
│  │  agent-worker (asyncio, ~220MB)           │                    │
│  │  调度循环 · Planner · Executor · Critic    │                    │
│  │  心跳/主动引擎 · 工具注册 · 记忆巩固        │                    │
│  └───┬───────────────┬───────────────┬───────┘                    │
│      │               │               │                            │
│  SQLite(WAL)     工具执行器       LLM 客户端(httpx)                │
│  agent.db        (bwrap 沙箱)     → token.sensenova.cn            │
│  data/artifacts/                                                   │
│                                                                   │
│  nginx :80 ── ~/iterwave :8000  ← 现有业务，完全不改动             │
└──────────────────────────────┬────────────────────────────────────┘
                               │ WireGuard UDP 51820（仅 10.8.0.0/24）
                               ▼
┌────────────────── 你的 Windows 电脑 ───────────────────┐
│  OpenClaw Gateway(127.0.0.1:18789)                    │
│  Node Agent(可选, 127.0.0.1:8765, 主动外连)             │
│  Chrome CDP(127.0.0.1:9222) · 本地软件/CLI/文件         │
└───────────────────────────────────────────────────────┘
```

### 4.2 为什么这样收敛

| 原方案 | 实测后 | 原因 |
|---|---|---|
| Docker Compose 12 个服务 | systemd + 2 进程 | 3.6GB 内存装不下；Docker 吃磁盘 |
| PostgreSQL + pgvector | SQLite WAL + FTS5 | PG 常驻 200-400MB；向量接口不可用 |
| Redis Streams 做队列 | SQLite `jobs` 表 + lease | 省 50MB+，单机无并发压力 |
| MinIO 存产物 | 本地 `data/artifacts` + 签名 URL | 省 80MB 与运维 |
| LiteLLM 网关 | 自研 ~200 行 LLM 客户端 | 少一个进程；路由规则简单 |
| Loki/Prom/Grafana | journald + 日报 + 飞书告警 | 全家桶要 500MB+ |
| Caddy 占 80 | **Caddy 占 9443（HTTP）** | nginx 已占 80；未备案无法在 443 上用域名证书 |
| 服务器常驻 Chromium | 按需拉起、单实例、空闲回收 | 一个 Chromium 约 400MB |

---

## 5. 模型层（已实测）

### 5.1 实测结论（2026-11-30）

| 验证项 | 结果 |
|---|---|
| 鉴权 | `GET https://token.sensenova.cn/v1/models` 携带该 Key **返回 200 并列出模型** ⇒ **Key 可用** |
| 旧域名 | `api.sensenova.cn/compatible-mode/v1/models` → **404**，不要用 |
| 对话 | `POST /v1/chat/completions` 存在（无 Key 返回 401，说明路由有效） |
| 文生图 | `POST /v1/images/generations` 存在 |
| **Embedding** | `POST /v1/embeddings` → **404 NOT_FOUND（该平台不提供）** |
| **Rerank** | `POST /v1/rerank` → **404（不提供）** |
| 协议 | OpenAI 兼容，`Authorization: Bearer <key>`，Base URL `https://token.sensenova.cn/v1` |

**可用模型清单（实测返回）**

| Model ID | 输入 → 输出 | 上下文 | 最大输出 | 定位 |
|---|---|---|---|---|
| `sensenova-6.8-flash` | 文本+**图像** → 文本 | 262,144 | 65,536 | 多模态主力（**思考不可关闭**） |
| `sensenova-6.8-flash-lite` | 文本+**图像** → 文本 | 262,144 | 65,536 | 轻量多模态（**可关思考**） |
| `deepseek-flash` | 文本 → 文本 | 1,048,576 | 65,536 | 规划/工具调用主力，1M 上下文 |
| `glm-5.3` | 文本 → 文本 | 1,048,576 | 131,072 | 复杂代码/长程任务 |
| `kimi-k3` | 文本 → 文本 | 1,048,576 | 65,536 | 长文深读 |
| `sensenova-u1.5-lite` | 文本 → **图像** | 262,144 | — | 文生图/改图（`/v1/images/*`） |

> 注：`/v1/models` 中 `deepseek-flash` 的 `input_modalities` 仅 text；文档虽写支持图片，**视觉任务统一走 `sensenova-6.8-flash`** 更稳。

### 5.2 关键调用特性（影响成本与写法）

- **思考模式默认开启**：`sensenova-6.8-flash` **不支持关闭**，每调用必产思考 token；`flash-lite`/`deepseek-flash` 可用 `reasoning_effort:"none"` 或 `thinking.type:"disabled"` 关闭。
- **工具调用**：标准 OpenAI `tools` / `tool_calls`，参数为 **JSON 字符串**，需 `json.loads` 后用 `tool_call_id` 回传。
- **结构化输出**：支持 `response_format: {type:"json_object"}` 与 `json_schema`；但**不建议与思考模式同时开**（官方明确提示）。
- **多轮上下文**：只回传 `content`，**不要回传 `reasoning`**，否则白烧 token。
- **超时**：开启思考时响应慢，长任务一律 `stream=true` + 60-120s 超时。
- **提示缓存**：积分公式区分「命中缓存输入」与「未命中」，说明平台支持前缀缓存 ⇒ **系统提示固定置前、上下文只追加不改写**，可显著降积分。
- **图片输入**：`image_url` 支持公网 URL 与 `data:image/png;base64,...`，格式 JPG/PNG/WebP。

### 5.3 模型路由矩阵

| 场景 | 模型 | 参数策略 |
|---|---|---|
| Triage/分类/抽取/记忆关键词 | `sensenova-6.8-flash-lite` | `reasoning_effort:"none"`，`max_tokens:512`，温度 0 |
| 规划/工具编排/Reflect | `deepseek-flash` | `thinking.type:"disabled"`（简单）或 `low`（复杂） |
| 复杂代码/长程多步 | `glm-5.3` | 默认思考，`max_tokens` 走流式 |
| 长文阅读/总结 | `kimi-k3` | 1M 上下文直塞 |
| **截图理解/视觉** | `sensenova-6.8-flash` | 必带思考，图片转 base64，控制分辨率 |
| 文生图（图表/海报） | `sensenova-u1.5-lite` | `watermark:false`，2K |
| 兜底 | 同级替换 | 429/5xx 切换另一模型并记录 |

**成本关键**：`sensenova-6.8-flash` 不能关思考，**严禁用于高频小任务**；80% 的调用应落在 `flash-lite`（有独立积分池）。

### 5.4 配额与成本模型

**当前政策（公测，2026-11-30）**：Token Plan Free 档 **¥0/月**，按滚动积分窗口限流：

| 池 | 5 小时 | 每周 |
|---|---|---|
| 通用积分池 | 120,000 | 1,200,000 |
| Flash-Lite 专属池 | 60,000 | 600,000 |

单次积分 ≈ `(缓存命中输入 token×系数 + 未命中输入 token×系数 + 输出 token×系数) / 1,000,000`，各模型系数不同且未公开。

**⇒ 必须在 P0 做一次「积分标定」**（见 §5.5），把「积分/token」实测出来，再设阈值。

**在系数未知前的容量估算**（令 c = 每 token 扣减积分）：

| c 值 | 5h 可处理 token | 复杂任务（≈12万 token）可跑 | 轻任务（≈3千 token）可跑 |
|---|---|---|---|
| 1.0 | 12 万 | 约 1 个 | 约 40 个 |
| 0.3 | 40 万 | 约 3 个 | 约 130 个 |
| 0.1 | 120 万 | 约 10 个 | 约 400 个 |

**省 token 六条硬规则**（写进代码，不靠自觉）：
1. 工具输出先截断/摘要到 ≤1.5k token 再回灌模型；
2. 单步上下文 ≤12k token，超出即压缩；
3. 系统提示稳定前缀，保证缓存命中；
4. 分类/抽取一律 `flash-lite + reasoning none`；
5. 只有规划与关键判断用大模型；
6. 窗口用量达 80% 自动降级（关思考、缩短上下文、暂停低优先级主动任务）。

### 5.5 P0 必做的积分标定

```
1. 跑 10 个代表性任务（各 1 次），记录每个响应的 usage（输入/输出/缓存命中）
2. 打开 platform.sensenova.cn 控制台「积分明细」，记录对应扣减
3. 反解每个模型的 系数 = 扣减积分 / 对应 token 数
4. 写入 config/pricing.yaml，供预算器使用
5. 之后每天自动对账一次，偏差 >20% 告警
```

### 5.6 密钥管理与轮换（明确建议：轮换）

**结论：部署前轮换一次，不要复用当前已出现过的 Key。**

理由：
1. 该 Key 已在对话上下文中明文出现，并随会话记录与工具调用日志留存；本轮还用它做过连通性探测，**暴露面已不可控**。
2. Token Plan 按积分池计费，Key 泄露 = 积分被刷，且会挤占你自己的 5h/周窗口，表现为「任务莫名中断」。
3. 轮换成本极低（控制台 1 分钟），泄露代价却是配额 + 潜在的对外调用冒名。

**操作步骤**
1. 控制台新建两枚 Key：`agent-prod`、`agent-dev`，用途隔离。
2. 服务器写入 `/etc/agent/agent.env`（`chmod 600`，属主 `agent`）：
   ```
   SENSENOVA_API_KEY=sk-***
   SENSENOVA_BASE_URL=https://token.sensenova.cn/v1
   ```
3. `systemctl restart agent-api agent-worker`，跑附录 C 冒烟测试。
4. 观察 24h 无 401 后，在控制台**吊销旧 Key**。
5. 吊销后核查日志残留：`grep -r "sk-" /var/log/agent` 应为空。

**长期约束**
- 绝不写进代码 / prompt / git / 飞书消息；日志统一正则脱敏（`sk-[A-Za-z0-9]{8,}` → `sk-***`）。
- 每 90 天轮换；设备丢失或人员变动立即吊销。
- 本地电脑侧不复用模型 Key，改用**一次性任务令牌**。

---

## 6. 组件详设

### 6.1 Agent Core

```
事件/心跳 → Triage(flash-lite) → Plan(deepseek/glm) → Policy → Execute → Critic → Reflect
```

- 状态机：`NEW → TRIAGED → PLANNED → RUNNING → (WAITING_INPUT|WAITING_APPROVAL|PAUSED) → SUCCEEDED|FAILED|CANCELLED → ARCHIVED`
- 所有状态落 `tasks` 表；worker 启动时扫 `RUNNING/PAUSED` 恢复。
- 单任务上限：40 步 / 2 小时 / 预算 token 触发即停。
- 死循环检测：同一工具+参数连续 3 次 → 中断并升级。

### 6.2 主动性引擎

| 类型 | 机制 | 例子 |
|---|---|---|
| 定时 | worker 内 asyncio 定时器（不用 cron 守护） | 08:30 晨报、02:00 记忆巩固 |
| 事件 | 事件表轮询 + 飞书/A2A 入站 | 新消息、新邮件 |
| 目标 | `goals` 表周期评估 | 盯价格、盯issue |

**说话策略**

```
score = 0.40×重要度 + 0.35×紧急度 + 0.25×相关度 − 0.50×打扰成本
```
发送需同时满足：score ≥ 阈值、在允许时段（08:00–22:30，P0 例外）、当日预算未耗尽（默认 ≤8 条）、24h 内未发过同类。

**自主等级**：A0 只观察 / A1 只读 / A2 可逆写（自动+回执）/ A3 不可逆（必批，默认关闭）。

### 6.3 记忆系统（无向量版）

| 层 | 内容 | 存储 |
|---|---|---|
| L0 工作记忆 | 当前任务上下文 | 进程内，裁剪 |
| L1 情节 | 任务全过程与结论 | `task_events` 表 |
| L2 语义 | 事实/偏好/人物/项目 | `memories` + `memories_fts` |
| L3 程序 | 工具、SOP | `tools` 表 + git 目录 |
| L4 用户模型 | 习惯、雷区、表达偏好 | `profile` 表（KV） |

**写入**：任务结束用 `flash-lite` 生成 3-5 条原子记忆 + 关键词，中文用 **jieba 预分词后空格拼接**存入 FTS5。

**检索（无向量）**：
```
query → jieba 分词 → FTS5 BM25 召回 top 50
      → 过滤（kind/时间/来源可信度）
      → 打分 = 0.6×BM25归一 + 0.2×重要度 + 0.2×时间衰减
      → （可选）flash-lite 对 top 15 重排
      → 取 top 5 注入上下文
```

**为什么够用**：个人分身记忆量级在 1e3–1e4 条，关键词+时间+重要度已能覆盖大部分场景；真正需要语义泛化时再加向量。

**可选升级（不在 P0）**：接一个外部 OpenAI 兼容 embedding（如智谱 embedding-3 / 硅基流动 BGE-M3），仅用它做向量列，成本约 ¥0.0005/千 token，可忽略。**但会引入第二个供应商 Key，默认不做。**

**巩固**：每晚 02:00 去重、冲突消解（新事实覆盖旧事实需带时间戳）、低价值衰减、30 天未命中且 importance<0.3 的归档。

**防污染**：每条记忆带 `source`(user/tool/web/inferred) 与 `confidence`；网页与工具输出**不得覆盖**你亲口说的事实。

### 6.4 工具系统与 Tool Forge

**三来源**：内置 → MCP 接入 → Forge 自动生成。

```
发现缺口 → 生成 manifest+代码 → bwrap 沙箱验证(静态检查+单测+dry-run)
        → 注册 forge.* → 按风险上线 → 监控成功率 → <80% 自动下线
```

**沙箱（无 Docker）**：`bubblewrap`：无网络命名空间、只读根、仅挂载 `/tmp` 与工具目录、`systemd-run --scope -p MemoryMax=256M -p CPUQuota=50%` 限制资源。

**风险分级**：L0 只读自动 / L1 可逆自动+通知 / L2 不可逆人工批 / L3 涉钱涉账号永久人工。

**防膨胀**：注册前相似度检索，同类 ≤3 个，季度清理 30 天零调用工具。

### 6.5 本地电脑桥

**主从**：服务器唯一调度；OpenClaw 关闭自主对话，只接受派单。

**网络**：WireGuard，服务器 `10.8.0.1/24`，电脑 `10.8.0.2/32`，`AllowedIPs=10.8.0.0/24`（不影响你正常上网），`PersistentKeepalive=25`。安全组仅放行 UDP 51820；18789/8765/9222 **绝不出公网**。

**接入优先级**：① OpenClaw Gateway（token+配对）→ ② 自建 Node Agent（主动外连，补能力缺口）→ ③ RDP/noVNC 人工接管。

**前置动作**：跑一次**能力探测**，产出 `capabilities.json`（见附录 B），再决定哪些走 OpenClaw、哪些走 Node Agent。

**Node Agent 能力**：`shell.exec`(白名单)、`fs.*`(目录白名单)、`screen.capture`、`app.launch`、`gui.uia`(pywinauto)、`browser.cdp`、`clipboard`。

**安全**：一次性任务令牌（签名+60s 过期+任务绑定防重放）、租约防重复执行、危险命令黑名单、全量留痕。

**能力路由**

| 条件 | 落点 |
|---|---|
| Windows 专属软件 / 本地 IDE / 微信 | 电脑 |
| 需要你的登录态 | 电脑 |
| 住宅 IP / 抗风控 | 电脑 |
| 大文件 / GPU | 电脑 |
| 通用抓取、无登录站点 | 服务器 |
| 不确定 | 服务器先试，失败升级到电脑（限 1 次） |

> 实测内存只有 3.6GB，**默认把浏览器任务放本地电脑**，服务器浏览器仅做兜底。

### 6.6 浏览器层

- **本机（默认）**：连你 Chrome 的 CDP `127.0.0.1:9222`，复用登录态，零服务器内存开销。
- **服务器（兜底）**：Playwright + 系统 Chromium，**按需启动**，单实例，`--disable-dev-shm-usage --renderer-process-limit=2`，空闲 5 分钟自动回收。
- **人工接管**：验证码/2FA 时截图推飞书卡片或临时 noVNC。
- **输出**：结构化抽取（JSON Schema）+ 截图存证；产物落 `data/artifacts`。

### 6.7 飞书通道（长连接为主）

**为什么改**：域名未备案 ⇒ 大陆机 80/443 上的域名会被拦截，HTTP 回调既拿不到合法证书也不可达。飞书**长连接模式由客户端主动外连**，无需公网 IP 与证书，是当前唯一稳妥的起步方式。

**方式对比**

| 方式 | 当前定位 | 说明 |
|---|---|---|
| 长连接（WebSocket 出站） | **主用** | agent-api 主动连 `open.feishu.cn`，NAT 后可用；断线自动重连 |
| HTTP 回调 | 备案后启用 | 处理函数已预留并与长连接**共用**，切换只改配置 |
| 群机器人 Webhook | 辅助 | 只发不收，做告警通道 |

**长连接实现要点**
- 独立协程常驻：指数退避重连（1s→2s→…→60s），连续失败 5 次或断线 >30s 升告警。
- 事件到达：解密 → 验 Token → `event_id` 幂等 → 写 `jobs` 表 → **立即 ack**，业务异步处理。
- 与回调模式共用 `handle_event(payload)`，避免两套逻辑分叉。
- 连接状态写入 `kv` 表，`/health` 暴露 `feishu_link: connected|degraded|down`。
- 单机单连接即可；多实例部署需按官方分片规则拆分。

**消息体验**
- 私聊全响应，群聊仅 @ 响应；
- 长任务先回「已接单」卡片，用**同一 `message_id` 持续 patch** 当任务面板；
- 审批走卡片三按钮（`card.action.trigger`）；
- 长文自动落飞书文档，卡片里给链接。

**指令集**：`/status` `/pause` `/resume` `/stop` `/approve` `/reject` `/budget` `/digest` `/mode A0..A3`

**权限（最小化）**：`im:message`、`im:message:send_as_bot`、`im:chat`、`im:resource`；事件 `im.message.receive_v1`、`card.action.trigger`。

**备案后切换清单**
1. DNS 解析 → Caddy 443 + 自动证书；
2. 飞书后台把请求地址指向 `https://<域名>/feishu/event`，完成 challenge 校验；
3. 双通道并行观察 24h，无重复/丢失；
4. 配置 `FEISHU_MODE=webhook` 并停止长连接协程，回滚开关保留。

### 6.8 AI 友好型网站 / A2A 网关

| 路径 | 面向 | 内容 |
|---|---|---|
| `/` | 人 | 能力介绍、SLA、示例 |
| `/llms.txt` | LLM | 纯文本能力索引 |
| `/.well-known/agent-card.json` | Agent | AgentCard 发现 |
| `/a2a/v1` | Agent | `message/send`、`tasks/get`、`tasks/cancel`、`tasks/resubscribe`(SSE) |
| `/mcp` | Agent | MCP Streamable HTTP |
| `/openapi.json` | Agent | REST 版接口 |
| `/health` | 运维 | 健康检查 |

**AgentCard 示例**

```json
{
  "protocolVersion": "0.3.0",
  "name": "Atlas",
  "description": "个人自主 Agent 分身：调研、文档处理、跨设备操作、定时任务",
  "url": "http://203.0.113.10:9443/a2a/v1",
  "version": "1.0.0",
  "capabilities": {"streaming": true, "pushNotifications": true, "stateTransitionHistory": true},
  "defaultInputModes": ["text/plain", "application/json"],
  "defaultOutputModes": ["application/json", "text/markdown"],
  "skills": [
    {"id": "web_research", "name": "深度调研", "description": "检索、交叉验证、输出带引用报告",
     "tags": ["research"], "examples": ["调研国产数据库市场格局"]},
    {"id": "doc_process", "name": "文档处理", "description": "解析 PDF/Word/Excel 并转换或摘要",
     "tags": ["document"], "examples": ["把 PDF 转成结构化 Markdown"]}
  ]
}
```

> 当前对外地址为 `http://<公网IP>:9443/a2a/v1`；备案后切换为 `https://agent.yourdomain.com/a2a/v1`，并在 AgentCard 保留 30 天的 `previousUrl` 供旧 peer 迁移。

**接口约定**：JSON-RPC 提交即返 `task.id`；`idempotencyKey` 必填；产物给 `url+sha256+mimeType`；统一错误体 `{code,message,retryable,hint}`。

**当前对外形态（未备案）**：`http://<公网 IP>:9443`，无 TLS。补偿措施：
- 写接口强制 **HMAC-SHA256 签名**（`X-Agent-Id / X-Timestamp / X-Nonce / X-Signature`），时间窗 ±300s，nonce 落库去重；
- 只读接口用**短期 Bearer（≤1h）**，由签名接口颁发；
- 应用层限流（IP 维度 60 rpm）+ 请求体大小上限 + 关闭目录列表；
- 站点显式声明「HTTPS 上线后 HTTP 端点仅保留 30 天」，并在 `llms.txt` 给出迁移说明；
- 入站内容一律视为不可信，**不得直接触发 A3 动作**。

**安全**：API Key / OAuth2 client credentials / HMAC；每 peer 配额与信誉分；对外只开只读+低风险技能。

### 6.9 安全与治理

| 域 | 措施 |
|---|---|
| 网络 | 安全组仅 9443/tcp、51820/udp、22 限源 IP；管理端口只走 WG |
| 隔离 | agent 独立系统用户；`~/iterwave` 无读写权限；工具跑 bwrap 沙箱 |
| 密钥 | `/etc/agent/agent.env` 600；日志脱敏；上线前轮换 |
| 注入 | 内容三色信任；工具/网页输出不可触发 A3；A3 一律人批 |
| 审批 | 飞书卡片；L2/L3 双确认；审计表哈希链防篡改 |
| 急停 | `/stop` + `systemctl stop agent-worker` + 本地物理开关 |
| 预算 | 日 token 上限、步数上限、死循环检测、窗口 80% 降级 |
| 备份 | 每日 SQLite 热备 + `data/` 增量 → COS，保留 14 天 |

### 6.10 可观测性（轻量版）

- 日志：JSON 结构化 → journald（`SystemMaxUse=500M`）。
- 指标：`/health` 返回队列长度、今日调用数、积分估算、内存 RSS；worker 每 5 分钟写 `metrics` 表。
- 告警到飞书：服务 down、连续 3 任务失败、密钥 401、窗口积分 >80%、磁盘 <5GB、内存 OOM。
- 评测：`evals/` 30 条回归任务，改 prompt/换模型后必跑。

### 6.11 人格

`persona.yaml` 单一来源，飞书/网站/A2A 共用；语气简洁直接、先给结论、不确定就问、不代你对外承诺。

---

## 7. 数据模型（SQLite）

```sql
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE tasks (
  id TEXT PRIMARY KEY,            -- uuid
  source TEXT NOT NULL,           -- feishu|a2a|cron|goal|internal
  requester TEXT,
  goal TEXT NOT NULL,
  status TEXT NOT NULL,
  risk TEXT,                      -- A0..A3
  plan_json TEXT,
  parent_id TEXT,
  idem_key TEXT UNIQUE,
  budget_tokens INTEGER,
  spent_tokens INTEGER DEFAULT 0,
  deadline TEXT,
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT,
  seq INTEGER,
  tool TEXT,
  args_json TEXT,
  result_json TEXT,
  status TEXT,
  attempt INTEGER DEFAULT 0,
  tokens_in INTEGER, tokens_out INTEGER,
  started_at TEXT, ended_at TEXT
);

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT,                      -- message|a2a|tick|tool
  payload_json TEXT,
  status TEXT DEFAULT 'queued',   -- queued|leased|done|failed
  lease_until TEXT,
  attempts INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX idx_jobs_status ON jobs(status, lease_until);

CREATE TABLE memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT,                      -- fact|preference|episode|person|project
  content TEXT,
  keywords TEXT,                  -- jieba 分词后空格拼接
  source TEXT, confidence REAL, importance REAL,
  last_used TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);

CREATE VIRTUAL TABLE memories_fts USING fts5(
  content, keywords, content='memories', content_rowid='id',
  tokenize='unicode61'
);

CREATE TABLE tools (
  name TEXT PRIMARY KEY, version TEXT, risk TEXT,
  manifest_json TEXT, enabled INTEGER DEFAULT 1,
  success_rate REAL, calls INTEGER DEFAULT 0
);

CREATE TABLE peers (
  id TEXT PRIMARY KEY, name TEXT, endpoint TEXT,
  api_key_hash TEXT, quota_daily INTEGER, reputation REAL, allowed_skills TEXT
);

CREATE TABLE audit_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT DEFAULT (datetime('now')),
  actor TEXT, action TEXT, target TEXT, payload_json TEXT,
  task_id TEXT, prev_hash TEXT, hash TEXT
);

CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT);  -- profile / budget / state
```

> 并发：WAL 下多读一写；**只让 worker 写**，api 只读+投递 `jobs`，避免写锁竞争。

---

## 8. 关键流程

### 8.1 飞书一句话

```
你 → 飞书 →（agent-api 出站长连接收到事件）解密验签去重 → jobs
worker → Triage(flash-lite, 无思考) → 建 task → Plan(deepseek) → 执行
每步 patch 飞书卡片；A3 发审批卡片等待；结束回执 + 落记忆
```

### 8.2 操作本地电脑

```
core 判定需 Windows 能力
→ Capability Router → 10.8.0.2 → WG 隧道
→ OpenClaw 派单（不支持则 Node Agent 拉取）
→ 执行 → 截图/输出 → MinIO 替代：本地 artifacts → 飞书通知
```

### 8.3 外部 Agent 下单

```
读 /.well-known/agent-card.json → POST /a2a/v1（API Key + idemKey）
→ 鉴权/配额/过滤 → 建 task(source=a2a) → 返 task.id
→ 执行（只读技能）→ 回调 callbackUrl 或 tasks/get → 产物 URL+sha256
```

### 8.4 自造工具

```
无工具可用/同类组合重复3次 → manifest+代码 → bwrap 沙箱验证
→ L0/L1 自动上线，L2+ 审批 → 本次直接使用 → 成功率监控 → 低于阈值下线
```

---

## 9. 部署方案（裸机）

### 9.1 目录与用户

```
/opt/agent/                # 代码（git 管理，独立仓库）
  api/  worker/  tools/  config/  evals/
/etc/agent/agent.env       # 600，密钥
/var/lib/agent/agent.db    # SQLite
/var/lib/agent/artifacts/  # 产物，14 天清理
/var/log/agent/            # 应用日志（journald 兜底）
```

```bash
sudo useradd -r -m -d /var/lib/agent -s /usr/sbin/nologin agent
sudo install -d -o agent -g agent /opt/agent /var/lib/agent/artifacts
```
> agent 用户**不得**属于 sudo 组；对 `~/iterwave` 无读权限（彻底隔离）。

### 9.2 Python 环境

```bash
sudo -u agent python3.12 -m venv /opt/agent/.venv
sudo -u agent /opt/agent/.venv/bin/pip install -U pip
# 依赖：fastapi uvicorn httpx pydantic apscheduler jieba / playwright（可选）
```

不使用 Docker；不装 torch/tensorflow；不装本地模型。

### 9.3 systemd 单元

```ini
# /etc/systemd/system/agent-api.service
[Unit]
Description=Agent API
After=network-online.target
[Service]
User=agent
EnvironmentFile=/etc/agent/agent.env
WorkingDirectory=/opt/agent
ExecStart=/opt/agent/.venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8100 --workers 1
Restart=always
RestartSec=3
MemoryMax=512M
OOMScoreAdjust=200
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/agent
[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/agent-worker.service
[Service]
User=agent
EnvironmentFile=/etc/agent/agent.env
WorkingDirectory=/opt/agent
ExecStart=/opt/agent/.venv/bin/python -m worker.main
Restart=always
RestartSec=5
MemoryMax=900M
OOMScoreAdjust=100
```

> `MemoryMax` 是硬闸：超限仅杀本服务，**不影响 nginx / iterwave**。

### 9.4 内存与交换

```bash
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
sudo sysctl -w vm.swappiness=10
sudo sysctl -w vm.overcommit_memory=1   # 防止 Chromium 申请大页失败
```

### 9.5 对外入口：Caddy 占 9443（IP 直连，不碰 nginx）

```caddyfile
:9443 {
    encode gzip

    handle /a2a/*  { reverse_proxy 127.0.0.1:8100 }
    handle /mcp*   { reverse_proxy 127.0.0.1:8100 }
    handle /health { reverse_proxy 127.0.0.1:8100 }
    handle         { reverse_proxy 127.0.0.1:8100 }

    header {
        X-Content-Type-Options nosniff
        X-Frame-Options DENY
        Referrer-Policy no-referrer
        -Server
    }
}
```

- 选 **9443**：避开 nginx 的 80、以及常见的 8080/8443；该端口需在腾讯云安全组放行（TCP）。
- 未备案阶段不启用 TLS；限流、签名校验、请求体上限全部在 **agent-api 应用层**做，Caddy 只做反代与响应头（不引入第三方插件）。
- 备案后：Caddyfile 换成 `agent.yourdomain.com { ... }`，自动签发证书，监听 443，9443 保留 30 天做过渡。
- 上线前执行 `ss -lntp | grep -E ':80|:443|:9443|:8000|:8100'` 确认端口占用，**不动 nginx**。

### 9.6 Windows 侧

1. OpenClaw：`gateway.auth.token` 强口令，监听 `127.0.0.1`；关闭自主对话；开启配对。
2. WireGuard for Windows：导入配置，`AllowedIPs=10.8.0.0/24`。
3. Chrome：独立用户数据目录 + `--remote-debugging-port=9222`（只监听本机）。
4. Node Agent（如需）：`python node_agent.py`，注册为计划任务，开机自启。

### 9.7 端口与安全组

| 端口 | 范围 | 用途 |
|---|---|---|
| 9443/tcp | 公网 | A2A / 站点（明文 HTTP，未备案期间的对外入口） |
| 51820/udp | 公网 | WireGuard |
| 22/tcp | 仅你的 IP | SSH |
| 80/tcp | 公网 | **现有 nginx，保持原样** |
| 443/tcp | 暂不开放 | 备案后启用（Caddy 自动 TLS） |
| 8000 | 127.0.0.1 | **现有 iterwave，保持原样** |
| 8100 | 127.0.0.1 | agent-api |
| 18789/8765/9222 | 仅 WG 内网 | OpenClaw / Node Agent / CDP |

> 出站需放行：`open.feishu.cn:443`（长连接）、`token.sensenova.cn:443`（模型）、各调研站点 `443`。

### 9.8 磁盘预算（40GB）

| 项 | 预估 |
|---|---|
| OS + 基础包 | 8 GB |
| 现有 iterwave | 2 GB |
| Python venv + 依赖 | 1.2 GB |
| Chromium + 系统库（可选） | 0.6 GB |
| swap | 4 GB |
| 代码 + git | 0.3 GB |
| artifacts（14 天滚动） | 5 GB |
| 日志（journald 500M + 应用 1G） | 1.5 GB |
| 备份临时 | 3 GB |
| **合计** | **≈26 GB（余 14GB 缓冲）** |

清理策略：`artifacts` 每日 03:00 按 14 天清理；>50MB 产物自动外置到本地电脑/COS；`journalctl --vacuum-size=500M`。

### 9.9 备份

每日 03:30：`sqlite3 agent.db ".backup /tmp/agent.db"` → gzip → 上传 COS（`restic` 或 `coscli`），保留 14 天；`data/` 增量同源。

### 9.10 复用 IterWave 评估

**背景约束**：`~/iterwave` 是线上 FastAPI 业务系统（systemd，127.0.0.1:8000），**无 git、无 README、213 个接口与业务深度混在一起**。已获同意复用，但「复用」≠「改造」——本期对它 **零修改、零重启、零注入**。

#### 9.10.1 结论先行

| 模块 | 复用价值 | 结论 | 接入方式 |
|---|---|---|---|
| SSE / 流式响应工具 | 高 | **可复用** | 复制为 `vendor/` 纯函数 |
| 统一响应体 / 异常处理 / 日志 | 高 | **可复用** | 复制，剥离业务错误码枚举 |
| Settings / `.env` 读取模式 | 高 | **借鉴模式**，配置值完全独立 | 重写 `config/` |
| 鉴权（JWT / API Key 校验） | 中高 | **复校验函数**，不复用用户表 | 复制 + 适配 `peers`/`api_keys` |
| SQLite 连接 / 事务 / WAL 封装 | 中 | **复连接层**，不复用表结构 | 复制 + 独立 `agent.db` |
| 限流 / 缓存中间件 | 中 | 视实现；若强绑 Redis 则放弃 | 复制或自研 ~30 行 |
| Playwright 浏览器层 | 高 | **优先复用**，先审计单例与端口 | 复制 + 独立 context |
| 调度器（APScheduler/后台任务） | 低 | **不复用运行时** | 自研 asyncio 循环，只借鉴配置 |
| ORM models / 业务 routers / 213 接口 | 无 | **不复用** | — |
| `app.main` 全局实例 / startup hooks | 无 | **禁止 import** | — |

#### 9.10.2 四条铁律

1. **只读复制，不 import 运行实例**：`import iterwave.main` 会触发建连接、起调度、加载业务配置；3.6GB 机器上极易拖垮线上。
2. **不共享有状态资源**：不同 DB 文件、不同进程、不同 `.env`、不同浏览器实例。
3. **不做源码内修改**：无 git ⇒ 改了就回不去。所有适配写在我方 `integrations/`。
4. **不复用其依赖清单**：vendor 模块只允许标准库 + 我方已装依赖，避免版本冲突。

#### 9.10.3 审计流程（P0 第一天，只读）

```bash
# 1. 只读快照（agent 只拿快照权限，原目录仍不可读）
sudo rsync -a --exclude '.venv' --exclude '__pycache__' --exclude 'logs' --exclude '.env' \
  /home/<you>/iterwave/ /opt/agent/audit/iterwave-snapshot-$(date +%F)/
sudo chown -R agent:agent /opt/agent/audit

# 2. 完整性基线（之后每日对比，发现线上变动）
find /opt/agent/audit/iterwave-snapshot-* -type f -name '*.py' \
  -exec sha256sum {} + | sort -k2 > /opt/agent/audit/manifest.sha256

# 3. 模块依赖图 → 找 fan-out 小的「叶子模块」
pydeps /opt/agent/audit/iterwave-snapshot-*/app --max-bacon=2 --noshow -o deps.dot

# 4. 模块级副作用（命中即 L3/L4，不复用）
grep -rnE "^(app|router|scheduler|engine|SessionLocal)\s*=|@app\.on_event|add_event_handler" \
  /opt/agent/audit/iterwave-snapshot-*/ --include='*.py'

# 5. 硬编码密钥扫描
grep -rnE "(sk-|AKID|secret|password)\s*=\s*['\"]" \
  /opt/agent/audit/iterwave-snapshot-*/ --include='*.py'
```

产出 `iterwave-audit.md`：模块职责、fan-in/fan-out、模块级副作用、第三方依赖，作为准入依据。

#### 9.10.4 分级准入

| 级别 | 判定 | 处理 |
|---|---|---|
| L1 | 纯函数、无 IO、无全局状态 | 直接复制 + 单测 |
| L2 | 有 IO 但依赖清晰（SSE、浏览器、SQLite 连接） | 复制 + 适配层 + 单测 + 冒烟 |
| L3 | 含全局状态 / startup 钩子 / 单例 | 只借鉴写法，重写 |
| L4 | 与业务表/路由耦合 | 不复用 |

#### 9.10.5 接入方式

```
/opt/agent/
├── vendor/
│   ├── iterwave_shared/        # 从快照复制的 L1/L2 模块
│   │   ├── sse.py
│   │   ├── responses.py
│   │   ├── sqlite_uow.py
│   │   └── browser.py
│   └── MANIFEST.json           # 来源快照、sha256、日期、负责人
├── integrations/
│   └── iterwave_adapter.py     # 唯一适配层：签名/入参/异常映射
└── config/                     # 我方独立配置，与 iterwave 的 .env 无交集
```

```json
{
  "source": "/home/<you>/iterwave",
  "snapshot": "iterwave-snapshot-2026-11-30",
  "synced_at": "2026-11-30",
  "modules": [
    {"path": "vendor/iterwave_shared/sse.py", "sha256": "…", "level": "L1", "origin": "app/utils/sse.py"}
  ]
}
```

**升级策略**：每日 hash 对比 → 仅对变化文件重新审计 → 手动同步 vendor → 跑单测 → 更新 MANIFEST。

#### 9.10.6 风险与对策

| 风险 | 说明 | 对策 |
|---|---|---|
| 无 git 无法回滚 | 误改直接影响线上 | 快照 + sha256 基线；改动只发生在 vendor |
| 无 README 语义不明 | 抄错模块 | 依赖图 + 阅读 + 单测锁定行为 |
| 213 接口混杂 | 隐藏依赖多 | 只取 fan-out 小的叶子模块；import 白名单 |
| 模块级副作用 | import 即连库/起调度 | grep 规则拦截；L3 只借鉴 |
| 依赖版本冲突 | FastAPI/Pydantic 版本不一 | vendor 只用标准库 + 现有依赖；`pip check` |
| 浏览器单例冲突 | 与其常驻 Chromium 抢 9222/内存 | 复用前查端口与进程；默认独立 user-data-dir |
| 鉴权代码含硬编码密钥 | 安全后门 | 密钥扫描 + 逐行审 |
| 读权限扩大 | 暴露生产代码/配置 | 只授权**快照**，原目录不可读；快照排除 `.env` |
| 数据串库 | 误写业务数据 | 独立 `agent.db`，连接层硬编码我方路径 |
| 内存叠加 | 3.6GB 紧张 | 按需 import；浏览器复用需实测 RSS 再定 |

#### 9.10.7 明确禁止

- ❌ 向 iterwave 的 venv 安装包、修改其 systemd unit / 配置
- ❌ 在 `~/iterwave` 内写文件、建日志、建缓存
- ❌ 共享 SQLite 文件、进程、`.env`
- ❌ `from app.main import app`
- ❌ 复用其数据库迁移脚本

#### 9.10.8 推荐顺序

1. **P0**：SSE、统一响应/异常、Settings 模式（低风险，当天可完成）
2. **P1**：鉴权校验函数、SQLite 连接/事务封装
3. **P2**：Playwright 浏览器层（收益最高、耦合最重，先审计再动）
4. **不复用**：调度运行时（自研 asyncio 定时循环）

**验收**：vendor 单测全绿；MANIFEST 与快照 hash 一一对应；常驻内存增量 <30MB；iterwave 线上可用性与延迟无变化。

---

## 10. 仓库结构

```
agent/
├── api/                  # FastAPI：飞书长连接/回调、A2A、MCP、站点
│   ├── main.py
│   ├── feishu.py
│   ├── a2a.py
│   └── site/             # 静态：llms.txt、agent-card.json、index.html
├── worker/               # 调度循环、planner、executor、critic
├── llm/                  # SenseNova 客户端、路由、预算、缓存
├── memory/               # FTS5 读写、jieba、巩固
├── tools/                # 内置工具 + forge 产物
├── bridge/               # 本地桥（WG 客户端、令牌）
├── config/               # persona.yaml、pricing.yaml、policy.yaml
├── vendor/               # 从 iterwave 只读快照复制的模块 + MANIFEST.json
├── integrations/         # 与 iterwave 等外部系统的适配层
├── evals/
├── windows-node/         # Node Agent（可单文件）
└── deploy/
    ├── systemd/
    └── Caddyfile
```

---

## 11. 路线图与验收

### P0 · 飞书闭环 + 三大验收任务
- 飞书**长连接** + 卡片 + 审批 + 幂等 + 断线重连
- 任务状态机 + SQLite + 断点恢复
- LLM 客户端（超时/重试/降级/预算）+ **积分标定**
- FTS5 记忆 v1 + 调研报告生成
- A2A 只读端点（`agent-card.json` / `tasks/get`）+ `IP:9443` 公网可达
- **IterWave 只读快照审计**（§9.10.3），产出 `iterwave-audit.md`
- 审计 + `/stop` + 飞书告警
- **技术验收**：① 飞书「查明天北京天气并加日历」无人工完成；② 重放事件被拒；③ `/stop` 5 秒生效；④ 24h 内存峰值 <800MB；⑤ 长连接断开后 60s 内自动重连
- **业务验收**：完成 §11.1 三大剧本，产物可查、可复述、可溯源

### P1 · 长出双手
- WireGuard 组网 + OpenClaw 能力探测 + Node Agent
- 本机 CDP 浏览器（默认）+ 服务器按需 Chromium
- 能力路由 + 风险分级
- **验收**：打开本机软件截图回传；抓 3 个需登录站点成功 ≥2；危险命令被拦截并告警

### P2 · 自主与开放
- Tool Forge（bwrap 沙箱）+ 健康度下线
- A2A 站 + AgentCard + 外部 agent 白名单配额
- **验收**：外部 agent 自动发现并成功下单取回产物；forge 工具经测试上线并被复用

### P3 · 调优
- 主动性调参（采纳率 >60%，忽略率 <20%）
- eval 常态化；token 压缩与缓存命中率优化
- **验收**：连续 7 天无人干预完成率 ≥70%，单任务 token 下降 30%

### 11.1 P0 验收剧本（用户指定的三个真实任务）

> 它们不是演示，而是**能力验收**：分别验证「联网调研」「开放世界盘点」「协议握手」。
> 三者跑通，等于证明系统具备：检索 → 结构化抽取 → 长期记忆 → 对外协议互通 → 产物交付。

#### 任务 ①：世界上有多少人做过这种 AI 分身

| 项 | 内容 |
|---|---|
| 目标 | 检索并回答「有多少人/团队在做个人 AI 分身」，给出量级、代表性项目清单与证据 |
| 依赖 | 服务器出网（搜索+抓取）；本地电脑兜底（需登录/风控站点）；FTS5 记忆 |
| 步骤 | 关键词矩阵检索 → 按「个人助手 / agent 分身 / 数字分身 / personal agent」聚类 → 逐条抽取（名称、作者、形态、是否开源、活跃度）→ 去重合并 → 量级估算（明确口径与误差）→ 输出报告 |
| 产物 | `artifacts/p0-1-avatar-landscape.md` + `avatar-landscape.json`（≥30 条，每条含 URL 与抓取时间） |
| 通过标准 | ① ≥30 条可访问来源，字段完整率 ≥80%；② 量级结论给出「口径 + 区间 + 置信度」，**不编造精确数字**；③ 每条可点击溯源；④ 不超预算、无死循环 |

#### 任务 ②：去和找到的 agent 握手，把他们的信息带回来

| 项 | 内容 |
|---|---|
| 目标 | 对 ①③ 产出的候选逐个执行 A2A 握手，取回 AgentCard 落库；有响应者建立长期 peer |
| **前置依赖** | **①③ 的候选清单**；**本站公网可达**（`http://<公网IP>:9443`）。否则只能单向抓取、对方无法回访，握手不完整 |
| 双侧动作 | **出站**：`GET /.well-known/agent-card.json` → 解析 skills → `POST /a2a/v1 message/send` 发自我介绍与能力声明；**入站**：本站 `/a2a/v1` 可被访问，接收 hello 并回卡 |
| 落库 | `peers`：endpoint、name、skills、协议版本、最后成功时间、延迟、信任等级 |
| 产物 | `peers.json` + `handshake-report.md`（成功/失败/超时分布 + 失败归因） |
| 通过标准 | ① 候选 ≥20，出站成功率 ≥60%；② ≥3 个完成**双向**握手；③ 失败有明确分类（DNS/超时/404/非 A2A/拒绝）；④ 站点访问日志能证明至少 1 个外部 agent 拉取过 `agent-card.json` |
| 降级 | 站点暂不可达时只做单向采集，标记 `handshake: one-way`，待可达后补做双向 |

#### 任务 ③：盘点世界上有多少 AI 友好型网站

| 项 | 内容 |
|---|---|
| 目标 | 找出「对 agent 友好」的站点，给出数量级、分类与「谁、做什么」 |
| 判定口径 | 强信号：`/.well-known/agent-card.json`、`/llms.txt`、`/openapi.json`、`/mcp`、A2A 端点；弱信号：JSON-LD、无 JS 依赖、干净 HTML、robots 允许 |
| 依赖 | 服务器出网 + 抓取；量大切本地电脑浏览器；FTS5 存盘 |
| 步骤 | 种子清单（公共 registry / 目录站 / 已知生态）→ 批量探测强信号 → 弱信号抽样 → 分类（工具/数据/电商/内容/基础设施）→ 统计去重 → 报告 |
| 产物 | `ai-friendly-sites.csv`（域名、命中信号、类型、一句话简介、探测时间）+ `report.md` |
| 通过标准 | ① 探测 ≥200 域名，命中强信号 ≥20；② 每条含「是谁/做什么」+ 证据字段；③ 给总量区间与抽样误差说明；④ 遵守 robots 与限速（同域 ≤1 req/s） |
| 与 ② 的关系 | ③ 是 ② 的候选池；② 的入站日志反过来验证 ③ 的「双向友好」判定 |

#### 依赖图与执行顺序

```
①（生态盘点：谁在做分身）──┐
                            ├──→ ②（握手：需 ①③ 候选 + 本站公网可达）
③（AI 友好站点盘点）──────┘
```

> 建议顺序 **① → ③ → ②**。② 最后执行，因为它同时依赖前两者产出与站点可达性。

---

## 12. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| 3.6GB 内存 OOM | 服务被 kill | MemoryMax 隔离、swap 4G、Chromium 按需、`OOMScoreAdjust` 让浏览器先死 |
| 40GB 磁盘写满 | 全线故障 | 产物 14 天滚动、journald 500M、磁盘 <5GB 告警 |
| **无 embedding** | 语义召回弱 | FTS5+关键词+重要度；必要时接外部 embedding（可选项） |
| **积分窗口耗尽** | 任务中断 | 预算器 + 80% 降级 + 5h/周双窗口计量 + 打散主动任务 |
| `6.8-flash` 关不掉思考 | 成本高 | 仅用于视觉；日常走 flash-lite |
| 飞书事件未及时 ack | 重复投递/重复执行 | 收到即写队列并 ack + 幂等表 + 工具层幂等键 |
| 未备案域名 | 443/证书不可用 | **已定**：飞书长连接 + 站点 `IP:9443`；备案后切 HTTPS |
| HTTP 明文对外 | 内容/凭据被嗅探 | HMAC 签名 + 短期令牌 + 应用层限流；30 天后强制 HTTPS |
| 长连接断线 | 收不到消息 | 指数退避重连 + `/health` 状态 + 30s 未恢复告警 |
| 复用 iterwave 带入缺陷 | 线上或本地故障 | 只读快照、vendor 复制、单测、禁止 import 运行实例（§9.10） |
| prompt injection | 被诱导执行危险动作 | 内容分级、A3 人批、工具白名单、出网限制 |
| 误操作本机 | 数据损坏 | 目录白名单、命令黑名单、租约、快照 |
| OpenClaw 能力不足 | 本地桥受限 | Node Agent 兜底，不做深度耦合 |
| 单机故障 | 全停 | 每日备份、systemd 自愈、状态可重建 |
| Key 泄露 | 被盗刷 | 上线前轮换、独立 Key、日志脱敏 |

---

## 13. 待你确认（已确认项已移出）

**已定**：域名暂不备案 → 飞书长连接 + 站点 `IP:9443`（§6.7/§9.5）；首批三任务 → §11.1；商汤 Key → 建议轮换（§5.6）；IterWave → 可复用，只读快照+vendor（§9.10）。

仍需确认：
1. **对外端口**：默认 **9443**（避开 80 与常用 8080/8443）。你有偏好端口吗？
2. **公网 IP 是否固定**：若为弹性 IP，需先固定再写进 `agent-card.json`，否则外部 agent 缓存会失效。
3. **Windows 侧**：允许我先跑一次 OpenClaw 能力探测吗？
4. **记忆升级**：接受「先无向量，不够再加外部 embedding」吗？
5. **A2A 开放范围**：仅自己的其他 agent，还是对公网任意 agent 开放只读技能？
6. **自主等级默认**：A2（可逆自动）还是保守 A1？
7. **电脑授权目录**：允许访问哪些盘/目录？
8. **IterWave 审计**：允许做只读快照（排除 `.env`）吗？需要你提供目录路径与运行用户。

---

## 附录 A · 飞书接入检查清单

- [ ] 创建企业自建应用，拿 App ID / Secret
- [ ] 权限：`im:message`、`im:message:send_as_bot`、`im:chat`、`im:resource`
- [ ] 事件：`im.message.receive_v1`、`card.action.trigger`
- [ ] **长连接模式**：应用后台启用「长连接」事件订阅（无需请求地址）
- [ ] 配置 Encrypt Key + Verification Token（长连接同样校验）
- [ ] 启动后确认 `/health` 中 `feishu_link=connected`
- [ ] 加入测试群，验证 @ 响应
- [ ] 并发 10 条压测，确认无重复、断线 60s 内自动重连
- [ ] （备案后补）请求地址、challenge 校验、回调 IP 白名单

## 附录 B · OpenClaw 能力探测清单

- [ ] Gateway 地址/端口、鉴权方式（token/配对）
- [ ] 可用工具：exec / shell / browser / screen / files / app
- [ ] 是否支持多节点/设备
- [ ] 能否关闭自主对话（仅被动执行）
- [ ] WS/HTTP 协议与消息 schema
- [ ] 并发与超时限制
- [ ] 日志与审计位置

## 附录 C · API 速查（实测）

| 能力 | 方法与地址 | 备注 |
|---|---|---|
| 模型列表 | `GET https://token.sensenova.cn/v1/models` | 200，可用于健康检查 |
| 对话 | `POST https://token.sensenova.cn/v1/chat/completions` | OpenAI 兼容 |
| 文生图 | `POST https://token.sensenova.cn/v1/images/generations` | `sensenova-u1.5-lite` |
| 图片编辑 | `POST https://token.sensenova.cn/v1/images/edits` | 最多 5 张参考图 |
| Embedding | — | **不存在（404）** |
| Rerank | — | **不存在（404）** |

冒烟测试（在服务器上用环境变量，勿把 Key 写进命令历史）：

```bash
export SENSENOVA_API_KEY='***'
curl -s https://token.sensenova.cn/v1/models -H "Authorization: Bearer $SENSENOVA_API_KEY" | head -c 300
curl -s https://token.sensenova.cn/v1/chat/completions \
  -H "Authorization: Bearer $SENSENOVA_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"sensenova-6.8-flash-lite","messages":[{"role":"user","content":"回复：ok"}],"reasoning_effort":"none","max_tokens":16}'
```

## 附录 D · 本次实测记录（2026-11-30）

| 请求 | 结果 |
|---|---|
| `GET api.sensenova.cn/compatible-mode/v1/models` | 404 NOT_FOUND（旧域名不可用） |
| `GET token.sensenova.cn/v1/models`（带 Key） | **200**，返回 6 个模型 |
| `POST token.sensenova.cn/v1/chat/completions`（无 Key） | 401 Authorization Not Found（路由存在） |
| `POST token.sensenova.cn/v1/images/generations`（无 Key） | 401（路由存在） |
| `POST token.sensenova.cn/v1/embeddings`（无 Key） | **404 NOT_FOUND** |
| `POST token.sensenova.cn/v1/rerank`（无 Key） | **404 NOT_FOUND** |

> 结论：**Key 有效**；对话与文生图可用；**Embedding/Rerank 不可用**，记忆方案据此调整为全文检索。

---

*确认第 13 节后即可进入 P0 开发。*
