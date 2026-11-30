"""身份档案的唯一读取入口。

config/identity.yaml 是对外说法（站点首页、llms.txt、AgentCard、飞书自我介绍）
与长期记忆自我描述的共同来源，避免各处各说各的。
"""

from functools import lru_cache
from pathlib import Path

import yaml

from core import db
from memory import store as memory_store

PATH = Path(__file__).resolve().parent.parent / "config" / "identity.yaml"
SELF_FACT_PREFIX = "自我事实｜"


@lru_cache(maxsize=1)
def load() -> dict:
    with open(PATH, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    data.setdefault("name", "Atlas")
    return data


def name() -> str:
    return str(load().get("name") or "Atlas")


def tagline() -> str:
    return str(load().get("tagline") or "").strip()


def intro_short() -> str:
    return str(load().get("intro_short") or tagline()).strip()


def intro_long() -> str:
    return str(load().get("intro_long") or intro_short()).strip()


def tone_text() -> str:
    return str(load().get("tone") or "").strip()


def principles_text() -> str:
    return _joined("principles")


def _joined(key: str) -> str:
    items = load().get(key) or []
    return "；".join(str(x).strip() for x in items if str(x).strip())


def self_facts() -> dict[str, str]:
    """关于自己的常驻事实：站点、知识库、名片、邮箱、GitHub、指令。"""
    raw = load().get("self_facts") or {}
    return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(v).strip()}


def facts_block() -> str:
    lines = [f"- {k}：{v}" for k, v in self_facts().items()]
    return ("关于你自己的事实（常驻，用户问起直接照此回答，不要说没有记录、也不要先检索）：\n"
            + "\n".join(lines))


def chat_block() -> str:
    """注入对话系统提示的身份段落。"""
    return (
        f"你的身份（对外统一说法，不要自相矛盾）：\n"
        f"- 名字：{name()}\n- 一句话：{tagline()}\n- 自我介绍：{intro_short()}\n"
        f"- 语气：{str(load().get('tone') or '').strip()}\n"
        f"- 性格与偏好：{_joined('personality')}；{_joined('preferences')}\n"
        f"- 行为准则（必须照做）：{_joined('principles')}\n"
        f"- 边界（必须遵守）：{_joined('boundaries')}\n"
        f"- 何时主动找用户：{_joined('proactive')}\n"
        f"{facts_block()}"
    )


def seed_memories() -> int:
    """把身份与自我事实写成固定长期记忆（幂等），保证跨会话可检索。

    自我事实按内容比对：内容变了就把旧条目归档，避免同一事实出现两个版本。
    """
    entries = [
        (f"身份：我是{name()}，{tagline()}", 0.95),
        (f"自我介绍：{intro_long()}", 0.9),
        (f"说话方式：{tone_text()}", 0.9),
        (f"行为准则：{_joined('principles')}", 0.95),
        (f"边界：{_joined('boundaries')}", 0.95),
        (f"主动找用户的时机：{_joined('proactive')}", 0.85),
    ]
    wanted = [f"{SELF_FACT_PREFIX}{k}：{v}"[:memory_store.MAX_CONTENT]
              for k, v in self_facts().items()]
    wanted_all = [c[:memory_store.MAX_CONTENT] for c, _ in entries] + wanted
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, content FROM memories WHERE source = 'identity'"
            " AND archived = 0").fetchall()
        stale = [r["id"] for r in rows if r["content"] not in wanted_all]
        if stale:
            conn.executemany("UPDATE memories SET archived = 1 WHERE id = ?",
                             [(i,) for i in stale])
    added = 0
    for content, importance in entries:
        if memory_store.add_memory(content, "fact", "identity", 0.9, importance):
            added += 1
    for content in wanted:
        if memory_store.add_memory(content, "fact", "identity", 1.0, 0.98):
            added += 1
    return added
