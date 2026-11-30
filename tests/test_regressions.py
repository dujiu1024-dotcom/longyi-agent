"""回归用例：覆盖 2026-11-30 任务 2 失败暴露的问题。

运行：在 /opt/agent 下执行
    .venv/bin/python -m unittest discover -s tests -v
"""

import asyncio
import tempfile
import unittest
from pathlib import Path

import tools.agent_tools as at
import core.tool_agent as ta
from worker.main import _unwrap_command


class CommandRoutingTest(unittest.TestCase):
    def test_backticked_command_is_unwrapped(self):
        # 用户实际发送的是 `/task all`，曾因此落到 LLM 兜底
        self.assertEqual(_unwrap_command("`/task all`"), "/task all")
        self.assertEqual(_unwrap_command(" “/status” "), "/status")
        self.assertEqual(_unwrap_command("/task 1"), "/task 1")


class A2AHandshakeTest(unittest.TestCase):
    def test_fetcher_accepts_headers(self):
        # 曾因 Fetcher.get 不接受 headers 参数，握手每次都 TypeError
        import inspect

        from tools.http import Fetcher

        self.assertIn("headers", inspect.signature(Fetcher.get).parameters)

    def test_no_candidates_returns_structured_error(self):
        # P17：候选为空时曾返回全 null，模型只能猜域名
        original = at.discover_agent_cards

        async def _empty(scope="registry"):
            return {"cards": []}

        at.discover_agent_cards = _empty
        try:
            r = asyncio.run(at.a2a_handshake())
        finally:
            at.discover_agent_cards = original
        self.assertEqual(r["tested"], 0)
        self.assertEqual(r["success"], 0)
        self.assertIn("error", r)
        self.assertTrue(r["error"])

    def test_exception_is_reported_not_raised(self):
        # 曾因 except 分支引用未定义的 logger 再次抛 NameError，时间线全是 null
        original = at.discover_agent_cards

        async def _boom(scope="registry"):
            raise RuntimeError("registry down")

        at.discover_agent_cards = _boom
        try:
            r = asyncio.run(at.a2a_handshake())
        finally:
            at.discover_agent_cards = original
        self.assertEqual(r["tested"], 0)
        self.assertIn("registry down", r["error"])


class WriteReportTest(unittest.TestCase):
    def test_report_file_open_truncate_and_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = at.ARTIFACT_DIR
            at.ARTIFACT_DIR = Path(tmp)
            try:
                asyncio.run(at.write_report("r.md"))
                (Path(tmp) / "r.md").write_text("旧内容\n", encoding="utf-8")
                asyncio.run(at.write_report("r.md"))
                truncated = (Path(tmp) / "r.md").read_text(encoding="utf-8")
                (Path(tmp) / "r.md").write_text("已有\n", encoding="utf-8")
                kept = asyncio.run(at.write_report("r.md", append=True))
                text = (Path(tmp) / "r.md").read_text(encoding="utf-8")
            finally:
                at.ARTIFACT_DIR = original
        self.assertEqual(truncated, "")
        self.assertEqual(text, "已有\n")
        self.assertEqual(kept["bytes"], len("已有\n".encode("utf-8")))


class TokenBudgetTest(unittest.TestCase):
    def test_single_global_output_budget(self):
        # 只保留一个全局输出上限，不再有工具步/成文分档和分段规则
        self.assertGreaterEqual(ta.MAX_OUTPUT_TOKENS, 4000)
        self.assertFalse(hasattr(ta, "STEP_MAX_TOKENS"))
        self.assertFalse(hasattr(ta, "REPORT_SECTION_HINT"))

    def test_report_tools_are_exposed_without_content_arg(self):
        tools = {t["function"]["name"]: t["function"] for t in ta._tool_schemas()}
        self.assertIn("write_report", tools)
        self.assertIn("finish_report", tools)
        self.assertNotIn("write_artifact", tools)
        self.assertNotIn("content", tools["write_report"]["parameters"]["properties"])


class LongReportPlainTextTest(unittest.TestCase):
    """长报告走纯文本落盘：正文不经过 JSON 参数，也不因截断报错。"""

    def test_long_report_roundtrip(self):
        long_body = ("这是一段用于验证长报告落盘的中文正文。" * 1800) + "\n（第一段结束）\n"
        tail = "报告结尾：以上为全部内容。\n"
        calls = [
            {"text": "", "finish_reason": "tool_calls", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": [{"id": "c1", "name": "write_report",
                             "arguments": {"name": "long-report.md"},
                             "raw_arguments": '{"name": "long-report.md"}'}]},
            {"text": long_body, "finish_reason": "length", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": []},
            {"text": tail, "finish_reason": "stop", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": []},
            {"text": "", "finish_reason": "tool_calls", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": [{"id": "c2", "name": "finish_report",
                             "arguments": {}, "raw_arguments": "{}"}]},
            {"text": "报告已写完。", "finish_reason": "stop", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": []},
        ]

        async def _fake_chat(*_args, **_kwargs):
            return calls.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            original_dir = at.ARTIFACT_DIR
            original_chat = ta.llm.chat
            original_db = ta.db.DB_PATH
            at.ARTIFACT_DIR = Path(tmp)
            ta.llm.chat = _fake_chat
            ta.db.DB_PATH = Path(tmp) / "t.db"
            try:
                ta.db.init_db()
                tid = ta.db.create_task("test", "tester", "长报告回归")
                result = asyncio.run(ta.run_task(tid, "长报告回归", "写一份长报告"))
                text = (Path(tmp) / "long-report.md").read_text(encoding="utf-8")
            finally:
                at.ARTIFACT_DIR = original_dir
                ta.llm.chat = original_chat
                ta.db.DB_PATH = original_db

        self.assertTrue(result["ok"], result)
        self.assertEqual(text, long_body + tail)
        self.assertIn(str(Path("long-report.md")), result["artifacts"][0])
        self.assertEqual(result["final"], "报告已写完。")

    def test_body_and_tool_call_in_same_message(self):
        # 模型可能把正文和 finish_report 放在同一条消息里，正文不能丢
        body = "这是一段正文。\n"
        calls = [
            {"text": "", "finish_reason": "tool_calls", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": [{"id": "c1", "name": "write_report",
                             "arguments": {"name": "mixed.md"},
                             "raw_arguments": '{"name": "mixed.md"}'}]},
            {"text": body, "finish_reason": "tool_calls", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": [{"id": "c2", "name": "finish_report",
                             "arguments": {}, "raw_arguments": "{}"}]},
            {"text": "完成。", "finish_reason": "stop", "tokens_in": 1, "tokens_out": 1,
             "tool_calls": []},
        ]

        async def _fake_chat(*_args, **_kwargs):
            return calls.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            original_dir = at.ARTIFACT_DIR
            original_chat = ta.llm.chat
            original_db = ta.db.DB_PATH
            at.ARTIFACT_DIR = Path(tmp)
            ta.llm.chat = _fake_chat
            ta.db.DB_PATH = Path(tmp) / "t.db"
            try:
                ta.db.init_db()
                tid = ta.db.create_task("test", "tester", "正文与工具同条")
                result = asyncio.run(ta.run_task(tid, "正文与工具同条", "写正文"))
                text = (Path(tmp) / "mixed.md").read_text(encoding="utf-8")
            finally:
                at.ARTIFACT_DIR = original_dir
                ta.llm.chat = original_chat
                ta.db.DB_PATH = original_db

        self.assertTrue(result["ok"], result)
        self.assertEqual(text, body)


class TaskPendingTest(unittest.TestCase):
    def test_create_task_defaults_to_pending(self):
        # P15：入队不应直接是 RUNNING
        import tempfile as _tf

        import core.db as db

        with _tf.TemporaryDirectory() as tmp:
            original = db.DB_PATH
            db.DB_PATH = Path(tmp) / "t.db"
            try:
                db.init_db()
                tid = db.create_task("feishu", "tester", "回归用例任务")
                status = db.connect().execute(
                    "SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
            finally:
                db.DB_PATH = original
        self.assertEqual(status, "PENDING")


class GitHubNotConfiguredTest(unittest.TestCase):
    def test_missing_token_returns_error_not_exception(self):
        import os

        import tools.github as gh

        original = os.environ.pop("GITHUB_TOKEN", None)
        try:
            r = asyncio.run(gh.github_repo("openai/openai-python"))
        finally:
            if original is not None:
                os.environ["GITHUB_TOKEN"] = original
        self.assertFalse(r["ok"])
        self.assertIn("GITHUB_TOKEN", r["error"])


if __name__ == "__main__":
    unittest.main()
