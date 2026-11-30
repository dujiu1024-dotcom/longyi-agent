"""Agent Core 最小闭环：输入目标 → 组织上下文 → LLM → 返回结果。

P0 阶段先不做工具调用与记忆注入，先把「飞书消息 → 任务 → 回复」跑通。
"""

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

from core import llm

DEFAULT_PERSONA_PATH = Path(__file__).resolve().parent.parent / "config" / "persona.yaml"


@dataclass
class AgentResult:
    text: str
    model: str
    tokens_in: int
    tokens_out: int


class Agent:
    def __init__(self, persona_path: Optional[Path] = None) -> None:
        path = Path(os.getenv("AGENT_PERSONA", str(persona_path or DEFAULT_PERSONA_PATH)))
        data: dict[str, Any] = {}
        if path.exists():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        self.name: str = data.get("name") or "Atlas"
        self.system_prompt: str = data.get("system_prompt") or "你是用户的个人助手，回答简洁直接。"

    def _system_message(self) -> str:
        now = datetime.now().astimezone().isoformat(timespec="minutes")
        return self.system_prompt.replace("{now}", now)

    async def run(self, goal: str, history: Optional[list[dict[str, str]]] = None,
                  memory_context: str = "") -> AgentResult:
        system = self._system_message()
        if memory_context:
            system = f"{system}\n\n{memory_context}"
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        for item in history or []:
            messages.append(item)
        messages.append({"role": "user", "content": goal})
        resp = await llm.chat(messages, max_tokens=1200)
        return AgentResult(
            text=resp["text"],
            model=resp["model"],
            tokens_in=resp["tokens_in"],
            tokens_out=resp["tokens_out"],
        )
