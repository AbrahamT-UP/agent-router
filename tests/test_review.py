"""T10 验收：diff 审查（改动收集、批注增删改、发回 CLI 会话、提交信息草稿、迁移）。

不联网：CLI 用 tests/fake_cli.py 的副本，模型只测本地兜底和注入的假实现。
"""

from __future__ import annotations

import http.client
import gc
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import db, executor, review, web, workspace  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")
CJK_RE = re.compile(r"[一-鿿]")


def wait_task(db_path: Path, task_id: str, timeout: float = 15.0) -> dict:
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


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {
            "AGENT_ROUTER_HOME": os.environ.get("AGENT_ROUTER_HOME"),
            "HOME": os.environ.get("HOME"),
            "AGENT_ROUTER_MAX_WORKERS": os.environ.get("AGENT_ROUTER_MAX_WORKERS"),
            "DEEPSEEK_API_KEY": os.environ.get("DEEPSEEK_API_KEY"),
            "FAKE_CLI_LOG": os.environ.get("FAKE_CLI_LOG"),
        }
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ["HOME"] = str(self.home)
        os.environ.pop("AGENT_ROUTER_MAX_WORKERS", None)
        os.environ.pop("DEEPSEEK_API_KEY", None)
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        self.log_path = self.home / "fake_cli.log"
        os.environ["FAKE_CLI_LOG"] = str(self.log_path)
        self.server = web.create_server(
            "127.0.0.1",
            0,
            db_path=self.db_path,
            attachments_dir=self.home / "attachments",
        )
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        for tid in executor.queued_task_ids() + executor.active_task_ids():
            try:
                executor.stop_task(tid, db_path=self.db_path, wait=2)
            except Exception:
                pass
        deadline = time.monotonic() + 3
        while (
            executor.active_task_ids() or executor.queued_task_ids()
        ) and time.monotonic() < deadline:
            time.sleep(0.05)
        try:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        except Exception:
            pass
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()

    # ---------- 测试工具 ----------

    def request(self, path: str, method: str = "GET", payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            body = None
            headers = {}
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = {}
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    data = {"raw": raw.decode("utf-8", "replace")}
            return resp.status, data
        finally:
            conn.close()

    def make_git_repo(self, name: str = "repo") -> Path:
        git = shutil.which("git")
        if not git:
            self.skipTest("没有找到 git，跳过 git 仓库相关测试")
        repo = self.home / name
        repo.mkdir(parents=True, exist_ok=True)
        run = lambda args: subprocess.run(  # noqa: E731
            [git, "-C", str(repo)] + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        run(["init"])
        run(["config", "user.name", "测试用户"])
        run(["config", "user.email", "test@example.com"])
        (repo / "README.md").write_text("初始提交\n", encoding="utf-8")
        run(["add", "."])
        run(["commit", "-m", "初始"])
        return repo

    def run_cli_task(self, prompt: str, repo: Path, *, session_id: str | None = None) -> dict:
        tid = executor.start_task(
            self.db_path,
            prompt,
            session_id=session_id,
            cli=str(self.claude_py),
            mode="full",
            title=prompt[:40],
            workdir=str(repo),
            base_dir=str(repo),
        )
        return wait_task(self.db_path, tid)

    def read_cli_log(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        out = []
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    def add_note(self, task_id: str, file: str = "README.md", line: int = 1,
                 side: str = "new", text: str = "这里要改成中文") -> dict:
        status, data = self.request(
            "/api/review/note",
            "POST",
            {
                "task_id": task_id,
                "file": file,
                "line": line,
                "side": side,
                "text": text,
            },
        )
        self.assertEqual(status, 201, data)
        return data["note"]

    # ---------- ① 改动收集 ----------

    def test_01_git_diff_collected_with_counts_and_new_file(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        self.assertEqual(task["status"], "done", task)

        status, data = self.request("/api/review?id=" + task["id"])
        self.assertEqual(status, 200, data)
        self.assertEqual(data["kind"], "git")
        files = {f["path"]: f for f in data["files"]}
        self.assertIn("README.md", files)
        info = files["README.md"]
        self.assertFalse(info["is_new"])
        self.assertGreaterEqual(info["added"], 1)
        self.assertGreaterEqual(info["deleted"], 1)
        self.assertIn("初始提交", info["diff"])
        self.assertIn("写文件 README.md", info["diff"])
        self.assertIn("初始提交", info["original"])
        self.assertIn("README.md", data["diff"])
        self.assertFalse(data["truncated"])
        # 任务记录里也存了结构化结果
        self.assertTrue(task.get("diff_info"))
        conn = db.connect(self.db_path)
        try:
            saved = db.get_task(conn, task["id"])
        finally:
            conn.close()
        self.assertEqual(saved["diff_info"]["files"][0]["path"], "README.md")

        # 未跟踪的新文件也能拿到 diff
        task2 = self.run_cli_task("写文件 newfile.txt", repo)
        self.assertEqual(task2["status"], "done", task2)
        status, data2 = self.request("/api/review?id=" + task2["id"])
        self.assertEqual(status, 200, data2)
        files2 = {f["path"]: f for f in data2["files"]}
        self.assertIn("newfile.txt", files2)
        new_info = files2["newfile.txt"]
        self.assertTrue(new_info["is_new"])
        self.assertGreaterEqual(new_info["added"], 1)
        self.assertEqual(new_info["deleted"], 0)
        self.assertIn("写文件 newfile.txt", new_info["diff"])

    def test_01b_non_git_copy_snapshot_diff_and_truncate(self):
        base = self.home / "plain"
        work = self.home / "plain_work"
        base.mkdir()
        work.mkdir()
        (base / "a.txt").write_text("旧的一行\n", encoding="utf-8")
        (work / "a.txt").write_text("新的一行\n新加一行\n", encoding="utf-8")
        (work / "b.txt").write_text("全新文件\n", encoding="utf-8")
        result = workspace.collect_changes("copy", work, base)
        self.assertIn("非 git", result["note"])
        by_path = {f["path"]: f for f in result["files"]}
        self.assertIn("a.txt", by_path)
        self.assertEqual(by_path["a.txt"]["added"], 2)
        self.assertEqual(by_path["a.txt"]["deleted"], 1)
        self.assertTrue(by_path["b.txt"]["is_new"])

        # 超过 200KB 的 diff 会被截断并标明
        big_base = self.home / "big_base"
        big_work = self.home / "big_work"
        big_base.mkdir()
        big_work.mkdir()
        (big_base / "big.txt").write_text("a\n" * 10, encoding="utf-8")
        (big_work / "big.txt").write_text(("b" * 80 + "\n") * 6000, encoding="utf-8")
        big = workspace.collect_changes("copy", big_work, big_base)
        self.assertTrue(big["truncated"])
        self.assertIn("截断", big["diff"])
        self.assertLess(len(big["diff"].encode("utf-8")), 200 * 1024 + 20 * 1024)

    # ---------- ② 批注增删改与接口 ----------

    def test_02_note_crud_via_api(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        note = self.add_note(task["id"], file="README.md", line=1, side="new", text="第一版意见")
        self.assertTrue(note["id"].startswith("n_"))
        self.assertEqual(note["side"], "new")
        self.assertEqual(note["side_label"], "新")

        status, data = self.request("/api/review?id=" + task["id"])
        self.assertEqual(status, 200)
        self.assertEqual(len(data["notes"]), 1)
        self.assertEqual(data["notes"][0]["text"], "第一版意见")
        self.assertEqual(data["notes"][0]["file"], "README.md")
        self.assertEqual(data["notes"][0]["line"], 1)

        # 改批注
        status, updated = self.request(
            "/api/review/note?id=" + note["id"],
            "PATCH",
            {"text": "改过的意见", "side": "旧"},
        )
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["note"]["text"], "改过的意见")
        self.assertEqual(updated["note"]["side"], "old")
        _s, data2 = self.request("/api/review?id=" + task["id"])
        self.assertEqual(data2["notes"][0]["text"], "改过的意见")

        # 删批注
        status, deleted = self.request("/api/review/note?id=" + note["id"], "DELETE")
        self.assertEqual(status, 200, deleted)
        _s, data3 = self.request("/api/review?id=" + task["id"])
        self.assertEqual(data3["notes"], [])
        status, missing = self.request("/api/review/note?id=" + note["id"], "DELETE")
        self.assertEqual(status, 404)
        self.assertIn("批注不存在", missing["error"])

    # ---------- ③ 批注发回 CLI ----------

    def test_03_send_with_session_uses_continue_and_receives_notes(self):
        repo = self.make_git_repo()
        conn = db.connect(self.db_path)
        try:
            sid = db.create_session(conn, "审查会话")
        finally:
            conn.close()
        task = self.run_cli_task("写文件 README.md", repo, session_id=sid)
        self.assertEqual(task["session_id"], sid)
        note = self.add_note(task["id"], file="README.md", line=1, side="new", text="请把这里改成中文说明")

        # 清空日志，只记录这次 send 起的 CLI
        if self.log_path.exists():
            self.log_path.unlink()
        status, sent = self.request(
            "/api/review/send",
            "POST",
            {"task_id": task["id"], "note_ids": [note["id"]]},
        )
        self.assertEqual(status, 201, sent)
        self.assertTrue(sent["resumed"])
        self.assertEqual(sent["notice"], "")
        new_task_id = sent["task_id"]
        self.assertEqual(sent["task"]["kind"], "review")
        self.assertEqual(sent["task"]["parent_id"], task["id"])

        new_task = wait_task(self.db_path, new_task_id)
        self.assertEqual(new_task["status"], "done", new_task)
        self.assertEqual(new_task["parent_id"], task["id"])
        self.assertEqual(new_task["kind"], "review")
        # 在同一个工作副本里续跑
        self.assertEqual(
            str(Path(new_task["workdir"]).resolve()),
            str(Path(task["workdir"]).resolve()),
        )

        entries = self.read_cli_log()
        self.assertTrue(entries, "fake_cli 没有收到调用")
        last = entries[-1]
        self.assertIn("--continue", last["argv"])
        self.assertIn("README.md", last["prompt"])
        self.assertIn("第 1 行", last["prompt"])
        self.assertIn("请把这里改成中文说明", last["prompt"])
        # 续跑时只发批注意见，不再重复原任务说明
        self.assertNotIn("原任务说明", last["prompt"])

        _s, review_data = self.request("/api/review?id=" + task["id"])
        followups = review_data["followups"]
        self.assertEqual(len(followups), 1)
        self.assertEqual(followups[0]["id"], new_task_id)

    def test_03b_send_without_session_starts_new_and_marks_notice(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo, session_id=None)
        self.assertFalse(task.get("session_id"))
        note = self.add_note(task["id"], file="README.md", line=1, side="new", text="补一段注释")

        if self.log_path.exists():
            self.log_path.unlink()
        status, sent = self.request(
            "/api/review/send",
            "POST",
            {"task_id": task["id"], "note_ids": [note["id"]]},
        )
        self.assertEqual(status, 201, sent)
        self.assertFalse(sent["resumed"])
        self.assertEqual(sent["notice"], "原会话接不上，已新开会话")
        self.assertEqual(sent["task"]["kind"], "review")
        self.assertEqual(sent["task"]["parent_id"], task["id"])

        new_task = wait_task(self.db_path, sent["task_id"])
        self.assertEqual(new_task["status"], "done", new_task)
        self.assertIn("原会话接不上，已新开会话", new_task["final_answer"])
        self.assertEqual(
            (new_task.get("meta") or {}).get("review_notice"),
            "原会话接不上，已新开会话",
        )

        entries = self.read_cli_log()
        self.assertTrue(entries)
        last = entries[-1]
        self.assertNotIn("--continue", last["argv"])
        # 新开会话要把原任务说明 + 批注一起发过去
        self.assertIn("原任务说明", last["prompt"])
        self.assertIn("写文件 README.md", last["prompt"])
        self.assertIn("补一段注释", last["prompt"])
        self.assertIn("README.md", last["prompt"])

    # ---------- ④ 提交信息草稿 ----------

    def test_04_commit_draft_non_empty_chinese_and_model_channel(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        status, data = self.request("/api/review?id=" + task["id"])
        self.assertEqual(status, 200, data)
        draft = data["commit_draft"]
        self.assertTrue(draft.strip())
        self.assertRegex(draft, CJK_RE)
        self.assertLessEqual(len([ln for ln in draft.splitlines() if ln.strip()]), 3)
        self.assertIn("README.md", draft)
        self.assertIn(data["commit_draft_source"], ("local", "model"))

        # 注入假模型：走 T9 的模型通道，最多 3 行
        calls = []

        def fake_model(prompt: str) -> str:
            calls.append(prompt)
            return "feat: 中文提交标题\n- 第一条要点\n- 第二条要点\n- 太多了要截掉"

        self.server.review_model_fn = fake_model
        try:
            status, data2 = self.request("/api/review?id=" + task["id"])
        finally:
            self.server.review_model_fn = None
        self.assertEqual(status, 200, data2)
        self.assertEqual(data2["commit_draft_source"], "model")
        self.assertEqual(
            data2["commit_draft"],
            "feat: 中文提交标题\n- 第一条要点\n- 第二条要点",
        )
        self.assertTrue(calls)
        self.assertIn("Conventional Commits", calls[0])

    # ---------- ⑤ 参数错误中文报错 ----------

    def test_05_bad_params_return_chinese_errors(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        cases = [
            ("GET", "/api/review", None, 400),
            ("POST", "/api/review/note", {}, 400),
            ("POST", "/api/review/note", {
                "task_id": task["id"], "file": "README.md", "line": 1, "side": "new", "text": "  "
            }, 400),
            ("POST", "/api/review/note", {
                "task_id": task["id"], "file": "README.md", "line": "abc", "side": "new", "text": "x"
            }, 400),
            ("POST", "/api/review/note", {
                "task_id": task["id"], "file": "README.md", "line": 1, "side": "侧面", "text": "x"
            }, 400),
            ("POST", "/api/review/note", {
                "task_id": "t_nope", "file": "a.txt", "line": 1, "side": "new", "text": "x"
            }, 404),
            ("DELETE", "/api/review/note", None, 400),
            ("POST", "/api/review/send", {"task_id": task["id"], "note_ids": "不是数组"}, 400),
            ("POST", "/api/review/send", {"task_id": task["id"]}, 400),
            ("POST", "/api/review/send", {"task_id": "t_nope"}, 404),
        ]
        for method, path, payload, expected in cases:
            with self.subTest(method=method, path=path, payload=payload):
                status, data = self.request(path, method, payload)
                self.assertEqual(status, expected, data)
                self.assertRegex(data.get("error", ""), CJK_RE)

    # ---------- ⑥ 老库迁移到 6 不丢数据 ----------

    def test_06_migrate_old_db_to_v6_keeps_data(self):
        old_path = self.home / "old.db"
        conn = sqlite3.connect(str(old_path))
        conn.row_factory = sqlite3.Row
        try:
            for ver, sql in db.MIGRATIONS:
                if ver > 5:
                    break
                conn.executescript(sql)
                conn.execute(f"PRAGMA user_version = {ver}")
            conn.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            conn.execute(
                "INSERT INTO messages(id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                ("m_old", "s_old", "user", "老消息", 1001),
            )
            conn.execute(
                "INSERT INTO tasks(id, session_id, title, prompt, status, created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("t_old", "s_old", "老任务", "老任务内容", "done", 1002),
            )
            conn.commit()
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
        finally:
            conn.close()

        upgraded = db.connect(old_path)
        try:
            self.assertEqual(db.schema_version(upgraded), db.MIGRATIONS[-1][0])
            task = db.get_task(upgraded, "t_old")
            self.assertIsNotNone(task)
            self.assertEqual(task["title"], "老任务")
            self.assertEqual(task["prompt"], "老任务内容")
            self.assertEqual(task["kind"], "task")
            self.assertEqual(task["parent_id"], "")
            self.assertEqual(task["diff_info"], {})
            session = db.get_session(upgraded, "s_old")
            self.assertEqual(session["title"], "老会话")
            msgs = db.list_messages(upgraded, "s_old")
            self.assertEqual(msgs[0]["content"], "老消息")
            tables = {
                r["name"]
                for r in upgraded.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("review_notes", tables)
            nid = db.add_review_note(upgraded, "t_old", "a.py", 3, "new", "老库也能加批注")
            self.assertEqual(db.get_review_note(upgraded, nid)["text"], "老库也能加批注")
        finally:
            upgraded.close()


if __name__ == "__main__":
    unittest.main()
