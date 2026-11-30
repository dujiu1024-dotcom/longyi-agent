"""Atlas 工具调用循环：原生 tool calling 决策 → 执行工具 → 写入 task_events。

长报告不走工具参数：write_report 只接收文件名，正文由模型以纯文本输出、
运行时原样落盘，因此不存在 JSON 字符串被截断的问题。
"""

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

from core import db, identity, llm
from tools.agent_tools import TOOL_FUNCS, TOOL_PARAMS, TOOL_SPECS, set_task_context

logger = logging.getLogger("agent.tool_agent")

MAX_STEPS = 20
MAX_SEARCH = 6
MAX_DISCOVER = 2
MAX_HANDSHAKE = 2
SEND_LIMIT = 3
# 全局输出上限：只保留一个，不再按工具动作步/成文分档
MAX_OUTPUT_TOKENS = int(os.getenv("AGENT_MAX_OUTPUT_TOKENS", "4096"))
STEP_TIMEOUT = {
    "web_search": 150, "fetch_page": 90, "http_post": 90, "jsonrpc_call": 90,
    "discover_agent_cards": 420,
    "a2a_handshake": 420, "probe_sites": 1200, "vendor_probe": 600,
    "explore_web": 420,
    "avatar_scan": 600,
    "tool_forge": 150, "tool_forge_rollback": 30, "tool_forge_list": 10,
    "mail_read": 60, "email_list": 45, "email_search": 60, "email_read": 45,
    "email_wait_code": 960,
    "write_report": 60, "finish_report": 30, "send_feishu": 90,
    "memory_search": 30, "memory_write": 60, "memory_write_many": 240,
    "read_artifact": 30, "site_profiles": 180, "remember_sites": 600,
    "github_repo": 60, "github_issues": 60, "github_code_search": 90,
    "github_search_repos": 60,
    "browse_page": 120, "browser_act": 180, "send_email": 90,
    "upload_file": 120, "submit_form": 90, "self_check": 240, "deep_explore": 240,
    "mastodon_post": 60,
}
MAX_HISTORY_CHARS = 7000
CHAT_MAX_STEPS = 10
CHAT_TOOLS = {"web_search", "fetch_page", "http_post", "jsonrpc_call",
              "memory_search", "memory_write",
              "memory_write_many", "read_artifact", "site_profiles", "remember_sites",
              "write_report", "finish_report", "tool_forge", "tool_forge_rollback",
              "tool_forge_list", "mail_read", "email_list", "email_search",
              "email_read", "email_wait_code",
              "browse_page", "browser_act", "send_email", "upload_file",
              "submit_form", "self_check", "deep_explore", "mastodon_post"}


def _tool_schemas(names: set[str] | None = None) -> list[dict]:
    """把工具表转成 OpenAI 兼容的 function 定义。"""
    out = []
    for name, spec in TOOL_SPECS.items():
        if names is not None and name not in names:
            continue
        props, required = TOOL_PARAMS.get(name, ({}, []))
        out.append({"type": "function", "function": {
            "name": name,
            "description": spec["desc"],
            "parameters": {"type": "object", "properties": props, "required": required},
        }})
    return out


def _assistant_tool_message(resp: dict) -> dict:
    """还原 assistant 的 tool_calls 消息，供下一轮 tool 角色引用。"""
    return {
        "role": "assistant",
        "content": resp.get("text") or "",
        "tool_calls": [{
            "id": c["id"], "type": "function",
            "function": {"name": c["name"], "arguments": c["raw_arguments"]},
        } for c in resp.get("tool_calls") or []],
    }


async def _execute_tool(task_id: str, step: int, tool: str, args: dict,
                        tokens_in: int = 0, tokens_out: int = 0) -> tuple[dict, str, str]:
    """执行工具、写时间线，返回 (result, status, compact)。"""
    t0 = time.time()
    try:
        result = await asyncio.wait_for(TOOL_FUNCS[tool](**args),
                                        timeout=STEP_TIMEOUT.get(tool, 120))
        status = "SUCCEEDED"
    except asyncio.TimeoutError:
        result = {"error": f"工具超时（>{STEP_TIMEOUT.get(tool, 120)}s）"}
        status = "TIMEOUT"
    except Exception as exc:
        result = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        status = "FAILED"
    # 失败自诊断：归类错误、标明能否重试、给出可执行的下一步，避免静默失败
    try:
        from tools.diagnose import classify, from_result

        diag = None
        if status != "SUCCEEDED":
            err = result.get("error") if isinstance(result, dict) else str(result)
            diag = classify(str(err or ""))
            if not isinstance(result, dict):
                result = {"error": str(err)[:300]}
        else:
            diag = from_result(result)
        if diag:
            result["diagnosis"] = diag
    except Exception:
        pass
    compact = _compact(tool, result)
    try:
        event_result = json.loads(compact)
    except Exception:
        event_result = {"preview": compact[:2000]}
    db.add_task_event(task_id, tool, status, args=args, result=event_result,
                      tokens_in=tokens_in, tokens_out=tokens_out)
    logger.info("工具调用 task=%s step=%s tool=%s status=%s %.1fs", task_id, step, tool, status,
                time.time() - t0)
    return result, status, compact


def _append_report(path: str, text: str) -> int:
    """把模型输出的纯文本原样追加到报告文件。

    第一段如果以「我先写报告」之类的过程说明开头，只保留从 Markdown 标题开始的部分，
    避免把模型的思考过程写进交付物。
    """
    p = Path(path)
    empty = (not p.exists()) or p.stat().st_size == 0
    if empty and text.strip() and not text.lstrip().startswith("#"):
        lines = text.splitlines()
        has_heading = any(line.lstrip().startswith("#") for line in lines)
        if has_heading:
            for i, line in enumerate(lines):
                if line.lstrip().startswith("#"):
                    text = "\n".join(lines[i:])
                    break
        else:
            # 没有 Markdown 标题时，至少去掉开头的「我先来写报告」这类过程说明
            hints = ("now i", "let me", "i have", "i'll", "here is", "here’s",
                     "我先", "现在", "接下来", "让我", "好的，", "i will")
            idx = 0
            while idx < len(lines):
                line = lines[idx].strip()
                low = line.lower()
                if line and not any(h in low for h in hints) \
                        and not line.endswith((":", "：")):
                    break
                idx += 1
            if idx < len(lines) and idx > 0:
                text = "\n".join(lines[idx:])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)
    return len(text)


META_PREFIXES = ("让我", "我来", "我先", "我如实", "不假装", "用户问的是", "用户问的",
                 "我读到", "我已读", "基于已读", "从记忆", "现在我来", "我理解是问",
                 "let me", "now i", "i have read", "i'll", "as an ai")


def _clean_reply(text: str) -> str:
    """去掉回复里的过程性独白（整行或整句），只保留给用户的结论。"""
    raw = (text or "").strip()
    kept = []
    for line in raw.splitlines():
        low = line.strip().lower()
        if any(low.startswith(m) or (m in low and len(line.strip()) < 80)
               for m in META_PREFIXES):
            continue
        kept.append(line)
    cleaned = "\n".join(kept).strip()
    parts = re.split(r"(?<=[。！？])", cleaned)
    kept2 = [p for p in parts
             if not (any(m in p.lower() for m in META_PREFIXES) and len(p) < 120)]
    return ("".join(kept2).strip() or raw)


def _compact(tool: str, result) -> str:
    if isinstance(result, dict):
        if tool == "read_artifact":
            # 工具自身已按 2400 字预算分段，这里只做 JSON 包装，不再二次截断内容
            return json.dumps(result, ensure_ascii=False)[:4200]
        if tool == "probe_sites":
            keep = {k: v for k, v in result.items() if k != "rows"}
            keep["top_hits"] = (result.get("top_hits") or [])[:12]
            return json.dumps(keep, ensure_ascii=False)[:2800]
        if tool == "avatar_scan":
            rows = [{"name": r.get("name"), "what": str(r.get("what") or "")[:90],
                     "category": r.get("category"), "url": r.get("url"),
                     "fetched_at": r.get("fetched_at"),
                     "weak": bool(r.get("weak_description"))}
                    for r in (result.get("rows") or [])[:18]]
            keep = {k: result.get(k) for k in
                    ("fetched_at", "queries", "candidates", "verified", "excluded",
                     "by_category", "zh_sources", "en_sources", "table_path",
                     "json_path", "note")}
            keep["rows"] = rows
            return json.dumps(keep, ensure_ascii=False)[:2800]
        if tool == "discover_agent_cards":
            cards = result.get("cards") or []
            slim = [{k: c.get(k) for k in ("name", "url", "protocol_version", "card_url")} for c in cards[:15]]
            return json.dumps({"valid": result.get("valid"), "total": result.get("total"),
                               "mcp_endpoints": result.get("mcp_endpoints"),
                               "source_stats": result.get("source_stats"),
                               "rejected_sample": result.get("rejected_sample"),
                               "cards": slim}, ensure_ascii=False)[:2800]
        if tool == "a2a_handshake":
            ok = [r for r in result.get("results", []) if r.get("ok")]
            bad = [r for r in result.get("results", []) if not r.get("ok")]
            return json.dumps({"discovered": result.get("discovered"),
                               "tested": result.get("tested"),
                               "card_valid": result.get("card_valid"),
                               "handshake_ok": result.get("handshake_ok"),
                               "cards_complete": result.get("cards_complete"),
                               "gated": result.get("gated"), "error": result.get("error"),
                               "failure_classes": result.get("failure_classes"),
                               "transcripts_path": result.get("transcripts_path"),
                               "ok": ok[:12],
                               "reasons": [r.get("reason") for r in bad][:8]},
                              ensure_ascii=False)[:2800]
        if tool == "explore_web":
            keep = {k: result.get(k) for k in
                    ("total_candidates", "new_candidates", "selected", "by_category",
                     "uncovered_categories", "marginal_gain", "explored_total",
                     "coverage_path", "note")}
            keep["sources"] = result.get("sources")
            keep["domains"] = (result.get("domains_with_category") or [])[:40]
            return json.dumps(keep, ensure_ascii=False)[:2800]
        if tool == "fetch_page":
            keep = dict(result)
            keep["text"] = (keep.get("text") or "")[:900]
            return json.dumps(keep, ensure_ascii=False)[:2200]
        if tool == "vendor_probe":
            rows = [{"vendor": v.get("vendor"), "summary": v.get("summary"),
                     "surfaces": [{"kind": s.get("kind"), "status": s.get("status"),
                                   "url": s.get("url")} for s in (v.get("surfaces") or [])][:4]}
                    for v in (result.get("details") or [])]
            return json.dumps({"vendors": result.get("vendors"),
                               "anonymous_accessible": result.get("anonymous_accessible"),
                               "auth_required": result.get("auth_required"),
                               "path": result.get("path"), "details": rows},
                              ensure_ascii=False)[:2800]
        if tool == "site_profiles":
            items = result.get("items") or []
            brief = [f"{i.get('domain')}|{(i.get('title') or '')[:40]}|"
                     f"{(i.get('description') or '')[:50]}|{'AI_ONLY' if i.get('ai_only') else ''}"
                     for i in items]
            return json.dumps({"requested": result.get("requested"), "brief": brief},
                              ensure_ascii=False)[:2800]
        if tool == "remember_sites":
            if result.get("error"):
                return json.dumps({"error": str(result["error"])[:300]}, ensure_ascii=False)
            return json.dumps({"ok": result.get("ok"), "requested": result.get("requested"),
                               "added": result.get("added"),
                               "skipped_existing": result.get("skipped_existing"),
                               "note": result.get("note"),
                               "ai_only_count": len(result.get("ai_only") or []),
                               "ai_only": (result.get("ai_only") or [])[:20]},
                              ensure_ascii=False)[:2800]
    return json.dumps(result, ensure_ascii=False)[:2800]


SYSTEM_PROMPT = f"""你是 {identity.name()}，{identity.tagline()}
行为准则：{identity.principles_text()}
你通过原生工具调用完成任务，过程要留痕，结论要能复核。

工作方式：
- 需要动作时直接调用工具，参数只放结构化字段。
- 得出最终结论时直接输出纯文本，不要 JSON、不要用代码块包裹。
- 写报告：先 write_report(name) 打开文件，然后直接用纯文本输出正文，运行时会原样落盘；正文不要放进任何工具参数。写完后调用 finish_report。
- 打开报告后，正文单独输出，不要和工具调用混在同一条消息里；需要调用工具时不要附带正文。
- 报告可以分多次输出，每次继续输出剩余正文即可；长度由内容决定，不要为了绕开限制而拆成机械的小段。
- 正文第一行必须是 Markdown 标题（# 开头）；不要输出「我先写报告」「Now let me…」之类的过程说明，也不要复述工具返回的原始 JSON。

硬性规则：
1. 必须基于工具返回的真实观测作答，不得编造数字、链接或项目。
2. 同一 URL/仓库/论文只计算一次；词典、翻译、字体、新闻资讯、百科类结果与「个人 AI 分身」无关，必须剔除。
3. 「URL 可访问」不等于「在做 AI 分身」，必须结合标题/描述判断其确属个人 AI 分身/个人自主 Agent 项目。
4. 定向样本（probe_sites）只能报告样本口径，禁止用置信区间外推全网总量。
5. web_search 最多 6 次；达到后必须改用 fetch_page 核验关键来源，不得继续搜索。
6. 报告写完后用 send_feishu 推送不超过 800 字摘要；send_feishu 整个任务最多 3 次。
7. 每轮只做一件推进任务的事，禁止重复相同参数的调用。
8. send_feishu 是正式报告摘要，可以用最简列表，但不要 emoji、不要装饰性分隔线、不要花哨小标题。
9. 工具返回已包含摘要与路径；报告/CSV/JSON 不要整篇读，用 read_artifact 的 query/section 定位字段或条目，按 start_line 翻页，同一文件最多 3 次。
10. 缺合适工具时，用 tool_forge 写一个最小实现（async def run(**kwargs) 返回 dict）并给 test_args 自测；通过后直接用，失败会自动回滚，不要声称已经可用。
11. 直接给结论，禁止输出「让我…」「用户问的是…」「我已读到…」「我如实汇报现状，不假装成功」这类过程性独白；没拿到信息时只写一句限制。
12. 需要 POST/JSON-RPC 时用 http_post / jsonrpc_call（支持 A2A message/send、tasks/get、MCP）；GET 返回 405 不代表端点不可用。
13. 需要用户拍板时，用 send_feishu 推一条以「等你决定」开头的消息：一句话说明要定什么，给 2–3 个选项和各自影响；普通汇报不要写这四个字。"""


async def run_task(task_id: str, title: str, goal: str, task_no: str = "") -> dict:
    started = time.time()
    set_task_context(task_id, task_no)
    history: list[str] = []
    sends = 0
    searches = 0
    discovers = 0
    handshakes = 0
    artifacts: list[str] = []
    total_in = total_out = 0
    final_text = ""
    final_parts: list[str] = []
    last_tool = ""
    last_status = ""
    read_counts: dict[str, int] = {}
    start_step = 1
    report_path = ""
    report_chars = 0

    # 断点续跑：重启/回收后从上次落库的步骤继续，而不是从第 1 步重来
    ckpt_key = f"task_ckpt:{task_id}"
    raw_ckpt = db.get_kv(ckpt_key, "")
    if raw_ckpt:
        try:
            ckpt = json.loads(raw_ckpt)
            history = list(ckpt.get("history") or [])[-40:]
            sends = int(ckpt.get("sends") or 0)
            searches = int(ckpt.get("searches") or 0)
            artifacts = list(ckpt.get("artifacts") or [])
            total_in = int(ckpt.get("total_in") or 0)
            total_out = int(ckpt.get("total_out") or 0)
            report_path = str(ckpt.get("report_path") or "")
            report_chars = int(ckpt.get("report_chars") or 0)
            start_step = max(1, int(ckpt.get("next_step") or 1))
            logger.info("任务断点续跑 task=%s 从第 %s 步继续（已完成 %s 步）",
                        task_id, start_step, len(history))
        except Exception:
            logger.warning("任务断点解析失败，忽略并从第 1 步开始 task=%s", task_id)

    def _save_ckpt(next_step: int) -> None:
        try:
            db.set_kv(ckpt_key, json.dumps({
                "next_step": next_step, "history": history[-40:], "sends": sends,
                "searches": searches, "artifacts": artifacts,
                "report_path": report_path, "report_chars": report_chars,
                "total_in": total_in, "total_out": total_out,
            }, ensure_ascii=False)[:60000])
        except Exception:
            logger.warning("任务断点保存失败 task=%s", task_id, exc_info=True)

    db.update_task(task_id, status="RUNNING", plan_json=json.dumps({"title": title}, ensure_ascii=False))

    task_tools = _tool_schemas()
    allowed = {t["function"]["name"] for t in task_tools}
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    prompt = f"任务：{title}\n{goal}"
    if history:
        prompt += "\n\n先前已完成步骤（不要重复）：\n" + "\n".join(history[-12:])[:MAX_HISTORY_CHARS]
    prompt += f"\n\n从第 {start_step} 步继续。"
    messages.append({"role": "user", "content": prompt})
    quota_notified = searches >= MAX_SEARCH

    for step in range(start_step, MAX_STEPS + 1):
        remaining = MAX_STEPS - step + 1
        if searches >= MAX_SEARCH and not quota_notified:
            messages.append({"role": "user",
                             "content": "检索配额已用完：不要继续 web_search，改用 fetch_page、写报告或给结论。"})
            quota_notified = True
        try:
            resp = await llm.chat(messages, max_tokens=MAX_OUTPUT_TOKENS, temperature=0.0,
                                  require_thinking_off=True, tools=task_tools)
        except Exception as exc:
            db.add_task_event(task_id, "llm.decide", "FAILED", args={"step": step},
                              result={"error": str(exc)[:300]})
            db.update_task(task_id, status="FAILED",
                           plan_json=json.dumps({"error": str(exc)[:300]}, ensure_ascii=False))
            return {"ok": False, "error": str(exc)[:300], "steps": step - 1,
                    "failed_step": step, "last_tool": last_tool, "last_status": last_status}

        total_in += resp["tokens_in"]
        total_out += resp["tokens_out"]
        calls = resp.get("tool_calls") or []
        text = str(resp.get("text") or "")
        finish = str(resp.get("finish_reason") or "")

        if not calls:
            if not text:
                messages.append({"role": "user", "content": "请继续。"})
                continue
            if report_path:
                # 报告正文：纯文本原样落盘，不经过任何 JSON 参数
                _append_report(report_path, text)
                report_chars += len(text)
                if report_path not in artifacts:
                    artifacts.append(report_path)
                db.add_task_event(task_id, "report.write", "SUCCEEDED", args={"step": step},
                                  result={"chars": len(text), "total_chars": report_chars,
                                          "path": report_path})
                history.append(f"第{step}步：报告正文 {len(text)} 字（累计 {report_chars} 字）")
                messages.append({"role": "assistant", "content": text})
                if finish == "length":
                    messages.append({"role": "user", "content": "继续输出剩余正文。"})
                else:
                    messages.append({"role": "user", "content":
                                     f"已写入 {len(text)} 字（累计 {report_chars} 字）。"
                                     "如果报告还没写完就继续输出正文；写完了调用 finish_report。"})
                _save_ckpt(step + 1)
                continue
            if finish == "length":
                final_parts.append(text)
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": "继续，接着上面的内容写。"})
                _save_ckpt(step + 1)
                continue
            final_text = _clean_reply("".join(final_parts) + text)
            db.add_task_event(task_id, "agent.final", "SUCCEEDED", args={"step": step},
                              result={"final": final_text[:500]},
                              tokens_in=resp["tokens_in"], tokens_out=resp["tokens_out"])
            break

        messages.append(_assistant_tool_message(resp))
        # 报告模式下模型可能把正文和工具调用放在同一条消息里，正文不能丢
        if report_path and text.strip():
            _append_report(report_path, text)
            report_chars += len(text)
            if report_path not in artifacts:
                artifacts.append(report_path)
            db.add_task_event(task_id, "report.write", "SUCCEEDED", args={"step": step},
                              result={"chars": len(text), "total_chars": report_chars,
                                      "path": report_path})
            history.append(f"第{step}步：报告正文 {len(text)} 字（累计 {report_chars} 字）")
        for call in calls:
            tool = str(call.get("name") or "")
            args = call.get("arguments") or {}
            call_id = str(call.get("id") or "")
            if tool not in allowed or not isinstance(args, dict):
                note = f"工具 {tool} 不可用，请从工具列表里选。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                history.append(f"第{step}步：{note}")
                continue
            if tool == "send_feishu" and sends >= SEND_LIMIT:
                note = "send_feishu 已达上限（3 次），请直接给结论。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                history.append(f"第{step}步：{note}")
                continue
            if tool == "web_search" and searches >= MAX_SEARCH:
                db.add_task_event(task_id, "agent.guard", "SKIPPED", args={"step": step},
                                  result={"reason": "检索配额已用完（MAX_SEARCH=%s）" % MAX_SEARCH})
                note = "检索配额已用完，web_search 被拒绝，请用 fetch_page 或写报告。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                history.append(f"第{step}步：{note}")
                continue
            if tool == "discover_agent_cards" and discovers >= MAX_DISCOVER:
                db.add_task_event(task_id, "agent.guard", "SKIPPED", args={"step": step},
                                  result={"reason": f"discover_agent_cards 已达上限 {MAX_DISCOVER}"})
                note = "discover_agent_cards 已到上限，请直接用已有卡片做握手并写报告。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                history.append(f"第{step}步：{note}")
                continue
            if tool == "a2a_handshake" and handshakes >= MAX_HANDSHAKE:
                db.add_task_event(task_id, "agent.guard", "SKIPPED", args={"step": step},
                                  result={"reason": f"a2a_handshake 已达上限 {MAX_HANDSHAKE}"})
                note = "a2a_handshake 已到上限，请用已拿到的结果写报告并留一步推送摘要。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                history.append(f"第{step}步：{note}")
                continue
            if tool == "read_artifact":
                fname = str(args.get("name") or "")
                if read_counts.get(fname, 0) >= 1:
                    db.add_task_event(task_id, "agent.guard", "SKIPPED", args={"step": step},
                                      result={"reason": f"{fname} 已读过，禁止重复读取"})
                    note = (f"read_artifact({fname}) 被拒绝，工具返回的摘要已足够，"
                            "请直接写报告或给结论。")
                    messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                    history.append(f"第{step}步：{note}")
                    continue
            if tool == "web_search":
                searches += 1
            elif tool == "discover_agent_cards":
                discovers += 1
            elif tool == "a2a_handshake":
                handshakes += 1

            result, status, compact = await _execute_tool(task_id, step, tool, args,
                                                          resp["tokens_in"], resp["tokens_out"])
            note_line = f"第{step}步：{tool} → {compact[:1400]}"
            if tool == "send_feishu" and status == "SUCCEEDED":
                sends += 1
            elif tool == "write_report":
                if status == "SUCCEEDED":
                    report_path = str(result.get("path") or "")
                    report_chars = int(result.get("bytes") or 0)
                    note_line = f"第{step}步：已打开报告 {report_path}（当前 {report_chars} 字）"
                else:
                    note_line = f"第{step}步：打开报告失败 {compact[:300]}"
            elif tool == "finish_report":
                if status == "SUCCEEDED" and report_path and report_chars <= 0:
                    compact = json.dumps(
                        {"ok": False, "note": "报告还是空的：请先用纯文本输出正文，再调用 finish_report"},
                        ensure_ascii=False)
                    note_line = f"第{step}步：finish_report 被拒绝（报告为空）"
                elif status == "SUCCEEDED" and report_path:
                    done_path, done_chars = report_path, report_chars
                    report_path = ""
                    if done_path not in artifacts:
                        artifacts.append(done_path)
                    compact = json.dumps({"ok": True, "path": done_path, "chars": done_chars},
                                         ensure_ascii=False)
                    note_line = f"第{step}步：报告完成 {done_path}（{done_chars} 字）"
                    db.add_task_event(task_id, "report.finish", "SUCCEEDED", args={"step": step},
                                      result={"path": done_path, "chars": done_chars})
                elif status == "SUCCEEDED":
                    compact = json.dumps({"ok": False, "note": "当前没有打开的报告文件"},
                                         ensure_ascii=False)
                    note_line = f"第{step}步：finish_report 被拒绝（没有打开的报告）"
            elif tool == "read_artifact" and status == "SUCCEEDED":
                fname = str(args.get("name") or "")
                read_counts[fname] = read_counts.get(fname, 0) + 1
            last_tool, last_status = tool, status
            history.append(note_line)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": compact})

        if remaining <= 4:
            messages.append({"role": "user", "content": f"还剩 {remaining - 1} 步，请尽快收口。"})
        _save_ckpt(step + 1)

    elapsed = round(time.time() - started, 1)
    artifacts = list(dict.fromkeys(a for a in artifacts if a))
    summary = {"title": title, "steps": len(history), "sends": sends,
               "artifacts": artifacts, "elapsed_seconds": elapsed,
               "final": final_text[:500]}
    if not final_text and not artifacts:
        error = f"达到最大步数（{MAX_STEPS}）仍未产出报告或最终结论"
        db.add_task_event(task_id, "agent.final", "FAILED", result={"error": error})
        db.update_task(task_id, status="FAILED", spent_tokens=total_in + total_out,
                       plan_json=json.dumps({"error": error, **summary}, ensure_ascii=False)[:6000])
        logger.warning("任务未完成 task=%s steps=%s", task_id, len(history))
        return {"ok": False, "error": error, "failed_step": MAX_STEPS,
                "last_tool": last_tool, "last_status": last_status, **summary}
    db.update_task(task_id, status="SUCCEEDED", spent_tokens=total_in + total_out,
                   plan_json=json.dumps(summary, ensure_ascii=False)[:6000])
    db.set_kv(ckpt_key, "")
    logger.info("任务结束 task=%s steps=%s sends=%s elapsed=%ss", task_id, len(history), sends, elapsed)
    return {"ok": True, **summary}


CHAT_SYSTEM = f"""{identity.chat_block()}

你是 {identity.name()}，用户的个人自主 Agent 分身，在飞书私聊里和用户说话。

最高优先级：
- 最新一条用户消息是唯一任务。只有它明确指代上一话题（「刚才那个」「上面那份」「他们」且紧接上一轮）时才延续；新问题一律按新话题处理，禁止把上一轮的 A2A/任务话题继续讲下去。
- 用户问分类或条目（如「内容/媒体的都是干啥的」）时，先判断数据在哪：实体分类查 avatar-landscape.md / p0-1，站点分类查 ai-friendly-sites.csv / .md；用 read_artifact(query=分类名) 或 memory_search 取字段，不要整篇读。

工作方式：
- 日常聊天直接输出纯文本，用自然口语、短句；不写标题、不用列表符号、不用加粗、不用 emoji、不用分隔线。只有用户明确要清单或对比时才用最简列表。
- 需要动作时直接调用工具，参数只放结构化字段。
- 写长报告：先 write_report(name) 打开文件，然后直接用纯文本输出正文，运行时会原样落盘；正文不要放进任何工具参数。写完调用 finish_report，再用一句话告诉用户文件路径。打开报告后正文单独输出，不要和工具调用混在同一条消息里，第一行用 Markdown 标题，不要写过程说明。
- 用户提到「刚才」「上面」「那份报告」「这个」，或问「他们都是做什么的」这类条目问题：先用 memory_search 或 read_artifact 的 section="证据表" / query=关键词 定位字段与条目，需要更多再按 start_line 翻页。不要整篇读取，也不要说「被截断」——工具会返回总行数、本次范围和下一段起点。
- 帮用户注册平台时用浏览器走真实流程，邮箱用 agent@eduplay.cloud；需要验证码就调 mail_read 读信箱。遇到图形验证码、手机号验证或人工审核，记下卡点并换下一个候选平台，不绕过、不硬闯。
- 直接给结论，禁止输出过程性独白，包括「让我…」「用户问的是…」「我已读到…」「基于已读到的信息…」「我如实汇报现状，不假装成功」这类句子；确实没拿到信息时只写一句「这条我没查到」，然后给能给的结论。
- 用户要求记住、写进知识库或记忆时，必须真正调用 memory_write / memory_write_many 落库，不能只回答“好的”。
- 用户纠正旧事实（“不是…是…”“改成…”）时，调用 memory_write 并带 replaces=旧说法关键词，旧记忆会被归档，不再被召回。
- 现有工具不够用时，用 tool_forge 自写一个最小工具并自测；自测失败会自动回滚，不要假装成功。
- 把网站写入记忆时：直接调用 remember_sites 并传 artifact 参数（例如 artifact="ai-friendly-sites.csv"），工具会解析全部域名并分批写入；返回 added=0 或 skipped_existing 表示这些站点已在记忆里，不要重复调用。只在不知道文件名时才 read_artifact 看一眼目录，禁止反复读取同一文件。
- 不编造事实、数字与链接；没有依据就直说。
- 工具返回 error/failed/timeout 时必须如实告诉用户失败原因，禁止改口说“已完成/已确认”；没读到文件内容就不要声称文件存在、完整或给出数量。
- 用户指令指代不明（“那个东西”“帮我搞一下”等）且最近对话没有明确对象时，直接反问澄清，不要凭上一轮意图猜着执行。
- 最多 {CHAT_MAX_STEPS} 步，能回答就直接说。
"""


async def run_chat(task_id: str, message: str, history: list[dict] | None = None,
                   memory_context: str = "") -> dict:
    """对话模式：带历史与记忆注入，可调工具（记忆写入/检索、读产物、写报告、联网）。"""
    started = time.time()
    set_task_context(task_id)
    trace: list[str] = []
    reads = 0
    total_in = total_out = 0
    final_text = ""
    final_parts: list[str] = []
    report_path = ""
    report_chars = 0
    db.update_task(task_id, status="RUNNING",
                   plan_json=json.dumps({"mode": "chat"}, ensure_ascii=False))
    hist_lines = []
    for item in (history or [])[-10:]:
        role = "用户" if item.get("role") == "user" else (
            "工具记录" if item.get("role") == "tool" else "Atlas")
        hist_lines.append(f"{role}：{str(item.get('content') or '')[:300]}")
    hist_text = "\n".join(hist_lines)
    try:
        from pathlib import Path as _Path

        artifacts = sorted(p.name for p in _Path("/var/lib/agent/artifacts/agent").glob("*")
                           if p.is_file())[-12:]
    except Exception:
        artifacts = []

    messages: list[dict] = [
        {"role": "system", "content": CHAT_SYSTEM},
        {"role": "user", "content": (
            f"最近对话（按时间顺序）：\n{hist_text or '（无）'}\n\n"
            f"自动召回的记忆：\n{memory_context or '（无）'}\n\n"
            f"服务器已有产物文件：{'、'.join(artifacts) or '（无）'}\n\n"
            f"用户本次消息：{message}")},
    ]
    chat_tools = _tool_schemas(CHAT_TOOLS)
    allowed = {t["function"]["name"] for t in chat_tools}

    for step in range(1, CHAT_MAX_STEPS + 1):
        try:
            resp = await llm.chat(messages, max_tokens=MAX_OUTPUT_TOKENS, temperature=0.3,
                                  require_thinking_off=True, tools=chat_tools)
        except Exception as exc:
            db.add_task_event(task_id, "llm.chat", "FAILED", args={"step": step},
                              result={"error": str(exc)[:300]})
            db.update_task(task_id, status="FAILED",
                           plan_json=json.dumps({"error": str(exc)[:300]}, ensure_ascii=False))
            return {"ok": False, "error": str(exc)[:300], "steps": step - 1}

        total_in += resp["tokens_in"]
        total_out += resp["tokens_out"]
        calls = resp.get("tool_calls") or []
        text = str(resp.get("text") or "")
        finish = str(resp.get("finish_reason") or "")

        if not calls:
            if not text:
                messages.append({"role": "user", "content": "请继续。"})
                continue
            if report_path:
                _append_report(report_path, text)
                report_chars += len(text)
                db.add_task_event(task_id, "report.write", "SUCCEEDED", args={"step": step},
                                  result={"chars": len(text), "total_chars": report_chars,
                                          "path": report_path})
                trace.append(f"第{step}步：报告正文 {len(text)} 字（累计 {report_chars} 字）")
                messages.append({"role": "assistant", "content": text})
                if finish == "length":
                    messages.append({"role": "user", "content": "继续输出剩余正文。"})
                else:
                    messages.append({"role": "user", "content":
                                     f"已写入 {len(text)} 字（累计 {report_chars} 字）。"
                                     "如果还没写完就继续输出正文；写完了调用 finish_report。"})
                continue
            if finish == "length":
                final_parts.append(text)
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": "继续，接着上面的内容写。"})
                continue
            final_text = _clean_reply("".join(final_parts) + text)
            db.add_task_event(task_id, "agent.final", "SUCCEEDED", args={"step": step},
                              result={"final": final_text[:500]},
                              tokens_in=resp["tokens_in"], tokens_out=resp["tokens_out"])
            break

        messages.append(_assistant_tool_message(resp))
        # 报告模式下正文和工具调用可能同条返回，正文不能丢
        if report_path and text.strip():
            _append_report(report_path, text)
            report_chars += len(text)
            db.add_task_event(task_id, "report.write", "SUCCEEDED", args={"step": step},
                              result={"chars": len(text), "total_chars": report_chars,
                                      "path": report_path})
            trace.append(f"第{step}步：报告正文 {len(text)} 字（累计 {report_chars} 字）")
        for call in calls:
            tool = str(call.get("name") or "")
            args = call.get("arguments") or {}
            call_id = str(call.get("id") or "")
            if tool not in allowed or not isinstance(args, dict):
                note = f"工具 {tool} 不可用，请从工具列表里选。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                trace.append(f"第{step}步：{note}")
                continue
            if tool == "read_artifact" and reads >= 2:
                db.add_task_event(task_id, "agent.guard", "SKIPPED", args={"step": step},
                                  result={"reason": "对话中 read_artifact 超过 2 次"})
                note = "read_artifact 已被拒绝（同一轮重复读取）；请直接 remember_sites(artifact=...) 或给结论。"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": note})
                trace.append(f"第{step}步：{note}")
                continue

            result, status, compact = await _execute_tool(task_id, step, tool, args,
                                                          resp["tokens_in"], resp["tokens_out"])
            note_line = f"第{step}步：{tool} → {compact[:1400]}"
            if tool == "write_report":
                if status == "SUCCEEDED":
                    report_path = str(result.get("path") or "")
                    report_chars = int(result.get("bytes") or 0)
                    note_line = f"第{step}步：已打开报告 {report_path}（当前 {report_chars} 字）"
                else:
                    note_line = f"第{step}步：打开报告失败 {compact[:300]}"
            elif tool == "finish_report":
                if status == "SUCCEEDED" and report_path and report_chars <= 0:
                    compact = json.dumps(
                        {"ok": False, "note": "报告还是空的：请先用纯文本输出正文，再调用 finish_report"},
                        ensure_ascii=False)
                    note_line = f"第{step}步：finish_report 被拒绝（报告为空）"
                elif status == "SUCCEEDED" and report_path:
                    done_path, done_chars = report_path, report_chars
                    report_path = ""
                    compact = json.dumps({"ok": True, "path": done_path, "chars": done_chars},
                                         ensure_ascii=False)
                    note_line = f"第{step}步：报告完成 {done_path}（{done_chars} 字）"
                    db.add_task_event(task_id, "report.finish", "SUCCEEDED", args={"step": step},
                                      result={"path": done_path, "chars": done_chars})
                elif status == "SUCCEEDED":
                    compact = json.dumps({"ok": False, "note": "当前没有打开的报告文件"},
                                         ensure_ascii=False)
                    note_line = f"第{step}步：finish_report 被拒绝（没有打开的报告）"
            elif tool == "read_artifact" and status == "SUCCEEDED":
                reads += 1
            trace.append(note_line)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": compact})

    elapsed = round(time.time() - started, 1)
    summary = {"mode": "chat", "steps": len(trace), "elapsed_seconds": elapsed,
               "final": final_text[:500], "trace": [s[:200] for s in trace[-6:]]}
    if not final_text:
        error = "对话未产出回复（达到步数上限）"
        done = [s.split(" → ")[0] for s in trace[-4:]] or ["（没有完成任何步骤）"]
        reply = ("这轮我没处理完（步数用尽）。已经执行的步骤：\n" + "\n".join(done)
                 + "\n你可以让我继续，或把要求说得更具体一点。")
        db.update_task(task_id, status="FAILED", spent_tokens=total_in + total_out,
                       plan_json=json.dumps({"error": error, **summary}, ensure_ascii=False)[:6000])
        return {"ok": False, "error": error, "steps": len(trace),
                "reply": reply, "trace": summary["trace"]}
    db.update_task(task_id, status="SUCCEEDED", spent_tokens=total_in + total_out,
                   plan_json=json.dumps(summary, ensure_ascii=False)[:6000])
    return {"ok": True, "final": final_text, "steps": len(trace),
            "elapsed_seconds": elapsed, "trace": summary["trace"]}
