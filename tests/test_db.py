"""T2 验收：数据层建表、读写、重启不丢、迁移可重复跑。"""

from __future__ import annotations

import os
import gc
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import db  # noqa: E402


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ["AGENT_ROUTER_HOME"] = self.tmp.name
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = db.connect(self.db_path)

    def tearDown(self):
        self.conn.close()
        os.environ.pop("AGENT_ROUTER_HOME", None)
        gc.collect()
        self.tmp.cleanup()

    def test_tables_and_version(self):
        self.assertEqual(db.schema_version(self.conn), db.MIGRATIONS[-1][0])
        names = {
            r["name"]
            for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for t in ("sessions", "messages", "tasks", "task_events", "usage", "blobs", "code_maps"):
            self.assertIn(t, names)

    def test_init_db_is_idempotent(self):
        db.init_db(self.conn)
        db.init_db(self.conn)
        self.assertEqual(db.schema_version(self.conn), db.MIGRATIONS[-1][0])

    def test_session_and_messages(self):
        sid = db.create_session(self.conn, "试试")
        self.assertTrue(sid.startswith("s_"))
        db.add_message(self.conn, sid, "user", "帮我把登录页改了")
        db.add_message(self.conn, sid, "assistant", "好了", tokens_in=100, tokens_out=20, meta={"ms": 900})
        msgs = db.list_messages(self.conn, sid)
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[1]["meta"], {"ms": 900})
        db.rename_session(self.conn, sid, "新名字")
        self.assertEqual(db.list_sessions(self.conn)[0]["title"], "新名字")
        db.delete_session(self.conn, sid)
        self.assertEqual(db.list_sessions(self.conn), [])
        self.assertEqual(len(db.list_sessions(self.conn, include_deleted=True)), 1)

    def test_task_lifecycle_and_events(self):
        tid = db.create_task(self.conn, "改一下按钮颜色", cli="claude", model="deepseek-v4-flash")
        self.assertEqual(db.get_task(self.conn, tid)["status"], "queued")
        db.update_task(self.conn, tid, status="running", started_at=db.now_ms())
        db.update_task(self.conn, tid, status="done", finished_at=db.now_ms())
        self.assertEqual(db.get_task(self.conn, tid)["status"], "done")
        self.assertEqual(len(db.list_tasks(self.conn, status="done")), 1)

        db.add_task_event(self.conn, tid, "step", {"text": "读文件", "file": "a.py"})
        db.add_task_event(self.conn, tid, "step", {"text": "跑命令", "cmd": "pytest"})
        ev = db.list_task_events(self.conn, tid)
        self.assertEqual([e["data"]["text"] for e in ev], ["读文件", "跑命令"])

    def test_invalid_task_update_rejected(self):
        tid = db.create_task(self.conn, "x")
        with self.assertRaises(ValueError):
            db.update_task(self.conn, tid, status="瞎写")
        with self.assertRaises(ValueError):
            db.update_task(self.conn, tid, nope=1)

    def test_usage_and_blob_and_map(self):
        tid = db.create_task(self.conn, "y")
        db.add_usage(self.conn, tid, "deepseek-v4-flash", 1000, 200, 300, 0.12)
        s = db.usage_summary(self.conn, tid)
        self.assertEqual((s["tokens_in"], s["tokens_out"], s["cached_tokens"]), (1000, 200, 300))

        h = db.save_blob(self.conn, "原始日志很长很长的内容", label="pytest 输出", task_id=tid, orig_tokens=500, comp_tokens=50, comp_bytes=10)
        self.assertTrue(h.startswith("ccr_"))
        self.assertEqual(db.get_blob(self.conn, h), "原始日志很长很长的内容")
        self.assertIsNone(db.get_blob(self.conn, "ccr_nope"))
        st = db.blob_stats(self.conn, tid)
        self.assertEqual((st["orig_tokens"], st["comp_tokens"]), (500, 50))

        db.save_code_map(self.conn, "/tmp/proj", "hash1", {"nodes": [1], "edges": []})
        db.save_code_map(self.conn, "/tmp/proj", "hash2", {"nodes": [1, 2], "edges": []})
        m = db.get_code_map(self.conn, "/tmp/proj")
        self.assertEqual(m["file_hash"], "hash2")
        self.assertEqual(len(m["graph"]["nodes"]), 2)

    def test_data_survives_reconnect(self):
        sid = db.create_session(self.conn, "重启也在")
        db.create_task(self.conn, "任务内容", session_id=sid)
        self.conn.close()
        self.conn = db.connect(self.db_path)
        self.assertEqual(db.list_sessions(self.conn)[0]["title"], "重启也在")
        self.assertEqual(db.list_tasks(self.conn)[0]["prompt"], "任务内容")

    def test_concurrent_first_connect(self):
        """新库第一次被多条线程同时打开时，不能出现「duplicate column name」。"""
        import threading

        fresh = self.tmp.name + "/fresh.db"
        errors = []
        barrier = threading.Barrier(8)

        def open_it():
            try:
                barrier.wait(timeout=5)
                conn = db.connect(fresh)
                conn.close()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=open_it) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertEqual(errors, [])
        conn = db.connect(fresh)
        try:
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
