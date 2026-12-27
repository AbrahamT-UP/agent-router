"""T6 验收：会话与消息存储、JSON 接口、附件上传、安全限制、重启持久化。"""

from __future__ import annotations

import base64
import gc
import json
import os
import shlex
import sqlite3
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


class SessionsApiTest(unittest.TestCase):
    """每个测试用独立的临时 AGENT_ROUTER_HOME 和随机端口，绝不碰真实数据。"""

    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self._old_path = os.environ.get("PATH", "")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self._install_fake_claude()
        self._start_server()

    def _install_fake_claude(self):
        """T7 后发消息会真的起默认 claude，这里在临时 PATH 里放一个假 claude，避免真调模型。"""
        script = self.home / "fake_claude.py"
        script.write_text(
            "import json\n"
            "print(json.dumps({'type': 'result', 'is_error': False, 'result': '测试完成',"
            " 'total_cost_usd': 0, 'num_turns': 1, 'duration_ms': 5,"
            " 'usage': {'input_tokens': 1, 'output_tokens': 1}}, ensure_ascii=False), flush=True)\n",
            encoding="utf-8",
        )
        bin_dir = self.home / "bin"
        bin_dir.mkdir(exist_ok=True)
        if os.name == "nt":
            cmd = bin_dir / "claude.cmd"
            cmd.write_text(
                f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8"
            )
        else:
            wrapper = bin_dir / "claude"
            wrapper.write_text(
                f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} \"$@\"\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
        os.environ["PATH"] = str(bin_dir) + os.pathsep + self._old_path

    def tearDown(self):
        self._stop_server()
        # 等后台任务线程收尾，避免临时目录删掉后还在写库
        deadline = time.monotonic() + 3
        while executor.active_task_ids() and time.monotonic() < deadline:
            time.sleep(0.05)
        os.environ["PATH"] = self._old_path
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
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

    def api(self, method: str, path: str, payload=None, headers: dict | None = None):
        url = f"http://{self.host}:{self.port}{path}"
        data = None
        hdrs = dict(headers or {})
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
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

    def upload(self, sid: str, name: str, raw: bytes, data_url: bool = False):
        b64 = base64.b64encode(raw).decode("ascii")
        if data_url:
            b64 = "data:application/octet-stream;base64," + b64
        return self.api("POST", f"/api/sessions/{sid}/attachments", {"name": name, "data": b64})

    # ---- 会话增删改查 ----

    def test_create_list_rename_delete_session(self):
        status, data = self.api("POST", "/api/sessions", {})
        self.assertEqual(status, 201)
        session = data["session"]
        sid = session["id"]
        self.assertTrue(sid.startswith("s_"))
        self.assertEqual(session["title"], "")

        status, data = self.api("GET", "/api/sessions")
        self.assertEqual(status, 200)
        self.assertEqual([s["id"] for s in data["sessions"]], [sid])

        status, data = self.api("PATCH", f"/api/sessions/{sid}", {"title": "  改个名字  "})
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["title"], "改个名字")

        # 空标题不允许
        status, _data = self.api("PATCH", f"/api/sessions/{sid}", {"title": "   "})
        self.assertEqual(status, 400)
        # 不存在的会话 404
        status, _data = self.api("PATCH", "/api/sessions/s_missing", {"title": "x"})
        self.assertEqual(status, 404)

        # 另一个会话发一条消息后删除，消息必须一起删掉
        sid2 = self.create_session()
        status, _data = self.api("POST", f"/api/sessions/{sid2}/messages", {"content": "要删掉的消息"})
        self.assertEqual(status, 201)
        status, data = self.api("DELETE", f"/api/sessions/{sid2}")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        status, data = self.api("GET", "/api/sessions")
        self.assertNotIn(sid2, [s["id"] for s in data["sessions"]])
        status, _data = self.api("GET", f"/api/sessions/{sid2}/messages")
        self.assertEqual(status, 404)
        status, _data = self.api("DELETE", f"/api/sessions/{sid2}")
        self.assertEqual(status, 404)

        conn = db.connect()
        try:
            left = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id=?", (sid2,)
            ).fetchone()[0]
            sess_left = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE id=?", (sid2,)
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(left, 0)
        self.assertEqual(sess_left, 0)

    def test_auto_title_from_first_message_first_20_chars(self):
        sid = self.create_session()
        first = "这是一条很长的第一条消息，用来验证会话名会自动截取前二十个字。"
        self.assertGreater(len(first), 20)
        expected = first[:20]

        status, data = self.api("POST", f"/api/sessions/{sid}/messages", {"content": first})
        self.assertEqual(status, 201)
        self.assertEqual(data["session"]["title"], expected)

        # 第二条消息不覆盖自动起的名字
        status, data = self.api("POST", f"/api/sessions/{sid}/messages", {"content": "第二条"})
        self.assertEqual(status, 201)
        self.assertEqual(data["session"]["title"], expected)

        status, data = self.api("GET", "/api/sessions")
        self.assertEqual(data["sessions"][0]["title"], expected)
        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(data["session"]["title"], expected)

    # ---- 消息 ----

    def test_post_and_get_messages_with_placeholder_reply(self):
        sid = self.create_session()
        status, data = self.api("POST", f"/api/sessions/{sid}/messages", {"content": "你好，助手"})
        self.assertEqual(status, 201)
        msgs = data["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[0]["content"], "你好，助手")
        self.assertEqual(msgs[0]["attachments"], [])
        self.assertTrue(msgs[1]["content"])  # 占位回复非空

        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(status, 200)
        self.assertEqual([m["role"] for m in data["messages"]], ["user", "assistant"])
        self.assertEqual(data["messages"][0]["content"], "你好，助手")
        self.assertEqual(data["messages"][0]["id"], msgs[0]["id"])

        # 空内容被拒绝
        status, _data = self.api("POST", f"/api/sessions/{sid}/messages", {"content": "   "})
        self.assertEqual(status, 400)
        # 不存在的会话发消息 404
        status, _data = self.api("POST", "/api/sessions/s_missing/messages", {"content": "x"})
        self.assertEqual(status, 404)
        # 非法 JSON 400
        req = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/sessions/{sid}/messages",
            data=b"not-json",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

    # ---- 附件 ----

    def test_attachment_upload_and_message_reference(self):
        sid = self.create_session()
        content = "hello 附件内容".encode("utf-8")
        status, data = self.upload(sid, "测试 文件.txt", content, data_url=True)
        self.assertEqual(status, 201, data)
        att = data["attachment"]
        self.assertTrue(att["id"].startswith("a_"))
        self.assertEqual(att["name"], "测试 文件.txt")
        self.assertEqual(att["size"], len(content))

        att_dir = self.home / "attachments"
        files = list(att_dir.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].parent.resolve(), att_dir.resolve())
        self.assertTrue(files[0].name.startswith(att["id"]))
        self.assertEqual(files[0].read_bytes(), content)

        status, data = self.api(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "看附件", "attachments": [att]},
        )
        self.assertEqual(status, 201, data)
        user_msg = data["messages"][0]
        self.assertEqual(user_msg["attachments"][0]["name"], "测试 文件.txt")

        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(data["messages"][0]["attachments"][0]["name"], "测试 文件.txt")

        # 非法 base64 拒绝
        status, _data = self.api(
            "POST", f"/api/sessions/{sid}/attachments", {"name": "x.bin", "data": "!!!bad!!!"}
        )
        self.assertEqual(status, 400)
        # 不存在的会话上传 404
        status, _data = self.upload("s_missing", "x.txt", b"x")
        self.assertEqual(status, 404)

    def test_attachment_size_limit_and_request_body_limit(self):
        # 常量本身必须符合 20MB 要求
        self.assertEqual(web.ATTACHMENT_MAX_BYTES, 20 * 1024 * 1024)
        self.assertEqual(web.MAX_JSON_BODY, 1024 * 1024)
        self.assertEqual(self.server.max_attachment_bytes, 20 * 1024 * 1024)

        # 测试里把上限调小，走同一条校验逻辑，速度快
        self.server.max_attachment_bytes = 128
        sid = self.create_session()
        status, data = self.upload(sid, "ok.bin", b"a" * 128)
        self.assertEqual(status, 201, data)
        status, data = self.upload(sid, "big.bin", b"a" * 129)
        self.assertEqual(status, 413)
        self.assertIn("error", data)
        self.assertEqual(len(list((self.home / "attachments").iterdir())), 1)

        # 普通 JSON 请求体也有上限
        self.server.max_json_body = 64
        status, data = self.api(
            "POST", f"/api/sessions/{sid}/messages", {"content": "x" * 200}
        )
        self.assertEqual(status, 413)
        self.assertIn("error", data)

    def test_path_traversal_and_filename_cleaning(self):
        sid = self.create_session()
        for bad_name in ("../../evil.txt", "..\\..\\evil.txt", "/etc/passwd", "a/b.txt", "..", "."):
            with self.subTest(name=bad_name):
                status, data = self.upload(sid, bad_name, b"evil")
                self.assertEqual(status, 400, data)
                self.assertIn("error", data)

        att_dir = self.home / "attachments"
        self.assertFalse(att_dir.exists() and any(att_dir.iterdir()))
        self.assertFalse((self.home / "evil.txt").exists())
        self.assertFalse((self.home.parent / "evil.txt").exists())

        # 非法字符会被清洗成下划线，仍然落在 attachments 目录内
        status, data = self.upload(sid, "bad<name>?.txt", b"safe")
        self.assertEqual(status, 201, data)
        cleaned = data["attachment"]["name"]
        self.assertNotIn("<", cleaned)
        self.assertNotIn(">", cleaned)
        self.assertNotIn("?", cleaned)
        files = list(att_dir.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].parent.resolve(), att_dir.resolve())

    # ---- 重启持久化 ----

    def test_data_survives_server_restart(self):
        sid = self.create_session()
        status, data = self.api(
            "POST", f"/api/sessions/{sid}/messages", {"content": "重启后也要在"}
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["session"]["title"], "重启后也要在")
        status, data = self.upload(sid, "note.txt", b"persist")
        self.assertEqual(status, 201)
        att_id = data["attachment"]["id"]

        self._stop_server()
        self._start_server()

        status, data = self.api("GET", "/api/sessions")
        self.assertEqual(status, 200)
        self.assertEqual([s["id"] for s in data["sessions"]], [sid])
        self.assertEqual(data["sessions"][0]["title"], "重启后也要在")

        status, data = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(status, 200)
        self.assertEqual([m["role"] for m in data["messages"]], ["user", "assistant"])
        self.assertEqual(data["messages"][0]["content"], "重启后也要在")

        files = list((self.home / "attachments").iterdir())
        self.assertTrue(any(f.name.startswith(att_id) for f in files))
        self.assertEqual(files[0].read_bytes(), b"persist")

    # ---- 安全 ----

    def test_security_bind_host_and_no_innerhtml(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        with self.assertRaises(ValueError):
            web.create_server("0.0.0.0", 0)

        # 非本机 Host 头被拒绝
        status, data = self.api(
            "GET", "/api/sessions", headers={"Host": "evil.example"}
        )
        self.assertEqual(status, 403)
        self.assertIn("error", data)

        # 前端脚本不使用 innerHTML / document.write 插入用户输入
        js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("document.write", js)
        self.assertIn("textContent", js)


class DbMigrationTest(unittest.TestCase):
    """旧版（user_version=1）数据库升级到 v2 不丢数据。"""

    def test_migrate_v1_database_preserves_data(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / "old.db"
            raw = sqlite3.connect(str(path))
            raw.executescript(db.MIGRATIONS[0][1])
            raw.execute("PRAGMA user_version = 1")
            raw.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            raw.execute(
                "INSERT INTO messages(id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                ("m_old", "s_old", "user", "老消息", 1000),
            )
            raw.commit()
            raw.close()

            conn = db.connect(path)
            try:
                self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
                self.assertEqual(db.list_sessions(conn)[0]["title"], "老会话")
                msgs = db.list_messages(conn, "s_old")
                self.assertEqual(msgs[0]["content"], "老消息")
                self.assertEqual(msgs[0]["attachments"], [])
                # 升级后可以正常写入带附件的消息
                db.add_message(
                    conn, "s_old", "assistant", "新回复",
                    attachments=[{"id": "a_1", "name": "x.txt"}],
                )
                self.assertEqual(db.list_messages(conn, "s_old")[1]["attachments"][0]["name"], "x.txt")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
