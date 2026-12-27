"""T7 验收：任务执行器、stream-json 步骤翻译、停止/超时/重试、接口与持久化。

全部用 tests/fake_cli.py 当被调命令，不真调模型、不真起 claude。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod  # noqa: E402
from agent_router import db, executor, procs, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")


def wait_task(db_path: Path, task_id: str, timeout: float = 10.0) -> dict:
    """等任务到终态；返回任务字典。"""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        conn = db.connect(db_path)
        try:
            task = db.get_task(conn, task_id)
        finally:
            conn.close()
        if task:
            last = task
            if task["status"] not in ("queued", "running"):
                return task
        time.sleep(0.05)
    raise AssertionError(f"任务没有在 {timeout} 秒内结束：{last}")


class FakeCliMixin:
    """准备临时 AGENT_ROUTER_HOME、假 claude.py 和假纯文本 CLI。"""

    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        self.other_py = self.home / "other_cli.py"
        self.other_py.write_text(
            "print('第一行')\nprint('第二行')\n", encoding="utf-8"
        )

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        # Windows 上没被回收的 sqlite 连接会锁住 test.db，删目录就报「另一个程序正在使用此文件」
        import gc

        gc.collect()
        self.tmp.cleanup()


class ExecutorUnitTest(FakeCliMixin, unittest.TestCase):
    def test_build_command_modes_and_full_path(self):
        argv, stream = executor.build_command(str(self.claude_py), "看看代码", "只读")
        self.assertTrue(stream)
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[1], str(self.claude_py))
        self.assertIn("-p", argv)
        self.assertEqual(argv[argv.index("-p") + 1], "看看代码")
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertIn("--verbose", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        allowed = argv[argv.index("--allowedTools") + 1]
        self.assertIn("Read", allowed)
        self.assertNotIn("Write", allowed)
        self.assertNotIn("Edit", allowed)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "plan")

        argv_full, stream_full = executor.build_command(
            str(self.claude_py), "随便改", "完全放开"
        )
        self.assertTrue(stream_full)
        self.assertIn("--dangerously-skip-permissions", argv_full)
        self.assertNotIn("--permission-mode", argv_full)

        argv_plain, stream_plain = executor.build_command(str(self.other_py), "你好", "只读")
        self.assertFalse(stream_plain)
        self.assertNotIn("--output-format", argv_plain)
        self.assertEqual(argv_plain[-2:], ["-p", "你好"])

    def test_normalize_mode_and_missing_cli(self):
        self.assertEqual(executor.normalize_mode("只读"), "readonly")
        self.assertEqual(executor.normalize_mode("完全放开"), "full")
        self.assertEqual(executor.normalize_mode("readonly"), "readonly")
        self.assertEqual(executor.normalize_mode(None), "readonly")
        with self.assertRaises(ValueError):
            executor.normalize_mode("乱写")
        with self.assertRaises(executor.ExecutorError):
            executor.build_command("绝对不存在的命令行工具_xyz", "hi", "只读")

    def test_translate_all_tools_and_limits(self):
        cases = [
            ("Read", {"file_path": "a.py"}, "读文件", "a.py"),
            ("Write", {"file_path": "b.py"}, "改文件", "b.py"),
            ("Edit", {"file_path": "c.py"}, "改文件", "c.py"),
            ("MultiEdit", {"file_path": "d.py"}, "改文件", "d.py"),
            ("Bash", {"command": "ls -la"}, "跑命令", "ls -la"),
            ("Grep", {"pattern": "TODO", "path": "src"}, "搜内容", "TODO"),
            ("Glob", {"pattern": "*.py"}, "找文件", "*.py"),
            ("TodoWrite", {"todos": [{"content": "一"}, {"content": "二"}]}, "列计划", "共 2 项"),
            ("Task", {"description": "子任务描述"}, "子任务", "子任务描述"),
            ("WebFetch", {"url": "https://example.com"}, "抓网页", "https://example.com"),
            ("WebSearch", {"query": "天气"}, "搜索", "天气"),
            ("Mystery", {"path": "x.y"}, "调工具", "Mystery"),
        ]
        for name, data, expected_action, expected_detail in cases:
            with self.subTest(tool=name):
                action, detail = executor.translate_tool(name, data)
                self.assertEqual(action, expected_action)
                self.assertIn(expected_detail, detail)

        long_cmd = "x" * 200
        action, detail = executor.translate_tool("Bash", {"command": long_cmd})
        self.assertEqual(action, "跑命令")
        self.assertEqual(len(detail), 80)
        self.assertEqual(detail, long_cmd[:80])

    def test_stream_task_translates_steps_and_usage(self):
        tid = executor.start_task(
            self.db_path, "正常任务", cli=str(self.claude_py), mode="只读"
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done", task)
        self.assertEqual(task["exit_code"], 0)
        self.assertEqual(task["final_answer"], "任务完成啦：测试通过")
        self.assertEqual(task["tokens_in"], 1234)
        self.assertEqual(task["tokens_out"], 567)
        self.assertEqual(task["cached_tokens"], 99)
        self.assertAlmostEqual(task["cost_usd"], 0.0123, places=6)
        self.assertEqual(task["num_turns"], 4)
        self.assertEqual(task["duration_ms"], 2345)
        self.assertEqual(task["mode"], "readonly")

        conn = db.connect(self.db_path)
        try:
            steps = db.list_steps(conn, tid)
        finally:
            conn.close()
        actions = [s["action"] for s in steps]
        self.assertEqual(
            actions,
            [
                "思考",
                "读文件",
                "跑命令",
                "思考",
                "改文件",
                "搜内容",
                "找文件",
                "列计划",
                "子任务",
                "抓网页",
                "搜索",
                "调工具",
                "回复",
            ],
        )
        self.assertEqual(steps[1]["detail"], "src/config.py")
        self.assertEqual(steps[2]["detail"], ("pytest -q " + "x" * 120)[:80])
        self.assertEqual(len(steps[1]["summary"]), 200)
        self.assertEqual(steps[1]["summary"], "甲" * 200)
        self.assertEqual(steps[2]["summary"], "测试通过")
        self.assertTrue(all(s["status"] == "done" for s in steps))

    def test_failed_exit_code(self):
        tid = executor.start_task(
            self.db_path, "失败任务", cli=str(self.claude_py), mode="只读"
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["exit_code"], 3)
        self.assertIn("3", task["error"])
        conn = db.connect(self.db_path)
        try:
            steps = db.list_steps(conn, tid)
        finally:
            conn.close()
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["action"], "跑命令")
        self.assertEqual(steps[0]["status"], "error")

    def test_timeout_terminates_process(self):
        started = time.monotonic()
        tid = executor.start_task(
            self.db_path,
            "慢任务",
            cli=str(self.claude_py),
            mode="只读",
            timeout=0.4,
        )
        task = wait_task(self.db_path, tid, timeout=8)
        elapsed = time.monotonic() - started
        self.assertEqual(task["status"], "timeout")
        self.assertIn("超时", task["error"])
        self.assertLess(elapsed, 5)
        deadline = time.monotonic() + 6
        while executor.get_handle(tid) is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNone(executor.get_handle(tid))
        conn = db.connect(self.db_path)
        try:
            steps = db.list_steps(conn, tid)
        finally:
            conn.close()
        self.assertTrue(steps)
        self.assertEqual(steps[0]["action"], "读文件")
        self.assertEqual(steps[0]["status"], "error")

    def test_stop_terminates_process_group(self):
        tid = executor.start_task(
            self.db_path, "慢任务", cli=str(self.claude_py), mode="只读"
        )
        # 等子进程真正起来并产出一个步骤
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            conn = db.connect(self.db_path)
            try:
                task = db.get_task(conn, tid)
                steps = db.list_steps(conn, tid)
            finally:
                conn.close()
            if task and task["status"] == "running" and steps:
                break
            time.sleep(0.05)
        self.assertTrue(executor.get_handle(tid) is not None)
        started = time.monotonic()
        stopped = executor.stop_task(tid, db_path=self.db_path)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(stopped["status"], "cancelled")
        self.assertIn("停止", stopped["error"])
        self.assertIsNone(executor.get_handle(tid))
        conn = db.connect(self.db_path)
        try:
            steps = db.list_steps(conn, tid)
        finally:
            conn.close()
        self.assertEqual(steps[0]["status"], "stopped")

    def test_plain_text_cli_fallback(self):
        tid = executor.start_task(
            self.db_path, "随便聊聊", cli=str(self.other_py), mode="只读"
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done")
        self.assertEqual(task["final_answer"], "第一行\n第二行")
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.list_steps(conn, tid), [])
        finally:
            conn.close()

    def test_retry_creates_new_task_with_same_prompt(self):
        first = executor.start_task(
            self.db_path, "正常任务", cli=str(self.claude_py), mode="只读"
        )
        old = wait_task(self.db_path, first)
        self.assertEqual(old["status"], "done")
        new_id = executor.retry_task(self.db_path, first)
        self.assertIsNotNone(new_id)
        self.assertNotEqual(new_id, first)
        new_task = wait_task(self.db_path, new_id)
        self.assertEqual(new_task["status"], "done")
        self.assertEqual(new_task["prompt"], old["prompt"])
        self.assertEqual(new_task["cli"], old["cli"])
        self.assertEqual(new_task["mode"], old["mode"])
        self.assertEqual(new_task["meta"].get("retry_of"), first)
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.get_task(conn, first)["status"], "done")
            self.assertTrue(db.list_steps(conn, new_id))
            self.assertEqual(len(db.list_tasks(conn)), 2)
        finally:
            conn.close()

    def test_old_task_survives_new_connection(self):
        tid = executor.start_task(
            self.db_path, "正常任务", cli=str(self.claude_py), mode="只读"
        )
        wait_task(self.db_path, tid)
        # 换一个新连接（模拟进程重开）仍能读到任务与步骤
        conn = db.connect(self.db_path)
        try:
            task = db.get_task(conn, tid)
            steps = db.list_steps(conn, tid)
            self.assertEqual(task["status"], "done")
            self.assertEqual(task["final_answer"], "任务完成啦：测试通过")
            self.assertGreaterEqual(len(steps), 10)
        finally:
            conn.close()


class ExecutorWebTest(FakeCliMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._start_server()

    def tearDown(self):
        self._stop_server()
        super().tearDown()

    def _start_server(self):
        self.server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def api(self, method: str, path: str, payload=None):
        url = f"http://{self.host}:{self.port}{path}"
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    body = {"raw": raw.decode("utf-8", "replace")}
                return exc.code, body
            finally:
                exc.close()

    def create_session(self) -> str:
        status, data = self.api("POST", "/api/sessions", {})
        self.assertEqual(status, 201, data)
        return data["session"]["id"]

    def wait_api_task(self, tid: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            status, data = self.api("GET", f"/api/tasks/{tid}")
            self.assertEqual(status, 200, data)
            last = data
            if data["task"]["status"] not in ("queued", "running"):
                return data
            time.sleep(0.08)
        raise AssertionError(f"接口轮询超时：{last}")

    def test_post_message_runs_task_and_writes_reply(self):
        sid = self.create_session()
        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "正常任务", "cli": str(self.claude_py), "mode": "只读"},
        )
        self.assertEqual(status, 201, data)
        tid = data["task"]["id"]
        self.assertTrue(tid.startswith("t_"))
        self.assertEqual(data["task"]["mode"], "readonly")

        detail = self.wait_api_task(tid)
        task = detail["task"]
        steps = detail["steps"]
        self.assertEqual(task["status"], "done")
        self.assertEqual(task["status_label"], "完成")
        self.assertEqual(task["final_answer"], "任务完成啦：测试通过")
        self.assertEqual([s["action"] for s in steps][:3], ["思考", "读文件", "跑命令"])

        # 任务状态先落库、答复随后回填，读消息时给几秒余量等它填好
        deadline = time.monotonic() + 6
        while True:
            status, data = self.api("GET", f"/api/sessions/{sid}/messages")
            self.assertEqual(status, 200)
            roles = [m["role"] for m in data["messages"]]
            self.assertEqual(roles, ["user", "assistant"])
            assistant = data["messages"][1]
            if assistant["content"] == "任务完成啦：测试通过" or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        self.assertEqual(assistant["content"], "任务完成啦：测试通过")
        self.assertEqual(assistant["tokens_in"], 1234)
        self.assertEqual(assistant["tokens_out"], 567)
        self.assertEqual(assistant["meta"].get("task_id"), tid)
        self.assertFalse(assistant["meta"].get("pending"))

        status, data = self.api("GET", f"/api/sessions/{sid}/tasks")
        self.assertEqual(status, 200)
        self.assertEqual([t["id"] for t in data["tasks"]], [tid])

        # 不认识的权限模式要被拒绝
        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "x", "cli": str(self.claude_py), "mode": "乱写"},
        )
        self.assertEqual(status, 400, data)

    def test_stop_and_retry_endpoints(self):
        sid = self.create_session()
        # 停止慢任务
        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "慢任务", "cli": str(self.claude_py), "mode": "只读"},
        )
        self.assertEqual(status, 201, data)
        slow_id = data["task"]["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status, data = self.api("GET", f"/api/tasks/{slow_id}")
            if data.get("steps"):
                break
            time.sleep(0.05)
        status, data = self.api("POST", f"/api/tasks/{slow_id}/stop", {})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["status"], "cancelled")
        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertTrue(any(m["role"] == "assistant" and "停止" in m["content"] for m in data["messages"]))

        # 正常任务完成后重试：新任务 id，最终答复再写一条 assistant 消息
        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "正常任务", "cli": str(self.claude_py), "mode": "完整放开"},
        )
        self.assertEqual(status, 400)  # 故意写错，确保模式校验严格
        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "正常任务", "cli": str(self.claude_py), "mode": "完全放开"},
        )
        self.assertEqual(status, 201, data)
        old_id = data["task"]["id"]
        self.assertEqual(data["task"]["mode"], "full")
        self.wait_api_task(old_id)

        status, data = self.api("POST", f"/api/tasks/{old_id}/retry", {})
        self.assertEqual(status, 201, data)
        new_id = data["task"]["id"]
        self.assertNotEqual(new_id, old_id)
        new_detail = self.wait_api_task(new_id)
        self.assertEqual(new_detail["task"]["status"], "done")
        self.assertEqual(new_detail["task"]["meta"].get("retry_of"), old_id)

        status, data = self.api("GET", f"/api/sessions/{sid}/tasks")
        ids = [t["id"] for t in data["tasks"]]
        self.assertIn(old_id, ids)
        self.assertIn(new_id, ids)
        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        assistant_texts = [m["content"] for m in data["messages"] if m["role"] == "assistant"]
        self.assertGreaterEqual(assistant_texts.count("任务完成啦：测试通过"), 2)

    def test_restart_keeps_old_task_and_steps(self):
        sid = self.create_session()
        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "正常任务", "cli": str(self.claude_py), "mode": "只读"},
        )
        self.assertEqual(status, 201, data)
        tid = data["task"]["id"]
        self.wait_api_task(tid)

        self._stop_server()
        self._start_server()

        status, data = self.api("GET", f"/api/tasks/{tid}")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["status"], "done")
        self.assertTrue(data["steps"])
        self.assertEqual(data["steps"][1]["action"], "读文件")

        status, data = self.api("GET", f"/api/tasks/t_missing")
        self.assertEqual(status, 404)
        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(data["messages"][1]["content"], "任务完成啦：测试通过")

    def test_timeout_via_config(self):
        sid = self.create_session()
        cfg = cfgmod.load_config()
        old_timeout = cfg["tasks"]["timeout_seconds"]
        cfg["tasks"]["timeout_seconds"] = 0.4
        cfgmod.save_config(cfg)
        try:
            status, data = self.api(
                "POST",
                f"/api/sessions/{sid}/messages",
                {"content": "慢任务", "cli": str(self.claude_py), "mode": "只读"},
            )
            self.assertEqual(status, 201, data)
            tid = data["task"]["id"]
            detail = self.wait_api_task(tid, timeout=8)
            self.assertEqual(detail["task"]["status"], "timeout")
            self.assertIn("超时", detail["task"]["error"])
            status, data = self.api("GET", f"/api/sessions/{sid}/messages")
            deadline = time.monotonic() + 6
            while not any("超时" in m["content"] for m in data["messages"]) and time.monotonic() < deadline:
                time.sleep(0.1)
                status, data = self.api("GET", f"/api/sessions/{sid}/messages")
            self.assertTrue(any("超时" in m["content"] for m in data["messages"]))
        finally:
            cfg = cfgmod.load_config()
            cfg["tasks"]["timeout_seconds"] = old_timeout
            cfgmod.save_config(cfg)


if __name__ == "__main__":
    unittest.main()
