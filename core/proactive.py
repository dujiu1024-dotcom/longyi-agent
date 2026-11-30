"""主动性控制：心跳、事件触发、打扰预算、静默时段。

所有主动推送都走 notify()：先判断静默时段与预算，再决定发不发；
被压下的消息记入 pending，静默结束后合并补发，避免刷屏。
"""

import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from core import db

TZ = ZoneInfo("Asia/Shanghai")
QUIET_START = int(os.getenv("AGENT_QUIET_START", "23"))
QUIET_END = int(os.getenv("AGENT_QUIET_END", "8"))
BUDGET_HOUR = int(os.getenv("AGENT_BUDGET_PER_HOUR", "3"))
BUDGET_DAY = int(os.getenv("AGENT_BUDGET_PER_DAY", "10"))
STATE_KEY = "proactive_state"
EVENTS_KEY = "proactive_events"
MAX_EVENTS = 50


def _now() -> datetime:
    return datetime.now(TZ)


def _state() -> dict:
    try:
        data = json.loads(db.get_kv(STATE_KEY, "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(state: dict) -> None:
    state["dedupe"] = dict(list((state.get("dedupe") or {}).items())[-50:])
    state["pending"] = (state.get("pending") or [])[-20:]
    db.set_kv(STATE_KEY, json.dumps(state, ensure_ascii=False))


def _log(event: dict) -> None:
    try:
        events = json.loads(db.get_kv(EVENTS_KEY, "[]") or "[]")
        if not isinstance(events, list):
            events = []
    except Exception:
        events = []
    events.append(event)
    db.set_kv(EVENTS_KEY, json.dumps(events[-MAX_EVENTS:], ensure_ascii=False))


def in_quiet(now: datetime | None = None) -> bool:
    """强制静默开关优先，其次按本地时间判断静默时段。"""
    if db.get_kv("proactive_force_quiet", "0") == "1":
        return True
    h = (now or _now()).hour
    if QUIET_START > QUIET_END:
        return h >= QUIET_START or h < QUIET_END
    return QUIET_START <= h < QUIET_END


def _roll_buckets(state: dict, now: datetime) -> None:
    hour_key, day_key = now.strftime("%Y-%m-%d %H"), now.strftime("%Y-%m-%d")
    if state.get("hour") != hour_key:
        state["hour"], state["hour_count"] = hour_key, 0
    if state.get("day") != day_key:
        state["day"], state["day_count"] = day_key, 0


def status() -> dict:
    now = _now()
    state = _state()
    _roll_buckets(state, now)
    events = []
    try:
        events = json.loads(db.get_kv(EVENTS_KEY, "[]") or "[]")
    except Exception:
        events = []
    return {
        "now": now.strftime("%Y-%m-%d %H:%M"),
        "quiet_hours": f"{QUIET_START}:00-{QUIET_END}:00",
        "in_quiet": in_quiet(now),
        "force_quiet": db.get_kv("proactive_force_quiet", "0") == "1",
        "budget": f"{state.get('hour_count', 0)}/{BUDGET_HOUR} 每小时，"
                  f"{state.get('day_count', 0)}/{BUDGET_DAY} 每天",
        "pending": len(state.get("pending") or []),
        "recent_events": (events or [])[-6:],
    }


async def notify(sender, chat_id: str, text: str, kind: str, priority: str = "normal",
                 dedupe_key: str | None = None, bypass_budget: bool = False) -> dict:
    """统一的主动推送入口；返回决策，便于验收「该找时找得到，不该找时不刷屏」。

    pending_flush 自身不再回填 pending，避免「补发消息又被压回队列」的递归膨胀。
    """
    now = _now()
    state = _state()
    _roll_buckets(state, now)
    day_key = now.strftime("%Y-%m-%d")
    dedupe = state.setdefault("dedupe", {})
    can_park = kind != "pending_flush"

    def _park(reason: str) -> None:
        if can_park:
            state.setdefault("pending", []).append(
                {"kind": kind, "text": text[:500], "at": now.strftime("%Y-%m-%d %H:%M")})

    def _record(decision: str, reason: str) -> dict:
        event = {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
                 "priority": priority, "decision": decision, "reason": reason,
                 "text": text[:120]}
        _log(event)
        _save(state)
        return {"decision": decision, "reason": reason, "kind": kind}

    if dedupe_key and dedupe.get(dedupe_key) == day_key:
        return _record("suppressed_duplicate", f"{dedupe_key} 今天已推送过")
    if in_quiet(now) and priority != "urgent":
        _park("quiet")
        return _record("suppressed_quiet", "静默时段，转为 pending")
    if not bypass_budget and int(state.get("hour_count") or 0) >= BUDGET_HOUR:
        _park("budget_hour")
        return _record("suppressed_budget_hour", f"本小时已推送 {BUDGET_HOUR} 次")
    if not bypass_budget and int(state.get("day_count") or 0) >= BUDGET_DAY:
        _park("budget_day")
        return _record("suppressed_budget_day", f"今天已推送 {BUDGET_DAY} 次")

    if sender is None or not chat_id:
        return _record("not_sent", "没有可用的飞书会话")
    try:
        await sender.send_text(chat_id, text)
    except Exception as exc:
        return _record("send_failed", f"{type(exc).__name__}: {str(exc)[:120]}")
    state["hour_count"] = int(state.get("hour_count") or 0) + 1
    state["day_count"] = int(state.get("day_count") or 0) + 1
    if dedupe_key:
        dedupe[dedupe_key] = day_key
    return _record("sent", "已推送")


async def flush_pending(sender, chat_id: str) -> dict:
    """静默结束或预算恢复后，把积压事件合并成一条补发。

    先清空队列再发送，发送失败才放回；补发本身不再受预算限制，
    也不再写回 pending（否则会自己压自己，越积越多）。
    """
    if in_quiet():
        return {"sent": 0, "reason": "仍在静默时段"}
    state = _state()
    pending = state.get("pending") or []
    if not pending:
        return {"sent": 0, "reason": "没有积压"}
    # 同一 kind + 同一文本只留一条，保持原顺序
    uniq, seen = [], set()
    for item in pending:
        sig = (item.get("kind"), item.get("text"))
        if sig in seen:
            continue
        seen.add(sig)
        uniq.append(item)
    lines = [f"静默时段积压 {len(uniq)} 条，合并补发："]
    lines += [f"- {item.get('at')} {item.get('kind')}：{item.get('text')}" for item in uniq[-8:]]
    state["pending"] = []
    _save(state)
    result = await notify(sender, chat_id, "\n".join(lines), "pending_flush",
                          priority="urgent", bypass_budget=True)
    if result.get("decision") not in ("sent", "not_sent"):
        # 没发出去就放回，避免丢消息
        state["pending"] = uniq
        _save(state)
    return {"sent": 1 if result.get("decision") == "sent" else 0, **result}


async def proactive_tick(sender, chat_id: str) -> dict:
    """心跳里的事件触发：积压补发、任务停滞、队列拥塞。"""
    out = {"flush": await flush_pending(sender, chat_id)}

    with db.connect() as conn:
        stalled = conn.execute(
            "SELECT id, goal FROM tasks WHERE status='RUNNING'"
            " AND updated_at < datetime('now', '-30 minute') LIMIT 3").fetchall()
        backlog = conn.execute(
            "SELECT COUNT(*) n, MIN(created_at) oldest FROM jobs WHERE status='queued'"
        ).fetchone()
    for row in stalled:
        await notify(sender, chat_id,
                     f"任务停滞超过 30 分钟：{str(row['goal'])[:60]}（{row['id'][:8]}）",
                     "task_stalled", priority="high", dedupe_key=f"stall:{row['id']}")
    if backlog and int(backlog["n"] or 0) >= 5:
        await notify(sender, chat_id,
                     f"队列积压 {backlog['n']} 个作业，最早排队于 {backlog['oldest']}",
                     "queue_backlog", priority="high",
                     dedupe_key=f"backlog:{_now().strftime('%Y-%m-%d %H')}")
    return out
