"""Tool Forge：缺工具时自写、自测、注册；失败自动回滚。

生成的工具放在 tools/dynamic/，调用时用独立子进程执行，避免污染 worker。
注册表存 SQLite kv（forge_registry），worker 启动时自动加载。
"""

import ast
import asyncio
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from core import db

ROOT = Path(__file__).resolve().parent
# 代码在 /opt/agent（只读），自造工具必须写到可写状态目录
DYNAMIC_DIR = Path(os.getenv("AGENT_TOOL_DIR", "/var/lib/agent/tools"))
ARCHIVE_DIR = DYNAMIC_DIR / "archive"
RUNNER = ROOT / "dynamic_runner.py"
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,30}$")
FORBIDDEN_MODULES = {"os", "sys", "subprocess", "socket", "ctypes", "shutil", "pathlib",
                     "importlib", "builtins", "pickle", "multiprocessing", "pty"}
BANNED_CALLS = {"eval", "exec", "compile", "__import__", "open"}


def _registry() -> dict:
    try:
        data = json.loads(db.get_kv("forge_registry", "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_registry(registry: dict) -> None:
    db.set_kv("forge_registry", json.dumps(registry, ensure_ascii=False))


def _log(entry: dict) -> None:
    try:
        log = json.loads(db.get_kv("forge_log", "[]") or "[]")
        if not isinstance(log, list):
            log = []
    except Exception:
        log = []
    log.append(entry)
    db.set_kv("forge_log", json.dumps(log[-30:], ensure_ascii=False))


def _check_code(code: str) -> str:
    """静态检查：只允许纯计算类实现，禁止系统调用与动态执行。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"语法错误：{exc}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_MODULES:
                    return f"禁止导入模块 {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in FORBIDDEN_MODULES:
                return f"禁止导入模块 {node.module}"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BANNED_CALLS:
                return f"禁止调用 {node.func.id}"
    funcs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not any(f.name == "run" for f in funcs):
        return "必须定义 async def run(**kwargs)"
    return ""


async def _run_subprocess(path: Path, payload: dict, timeout: float = 60.0) -> dict:
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(RUNNER), str(path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, cwd=str(ROOT.parent))
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return {"ok": False, "error": f"工具执行超时（>{timeout}s）"}
    stdout = (out or b"").decode("utf-8", "replace").strip()
    stderr = (err or b"").decode("utf-8", "replace").strip()[-600:]
    try:
        data = json.loads(stdout)
    except Exception:
        data = {"ok": False, "error": f"子进程输出不是 JSON（exit={proc.returncode}）",
                "stdout": stdout[-600:], "stderr": stderr}
    if proc.returncode != 0 and data.get("ok"):
        data = {"ok": False, "error": f"子进程退出码 {proc.returncode}", "stderr": stderr}
    if stderr and not data.get("ok"):
        data.setdefault("stderr", stderr)
    return data


def _make_caller(name: str, path: Path):
    async def _call(**kwargs):
        return await _run_subprocess(path, kwargs)

    _call.__name__ = f"dynamic_{name}"
    return _call


def register_dynamic(name: str, path: Path, description: str, schema: dict | None = None) -> None:
    from tools import agent_tools as at

    schema = schema or {}
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    at.TOOL_FUNCS[name] = _make_caller(name, path)
    at.TOOL_SPECS[name] = {"args": props, "desc": f"[自造工具] {description}"}
    at.TOOL_PARAMS[name] = (props, required)


def load_dynamic_tools() -> int:
    """worker 启动时把已注册的自造工具加载回内存。"""
    registry = _registry()
    loaded = 0
    for name, meta in registry.items():
        path = Path(str(meta.get("path") or ""))
        if not path.is_file():
            continue
        try:
            register_dynamic(name, path, str(meta.get("description") or ""),
                             meta.get("schema") or {})
            loaded += 1
        except Exception:
            continue
    return loaded


async def forge_tool(name: str, description: str, code: str,
                     test_args: dict | None = None, expect_key: str = "",
                     schema: dict | None = None) -> dict:
    """写文件 → 子进程自测 → 通过才注册；失败立刻回滚（删除文件、不注册）。"""
    from tools import agent_tools as at

    name = str(name or "").strip().lower()
    if not NAME_RE.match(name):
        return {"ok": False, "error": "name 需为 3-31 位小写字母/数字/下划线，且以字母开头"}
    if name in at.TOOL_FUNCS:
        return {"ok": False, "error": f"工具 {name} 已存在，不能覆盖"}
    check = _check_code(code or "")
    if check:
        return {"ok": False, "error": check}

    DYNAMIC_DIR.mkdir(parents=True, exist_ok=True)
    path = DYNAMIC_DIR / f"{name}.py"
    path.write_text(code, encoding="utf-8")

    started = time.time()
    test_args = test_args if isinstance(test_args, dict) else {}
    probe = await _run_subprocess(path, test_args, timeout=40)
    elapsed = round(time.time() - started, 2)
    result = probe.get("result")
    passed = bool(probe.get("ok")) and isinstance(result, dict)
    if passed and expect_key and expect_key not in result:
        passed = False
        probe["error"] = f"测试结果缺少字段 {expect_key}"

    entry = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "name": name,
             "description": description[:120], "test_args": test_args,
             "passed": passed, "elapsed": elapsed,
             "error": "" if passed else str(probe.get("error") or probe.get("stderr") or "")[:300]}
    _log(entry)

    if not passed:
        # 自测失败：立即回滚，不留下半成品
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return {"ok": False, "rolled_back": True, "elapsed": elapsed,
                "error": probe.get("error") or probe.get("stderr") or "自测未通过",
                "stdout": probe.get("stdout", "")[:400]}

    registry = _registry()
    registry[name] = {"path": str(path), "description": description,
                      "schema": schema or {"properties": {}, "required": []},
                      "created_at": entry["at"]}
    _save_registry(registry)
    register_dynamic(name, path, description, schema)
    return {"ok": True, "name": name, "path": str(path), "elapsed": elapsed,
            "test_args": test_args, "test_result": result,
            "schema": schema or {"properties": {}, "required": []},
            "note": "已注册到当前 worker；下个任务即可直接调用"}


async def forge_rollback(name: str) -> dict:
    """回滚：从注册表移除、内存注销，文件移入 archive，不再可调用。"""
    from tools import agent_tools as at

    name = str(name or "").strip().lower()
    registry = _registry()
    meta = registry.pop(name, None)
    if not meta:
        return {"ok": False, "error": f"没有名为 {name} 的自造工具"}
    for mapping in (at.TOOL_FUNCS, at.TOOL_SPECS, at.TOOL_PARAMS):
        mapping.pop(name, None)
    src = Path(str(meta.get("path") or ""))
    archived = ""
    if src.is_file():
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        dst = ARCHIVE_DIR / f"{name}.{int(time.time())}.py"
        shutil.move(str(src), str(dst))
        archived = str(dst)
    _save_registry(registry)
    _log({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "name": name,
          "description": meta.get("description", ""), "rolled_back": True,
          "archived": archived})
    return {"ok": True, "name": name, "archived": archived,
            "note": "已回滚；文件归档，工具从当前 worker 注销"}


def forge_list() -> dict:
    registry = _registry()
    return {"count": len(registry),
            "tools": [{"name": k, "description": v.get("description"),
                       "created_at": v.get("created_at")} for k, v in registry.items()]}
