"""硅基拍档资料库的只读访问层。

安装位置：/opt/agent/vault/<版本目录>/（root:root，目录 755、文件 644）。
worker 的 systemd 单元带 ProtectSystem=strict，对 /opt 只有读权限；
本模块也只实现检索、列表、读取，不提供任何写入接口。
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

DEFAULT_VAULT = Path("/opt/agent/vault")
SKIP_DIRS = {".obsidian", ".agents", "工具", "__pycache__"}
TEXT_SUFFIXES = {".md", ".txt", ".json"}
MAX_FILE_BYTES = 400_000
MAX_CHUNK_CHARS = 1400

_HEADING_RE = re.compile(r"^#{1,4}\s+(.+?)\s*$")
_LATIN_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_lock = threading.Lock()
_chunks: list["Chunk"] | None = None


def _resolve_root() -> Path:
    raw = os.getenv("AGENT_PARTNER_VAULT", "").strip()
    base = Path(raw) if raw else DEFAULT_VAULT
    try:
        if (base / "个人配置层").is_dir():
            return base
        if base.is_dir():
            cands = [p for p in base.iterdir()
                     if p.is_dir() and (p / "个人配置层").is_dir()]
            if len(cands) == 1:
                return cands[0]
    except OSError:
        pass
    return base


VAULT_ROOT = _resolve_root()


@dataclass(frozen=True)
class Chunk:
    rel: str
    heading: str
    text: str


def ready() -> bool:
    return (VAULT_ROOT / "个人配置层").is_dir()


def _iter_docs():
    root = VAULT_ROOT
    if not ready():
        return
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.name.startswith("."):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name != "LICENSE":
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        yield path, rel.as_posix()


def _segments(body: str):
    heading = ""
    buf: list[str] = []
    size = 0
    for line in body.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            if buf:
                yield heading, "\n".join(buf).strip()
            heading = m.group(1).strip()
            buf = [line]
            size = len(line)
            continue
        buf.append(line)
        size += len(line) + 1
        if size >= MAX_CHUNK_CHARS:
            yield heading, "\n".join(buf).strip()
            buf = []
            size = 0
    if buf:
        yield heading, "\n".join(buf).strip()


def _load(force: bool = False) -> list["Chunk"]:
    global _chunks
    with _lock:
        if _chunks is not None and not force:
            return _chunks
        chunks: list[Chunk] = []
        for path, rel in _iter_docs():
            try:
                body = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for heading, text in _segments(body):
                if len(text) < 20:
                    continue
                chunks.append(Chunk(rel=rel, heading=heading, text=text))
        _chunks = chunks
        return chunks


def reload() -> int:
    return len(_load(force=True))


def doc_count() -> int:
    return sum(1 for _ in _iter_docs())


def list_docs() -> list[str]:
    return [rel for _, rel in _iter_docs()]


def _tokens(query: str) -> list[str]:
    q = (query or "").strip().lower()
    toks: list[str] = []
    seen: set[str] = set()
    for word in _LATIN_RE.findall(q):
        if word not in seen:
            seen.add(word)
            toks.append(word)
    for run in _CJK_RE.findall(q):
        grams = [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
        for gram in grams:
            if gram not in seen:
                seen.add(gram)
                toks.append(gram)
    return toks[:40]


def search(query: str, limit: int = 5) -> list["Chunk"]:
    q = (query or "").strip()
    if not q:
        return []
    toks = _tokens(q)
    if not toks:
        return []
    exact = re.sub(r"\s+", "", q.lower())
    scored: list[tuple[float, Chunk]] = []
    for ch in _load():
        text_l = ch.text.lower()
        head_l = ch.heading.lower()
        score = 0.0
        for tok in toks:
            cnt = text_l.count(tok)
            if cnt:
                score += min(cnt, 5) * (3 if tok in head_l else 1)
        if len(exact) >= 4 and exact in re.sub(r"\s+", "", text_l):
            score += 12
        if score > 0:
            scored.append((score, ch))
    scored.sort(key=lambda item: item[0], reverse=True)
    out: list[Chunk] = []
    seen: set[tuple[str, str]] = set()
    cap = max(1, min(int(limit or 5), 10))
    for _, ch in scored:
        key = (ch.rel, ch.heading)
        if key in seen:
            continue
        seen.add(key)
        out.append(ch)
        if len(out) >= cap:
            break
    return out


def read_doc(rel: str, limit: int = 2400) -> dict:
    raw = (rel or "").strip().replace("\\", "/").lstrip("/")
    if not raw or ".." in raw.split("/"):
        return {"error": "路径不合法"}
    root = VAULT_ROOT.resolve()
    try:
        path = (root / raw).resolve()
        path.relative_to(root)
    except (OSError, ValueError):
        return {"error": "路径越界"}
    if not path.is_file():
        return {"error": f"未找到 {raw}"}
    if path.suffix.lower() not in TEXT_SUFFIXES and path.name != "LICENSE":
        return {"error": "只允许读取文本资料"}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"error": f"读取失败：{exc}"}
    limit = max(500, min(int(limit or 2400), 6000))
    return {"rel": raw, "chars": len(text), "truncated": len(text) > limit,
            "content": text[:limit]}
