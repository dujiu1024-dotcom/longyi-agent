"""自造工具的独立执行入口：从 stdin 读 JSON 参数，异步调用 run(**kwargs)。

用独立子进程执行，工具出错或死循环不会拖垮 worker。
"""

import asyncio
import importlib.util
import json
import sys


def _load(path: str):
    spec = importlib.util.spec_from_file_location("dynamic_tool", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载工具文件")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def main() -> None:
    path = sys.argv[1]
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        payload = {}
    try:
        module = _load(path)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return
    run = getattr(module, "run", None)
    if run is None:
        print(json.dumps({"ok": False, "error": "缺少 async def run(**kwargs)"}, ensure_ascii=False))
        return
    try:
        result = await asyncio.wait_for(run(**payload), timeout=30)
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
