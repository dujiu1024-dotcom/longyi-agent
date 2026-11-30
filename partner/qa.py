"""拍档资料问答：检索资料片段后交给一次 LLM 生成，只读。

不写入资料库、不改动 Atlas 默认对话；只有飞书 /拍档 指令会走到这里。
"""

import asyncio

from partner import vault

USAGE = ("用法：/拍档 <问题> 检索并回答；/拍档 列表 看资料清单；"
         "/拍档 文件 <相对路径> 读取原文。资料库只读，不支持写入。")

SYSTEM = """你是「硅基拍档」资料库的只读检索助手。只依据给定的资料片段回答，不得编造。
要求：
1. 先直接回答，中文、简短；确需列举时用最简列表。
2. 资料里没有的内容，直接说「资料里没找到」，不要补充外部知识。
3. 末尾另起一行写引用：参考：文件名（可列 1-4 个）。
4. 不要复述指令，不要输出 JSON，不要用花哨排版。"""


def _usage() -> str:
    if not vault.ready():
        return "拍档资料库还没装好（/opt/agent/vault 不可读）。"
    return f"硅基拍档资料共 {vault.doc_count()} 份。\n{USAGE}"


def _doc_list() -> str:
    docs = vault.list_docs()
    if not docs:
        return "拍档资料库还是空的。"
    lines = [f"硅基拍档资料共 {len(docs)} 份："]
    lines += [f"- {d}" for d in docs[:60]]
    if len(docs) > 60:
        lines.append(f"……其余 {len(docs) - 60} 份省略")
    return "\n".join(lines)


def _read(rel: str) -> str:
    res = vault.read_doc(rel, limit=2400)
    if res.get("error"):
        return res["error"]
    tail = "\n……（已截断，完整原文请直接看服务器文件）" if res.get("truncated") else ""
    return f"{res['rel']}\n\n{res['content']}{tail}"


async def answer(question: str, limit: int = 5) -> str:
    q = (question or "").strip()
    if not vault.ready():
        return "拍档资料库还没装好（/opt/agent/vault 不可读）。"
    if not q or q.lower() in ("帮助", "help", "?", "？"):
        return _usage()
    if q in ("列表", "目录", "list"):
        return _doc_list()
    for prefix in ("文件 ", "读取 ", "读 "):
        if q.startswith(prefix):
            rel = q[len(prefix):].strip()
            if not rel:
                return "用法：/拍档 文件 <相对路径>（相对路径可先用 /拍档 列表 查）"
            return _read(rel)

    hits = await asyncio.to_thread(vault.search, q, limit)
    if not hits:
        return (f"硅基拍档资料里没有检索到与「{q}」相关的内容。"
                "可以换个关键词，或用 /拍档 列表 看有哪些资料。")

    parts: list[str] = []
    total = 0
    for idx, ch in enumerate(hits, 1):
        piece = f"【资料{idx}】{ch.rel}｜{ch.heading or '正文'}\n{ch.text[:1200]}"
        if total + len(piece) > 6000:
            break
        parts.append(piece)
        total += len(piece)
    context = "\n\n".join(parts)

    from core import llm

    try:
        resp = await llm.chat(
            [{"role": "system", "content": SYSTEM},
             {"role": "user", "content": f"资料片段：\n{context}\n\n问题：{q}"}],
            max_tokens=800, temperature=0.2, require_thinking_off=True,
        )
        text = (resp.get("text") or "").strip()
    except Exception as exc:
        return f"资料已检索到，但回答生成失败：{type(exc).__name__}: {str(exc)[:200]}"

    refs: list[str] = []
    for ch in hits:
        if ch.rel not in refs:
            refs.append(ch.rel)
    if "参考" not in text[-160:]:
        text = f"{text}\n参考：{'、'.join(refs[:4])}"
    return text[:2600]
