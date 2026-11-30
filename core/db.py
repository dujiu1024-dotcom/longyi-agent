"""SQLite(WAL) 状态库：任务、作业队列、事件幂等、KV。

约束（见设计 §7）：
- 只让 worker 写业务表，api 只投递 jobs；
- 每次操作使用短连接，避免跨线程共享连接；
- 路径由 AGENT_DB 环境变量指定，默认 /var/lib/agent/agent.db。
"""

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

DB_PATH = os.getenv("AGENT_DB", "/var/lib/agent/agent.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  requester TEXT,
  goal TEXT NOT NULL,
  status TEXT NOT NULL,
  risk TEXT,
  plan_json TEXT,
  parent_id TEXT,
  idem_key TEXT UNIQUE,
  budget_tokens INTEGER,
  spent_tokens INTEGER DEFAULT 0,
  deadline TEXT,
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT,
  seq INTEGER,
  tool TEXT,
  args_json TEXT,
  result_json TEXT,
  status TEXT,
  attempt INTEGER DEFAULT 0,
  tokens_in INTEGER,
  tokens_out INTEGER,
  started_at TEXT,
  ended_at TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT,
  payload_json TEXT,
  status TEXT DEFAULT 'queued',
  lease_until TEXT,
  attempts INTEGER DEFAULT 0,
  idem_key TEXT,
  last_error TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_idem ON jobs(idem_key);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, lease_until);

CREATE TABLE IF NOT EXISTS seen_events (
  event_id TEXT PRIMARY KEY,
  kind TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT,
  content TEXT NOT NULL,
  keywords TEXT,
  source TEXT,
  confidence REAL,
  importance REAL,
  content_hash TEXT UNIQUE,
  last_used TEXT,
  archived INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_memories_kind ON memories(kind, created_at);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  content, keywords, content='memories', content_rowid='id', tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content, keywords) VALUES (new.id, new.content, new.keywords);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, keywords) VALUES ('delete', old.id, old.content, old.keywords);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, keywords) VALUES ('delete', old.id, old.content, old.keywords);
  INSERT INTO memories_fts(rowid, content, keywords) VALUES (new.id, new.content, new.keywords);
END;

CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);

CREATE TABLE IF NOT EXISTS chat_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT,
  role TEXT,
  content TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_messages ON chat_messages(chat_id, id);

CREATE TABLE IF NOT EXISTS inbound_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ip TEXT,
  method TEXT,
  path TEXT,
  status INTEGER,
  ua TEXT,
  action TEXT,
  result TEXT,
  ms INTEGER,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS visitor_profiles (
  ip TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  updated_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dedupe_key TEXT UNIQUE,
  domain TEXT NOT NULL,
  name TEXT,
  description TEXT,
  capabilities TEXT,
  card_url TEXT,
  endpoint TEXT,
  auth TEXT,
  status TEXT,
  last_result TEXT,
  first_seen TEXT DEFAULT (datetime('now')),
  last_checked TEXT DEFAULT (datetime('now')),
  tags TEXT
);
CREATE INDEX IF NOT EXISTS idx_contacts_status ON contacts(status, first_seen);

CREATE TABLE IF NOT EXISTS sent_messages (
  idem_key TEXT PRIMARY KEY,
  task_id TEXT,
  kind TEXT,
  content_hash TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    path = Path(DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


# ---------- 队列 ----------

def enqueue_job(kind: str, payload: dict, idem_key: Optional[str] = None) -> bool:
    """投递作业；idem_key 重复时忽略。返回是否真正入队。"""
    with connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO jobs(kind, payload_json, idem_key) VALUES(?,?,?)",
            (kind, json.dumps(payload, ensure_ascii=False), idem_key),
        )
        return cur.rowcount > 0


MAX_JOB_ATTEMPTS = 3


def claim_job(lease_seconds: int = 600) -> Optional[dict]:
    lease = (datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # 超过重试上限的作业直接判失败，避免单条消息长期占用 worker
        conn.execute(
            "UPDATE jobs SET status='failed', last_error=COALESCE(last_error,'超过最大重试次数')"
            " WHERE status='queued' AND attempts >= ?", (MAX_JOB_ATTEMPTS,))
        row = conn.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute(
            "UPDATE jobs SET status='leased', lease_until=?, attempts=attempts+1 WHERE id=?",
            (lease, row["id"]),
        )
        conn.execute("COMMIT")
        return dict(row)


def finish_job(job_id: int, status: str, error: Optional[str] = None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status=?, last_error=? WHERE id=?", (status, error, job_id)
        )


def requeue_expired() -> int:
    """回收租约过期的作业（进程重启/任务中断后的断点恢复）；超过上限直接失败。"""
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status='failed', last_error=COALESCE(last_error,'租约过期且超过重试上限')"
            " WHERE status='leased' AND lease_until < ? AND attempts >= ?",
            (now(), MAX_JOB_ATTEMPTS),
        )
        cur = conn.execute(
            "UPDATE jobs SET status='queued' WHERE status='leased' AND lease_until < ?",
            (now(),),
        )
        return cur.rowcount


# ---------- 幂等 ----------

def mark_event_seen(event_id: str, kind: str = "feishu") -> bool:
    """首次见到返回 True，重复事件返回 False。"""
    if not event_id:
        return True
    with connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO seen_events(event_id, kind) VALUES(?,?)",
            (event_id, kind),
        )
        return cur.rowcount > 0


def content_hash(text: str) -> str:
    norm = " ".join((text or "").split())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def mark_push(key: str, task_id: str = "", kind: str = "", content: str = "",
              window_hours: int = 0) -> bool:
    """推送幂等：首次返回 True；重复返回 False 并记日志。

    两道闸：
    1) idem_key 永久唯一（同一任务、同一条推送只发一次）；
    2) window_hours > 0 时，同 kind + 同内容哈希在该时间窗内也只发一次，
       用于拦住「不同 task_id 重跑同一任务、文本完全一样」的重复推送。
    """
    if not key:
        return True
    h = content_hash(content)
    reason = ""
    with connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO sent_messages(idem_key, task_id, kind, content_hash)"
            " VALUES(?,?,?,?)", (key, task_id, kind, h))
        fresh = cur.rowcount > 0
        if fresh and window_hours > 0 and kind:
            dup = conn.execute(
                "SELECT idem_key FROM sent_messages WHERE kind=? AND content_hash=?"
                " AND idem_key<>? AND created_at >= datetime('now', ?)"
                " LIMIT 1",
                (kind, h, key, f"-{int(window_hours)} hours")).fetchone()
            if dup:
                conn.execute("DELETE FROM sent_messages WHERE idem_key=?", (key,))
                fresh = False
                reason = f"same_hash:{dup['idem_key']}"
    if not fresh:
        try:
            log = json.loads(get_kv("push_duplicates", "[]") or "[]")
            if not isinstance(log, list):
                log = []
            log.append({"at": now(), "key": key, "task_id": task_id, "kind": kind,
                        "reason": reason or "same_key"})
            set_kv("push_duplicates", json.dumps(log[-50:], ensure_ascii=False))
        except Exception:
            pass
    return fresh


def active_task_by_goal(goal: str) -> Optional[dict]:
    """同一目标的未完成任务（PENDING/RUNNING），用于阻止重复入队。"""
    if not goal:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT id, status, created_at FROM tasks WHERE goal=?"
            " AND status IN ('PENDING','RUNNING') ORDER BY created_at DESC LIMIT 1",
            (goal,)).fetchone()
    return dict(row) if row else None


def add_inbound(ip: str, method: str, path: str, status: int, ua: str = "",
                action: str = "", result: str = "", ms: int = 0) -> None:
    """登记一次外部访问（AgentCard 抓取、A2A 调用等）。"""
    try:
        with connect() as conn:
            conn.execute(
                "INSERT INTO inbound_requests(ip,method,path,status,ua,action,result,ms)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (ip or "", method or "", path or "", int(status or 0), (ua or "")[:180],
                 action or "", (result or "")[:200], int(ms or 0)))
    except Exception:
        pass


def recent_inbound(limit: int = 12) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id,ip,method,path,status,ua,action,result,ms,created_at"
            " FROM inbound_requests ORDER BY id DESC LIMIT ?", (limit,))]


def inbound_page(limit: int = 10, offset: int = 0, kind: str = "",
                 status: str = "") -> tuple[list[dict], int]:
    """按行为类型与结果筛选的来访记录，返回 (当页记录, 总数)。"""
    where: list[str] = []
    if kind == "card":
        where.append("path LIKE '%agent-card%'")
    elif kind == "a2a":
        where.append("path LIKE '/a2a/%'")
    elif kind == "data":
        where.append("path NOT LIKE '%agent-card%' AND path NOT LIKE '/a2a/%'")
    if status == "ok":
        where.append("status < 400")
    elif status == "fail":
        where.append("status >= 400")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with connect() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) n FROM inbound_requests{clause}").fetchone()["n"]
        rows = conn.execute(
            "SELECT id,ip,method,path,status,ua,action,result,ms,created_at"
            f" FROM inbound_requests{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset)).fetchall()
    return [dict(r) for r in rows], int(total)


def inbound_sources() -> list[dict]:
    """按 IP 聚合的来源清单，用于识别与回填。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT ip, COUNT(*) n, MAX(created_at) last_seen"
            " FROM inbound_requests WHERE ip != '' GROUP BY ip"
            " ORDER BY last_seen DESC").fetchall()
    return [dict(r) for r in rows]


def get_visitor_profiles(ips: list[str]) -> dict[str, dict]:
    if not ips:
        return {}
    marks = ",".join("?" for _ in ips)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT ip,data,updated_at FROM visitor_profiles WHERE ip IN ({marks})",
            tuple(ips)).fetchall()
    out: dict[str, dict] = {}
    for row in rows:
        try:
            data = json.loads(row["data"])
        except Exception:
            data = {}
        data["updated_at"] = row["updated_at"]
        out[row["ip"]] = data
    return out


def save_visitor_profile(ip: str, data: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO visitor_profiles(ip,data,updated_at) VALUES(?,?,datetime('now'))"
            " ON CONFLICT(ip) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (ip, json.dumps(data, ensure_ascii=False)))


def inbound_stats() -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) total, COUNT(DISTINCT ip) ips, MAX(created_at) latest"
            " FROM inbound_requests").fetchone()
    return dict(row) if row else {"total": 0, "ips": 0, "latest": ""}


# ---------- 任务 ----------

def create_task(source: str, requester: Optional[str], goal: str, risk: str = "A1",
                idem_key: Optional[str] = None) -> str:
    task_id = uuid.uuid4().hex
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tasks(id, source, requester, goal, status, risk, idem_key)"
            " VALUES(?,?,?,?,?,?,?)",
            (task_id, source, requester, goal, "PENDING", risk, idem_key),
        )
    return task_id


def update_task(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))


def add_task_event(task_id: str, tool: str, status: str, args: Any = None,
                   result: Any = None, tokens_in: Optional[int] = None,
                   tokens_out: Optional[int] = None) -> None:
    with connect() as conn:
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM task_events WHERE task_id=?", (task_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO task_events(task_id, seq, tool, args_json, result_json, status,"
            " tokens_in, tokens_out, started_at, ended_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                task_id, seq, tool,
                json.dumps(args, ensure_ascii=False) if args is not None else None,
                json.dumps(result, ensure_ascii=False) if result is not None else None,
                status, tokens_in, tokens_out, now(), now(),
            ),
        )


# ---------- KV ----------

def get_kv(k: str, default: Optional[str] = None) -> Optional[str]:
    with connect() as conn:
        row = conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default


def set_kv(k: str, v: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO kv(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (k, v),
        )


def add_chat_message(chat_id: str, role: str, content: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO chat_messages(chat_id, role, content) VALUES(?,?,?)",
            (chat_id, role, (content or "")[:4000]),
        )


def recent_chat(chat_id: str, limit: int = 12) -> list[dict]:
    """最近 N 条对话，按时间正序返回，供模型做上下文。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM chat_messages WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def counts() -> dict:
    with connect() as conn:
        queued = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0]
        leased = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='leased'").fetchone()[0]
        tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        running = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='RUNNING'").fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='PENDING'").fetchone()[0]
        memories = conn.execute("SELECT COUNT(*) FROM memories WHERE archived=0").fetchone()[0]
    return {"jobs_queued": queued, "jobs_leased": leased, "tasks": tasks,
            "tasks_running": running, "tasks_pending": pending, "memories": memories}


def active_memories(limit: int = 500) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, kind, content, created_at FROM memories"
            " WHERE archived = 0 ORDER BY id DESC LIMIT ?", (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def last_feishu_user() -> Optional[str]:
    """最近一次飞书消息的发送者 open_id（用于知识库授权）。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT requester FROM tasks WHERE source='feishu' AND requester IS NOT NULL"
            " ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    return row["requester"] if row else None
