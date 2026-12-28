"""T44 验收：任务总览就地展开 / 标注 / 删除（后端接口 + 前端静态检查）。"""

from __future__ import annotations

import gc
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import db, web  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "src" / "agent_router" / "web"
INDEX_HTML = WEB_DIR / "index.html"
APP_JS = WEB_DIR / "app.js"
STYLE_CSS = WEB_DIR / "style.css"


class NoteMigrationTest(unittest.TestCase):
    """旧库升级到带 note 列后，原有任务数据不能丢。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp.name) / "old.db"

    def tearDown(self):
        gc.collect()
        self.tmp.cleanup()

    def _make_old_db(self) -> str:
        """只跑到 13 号迁移，模拟 T44 之前的老库。"""
        raw = sqlite3.connect(str(self.db_path))
        try:
            raw.row_factory = sqlite3.Row
            for ver, sql in db.MIGRATIONS:
                if ver <= 13:
                    raw.executescript(sql)
            raw.execute("PRAGMA user_version = 13")
            raw.commit()
            tid = db.create_task(raw, "旧任务内容", title="老任务", cli="claude")
            raw.execute(
                "UPDATE tasks SET status='done', final_answer='旧回答', workdir='/tmp/old' WHERE id=?",
                (tid,),
            )
            raw.commit()
            return tid
        finally:
            raw.close()

    def test_migration_adds_note_and_keeps_old_rows(self):
        tid = self._make_old_db()
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
            task = db.get_task(conn, tid)
            self.assertIsNotNone(task)
            self.assertEqual(task["title"], "老任务")
            self.assertEqual(task["prompt"], "旧任务内容")
            self.assertEqual(task["status"], "done")
            self.assertEqual(task["final_answer"], "旧回答")
            self.assertEqual(task["workdir"], "/tmp/old")
            self.assertEqual(task["note"], "")

            db.update_task(conn, tid, note="迁移后加的标注")
            self.assertEqual(db.get_task(conn, tid)["note"], "迁移后加的标注")
        finally:
            conn.close()


class TaskOverviewApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_home = os.environ.get("AGENT_ROUTER_HOME")
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.home = Path(cls.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.home)
        cls.db_path = cls.home / "t44.db"
        cls.server = web.create_server("127.0.0.1", 0, db_path=str(cls.db_path))
        cls.host, cls.port = cls.server.server_address[0], cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        if cls._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_home
        gc.collect()
        cls.tmp.cleanup()

    def request(self, path: str, method: str = "GET", payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            try:
                data = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                data = {"raw": raw}
            return resp.status, data
        finally:
            conn.close()

    def make_task(self, status: str = "done", workdir: str = "", final_answer: str = "") -> str:
        conn = db.connect(self.db_path)
        try:
            tid = db.create_task(conn, "任务正文内容", title="T44 测试任务", workdir=workdir, cli="claude")
            fields: dict = {"status": status}
            if status == "done":
                fields["finished_at"] = db.now_ms()
                fields["duration_ms"] = 2500
                fields["final_answer"] = final_answer or "任务完成后的回答全文"
                fields["tokens_in"] = 100
                fields["tokens_out"] = 50
            db.update_task(conn, tid, **fields)
            return tid
        finally:
            conn.close()

    # ---------- 标注 ----------

    def test_note_save_and_clear_roundtrip(self):
        tid = self.make_task()
        status, data = self.request(
            f"/api/tasks/{tid}/note", "POST", {"note": "重点看登录页"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "note": "重点看登录页"})

        # 详情接口带 note
        status, detail = self.request(f"/api/tasks/{tid}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["task"]["note"], "重点看登录页")

        # 总览列表也带 note
        status, overview = self.request("/api/tasks")
        self.assertEqual(status, 200)
        found = next((t for t in overview["tasks"] if t["id"] == tid), None)
        self.assertIsNotNone(found)
        self.assertEqual(found["note"], "重点看登录页")

        # 空字符串 = 清空
        status, data = self.request(f"/api/tasks/{tid}/note", "POST", {"note": ""})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "note": ""})
        status, detail = self.request(f"/api/tasks/{tid}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["task"]["note"], "")
        status, overview = self.request("/api/tasks")
        found = next((t for t in overview["tasks"] if t["id"] == tid), None)
        self.assertEqual(found["note"], "")

    def test_note_truncated_to_40_chars(self):
        tid = self.make_task()
        long_note = "字" * 55
        status, data = self.request(f"/api/tasks/{tid}/note", "POST", {"note": long_note})
        self.assertEqual(status, 200)
        self.assertEqual(len(data["note"]), 40)
        self.assertEqual(data["note"], "字" * 40)
        status, detail = self.request(f"/api/tasks/{tid}")
        self.assertEqual(detail["task"]["note"], "字" * 40)

    def test_note_missing_task_returns_404_chinese(self):
        status, data = self.request("/api/tasks/t_not_exist_44/note", "POST", {"note": "x"})
        self.assertEqual(status, 404)
        self.assertIn("任务不存在", data.get("error", ""))

    # ---------- 删除 ----------

    def test_delete_removes_task_steps_and_events_but_keeps_workspace(self):
        ws = self.home / "workspace_keep"
        ws.mkdir(parents=True, exist_ok=True)
        keep_file = ws / "用户文件.txt"
        keep_file.write_text("不能被删的内容\n", encoding="utf-8")
        tid = self.make_task(status="done", workdir=str(ws))
        conn = db.connect(self.db_path)
        try:
            step_id = db.add_step(
                conn, tid, "跑测试", "pytest", summary="通过", status="done",
                input_text="输入内容", output_text="输出内容",
            )
            db.add_task_event(conn, tid, "step", {"text": "读文件"})
        finally:
            conn.close()

        status, data = self.request(f"/api/tasks/{tid}", "DELETE")
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))

        # 总览里没有了，详情接口 404
        status, overview = self.request("/api/tasks")
        self.assertEqual(status, 200)
        self.assertNotIn(tid, [t.get("id") for t in overview["tasks"]])
        status, detail = self.request(f"/api/tasks/{tid}")
        self.assertEqual(status, 404)

        # 步骤、步骤输入输出、事件都清干净了
        conn = db.connect(self.db_path)
        try:
            self.assertIsNone(db.get_task(conn, tid))
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM steps WHERE task_id=?", (tid,)).fetchone()["n"],
                0,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM step_io WHERE step_id=?", (step_id,)).fetchone()["n"],
                0,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM task_events WHERE task_id=?", (tid,)).fetchone()["n"],
                0,
            )
        finally:
            conn.close()

        # 工作区目录和用户文件原样保留
        self.assertTrue(ws.is_dir())
        self.assertTrue(keep_file.is_file())
        self.assertEqual(keep_file.read_text(encoding="utf-8"), "不能被删的内容\n")

    def test_delete_running_or_queued_returns_409(self):
        for status_name in ("queued", "running"):
            tid = self.make_task(status=status_name)
            status, data = self.request(f"/api/tasks/{tid}", "DELETE")
            self.assertEqual(status, 409, f"{status_name} 状态删除应返回 409")
            self.assertIn("任务还在跑", data.get("error", ""))
            conn = db.connect(self.db_path)
            try:
                self.assertIsNotNone(db.get_task(conn, tid))
            finally:
                conn.close()

    def test_delete_missing_task_returns_404_chinese(self):
        status, data = self.request("/api/tasks/t_not_exist_44", "DELETE")
        self.assertEqual(status, 404)
        self.assertIn("任务不存在", data.get("error", ""))


class TaskOverviewUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_index_has_delete_confirm_modal_and_intact_overview(self):
        self.assertIn('id="taskOverviewList"', self.html)
        self.assertIn('id="taskDeleteConfirmModal"', self.html)
        self.assertIn('id="taskDeleteConfirmOkBtn"', self.html)
        self.assertIn('id="taskDeleteConfirmCancelBtn"', self.html)
        self.assertIn("删除这条任务记录？只删工作台的记录，不动工作区里的文件", self.html)
        # 页面结构完整
        self.assertIn("</html>", self.html)
        self.assertIn('id="panel-task"', self.html)

    def test_js_has_expand_note_and_delete_handlers(self):
        for token in (
            "expandedTaskIds",
            "taskDetailCache",
            "task-overview-detail",
            "taskDetailLoading",
            "aria-expanded",
            "function toggleOverviewTask",
            "function renderTaskOverviewDetail",
            "function loadTaskDetail",
            "/api/tasks/",
            "/note",
            "function saveTaskNote",
            "function startNoteEdit",
            "function cancelNoteEdit",
            "note-save",
            "note-cancel",
            "标注",
            "改标注",
            "function openTaskDeleteConfirm",
            "function confirmTaskDelete",
            "function removeTaskFromOverviewLocal",
            'method: "DELETE"',
            "任务还在跑，先停掉再删",
            "task-overview-note",
            "task-overview-btn",
            "task-overview-delete-btn",
        ):
            self.assertIn(token, self.js, f"app.js 缺少 T44 逻辑：{token}")

    def test_js_delete_uses_modal_not_native_confirm(self):
        start = self.js.index("function confirmTaskDelete")
        end = self.js.index("function renderTaskOverview", start)
        chunk = self.js[start:end]
        self.assertNotIn("window.confirm", chunk)
        self.assertIn('method: "DELETE"', chunk)
        # 删除后清空下方当前任务面板
        self.assertIn("state.task = null", self.js)

    def test_css_has_detail_note_delete_styles_with_theme_variables(self):
        for cls in (
            ".task-overview-detail",
            ".task-overview-detail-text",
            ".task-overview-note",
            ".task-overview-note-form",
            ".task-overview-note-input",
            ".task-overview-actions",
            ".task-overview-btn",
            ".task-overview-delete-btn",
        ):
            self.assertIn(cls, self.css, f"style.css 缺少 T44 样式：{cls}")
        # 展开结果区最高 240px 可滚动
        self.assertIn("max-height:240px", self.css)
        # 新样式块里不能写死颜色
        block = self.css[self.css.index("/* T44："):self.css.index(".step{")]
        self.assertNotRegex(block, r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d")


if __name__ == "__main__":
    unittest.main()
