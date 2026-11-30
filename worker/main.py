"""agent-worker：从 jobs 表取作业 → 调 Agent Core → 回飞书。

单进程 asyncio 循环，无并发写压力；/pause、/stop 通过 kv 表即时生效。
"""

import asyncio
import json
import logging
import os
import signal
import time

from core import db, identity, memory_view, proactive, tool_agent
from core.agent import Agent
from core.feishu import FeishuSender
from exploration import idle as explorer
from memory import store as memory_store
from p0 import goals
from tools import forge

logging.basicConfig(
    level=os.getenv("AGENT_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("agent.worker")

HEARTBEAT_INTERVAL = 30.0
_agent_lock: "asyncio.Lock | None" = None
_chat_lock: "asyncio.Lock | None" = None
_active_tasks: set = set()
_rss_peak_mb = 0


def _rss_mb() -> int:
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0
HELP_TEXT = ("可用指令：/about /status /proactive /pause /resume /stop /memory <关键词> /kb <关键词|sync> "
             "/browse <url> /task <1|2|3|all> /拍档 <问题|列表|文件 相对路径>")


def _paused() -> bool:
    return db.get_kv("paused", "0") == "1"


def _local_time() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%m月%d日 %H:%M")


def _link_text(raw: str) -> str:
    """把飞书长连接状态的 JSON 转成人话。"""
    try:
        state = json.loads(raw or "{}").get("state") or "unknown"
    except Exception:
        state = "unknown"
    return {"connected": "正常", "connecting": "连接中", "disabled": "未启用"}.get(state, state)


def _unwrap_command(text: str) -> str:
    """去掉消息整体被反引号/引号包裹的情况，例如 `"/task all"`。"""
    t = (text or "").strip()
    if len(t) >= 3 and t[0] in "`'\"“「" and t[-1] in "`'\"”」":
        inner = t[1:-1].strip()
        if inner.startswith("/"):
            return inner
    return t


def _enqueue_tasks(arg: str) -> tuple[list[str], list[str]]:
    """由 /task 指令入队 agent_task 作业。

    同一目标已有 PENDING/RUNNING 任务时不再重复入队，避免同一任务被反复重跑、
    把同一份结果重复推到飞书。返回 (已入队, 已跳过)。
    """
    keys = goals.ORDER if arg == "all" else [arg]
    queued, skipped = [], []
    for key in keys:
        goal = goals.TITLES[key]
        active = db.active_task_by_goal(goal)
        if active:
            logger.info("worker 调度：任务%s 已在执行（task=%s status=%s），跳过重复入队",
                        key, active.get("id"), active.get("status"))
            skipped.append(key)
            continue
        task_id = db.create_task("feishu", "worker", goal, risk="A1")
        db.enqueue_job("agent_task", {"task_no": key, "task_id": task_id})
        logger.info("worker 调度：任务%s 入队 task=%s", key, task_id)
        queued.append(key)
    return queued, skipped


def _spawn(coro) -> None:
    """登记后台作业，供 drain（优雅停机）等待收尾。"""
    task = asyncio.create_task(coro)
    _active_tasks.add(task)
    task.add_done_callback(_active_tasks.discard)


async def _notify_failure(sender: FeishuSender, key: str, result: dict) -> None:
    chat_id = db.get_kv("last_p2p_chat_id")
    if not chat_id:
        return
    step = result.get("failed_step") or result.get("steps") or "未知"
    tool = result.get("last_tool") or "未知步骤"
    state = result.get("last_status") or ""
    reason = str(result.get("error") or "未知错误")[:300]
    text = (f"任务{key}失败了\n失败步骤：第{step}步 {tool} {state}\n原因：{reason}\n"
            f"重试方式：发送 /task {key}，会从断点继续，不会从第 1 步重来。")
    decision = await proactive.notify(sender, chat_id, text, "task_failure", priority="high",
                                      dedupe_key=f"task_fail:{key}:{result.get('failed_step')}")
    if decision.get("decision") == "sent":
        db.add_chat_message(chat_id, "assistant", text)


async def _run_agent_task(job: dict, payload: dict, sender: FeishuSender) -> None:
    key = payload.get("task_no")
    task_id = payload.get("task_id")
    lock = _agent_lock or asyncio.Lock()
    async with lock:
        logger.info("worker 调度：开始任务%s job=%s task=%s", key, job.get("id"), task_id)
        rss = _rss_mb()
        if rss > 650:
            deadline = time.monotonic() + 90
            while _rss_mb() > 650 and time.monotonic() < deadline:
                await asyncio.sleep(5)
            db.add_task_event(task_id, "agent.memory", "DEGRADED",
                              result={"rss_mb": _rss_mb(), "limit_mb": 650,
                                      "action": "内存接近上限，等待回落后再跑，降低并发"})
        chat_id = db.get_kv("last_p2p_chat_id")
        if chat_id:
            start_text = f"任务{key}开始：{goals.TITLES[key]}"
            start_key = f"task_start:{key}:{db.content_hash(start_text)}"
            if db.mark_push(start_key, task_id, "task_start", start_text, window_hours=24):
                try:
                    await sender.send_text(chat_id, start_text)
                except Exception:
                    logger.warning("任务开始通知发送失败", exc_info=True)
        try:
            result = await tool_agent.run_task(task_id, goals.TITLES[key], goals.GOALS[key],
                                               task_no=key)
            status = "done" if result.get("ok") else "failed"
            db.finish_job(job["id"], status, None if result.get("ok") else str(result.get("error"))[:400])
            logger.info("worker 调度：任务%s 结束 status=%s steps=%s", key, status, result.get("steps"))
            if status != "done":
                await _notify_failure(sender, key, result)
            if status == "done":
                final = str(result.get("final") or "").strip()
                if final:
                    try:
                        await asyncio.to_thread(
                            memory_store.add_memory,
                            f"{goals.TITLES[key]}：{final[:300]}",
                            "project", "task", 0.7, 0.7,
                        )
                    except Exception:
                        logger.warning("任务结论写入长期记忆失败", exc_info=True)
                try:
                    synced = await memory_view.a_sync()
                    logger.info("worker 调度：任务%s 记忆已镜像到飞书视图 新增=%s",
                                key, synced.get("added"))
                except Exception as exc:
                    logger.warning("记忆视图同步失败（不影响任务）", exc_info=True)
                    fail_chat = db.get_kv("last_p2p_chat_id")
                    if fail_chat:
                        await proactive.notify(
                            sender, fail_chat,
                            f"长期记忆同步失败：{type(exc).__name__}: {str(exc)[:200]}",
                            "kb_sync_failure", priority="high")
                chat_id = db.get_kv("last_p2p_chat_id")
                if chat_id:
                    paths = "、".join(result.get("artifacts") or [])
                    note = f"任务{key}完成"
                    if paths:
                        note += f"，详情：{paths}"
                    result_key = f"task_result:{key}:{db.content_hash(note)}"
                    if db.mark_push(result_key, task_id, "task_result", note, window_hours=24):
                        try:
                            await sender.send_text(chat_id, note)
                        except Exception:
                            logger.warning("任务结束通知发送失败", exc_info=True)
                    else:
                        logger.info("任务%s 结果通知重复，已跳过推送 task=%s", key, task_id)
                    db.add_chat_message(chat_id, "assistant", note)
        except Exception as exc:
            logger.exception("worker 调度：任务%s 执行异常", key)
            db.finish_job(job["id"], "failed", str(exc)[:400])
            db.update_task(task_id, status="FAILED",
                           plan_json=json.dumps({"error": str(exc)[:300]}, ensure_ascii=False))
            await _notify_failure(sender, key, {"error": str(exc)[:300]})


async def handle_command(text: str, payload: dict, sender: FeishuSender) -> None:
    parts = text.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    chat_id = payload.get("chat_id") or db.get_kv("last_p2p_chat_id")
    if cmd == "/about":
        reply = identity.intro_long()
    elif cmd == "/status":
        try:
            await sender.send_text(chat_id, "收到，我查一下。")
        except Exception:
            logger.warning("发送 /status 确认语失败（继续查询）", exc_info=True)
        counts = db.counts()
        reply = (
            f"运行状态：{'已暂停' if _paused() else '运行中'}\n"
            f"队列：{counts['jobs_queued']} 个排队，{counts['jobs_leased']} 个在执行\n"
            f"任务：累计 {counts['tasks']} 个，待执行 {counts.get('tasks_pending', 0)} 个，"
            f"正在跑 {counts['tasks_running']} 个\n"
            f"长期记忆：{counts['memories']} 条\n"
            f"飞书长连接：{_link_text(db.get_kv('feishu_link', '{}'))}\n"
            f"查询时间：{_local_time()}"
        )
    elif cmd == "/memory":
        if not arg:
            reply = "用法：/memory 关键词"
        else:
            items = memory_store.search(arg, limit=5)
            if items:
                lines = [f"命中 {len(items)} 条长期记忆："]
                lines += [f"- [{it['kind']}] {it['content']}" for it in items]
                reply = "\n".join(lines)
            else:
                reply = "没有命中长期记忆。"
    elif cmd == "/browse":
        if not arg.startswith("http"):
            reply = "用法：/browse https://example.com"
        else:
            reply = await _browse(arg)
    elif cmd == "/kb":
        reply = await _kb_command(arg)
    elif cmd in ("/拍档", "/partner"):
        # 只读资料库：独立 partner 模块，懒加载，失败不影响其它指令
        try:
            from partner import answer as partner_answer
            reply = await partner_answer(arg)
        except Exception as exc:
            logger.warning("拍档资料查询失败", exc_info=True)
            reply = f"拍档资料查询失败：{type(exc).__name__}: {str(exc)[:200]}"
    elif cmd == "/proactive":
        reply = await _proactive_command(arg, sender, chat_id)
    elif cmd == "/task":
        if arg not in ("1", "2", "3", "all"):
            reply = "用法：/task 1|2|3|all（1 分身生态盘点 / 2 A2A 握手 / 3 AI 友好站点）"
        else:
            queued, skipped = _enqueue_tasks(arg)
            if queued:
                reply = (f"已由 worker 入队任务 {'、'.join(queued)}，将按顺序自主执行；"
                         f"每一步工具调用都会记入任务时间线，完成后推送结果。")
            else:
                reply = "没有新任务入队。"
            if skipped:
                reply += f"任务 {'、'.join(skipped)} 已在执行或排队，未重复入队。"
    elif cmd in ("/pause", "/stop"):
        db.set_kv("paused", "1")
        reply = "已暂停接收新任务。发送 /resume 恢复。"
    elif cmd == "/resume":
        db.set_kv("paused", "0")
        reply = "已恢复接收任务。"
    else:
        reply = HELP_TEXT
    if chat_id:
        db.add_chat_message(chat_id, "user", text)
        db.add_chat_message(chat_id, "assistant", reply)
    await sender.send_text(chat_id, reply)


async def _proactive_command(arg: str, sender: FeishuSender, chat_id: str) -> str:
    """主动性自检：查看预算/静默状态，或模拟一次事件验证发不发。"""
    parts = (arg or "").split()
    sub = parts[0].lower() if parts else "status"
    if sub in ("", "status"):
        return json.dumps(proactive.status(), ensure_ascii=False, indent=1)
    if sub == "test":
        decision = await proactive.notify(sender, chat_id,
                                          "这是一条主动性测试事件（/proactive test）。",
                                          "proactive_test")
        snapshot = json.dumps(proactive.status(), ensure_ascii=False)
        return f"测试事件：{decision['decision']}（{decision['reason']}）\n{snapshot}"
    if sub == "flush":
        result = await proactive.flush_pending(sender, chat_id)
        return f"补发结果：{json.dumps(result, ensure_ascii=False)}"
    if sub in ("quiet", "silent"):
        on = "off" not in arg
        db.set_kv("proactive_force_quiet", "1" if on else "0")
        return f"强制静默已{'开启' if on else '关闭'}。"
    if sub == "reset":
        db.set_kv("proactive_state", "{}")
        db.set_kv("proactive_events", "[]")
        return "主动性状态已重置。"
    return "用法：/proactive status | test | flush | quiet on|off | reset"


async def _kb_command(arg: str) -> str:
    """长期记忆的视图入口：检索走 SQLite FTS5 真源，sync 只重建飞书镜像。"""
    try:
        if arg in ("", "help", "status"):
            info = await memory_view.a_stats()
            sync = {}
            try:
                sync = json.loads(db.get_kv("mem_view_last_sync", "{}") or "{}")
            except Exception:
                sync = {}
            if sync.get("ok"):
                sync_line = (f"最近同步：{sync.get('at')}，新增 {sync.get('added', 0)}，"
                             f"移除 {sync.get('removed', 0)}")
            elif sync.get("error"):
                sync_line = f"最近同步失败：{sync.get('at')} {sync.get('error')}"
            else:
                sync_line = "最近同步：暂无记录"
            return (f"长期记忆 {info['memories']} 条，飞书视图 {info['view_records']} 条。\n"
                    f"{sync_line}\n{info['url']}\n"
                    "用法：/kb 关键词 检索长期记忆；/kb sync 重建视图；/memory 关键词 同义")
        if arg == "init":
            info = await memory_view.a_ensure()
            return f"长期记忆视图已就绪：\n{info['url']}"
        if arg == "sync":
            result = await memory_view.a_sync()
            info = await memory_view.a_stats()
            return (f"视图已与记忆真源对齐：新增 {result['added']}，移除 {result['removed']}；"
                    f"视图 {info['view_records']} 条 / 记忆 {info['memories']} 条。\n{info['url']}")
        if arg == "rebuild":
            result = await memory_view.a_rebuild()
            info = await memory_view.a_stats()
            return (f"视图已按真源重建：{result['view_records']} 条（记忆 {info['memories']} 条）。\n{info['url']}")
        items = await asyncio.to_thread(memory_store.search, arg, 5)
        if not items:
            return f"长期记忆中没有找到与「{arg}」相关的条目。"
        lines = [f"长期记忆命中 {len(items)} 条："]
        lines += [f"- [{it['kind']}] {it['content']}" for it in items]
        return "\n".join(lines)
    except Exception as exc:
        return f"长期记忆操作失败：{type(exc).__name__}: {str(exc)[:200]}"


async def _browse(url: str) -> str:
    try:
        from browser import session as browser

        result = await browser.render(url)
    except Exception as exc:
        return f"浏览器渲染失败：{type(exc).__name__}: {str(exc)[:200]}"
    if result.get("error"):
        return f"浏览器渲染失败：{result['error']}"
    text = (result.get("text") or "").strip()[:700]
    return (
        f"标题：{result['title'] or '(无)'}\n"
        f"地址：{result['final_url']}\n"
        f"耗时：{result.get('elapsed')}s｜HTML {result.get('html_len')} 字符\n\n"
        f"{text}\n\n截图：{result.get('screenshot') or '未生成'}"
    )


async def handle_feishu_message(payload: dict, sender: FeishuSender, agent: Agent) -> None:
    text = (payload.get("text") or "").strip()
    chat_id = payload.get("chat_id")
    message_id = payload.get("message_id")
    if not text or not chat_id or not message_id:
        return

    text = _unwrap_command(text)
    if text.startswith("/"):
        await handle_command(text, payload, sender)
        return

    task_id = db.create_task("feishu", payload.get("user_id"), text)
    logger.info("任务开始 task=%s text=%s", task_id, text[:100])
    history = db.recent_chat(chat_id, 10)
    memory_context = memory_store.context_for(text)
    if memory_context:
        logger.info("注入长期记忆 %s 条", memory_context.count("\n- "))
    db.add_chat_message(chat_id, "user", text)
    try:
        result = await tool_agent.run_chat(task_id, text, history=history,
                                           memory_context=memory_context)
    except Exception as exc:
        detail = str(exc)[:400]
        db.update_task(task_id, status="FAILED", plan_json=json.dumps({"error": detail}, ensure_ascii=False))
        db.add_task_event(task_id, "llm.chat", "FAILED", result={"error": detail})
        logger.exception("对话失败 task=%s", task_id)
        await sender.send_text(chat_id, f"这次没处理成功：{detail[:200]}")
        db.add_chat_message(chat_id, "assistant", f"（处理失败：{detail[:120]}）")
        return

    if not result.get("ok"):
        detail = str(result.get("error") or "未知错误")[:300]
        reply = str(result.get("reply") or f"这次没处理完：{detail[:200]}")
        logger.warning("对话未完成 task=%s err=%s", task_id, detail)
        await sender.send_text(chat_id, reply)
        db.add_chat_message(chat_id, "assistant", reply)
        return

    reply = result.get("final") or ""
    logger.info("对话完成 task=%s steps=%s", task_id, result.get("steps"))
    db.add_chat_message(chat_id, "assistant", reply)
    trace = result.get("trace") or []
    if trace:
        db.add_chat_message(chat_id, "tool",
                            "\n".join(str(t)[:160] for t in trace)[:1200])
    await sender.send_text(chat_id, reply)
    try:
        added = await asyncio.wait_for(memory_store.remember_task(text, reply), timeout=25)
        if added:
            logger.info("新增长期记忆 %s 条", added)
    except asyncio.TimeoutError:
        logger.warning("记忆写回超时（25s），已跳过，不影响回复")
    except Exception:
        logger.warning("记忆写回失败（不影响回复）", exc_info=True)


async def _run_chat_job(job: dict, payload: dict, sender: FeishuSender, agent: Agent) -> None:
    """对话在后台串行执行，指令类消息可以插队立即响应。"""
    lock = _chat_lock or asyncio.Lock()
    async with lock:
        try:
            await handle_feishu_message(payload, sender, agent)
            db.finish_job(job["id"], "done")
        except Exception as exc:
            logger.exception("对话作业失败 job=%s", job["id"])
            db.finish_job(job["id"], "failed", str(exc)[:400])


async def handle_a2a_message(payload: dict, agent: Agent) -> None:
    task_id = payload.get("task_id")
    goal = (payload.get("goal") or "").strip()
    if not task_id or not goal:
        return
    logger.info("A2A 任务开始 task=%s goal=%s", task_id, goal[:100])
    try:
        result = await agent.run(goal, memory_context=memory_store.context_for(goal))
    except Exception as exc:
        detail = str(exc)[:300]
        db.update_task(task_id, status="FAILED", plan_json=json.dumps({"error": detail}, ensure_ascii=False))
        db.add_task_event(task_id, "llm.chat", "FAILED", result={"error": detail})
        logger.exception("A2A 任务失败 task=%s", task_id)
        return
    spent = result.tokens_in + result.tokens_out
    db.update_task(task_id, status="SUCCEEDED", spent_tokens=spent,
                   plan_json=json.dumps({"model": result.model}, ensure_ascii=False))
    db.add_task_event(task_id, "llm.chat", "SUCCEEDED", args={"model": result.model},
                      result=result.text[:2000], tokens_in=result.tokens_in, tokens_out=result.tokens_out)
    logger.info("A2A 任务完成 task=%s tokens=%s", task_id, spent)


async def handle_job(job: dict, sender: FeishuSender, agent: Agent) -> bool:
    """返回 True 表示作业由后台任务自行收尾（不再由主循环标记完成）。"""
    payload = json.loads(job.get("payload_json") or "{}")
    kind = job.get("kind")
    if kind == "feishu_message":
        text = _unwrap_command(payload.get("text") or "")
        if text.startswith("/"):
            # 指令快进快出，不排在长对话后面
            await handle_command(text, payload, sender)
        else:
            _spawn(_run_chat_job(job, payload, sender, agent))
            return True
    elif kind == "a2a_message":
        await handle_a2a_message(payload, agent)
    elif kind == "agent_task":
        _spawn(_run_agent_task(job, payload, sender))
        return True
    else:
        logger.warning("未知作业类型：%s", kind)
    return False


async def _ensure_kb() -> None:
    """启动时确保长期记忆视图存在，并把记忆真源镜像进去。"""
    try:
        info = await memory_view.a_ensure()
        seeded = await asyncio.to_thread(identity.seed_memories)
        if seeded:
            logger.info("身份记忆已写入 %s 条", seeded)
        result = await memory_view.a_sync()
        logger.info("长期记忆视图就绪 url=%s 镜像新增=%s 移除=%s",
                    info.get("url"), result.get("added"), result.get("removed"))
    except Exception as exc:
        logger.warning("长期记忆视图初始化/镜像失败：%s: %s", type(exc).__name__, str(exc)[:200])


async def _maybe_consolidate() -> None:
    """每日一次记忆巩固（去重/归档冷记忆），失败不影响主循环。"""
    try:
        now = int(time.time())
        last = int(db.get_kv("memory_consolidated_at", "0") or 0)
        if now - last < 86400:
            return
        result = await asyncio.to_thread(memory_store.consolidate)
        db.set_kv("memory_consolidated_at", str(now))
        logger.info("记忆巩固完成：%s", result)
    except Exception:
        logger.warning("记忆巩固失败", exc_info=True)


async def main() -> None:
    global _agent_lock, _chat_lock, _rss_peak_mb
    _agent_lock = asyncio.Semaphore(2)  # 允许两个任务并行；再高会挤占模型与内存
    _chat_lock = asyncio.Lock()
    idle_state = {"last": 0.0, "busy": False}
    db.init_db()
    loaded = forge.load_dynamic_tools()
    if loaded:
        logger.info("已加载 %s 个自造工具", loaded)
    recovered = db.requeue_expired()
    if recovered:
        logger.info("回收过期租约作业 %s 个", recovered)

    sender = FeishuSender()
    agent = Agent()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    logger.info("agent-worker 启动（paused=%s）", _paused())
    await _maybe_consolidate()
    kb_task = asyncio.create_task(_ensure_kb())
    last_beat = 0.0
    last_tick = 0.0
    while not stop.is_set():
        try:
            if _paused():
                db.set_kv("worker_heartbeat", db.now())
                await asyncio.sleep(1.0)
                continue
            job = await asyncio.to_thread(db.claim_job)
            if job is None:
                now = time.monotonic()
                if now - last_beat >= HEARTBEAT_INTERVAL:
                    db.set_kv("worker_heartbeat", db.now())
                    rss = _rss_mb()
                    if rss > _rss_peak_mb:
                        _rss_peak_mb = rss
                        db.set_kv("worker_rss_peak_mb", str(rss))
                    db.set_kv("worker_rss_mb", str(rss))
                    last_beat = now
                if now - last_tick >= 60:
                    last_tick = now
                    chat_id = db.get_kv("last_p2p_chat_id") or ""
                    try:
                        await proactive.proactive_tick(sender, chat_id)
                    except Exception:
                        logger.warning("主动性心跳失败", exc_info=True)
                    try:
                        await explorer.scheduled_reports(sender, chat_id)
                    except Exception:
                        logger.warning("定时汇报失败", exc_info=True)
                    if now - idle_state["last"] >= 60 and not idle_state["busy"]:
                        idle_state["last"] = now
                        idle_state["busy"] = True

                        async def _run_idle() -> None:
                            try:
                                result = await explorer.idle_round(
                                    sender, db.get_kv("last_p2p_chat_id") or "")
                                logger.info("空闲巡视：%s", result)
                            except Exception:
                                logger.warning("空闲巡视失败", exc_info=True)
                            finally:
                                idle_state["busy"] = False

                        _spawn(_run_idle())
                await asyncio.sleep(0.5)
                continue
            try:
                handled = await handle_job(job, sender, agent)
                if not handled:
                    db.finish_job(job["id"], "done")
            except Exception as exc:
                logger.exception("作业执行失败 job=%s", job["id"])
                db.finish_job(job["id"], "failed", str(exc)[:500])
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("主循环异常，2 秒后继续")
            await asyncio.sleep(2.0)

    # drain：停止取新任务后，等待在跑作业收尾再退出，避免部署打断任务
    if _active_tasks:
        drain_seconds = float(os.getenv("AGENT_DRAIN_SECONDS", "300"))
        logger.info("开始 drain：等待 %s 个在跑作业收尾（上限 %ss）",
                    len(_active_tasks), int(drain_seconds))
        pending = set(_active_tasks)
        _, still = await asyncio.wait(pending, timeout=drain_seconds)
        if still:
            logger.warning("drain 超时，仍有 %s 个作业未收尾，下次启动按租约回收", len(still))
        else:
            logger.info("drain 完成：在跑作业已全部收尾")
    logger.info("agent-worker 退出")


if __name__ == "__main__":
    asyncio.run(main())
