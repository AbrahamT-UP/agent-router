"""T8 验收：多任务并行、排队/取消、工作副本隔离、同文件冲突提示、总览接口。

全部用 tests/fake_cli.py 当被调命令，临时 HOME / AGENT_ROUTER_HOME / 数据库 / 随机端口，
不碰真实用户目录。
"""

from __future__ import annotations

import json
import gc
import os
import shutil
import subprocess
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


def wait_task(db_path: Path, task_id: str, timeout: float = 12.0) -> dict:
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


class ParallelTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {
            "AGENT_ROUTER_HOME": os.environ.get("AGENT_ROUTER_HOME"),
            "HOME": os.environ.get("HOME"),
            "AGENT_ROUTER_MAX_WORKERS": os.environ.get("AGENT_ROUTER_MAX_WORKERS"),
        }
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ["HOME"] = str(self.home)
        os.environ.pop("AGENT_ROUTER_MAX_WORKERS", None)
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)

    def tearDown(self):
        # 清掉还没结束的任务，避免后台线程碰已经删掉的临时目录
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
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()

    # ---------- 测试用目录 ----------

    def make_non_git_base(self, name: str = "project") -> Path:
        base = self.home / name
        base.mkdir(parents=True, exist_ok=True)
        (base / "keep.txt").write_text("原来的内容\n", encoding="utf-8")
        return base

    def make_git_repo(self, name: str = "git_project") -> Path:
        git = shutil.which("git")
        if not git:
            self.skipTest("没有找到 git，跳过 git worktree 测试")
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

    def workspaces_dir(self) -> Path:
        return self.home / "workspaces"

    def assert_under_workspaces(self, workdir: str | Path) -> None:
        self.assertTrue(Path(workdir).is_relative_to(self.workspaces_dir()))

    def wait_status(self, task_id: str, statuses: tuple[str, ...], timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            conn = db.connect(self.db_path)
            try:
                last = db.get_task(conn, task_id)
            finally:
                conn.close()
            if last and last.get("status") in statuses:
                return last
            time.sleep(0.03)
        raise AssertionError(f"任务状态没有在 {timeout} 秒内变成 {statuses}：{last}")

    # ---------- a) 3 个任务并发跑，互不覆盖 ----------

    def test_three_tasks_run_concurrently_in_isolated_workdirs(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "3"
        base = self.make_non_git_base()
        ids = []
        for i in range(1, 4):
            tid = executor.start_task(
                self.db_path,
                f"写文件 out{i}.txt 睡0.6",
                cli=str(self.claude_py),
                mode="完全放开",
                workdir=str(base),
            )
            ids.append(tid)

        # 三个任务应该同时在跑（都没被排队）
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            statuses = []
            conn = db.connect(self.db_path)
            try:
                for tid in ids:
                    statuses.append(db.get_task(conn, tid)["status"])
            finally:
                conn.close()
            if all(s == "running" for s in statuses):
                break
            time.sleep(0.03)
        self.assertEqual(statuses, ["running", "running", "running"])

        tasks = [wait_task(self.db_path, tid, timeout=15) for tid in ids]
        workdirs = [t["workdir"] for t in tasks]
        self.assertEqual(len(set(workdirs)), 3)
        for i, task in enumerate(tasks, start=1):
            self.assertEqual(task["status"], "done", task)
            self.assertEqual(task["base_dir"], str(base))
            wd = Path(task["workdir"])
            self.assertTrue(wd.is_dir())
            self.assert_under_workspaces(wd)
            self.assertNotEqual(wd, base)
            self.assertTrue((wd / f"out{i}.txt").is_file())
            self.assertIn(f"out{i}.txt", task["changed_files"])
            for j in range(1, 4):
                if j != i:
                    self.assertFalse((wd / f"out{j}.txt").exists())
                    self.assertNotIn(f"out{j}.txt", task["changed_files"])
            # 用户原目录一个产出文件都不能多
            self.assertFalse((base / f"out{i}.txt").exists())

    # ---------- b) max_workers=1：第 2 个排队，第一个完自动开跑 ----------

    def test_queue_when_max_workers_is_one(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "1"
        base = self.make_non_git_base()
        first = executor.start_task(
            self.db_path,
            "写文件 first.txt 睡1.0",
            cli=str(self.claude_py),
            mode="完全放开",
            workdir=str(base),
        )
        self.wait_status(first, ("running",))
        second = executor.start_task(
            self.db_path,
            "写文件 second.txt 睡0.1",
            cli=str(self.claude_py),
            mode="完全放开",
            workdir=str(base),
        )
        conn = db.connect(self.db_path)
        try:
            second_task = db.get_task(conn, second)
        finally:
            conn.close()
        self.assertEqual(second_task["status"], "queued")
        self.assertIsNone(executor.get_handle(second))
        self.assertIn(second, executor.queued_task_ids())
        # 排队中的任务还没建工作副本、也没启动子进程
        self.assertFalse((self.workspaces_dir() / second).exists())

        # 第一个结束后，第二个自动从队列取出来跑完
        first_done = wait_task(self.db_path, first, timeout=12)
        self.assertEqual(first_done["status"], "done")
        second_done = wait_task(self.db_path, second, timeout=12)
        self.assertEqual(second_done["status"], "done", second_done)
        self.assertNotIn(second, executor.queued_task_ids())
        self.assertIsNotNone(second_done["started_at"])
        self.assertGreaterEqual(second_done["started_at"], first_done["finished_at"])
        self.assertNotEqual(second_done["workdir"], first_done["workdir"])
        self.assertTrue((Path(second_done["workdir"]) / "second.txt").is_file())
        self.assertTrue((Path(first_done["workdir"]) / "first.txt").is_file())

    # ---------- c) 排队任务能 stop 撤掉 ----------

    def test_stop_queued_task_removes_it(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "1"
        base = self.make_non_git_base()
        first = executor.start_task(
            self.db_path,
            "写文件 first.txt 睡0.8",
            cli=str(self.claude_py),
            mode="完全放开",
            workdir=str(base),
        )
        self.wait_status(first, ("running",))
        queued = executor.start_task(
            self.db_path,
            "写文件 never.txt 睡0.1",
            cli=str(self.claude_py),
            mode="完全放开",
            workdir=str(base),
        )
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.get_task(conn, queued)["status"], "queued")
        finally:
            conn.close()

        stopped = executor.stop_task(queued, db_path=self.db_path)
        self.assertEqual(stopped["status"], "cancelled")
        self.assertIn("停止", stopped["error"])
        self.assertNotIn(queued, executor.queued_task_ids())

        first_done = wait_task(self.db_path, first, timeout=12)
        self.assertEqual(first_done["status"], "done")
        # 等一会儿确认被撤掉的任务不会偷偷再跑起来
        time.sleep(0.4)
        conn = db.connect(self.db_path)
        try:
            still = db.get_task(conn, queued)
        finally:
            conn.close()
        self.assertEqual(still["status"], "cancelled")
        self.assertFalse((self.workspaces_dir() / queued).exists())
        self.assertFalse((base / "never.txt").exists())

    # ---------- d) git 走 worktree，非 git 走副本（忽略 node_modules） ----------

    def test_git_repo_uses_worktree(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "3"
        repo = self.make_git_repo()
        tid = executor.start_task(
            self.db_path,
            "写文件 new.txt",
            cli=str(self.claude_py),
            mode="完全放开",
            workdir=str(repo),
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done", task)
        self.assertEqual(task["base_dir"], str(repo))
        workdir = Path(task["workdir"])
        self.assertTrue(workdir.is_dir())
        self.assertNotEqual(workdir, repo)
        self.assert_under_workspaces(workdir)
        self.assertEqual(task["branch"], f"ar-{tid}")
        self.assertTrue((workdir / "new.txt").is_file())
        # 用户原目录没被改
        self.assertFalse((repo / "new.txt").exists())
        self.assertIn("new.txt", task["changed_files"])

        git = shutil.which("git")
        self.assertTrue(git)
        branch = subprocess.run(
            [git, "-C", str(workdir), "branch", "--show-current"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
        ).stdout.strip()
        self.assertEqual(branch, f"ar-{tid}")
        listed = subprocess.run(
            [git, "-C", str(repo), "worktree", "list", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
        ).stdout
        # git 打出来的路径在 Windows 上是正斜杠、在 mac 上 /var 会变 /private/var，两侧统一取真实路径再比
        listed_norm = {os.path.normcase(os.path.realpath(ln[9:].strip()))
                       for ln in listed.splitlines() if ln.startswith("worktree ")}
        self.assertIn(os.path.normcase(os.path.realpath(str(workdir))), listed_norm)

    def test_non_git_repo_uses_copy_and_ignores_node_modules(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "3"
        base = self.make_non_git_base("plain_project")
        (base / "node_modules").mkdir()
        (base / "node_modules" / "dep.js").write_text("依赖内容\n", encoding="utf-8")
        (base / ".venv").mkdir()
        (base / ".venv" / "x.py").write_text("虚拟环境\n", encoding="utf-8")
        (base / "__pycache__").mkdir()
        (base / "__pycache__" / "a.pyc").write_text("缓存\n", encoding="utf-8")

        tid = executor.start_task(
            self.db_path,
            "写文件 added.txt",
            cli=str(self.claude_py),
            mode="完全放开",
            workdir=str(base),
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done", task)
        self.assertEqual(task["base_dir"], str(base))
        workdir = Path(task["workdir"])
        self.assertTrue(workdir.is_dir())
        self.assertNotEqual(workdir, base)
        self.assert_under_workspaces(workdir)
        self.assertEqual(task["branch"], "")
        self.assertTrue((workdir / "keep.txt").is_file())
        self.assertTrue((workdir / "added.txt").is_file())
        for skipped in ("node_modules", ".venv", "__pycache__"):
            self.assertFalse((workdir / skipped).exists())
            self.assertTrue((base / skipped).exists())
        # 原目录没被改
        self.assertFalse((base / "added.txt").exists())
        self.assertIn("added.txt", task["changed_files"])
        self.assertNotIn("node_modules/dep.js", task["changed_files"])

    # ---------- e) 两个任务改同一文件 → 总览里出现冲突提示 ----------

    def test_overview_lists_tasks_and_conflict_hint(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "3"
        base = self.make_non_git_base("conflict_project")
        (base / "shared.txt").write_text("旧内容\n", encoding="utf-8")
        tids = []
        for i in range(2):
            tid = executor.start_task(
                self.db_path,
                f"写文件 shared.txt 任务{i} 睡0.1",
                cli=str(self.claude_py),
                mode="完全放开",
                workdir=str(base),
            )
            tids.append(tid)
        tasks = [wait_task(self.db_path, tid) for tid in tids]
        for task in tasks:
            self.assertEqual(task["status"], "done", task)
            self.assertIn("shared.txt", task["changed_files"])

        server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
        host, port = server.server_address[0], server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        thread.start()

        def get(path: str):
            with urllib.request.urlopen(
                f"http://{host}:{port}{path}", timeout=10
            ) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        try:
            status, data = get("/api/tasks")
            self.assertEqual(status, 200)
            overview = {t["id"]: t for t in data["tasks"]}
            self.assertEqual(set(overview), set(tids))
            for tid in tids:
                task = overview[tid]
                other = [x for x in tids if x != tid][0]
                self.assertEqual(task["status"], "done")
                self.assertEqual(task["status_label"], "完成")
                self.assertEqual(task["base_dir"], str(base))
                self.assertTrue(task["workdir"])
                self.assertIn("elapsed_ms", task)
                self.assertIn("tokens_total", task)
                self.assertIn("session_title", task)
                self.assertIn("shared.txt", task["changed_files"])
                self.assertIn(f"与任务 {other[:8]} 冲突：shared.txt", task["conflict_text"])
                self.assertTrue(task["conflicts"])
                self.assertEqual(
                    task["conflicts"][0]["message"],
                    f"与任务 {other[:8]} 冲突：shared.txt",
                )

            status, data = get("/api/tasks?status=done")
            self.assertEqual(status, 200)
            self.assertEqual({t["id"] for t in data["tasks"]}, set(tids))
            status, data = get("/api/tasks?status=cancelled")
            self.assertEqual(status, 200)
            self.assertEqual(data["tasks"], [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
