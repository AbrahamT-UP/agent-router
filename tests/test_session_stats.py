"""T35 验收：会话详细信息接口（长度、token、对话数量、工具明细、代码行数）。

用临时 AGENT_ROUTER_HOME 造数据，不碰真实库；集成用例用 fake_cli 真跑一次写文件任务。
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

from agent_router import db, executor, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")


class SessionStatsApiTest(unittest.TestCase):
    """会话详细信息接口：空会话、正常会话、无 usage、404、群聊与真实任务。"""

    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self._start_server()

    def tearDown(self):
        self._stop_server()
        deadline = time.monotonic() + 3
        while executor.active_task_ids() and time.monotonic() < deadline:
            time.sleep(0.05)
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        import gc

        gc.collect()
        self.tmp.cleanup()

    def _start_server(self):
        self.server = web.create_server("127.0.0.1", 0)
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

    def create_session(self, kind: str = "single", members=None) -> str:
        payload = {"kind": kind}
        if members is not None:
            payload["members"] = members
        status, data = self.api("POST", "/api/sessions", payload)
        self.assertEqual(status, 201, data)
        return data["session"]["id"]

    def test_empty_session_stats_zeros_or_null(self):
        sid = self.create_session()
        status, data = self.api("GET", f"/api/sessions/{sid}/stats")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["session_id"], sid)
        self.assertEqual(data["length"], {"messages": 0, "rounds": 0, "chars": 0})
        for key in ("input", "output", "cache", "total"):
            self.assertIsNone(data["tokens"][key])
        self.assertIsInstance(data["conversations"]["all_sessions"], int)
        self.assertEqual(data["tools"], [])
        self.assertEqual(data["total_calls"], 0)
        for key in ("added", "removed", "files"):
            self.assertIsNone(data["code"][key])

    def test_messages_task_steps_tokens_and_code_stats(self):
        sid = self.create_session()
        conn = db.connect()
        try:
            db.add_message(conn, sid, "user", "你好呀")
            db.add_message(conn, sid, "assistant", "好的")
            tid = db.create_task(conn, "读两个文件", session_id=sid, agent_id="ag_demo")
            db.update_task(
                conn,
                tid,
                status="done",
                tokens_in=1200,
                tokens_out=300,
                cached_tokens=50,
                meta={"usage_recorded": True},
                diff_json={
                    "kind": "git",
                    "files": [
                        {"path": "src/a.py", "added": 12, "deleted": 3, "diff": ""},
                        {"path": "src/b.py", "added": 8, "deleted": 1, "diff": ""},
                    ],
                },
            )
            db.add_step(conn, tid, "读文件", "src/a.py", tool="Read", status="done")
            db.add_step(conn, tid, "跑命令", "pytest -q", tool="Bash", status="error")
            db.add_step(conn, tid, "回复", "好的", kind="text", status="done")
        finally:
            conn.close()

        status, data = self.api("GET", f"/api/sessions/{sid}/stats")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["length"]["messages"], 2)
        self.assertEqual(data["length"]["rounds"], 1)
        self.assertEqual(data["length"]["chars"], len("你好呀") + len("好的"))
        self.assertEqual(data["tokens"]["input"], 1200)
        self.assertEqual(data["tokens"]["output"], 300)
        self.assertEqual(data["tokens"]["cache"], 50)
        self.assertEqual(data["tokens"]["total"], 1550)
        # 文字步骤不算工具调用；两个工具各一次，同次数按名字排序
        self.assertEqual(data["tools"], [{"name": "Bash", "count": 1}, {"name": "Read", "count": 1}])
        self.assertEqual(data["total_calls"], 2)
        self.assertEqual(data["code"], {"added": 20, "removed": 4, "files": 2})
        self.assertEqual(data["conversations"]["all_sessions"], 1)
        self.assertEqual(data["conversations"]["agent_sessions"], 1)

    def test_no_usage_returns_null_tokens_not_zero(self):
        sid = self.create_session()
        conn = db.connect()
        try:
            tid = db.create_task(conn, "纯文本任务", session_id=sid, agent_id="ag_plain")
            db.update_task(conn, tid, status="done", meta={"usage_recorded": False})
            db.add_step(conn, tid, "跑命令", "echo hi", tool="Bash", status="done")
        finally:
            conn.close()
        status, data = self.api("GET", f"/api/sessions/{sid}/stats")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["tools"], [{"name": "Bash", "count": 1}])
        self.assertEqual(data["total_calls"], 1)
        for key in ("input", "output", "cache", "total"):
            self.assertIsNone(data["tokens"][key])

    def test_missing_session_returns_404_chinese_error(self):
        status, data = self.api("GET", "/api/sessions/s_missing/stats")
        self.assertEqual(status, 404)
        self.assertIn("会话不存在", data.get("error", ""))

    def test_group_session_agent_sessions_null_and_totals(self):
        # 直接建群聊会话，不必先配置智能体；接口只读统计
        conn = db.connect()
        try:
            sid = db.create_session(conn, "群聊 · 2 人", kind="group", members=["ag_a", "ag_b"])
        finally:
            conn.close()
        conn = db.connect()
        try:
            db.add_message(conn, sid, "user", "@A 看看")
            db.add_message(conn, sid, "assistant", "A 回复")
            t1 = db.create_task(conn, "A", session_id=sid, agent_id="ag_a")
            db.update_task(
                conn, t1, status="done", tokens_in=10, tokens_out=2,
                meta={"usage_recorded": True},
            )
            db.add_step(conn, t1, "读文件", "a.py", tool="Read", status="done")
            t2 = db.create_task(conn, "B", session_id=sid, agent_id="ag_b")
            db.update_task(
                conn, t2, status="failed", tokens_in=7, tokens_out=1,
                cached_tokens=3, meta={"usage_recorded": True},
            )
            db.add_step(conn, t2, "读文件", "b.py", tool="Read", status="error")
        finally:
            conn.close()
        status, data = self.api("GET", f"/api/sessions/{sid}/stats")
        self.assertEqual(status, 200, data)
        self.assertIsNone(data["conversations"]["agent_sessions"])
        self.assertEqual(data["tokens"]["input"], 17)
        self.assertEqual(data["tokens"]["output"], 3)
        self.assertEqual(data["tokens"]["cache"], 3)
        self.assertEqual(data["tokens"]["total"], 23)
        self.assertEqual(data["tools"], [{"name": "Read", "count": 2}])
        self.assertEqual(data["total_calls"], 2)

    def test_real_write_task_records_full_step_io_and_code_lines(self):
        """真实跑一次 fake_cli 的「写文件」：步骤完整输入/输出和代码行数都能看到。"""
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        workdir = self.home / "project"
        workdir.mkdir()
        sid = self.create_session()
        tid = executor.start_task(
            self.home / "agent-router.db",
            "写文件 demo.py",
            cli=str(self.claude_py),
            mode="完全放开",
            session_id=sid,
            workdir=str(workdir),
            base_dir=str(workdir),
            agent_id="ag_demo",
        )
        deadline = time.monotonic() + 10
        task = None
        while time.monotonic() < deadline:
            conn = db.connect()
            try:
                task = db.get_task(conn, tid)
            finally:
                conn.close()
            if task and task["status"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        self.assertIsNotNone(task)
        self.assertEqual(task["status"], "done", task)

        conn = db.connect()
        try:
            steps = db.list_steps(conn, tid)
        finally:
            conn.close()
        write_step = next((s for s in steps if s["tool"] == "Write"), None)
        self.assertIsNotNone(write_step)
        self.assertIn("demo.py", write_step["input_text"])
        self.assertIn("demo.py", write_step["output_text"])

        status, data = self.api("GET", f"/api/sessions/{sid}/stats")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["tokens"]["input"], 10)
        self.assertEqual(data["tokens"]["output"], 5)
        self.assertEqual(data["tokens"]["cache"], 0)
        self.assertEqual(data["tools"], [{"name": "Write", "count": 1}])
        self.assertEqual(data["total_calls"], 1)
        self.assertEqual(data["code"]["files"], 1)
        self.assertGreaterEqual(data["code"]["added"], 1)
        self.assertEqual(data["code"]["removed"], 0)


if __name__ == "__main__":
    unittest.main()
