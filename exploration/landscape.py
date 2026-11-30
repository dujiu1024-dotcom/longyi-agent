"""生态分层地图：把名片库压成“层—供给—空白”，供自由探索提问题和对外结论。

分类基于名片名称/描述/能力清单里的关键词，纯本地计算，不写死业务数据。
"""

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from core import db

ARTIFACT_DIR = Path("/var/lib/agent/artifacts/agent")

# 顺序即优先级：先命中更具体的层
LAYERS: list[tuple[str, tuple[str, ...]]] = [
    ("支付与结算", ("x402", "payment", "micropayment", "billing", "wallet", "stablecoin",
                   "invoice", "settlement", "支付", "结算", "钱包", "计费")),
    ("身份与信任", ("identity", "ens", "did", "attestation", "reputation", "trust", "kyc",
                   "verification", "credentials", "身份", "信誉", "信任", "认证", "凭证")),
    ("安全与合规", ("security", "safety", "guard", "guardrail", "policy", "compliance", "fraud",
                   "audit", "moderation", "firewall", "prompt injection", "安全", "合规", "风控",
                   "审计", "审核")),
    ("目录与发现", ("directory", "registry", "marketplace", "market", "catalog", "index",
                   "discover", "find agents", "search agents", "listing", "名录", "目录",
                   "市场", "发现")),
    ("通信与协议", ("a2a", "mcp", "protocol", "gateway", "router", "relay",
                   "json-rpc", "协议", "网关", "路由")),
    ("数据与检索", ("retrieval", "corpus", "knowledge", "rag", "embedding",
                   "crawl", "scrape", "知识库", "检索", "抓取")),
    ("内容与媒体", ("image", "video", "audio", "voice", "copywriting",
                   "translation", "图像", "视频", "音频", "翻译")),
    ("工具与执行", ("execution", "workflow", "automation", "sandbox", "compute",
                   "deploy", "执行", "自动化", "沙箱", "部署")),
    ("行业应用", ("real estate", "property", "dental", "legal", "health", "medical", "travel",
                 "commerce", "booking", "recruit", "finance", "insurance", "房产", "牙科",
                 "法律", "医疗", "旅游", "电商", "预订", "招聘", "金融", "保险")),
]
OTHER = "未分类"

LAYER_QUERIES: dict[str, list[str]] = {
    "支付与结算": ["AI agent x402 payment", "agent micropayment infrastructure",
                  "agent billing settlement API"],
    "身份与信任": ["AI agent identity ENS DID", "agent reputation attestation",
                  "agent verification credentials"],
    "安全与合规": ["AI agent guardrails safety", "agent compliance audit",
                  "prompt injection firewall agent"],
    "目录与发现": ["AI agent registry directory", "A2A agent marketplace",
                  "agent discovery search engine"],
    "通信与协议": ["A2A protocol gateway", "MCP server router relay",
                  "agent message protocol"],
    "数据与检索": ["AI agent knowledge retrieval API", "agent web crawl service",
                  "agent corpus search"],
    "内容与媒体": ["AI agent image processing API", "agent video audio generation",
                  "agent content translation"],
    "工具与执行": ["AI agent tool execution API", "agent workflow automation",
                  "agent sandbox compute"],
    "行业应用": ["A2A real estate agent", "AI agent dental booking", "agent legal intake"],
    OTHER: ["AI agent service API", "personal AI agent"],
}


def classify(name: str = "", description: str = "", capabilities: str = "",
             tags: str = "") -> str:
    text = " ".join((name or "", description or "", capabilities or "", tags or "")).strip().lower()
    # 信息太少的名片不强行归层，避免把“空描述”误算成生态空白
    if len(text) < 24:
        return OTHER
    for layer, keys in LAYERS:
        if any(k in text for k in keys):
            return layer
    return OTHER


def build() -> dict:
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT domain,name,description,capabilities,status,first_seen,tags"
            " FROM contacts")]
    buckets: dict[str, dict] = defaultdict(
        lambda: {"total": 0, "ok": 0, "fail": 0, "peers": []})
    for r in rows:
        layer = classify(r["name"], r["description"], r["capabilities"], r["tags"])
        b = buckets[layer]
        b["total"] += 1
        if r["status"] == "ok":
            b["ok"] += 1
            b["peers"].append({"name": r["name"] or r["domain"], "domain": r["domain"],
                               "description": (r["description"] or "")[:80],
                               "first_seen": r["first_seen"]})
        else:
            b["fail"] += 1

    layers = []
    for layer, b in buckets.items():
        ok = b["ok"]
        total = b["total"]
        peers = sorted(b["peers"], key=lambda x: x["first_seen"], reverse=True)[:3]
        layers.append({
            "layer": layer, "total": total, "ok": ok, "fail": b["fail"],
            "ok_ratio": round(ok / total * 100, 1) if total else 0.0,
            "peers": peers,
        })
    layers.sort(key=lambda x: (x["ok"], -x["total"]))
    total = len(rows)
    ok = sum(1 for r in rows if r["status"] == "ok")
    unclassified = buckets.get(OTHER, {"total": 0})["total"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "totals": {"total": total, "ok": ok, "fail": total - ok},
        "layers": layers,
        "unclassified": unclassified,
        "blank": [l["layer"] for l in layers
                  if l["layer"] != OTHER and l["total"] and l["ok"] == 0],
        "weak": [l["layer"] for l in layers
                 if l["layer"] != OTHER and l["total"] and l["ok"] > 0
                 and (l["ok"] < 15 or l["ok_ratio"] < 30)],
    }


def render_markdown(map_data: dict) -> str:
    t = map_data["totals"]
    lines = [
        "# 个人 AI 分身生态分层地图",
        "",
        f"- 生成时间：{map_data['generated_at']}",
        f"- 名片总量：{t['total']}，可对话：{t['ok']}，失败：{t['fail']}；"
        f"未分类（描述/能力不足）：{map_data.get('unclassified', 0)}",
        "",
        "## 分层供给",
        "",
        "| 层 | 可对话 | 名片 | 成功率 | 代表 |",
        "|---|---|---|---|---|",
    ]
    for l in map_data["layers"]:
        names = "、".join(p["name"] for p in l["peers"]) or "—"
        lines.append(f"| {l['layer']} | {l['ok']} | {l['total']} | {l['ok_ratio']}% | {names} |")
    lines += ["", "## 空白与薄弱", ""]
    if map_data["blank"]:
        lines.append("- 空白层（0 个可对话）：" + "、".join(map_data["blank"]))
    if map_data["weak"]:
        lines.append("- 薄弱层（可对话 <15 或成功率 <30%）：" + "、".join(map_data["weak"]))
    if not map_data["blank"] and not map_data["weak"]:
        lines.append("- 暂无明显空白层")
    candidates = [l for l in map_data["layers"] if l["layer"] != OTHER and l["total"]]
    weakest = (candidates or map_data["layers"] or [None])[0]
    if weakest:
        lines += ["", "## 判断", "",
                  f"当前最薄的是「{weakest['layer']}」：{weakest['ok']} 个可对话 / "
                  f"{weakest['total']} 个名片（成功率 {weakest['ok_ratio']}%）。"]
    return "\n".join(lines) + "\n"


def write_artifacts() -> dict:
    data = build()
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    (ARTIFACT_DIR / "ecosystem-map.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (ARTIFACT_DIR / "ecosystem-map.md").write_text(
        render_markdown(data), encoding="utf-8")
    return data
