"""T15 验收：省 token 引擎（规则压缩、原文回查、开关、垫片、集成、迁移）。"""

from __future__ import annotations

import http.client
import gc
import json
import os
import re
import shlex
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
# Windows 子进程默认按 GBK 输出中文，测试里统一让子进程说 UTF-8（产品代码两种编码都能解）
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")

from agent_router import compress, db, executor, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")


# ---------------------------------------------------------------------------
# ① 六类规则
# ---------------------------------------------------------------------------

class CompressRulesTest(unittest.TestCase):
    def test_unittest_passing_output_becomes_one_line(self):
        text = "\n".join(
            [
                "test_a (tests.test_x.TestX) ... ok",
                "test_b (tests.test_x.TestX) ... ok",
                "test_c (tests.test_x.TestX) ... ok",
                "",
                "----------------------------------------------------------------------",
                "Ran 3 tests in 0.012s",
                "",
                "OK",
            ]
        )
        out, meta = compress.compress(text, "auto")
        self.assertEqual(meta["kind"], "tests")
        self.assertNotIn("\n", out)
        self.assertIn("Ran 3 tests", out)
        self.assertIn("OK", out)
        self.assertNotIn("test_a", out)
        self.assertLess(len(out), len(text))

    def test_unittest_failures_keep_name_and_assertion(self):
        text = "\n".join(
            [
                "test_pass_1 (tests.test_x.TestX) ... ok",
                "test_pass_2 (tests.test_x.TestX) ... ok",
                "test_bad (tests.test_x.TestX) ... FAIL",
                "",
                "======================================================================",
                "FAIL: test_bad (tests.test_x.TestX)",
                "----------------------------------------------------------------------",
                "Traceback (most recent call last):",
                '  File "tests/test_x.py", line 9, in test_bad',
                "    self.assertEqual(1, 2)",
                "AssertionError: 1 != 2",
                "",
                "----------------------------------------------------------------------",
                "Ran 3 tests in 0.015s",
                "",
                "FAILED (failures=1)",
            ]
        )
        out, meta = compress.compress(text, "auto")
        self.assertEqual(meta["kind"], "tests")
        self.assertIn("FAIL: test_bad", out)
        self.assertIn("AssertionError: 1 != 2", out)
        self.assertIn("失败 1", out)
        self.assertNotIn("test_pass_1", out)
        self.assertNotIn("test_pass_2", out)
        self.assertLess(len(out), len(text))

    def test_pytest_pass_and_fail_output(self):
        passing = "\n".join(
            [
                "tests/test_a.py::test_one PASSED",
                "tests/test_a.py::test_two PASSED",
                "tests/test_b.py::test_three PASSED",
                "=========================== 3 passed in 0.12s ===========================",
            ]
        )
        out, meta = compress.compress(passing, "auto")
        self.assertEqual(meta["kind"], "tests")
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("测试通过", out)
        self.assertIn("3 passed", out)
        self.assertNotIn("test_one", out)

        failing = "\n".join(
            [
                "tests/test_a.py::test_ok PASSED",
                "tests/test_a.py::test_bad FAILED",
                "FAILED tests/test_a.py::test_bad - AssertionError: 1 != 2",
                "E       AssertionError: 1 != 2",
                "=========================== 1 failed, 1 passed in 0.20s ====================",
            ]
        )
        out2, _ = compress.compress(failing, "auto")
        self.assertIn("测试失败", out2)
        self.assertIn("tests/test_a.py::test_bad", out2)
        self.assertIn("AssertionError: 1 != 2", out2)
        self.assertNotIn("test_ok PASSED", out2)
        self.assertLess(len(out2), len(failing))

    def test_npm_test_output(self):
        text = "\n".join(
            [
                "PASS src/a.test.js",
                "PASS src/b.test.js",
                "Tests:       5 passed, 5 total",
                "Test Suites: 2 passed, 2 total",
                "Time:        1.234 s",
            ]
        )
        out, meta = compress.compress(text, "auto")
        self.assertEqual(meta["kind"], "tests")
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("测试通过", out)
        self.assertIn("5 passed", out)
        self.assertNotIn("PASS src/a.test.js", out)

    def test_log_duplicates_and_progress(self):
        lines = ["启动服务", "连接数据库", "连接数据库", "连接数据库", "连接数据库"]
        lines += [f"下载进度 {i}%" for i in range(0, 101, 10)]
        lines += ["完成"]
        text = "\n".join(lines)
        out, meta = compress.compress(text, "log")
        self.assertEqual(meta["kind"], "log")
        self.assertIn("连接数据库 ×4", out)
        self.assertIn("已折叠", out)
        self.assertIn("下载进度 0%", out)
        self.assertIn("下载进度 100%", out)
        self.assertNotIn("下载进度 50%", out)
        self.assertLess(len(out), len(text))

    def test_log_stack_head8_tail8(self):
        tb = ["Traceback (most recent call last):"]
        tb += [f'  File "a.py", line {i}, in func_{i}' for i in range(1, 41)]
        tb.append("ValueError: 坏掉了")
        out, _ = compress.compress("\n".join(tb), "log")
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("Traceback"))
        self.assertIn("func_1", out)
        self.assertNotIn("func_20", out)
        self.assertIn("…省略", out)
        self.assertIn("ValueError: 坏掉了", out)
        self.assertEqual(len(lines), 8 + 1 + 8)

    def test_log_over_200_lines_keeps_head40_tail20(self):
        lines = [f"日志行 {i:03d}" for i in range(250)]
        out, meta = compress.compress("\n".join(lines), "log")
        out_lines = out.splitlines()
        self.assertEqual(len(out_lines), 40 + 1 + 20)
        self.assertEqual(out_lines[0], "日志行 000")
        self.assertEqual(out_lines[39], "日志行 039")
        self.assertIn("…省略 190 行…", out)
        self.assertEqual(out_lines[-1], "日志行 249")
        self.assertLess(meta["comp_chars"], meta["orig_chars"])

    def test_json_array_and_object(self):
        arr = [
            {"id": i, "name": "名字" * 40, "items": list(range(i + 1))}
            for i in range(30)
        ]
        arr_text = json.dumps(arr, ensure_ascii=False)
        out, meta = compress.compress(arr_text, "auto")
        self.assertEqual(meta["kind"], "json")
        self.assertIn("共 30 条", out)
        self.assertIn("1. ", out)
        self.assertIn("2. ", out)
        self.assertNotIn("3. ", out)
        self.assertIn("已省略", out)
        self.assertLess(len(out), len(arr_text))
        # 每条样例也被截短
        for line in out.splitlines()[1:3]:
            self.assertLessEqual(len(line), 130)

        obj = {
            "ok": True,
            "count": 7,
            "nested": {"a": 1, "b": 2},
            "list": [1, 2, 3, 4],
            "long_text": "甲" * 200,
            "nothing": None,
        }
        obj_text = json.dumps(obj, ensure_ascii=False)
        out2, meta2 = compress.compress(obj_text, "json")
        self.assertEqual(meta2["kind"], "json")
        self.assertIn("共 6 条", out2)
        self.assertIn("ok: bool", out2)
        self.assertIn("count: int", out2)
        self.assertIn("nested: dict", out2)
        self.assertIn("list: list", out2)
        self.assertIn("nothing: null", out2)
        self.assertIn("long_text: str", out2)
        self.assertIn("甲" * 80, out2)
        self.assertNotIn("甲" * 81, out2)
        self.assertLess(len(out2), len(obj_text))

    def test_csv_and_tsv(self):
        rows = ["name,age,city"]
        rows += [f"用户{i},{20 + i},城市{i}" for i in range(12)]
        text = "\n".join(rows)
        out, meta = compress.compress(text, "auto")
        self.assertEqual(meta["kind"], "csv")
        lines = out.splitlines()
        self.assertEqual(lines[0], "name,age,city")
        self.assertIn("用户0,20,城市0", out)
        self.assertIn("用户4,24,城市4", out)
        self.assertNotIn("用户7,27,城市7", out)
        self.assertIn("共 12 行", out)
        self.assertLess(len(out), len(text))

        tsv_rows = ["id\tvalue"] + [f"{i}\tv{i}" for i in range(8)]
        tsv_text = "\n".join(tsv_rows)
        out2, meta2 = compress.compress(tsv_text, "tsv")
        self.assertEqual(meta2["kind"], "tsv")
        self.assertIn("id\tvalue", out2)
        self.assertIn("共 8 行", out2)
        self.assertNotIn("5\tv5", out2)

    def test_long_text_head_tail_configurable(self):
        text = "".join(chr(ord("a") + (i % 26)) for i in range(1000))
        out, meta = compress.compress(text, "long", head_ratio=0.2, tail_ratio=0.2)
        self.assertEqual(meta["kind"], "long")
        self.assertTrue(out.startswith(text[:200]))
        self.assertTrue(out.endswith(text[-200:]))
        self.assertIn("…省略 600 字…", out)
        self.assertLess(len(out), len(text))

        out_cfg, _ = compress.compress(text, "long", cfg={"head_ratio": 0.3})
        self.assertTrue(out_cfg.startswith(text[:300]))
        self.assertTrue(out_cfg.endswith(text[-300:]))

    def test_diff_keeps_headers_and_folded_counts(self):
        diff = "\n".join(
            [
                "diff --git a/a.py b/a.py",
                "index 111..222 100644",
                "--- a/a.py",
                "+++ b/a.py",
                "@@ -1,3 +1,4 @@",
                " line1",
                "-old line",
                "+new line 1",
                "+new line 2",
                " line3",
                *[f"+extra added line {i}" for i in range(20)],
                "diff --git a/b.py b/b.py",
                "--- a/b.py",
                "+++ b/b.py",
                "@@ -1,2 +1,1 @@",
                "-deleted line",
                " keep",
            ]
        )
        out, meta = compress.compress(diff, "auto")
        self.assertEqual(meta["kind"], "diff")
        self.assertIn("diff --git a/a.py b/a.py", out)
        self.assertIn("--- a/a.py", out)
        self.assertIn("+++ b/a.py", out)
        self.assertIn("@@ -1,3 +1,4 @@", out)
        self.assertIn("diff --git a/b.py b/b.py", out)
        self.assertIn("+22 -1 行", out)
        self.assertIn("+0 -1 行", out)
        self.assertNotIn("+new line 1", out)
        self.assertNotIn("-deleted line", out)
        self.assertLess(len(out), len(diff))

    def test_meta_numbers_match(self):
        text = "\n".join(["重复日志甲乙丙"] * 12)
        out, meta = compress.compress(text, "log")
        self.assertEqual(meta["orig_chars"], len(text))
        self.assertEqual(meta["comp_chars"], len(out))
        self.assertEqual(meta["orig_tokens"], compress.estimate_tokens(text))
        self.assertEqual(meta["comp_tokens"], compress.estimate_tokens(out))
        self.assertEqual(meta["saved_tokens"], meta["orig_tokens"] - meta["comp_tokens"])
        self.assertEqual(
            meta["saved_percent"],
            round((meta["orig_chars"] - meta["comp_chars"]) / meta["orig_chars"] * 100, 1),
        )
        self.assertIn("口径", meta["token_note"])
        self.assertIn("1 字≈1 token", meta["token_note"])


# ---------------------------------------------------------------------------
# ③ 原文回查 / 上限 / 统计 / 设置 / 迁移
# ---------------------------------------------------------------------------

class CompressStorageTest(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test.db"
        self.conn = db.connect(self.db_path)

    def tearDown(self):
        self.conn.close()
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def test_original_lookup_and_stats(self):
        tid = db.create_task(self.conn, "压缩任务")
        text = "\n".join(["重复的一行日志"] * 30)
        out, meta, item_id = compress.compress_and_store(
            self.conn, text, task_id=tid, kind="auto"
        )
        self.assertIsNotNone(item_id)
        self.assertLess(len(out), len(text))
        item = db.get_compress_item(self.conn, item_id)
        self.assertEqual(item["original"], text)
        self.assertEqual(item["compressed"], out)
        self.assertEqual(item["task_id"], tid)
        self.assertEqual(item["orig_chars"], len(text))
        self.assertEqual(item["comp_chars"], len(out))

        text2 = "a\n" * 100
        _, _, item_id2 = compress.compress_and_store(
            self.conn, text2, task_id=tid, kind="log"
        )
        self.assertIsNotNone(item_id2)
        stats = db.compress_stats(self.conn, tid)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["orig_chars"], len(text) + len(text2))
        self.assertEqual(
            stats["comp_chars"],
            db.get_compress_item(self.conn, item_id)["comp_chars"]
            + db.get_compress_item(self.conn, item_id2)["comp_chars"],
        )
        expected_pct = round(stats["saved_chars"] / stats["orig_chars"] * 100, 1)
        self.assertEqual(stats["saved_percent"], expected_pct)
        self.assertGreater(stats["saved_tokens"], 0)

    def test_oversize_original_truncated_with_note(self):
        oversized = "x" * (compress.MAX_ORIGINAL_BYTES + 1024)
        item_id = db.save_compress_item(
            self.conn,
            task_id="t_big",
            kind="log",
            original=oversized,
            compressed="短文本",
            orig_chars=len(oversized),
            comp_chars=3,
        )
        item = db.get_compress_item(self.conn, item_id)
        self.assertTrue(item["truncated"])
        self.assertLessEqual(len(item["original"].encode("utf-8")), compress.MAX_ORIGINAL_BYTES)
        self.assertIn("截断", item["original"])

    def test_table_keeps_latest_5000_items(self):
        for i in range(db.COMPRESS_MAX_ITEMS + 5):
            db.save_compress_item(
                self.conn,
                task_id="t_many",
                kind="log",
                original=f"原文 {i}",
                compressed=f"压 {i}",
                orig_chars=3,
                comp_chars=3,
            )
        count = self.conn.execute("SELECT COUNT(*) FROM compress_items").fetchone()[0]
        self.assertEqual(count, db.COMPRESS_MAX_ITEMS)
        oldest = self.conn.execute("SELECT MIN(id) FROM compress_items").fetchone()[0]
        newest = self.conn.execute("SELECT MAX(id) FROM compress_items").fetchone()[0]
        self.assertEqual(newest - oldest + 1, db.COMPRESS_MAX_ITEMS)
        self.assertIsNone(
            self.conn.execute(
                "SELECT id FROM compress_items WHERE original='原文 0'"
            ).fetchone()
        )

    def test_setting_default_on_global_off_and_task_off(self):
        snap = compress.get_setting()
        self.assertTrue(snap["enabled"])
        self.assertTrue(snap["effective_enabled"])

        long_prompt = "很长的输入。" * 1000  # 超过 4000 字才走提示词压缩
        self.assertLess(len(compress.compress_for_model(long_prompt)), len(long_prompt))

        compress.set_setting(False)
        self.assertFalse(compress.get_setting()["enabled"])
        self.assertEqual(compress.compress_for_model(long_prompt), long_prompt)
        out, _, item_id = compress.compress_and_store(
            self.conn, "\n".join(["重复"] * 50), task_id="t1"
        )
        self.assertIsNone(item_id)
        self.assertIn("重复", out)

        compress.set_setting(True)
        compress.set_setting(False, task_id="t_off")
        snap_off = compress.get_setting("t_off")
        self.assertTrue(snap_off["global_enabled"])
        self.assertFalse(snap_off["effective_enabled"])
        self.assertTrue(snap_off["task_disabled"])
        self.assertTrue(compress.get_setting("t_on")["effective_enabled"])
        self.assertEqual(compress.compress_for_model(long_prompt, task_id="t_off"), long_prompt)
        self.assertLess(
            len(compress.compress_for_model(long_prompt, task_id="t_on")),
            len(long_prompt),
        )
        # 按任务重新打开就是跟随总开关
        compress.set_setting(True, task_id="t_off")
        self.assertTrue(compress.get_setting("t_off")["effective_enabled"])
        self.assertFalse(compress.get_setting("t_off")["task_disabled"])

    def test_migrate_v9_database_to_v10_keeps_data(self):
        old_path = self.home / "old.db"
        raw = sqlite3.connect(str(old_path))
        raw.row_factory = sqlite3.Row
        try:
            for ver, sql in db.MIGRATIONS:
                if ver > 9:
                    break
                raw.executescript(sql)
                raw.execute(f"PRAGMA user_version = {ver}")
            raw.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            raw.execute(
                "INSERT INTO tasks(id, session_id, title, prompt, status, created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("t_old", "s_old", "老任务", "老任务内容", "done", 1001),
            )
            raw.execute(
                "INSERT INTO remote_hosts(id, name, address, port, username, auth_type,"
                " key_path, credential_ref, note, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("h_old", "老主机", "203.0.113.9", 22, "root", "key", "", "", "", 1002, 1002),
            )
            raw.commit()
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 9)
        finally:
            raw.close()

        conn = db.connect(old_path)
        try:
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertIn("compress_items", tables)
            self.assertEqual(db.get_session(conn, "s_old")["title"], "老会话")
            self.assertEqual(db.get_task(conn, "t_old")["prompt"], "老任务内容")
            self.assertEqual(db.get_remote_host(conn, "h_old")["name"], "老主机")
            item_id = db.save_compress_item(
                conn, "t_old", "log", "原文", "压缩", 2, 2
            )
            self.assertEqual(db.get_compress_item(conn, item_id)["original"], "原文")
            db.init_db(conn)
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# ⑤ 垫片
# ---------------------------------------------------------------------------

class ShimTest(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "shim.db"
        conn = db.connect(self.db_path)
        conn.close()
        self.shell = compress.ensure_shims()["bash"] or shutil.which("bash") or shutil.which("sh") or "/bin/sh"

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def _env(self, task_id="t_shim"):
        return compress.build_shim_env(
            dict(os.environ), task_id=task_id, db_path=self.db_path, kind="auto"
        )

    def _run(self, env, pycode, shell_name=None):
        # 把要跑的一段 python 写进文件，命令行里只留两个带双引号的路径：
        # Windows 上 cmd.exe / .cmd 垫片 / Git bash 三层对单引号转义处理不一样，写在行内会被吃坏
        case = self.home / "shim_case.py"
        case.write_text(pycode, encoding="utf-8")
        if os.name == "nt":
            # 落到 cmd.exe 用本机反斜杠路径，而且别加引号（.cmd 再套一层 cmd 会把引号当命令名）；
            # 落到 Git bash 得用正斜杠并加引号（反斜杠在 bash 里是转义符）
            real = compress._resolve_real_shell("bash").lower()
            if real.endswith("cmd.exe"):
                py_p, case_p = sys.executable, str(case)
                cmd = f"{py_p} {case_p}"
            else:
                py_p, case_p = Path(sys.executable).as_posix(), Path(case).as_posix()
                cmd = f'"{py_p}" "{case_p}"'
        else:
            py_p, case_p = sys.executable, str(case)
            cmd = f'"{py_p}" "{case_p}"'
        shell = shell_name or env.get("SHELL") or self.shell
        return subprocess.run(
            [shell, "-c", cmd],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )

    def test_shim_compresses_stdout_and_original_lookup(self):
        env = self._env("t_shim")
        self.assertEqual(env["AR_COMPRESS_TASK_ID"], "t_shim")
        code = (
            "for i in range(40):\n"
            "    print('重复日志行 abcdef')\n"
            "print('最后一行正常输出')\n"
        )
        proc = self._run(env, code)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(len(proc.stdout), 400)
        self.assertIn("×40", proc.stdout)
        self.assertIn("最后一行正常输出", proc.stdout)
        conn = db.connect(self.db_path)
        try:
            rows = db.list_compress_items(conn, task_id="t_shim")
            self.assertEqual(len(rows), 1)
            item = db.get_compress_item(conn, rows[0]["id"])
            self.assertEqual(item["original"].count("重复日志行 abcdef"), 40)
            self.assertLess(item["comp_chars"], item["orig_chars"])
            self.assertEqual(item["original"].strip().splitlines()[-1], "最后一行正常输出")
        finally:
            conn.close()

    def test_shim_nonzero_exit_keeps_error(self):
        env = self._env("t_fail")
        code = (
            "import sys\n"
            "for i in range(30):\n"
            "    print('循环输出行')\n"
            "sys.stderr.write('错误：数据库连接失败\\n')\n"
            "sys.stderr.write('Traceback (most recent call last):\\n')\n"
            "for i in range(30):\n"
            "    sys.stderr.write('  File \"a.py\", line %d\\n' % i)\n"
            "sys.stderr.write('RuntimeError: 真正的报错\\n')\n"
            "sys.exit(7)\n"
        )
        proc = self._run(env, code)
        self.assertEqual(proc.returncode, 7)
        self.assertLess(len(proc.stdout), 300)
        self.assertIn("×30", proc.stdout)
        self.assertIn("错误：数据库连接失败", proc.stderr)
        self.assertIn("真正的报错", proc.stderr)
        self.assertLess(len(proc.stderr), 1200)

    def test_shim_respects_global_and_task_switches(self):
        compress.set_setting(False)
        env = self._env("t_off_global")
        self.assertNotIn("AR_COMPRESS_TASK_ID", env)
        code = "for i in range(30):\n    print('不压缩的重复行')\n"
        proc = self._run(env, code, shell_name=self.shell)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.count("不压缩的重复行"), 30)

        compress.set_setting(True)
        compress.set_setting(False, task_id="t_off_task")
        env_on = self._env("t_on")
        env_task_off = self._env("t_off_task")
        # 即使带着 AR_COMPRESS_TASK_ID 去跑旧垫片环境，垫片也会按任务设置透传原文
        proc2 = self._run(env_task_off, code, shell_name=self.shell)
        self.assertEqual(proc2.stdout.count("不压缩的重复行"), 30)

        env_forced = dict(env_on)
        env_forced["AR_COMPRESS_TASK_ID"] = "t_off_task"
        env_forced["AR_COMPRESS_DB"] = str(self.db_path)
        proc3 = self._run(env_forced, code)
        self.assertEqual(proc3.stdout.count("不压缩的重复行"), 30)
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.compress_stats(conn, "t_off_task")["count"], 0)
        finally:
            conn.close()

    def test_build_env_prepends_path_and_generates_windows_wrappers(self):
        env = self._env("t_env")
        info = compress.ensure_shims()
        shim_path = info["dir"]
        self.assertEqual(env["PATH"].split(os.pathsep)[0], shim_path)
        self.assertEqual(env["SHELL"], info["bash"])
        self.assertEqual(env["AR_COMPRESS_KIND"], "auto")
        self.assertTrue(env.get("AR_COMPRESS_CFG"))
        self.assertEqual(env["AR_COMPRESS_DB"], str(self.db_path))
        self.assertTrue((Path(shim_path) / "bash").exists())
        self.assertTrue((Path(shim_path) / "sh").exists())
        self.assertTrue((Path(shim_path) / "bash.cmd").exists())
        self.assertTrue((Path(shim_path) / "sh.cmd").exists())
        self.assertTrue((Path(shim_path) / "ar_shim.py").exists())
        cmd_text = (Path(shim_path) / "bash.cmd").read_text(encoding="utf-8")
        self.assertIn("AR_COMPRESS_SHELL_NAME=bash", cmd_text)
        self.assertIn("ar_shim.py", cmd_text)
        posix_text = (Path(shim_path) / "bash").read_text(encoding="utf-8")
        self.assertTrue(posix_text.startswith("#!"))
        self.assertIn("compress.shim_entry", posix_text)


# ---------------------------------------------------------------------------
# ④ Web 接口：开关 / 原文 / 统计
# ---------------------------------------------------------------------------

class CompressWebTest(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "web.db"
        self.server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        finally:
            if self._old_home is None:
                os.environ.pop("AGENT_ROUTER_HOME", None)
            else:
                os.environ["AGENT_ROUTER_HOME"] = self._old_home
            gc.collect()
            self.tmp.cleanup()

    def request(self, method, path, payload=None):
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
            data = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, data
        finally:
            conn.close()

    def test_setting_api_default_and_toggles(self):
        status, data = self.request("GET", "/api/compress/setting")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["enabled"])

        status, data = self.request("POST", "/api/compress/setting", {"enabled": False})
        self.assertEqual(status, 200, data)
        self.assertFalse(data["enabled"])
        self.assertFalse(data["effective_enabled"])
        status, data = self.request("GET", "/api/compress/setting")
        self.assertFalse(data["enabled"])

        status, data = self.request("POST", "/api/compress/setting", {"enabled": True})
        self.assertTrue(data["enabled"])

        conn = db.connect(self.db_path)
        try:
            tid = db.create_task(conn, "任务甲")
            other = db.create_task(conn, "任务乙")
        finally:
            conn.close()
        status, data = self.request(
            "POST", "/api/compress/setting", {"task_id": tid, "enabled": False}
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["global_enabled"])
        self.assertFalse(data["effective_enabled"])
        self.assertTrue(data["task_disabled"])
        status, data = self.request("GET", f"/api/compress/setting?task_id={tid}")
        self.assertFalse(data["effective_enabled"])
        status, data = self.request("GET", f"/api/compress/setting?task_id={other}")
        self.assertTrue(data["effective_enabled"])
        status, data = self.request(
            "POST", "/api/compress/setting", {"task_id": tid, "enabled": True}
        )
        self.assertTrue(data["effective_enabled"])
        self.assertFalse(data["task_disabled"])

        status, _ = self.request("POST", "/api/compress/setting", {"enabled": "no"})
        self.assertEqual(status, 400)
        status, data = self.request(
            "POST", "/api/compress/setting", {"task_id": "t_nope", "enabled": False}
        )
        self.assertEqual(status, 200, data)
        self.assertFalse(data["effective_enabled"])

    def test_item_stats_items_and_task_detail(self):
        conn = db.connect(self.db_path)
        try:
            tid = db.create_task(conn, "任务原文")
            original = "\n".join(["重复日志"] * 20)
            out, meta, item_id = compress.compress_and_store(
                conn, original, task_id=tid, kind="auto"
            )
        finally:
            conn.close()

        status, data = self.request("GET", f"/api/compress/item?id={item_id}")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["original"], original)
        self.assertEqual(data["compressed"], out)
        self.assertEqual(data["item"]["original"], original)

        status, data = self.request("GET", f"/api/compress/stats?task_id={tid}")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["orig_chars"], len(original))
        self.assertEqual(data["comp_chars"], len(out))
        self.assertGreater(data["saved_percent"], 0)
        self.assertEqual(data["stats"]["count"], 1)
        self.assertEqual(len(data["recent"]), 1)

        status, data = self.request("GET", f"/api/compress/items?task_id={tid}")
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["id"], item_id)

        status, data = self.request("GET", f"/api/tasks/{tid}")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["compress_stats"]["count"], 1)
        self.assertTrue(data["task"]["compress_enabled"])

        status, _ = self.request("GET", "/api/compress/item?id=999999")
        self.assertEqual(status, 404)
        status, _ = self.request("GET", "/api/compress/item?id=abc")
        self.assertEqual(status, 400)

    def test_disable_stops_compression_global_and_per_task(self):
        conn = db.connect(self.db_path)
        try:
            tid = db.create_task(conn, "关压缩任务")
            other = db.create_task(conn, "别任务")
            text = "\n".join(["重复行 x"] * 40)
            self.request("POST", "/api/compress/setting", {"task_id": tid, "enabled": False})
            out, _, item_id = compress.compress_and_store(conn, text, task_id=tid)
            self.assertEqual(out, text)
            self.assertIsNone(item_id)
            # 别的任务照常压
            out2, _, item_id2 = compress.compress_and_store(conn, text, task_id=other)
            self.assertLess(len(out2), len(text))
            self.assertIsNotNone(item_id2)
            # 总开关关掉后所有任务都不压
            compress.set_setting(False)
            out3, _, item_id3 = compress.compress_and_store(conn, text, task_id=other)
            self.assertEqual(out3, text)
            self.assertIsNone(item_id3)
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# ⑥ 集成：fake_cli 开/关压缩各跑一次
# ---------------------------------------------------------------------------

class CompressIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {
            key: os.environ.get(key)
            for key in ("AGENT_ROUTER_HOME", "SHELL", "FAKE_CLI_LOG")
        }
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ.pop("FAKE_CLI_LOG", None)
        real_shell = shutil.which("bash") or shutil.which("sh") or "/bin/sh"
        os.environ["SHELL"] = real_shell
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        conn = db.connect(self.db_path)
        conn.close()

    def tearDown(self):
        deadline = time.monotonic() + 5
        while (executor.active_task_ids() or executor.queued_task_ids()) and time.monotonic() < deadline:
            time.sleep(0.05)
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()

    def wait_task(self, tid, timeout=15.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            conn = db.connect(self.db_path)
            try:
                task = db.get_task(conn, tid)
            finally:
                conn.close()
            if task:
                last = task
                if task["status"] not in ("queued", "running"):
                    return task
            time.sleep(0.05)
        raise AssertionError(f"任务超时未结束：{last}")

    def _received_chars(self, task):
        m = re.search(r"收到\s+(\d+)\s+字符", task.get("final_answer") or "")
        self.assertIsNotNone(m, task.get("final_answer"))
        return int(m.group(1))

    def test_on_off_compression_differs_in_chars_and_tokens(self):
        tid_on = executor.start_task(
            self.db_path, "压缩测试", cli=str(self.claude_py), mode="只读"
        )
        task_on = self.wait_task(tid_on)
        self.assertEqual(task_on["status"], "done", task_on)
        conn = db.connect(self.db_path)
        try:
            stats_on = db.compress_stats(conn, tid_on)
            items_on = db.list_compress_items(conn, task_id=tid_on)
            item_on = db.get_compress_item(conn, items_on[0]["id"]) if items_on else None
        finally:
            conn.close()
        self.assertGreaterEqual(stats_on["count"], 1)
        self.assertGreater(stats_on["orig_chars"], stats_on["comp_chars"])
        self.assertIsNotNone(item_on)
        self.assertGreaterEqual(item_on["original"].count("重复日志行"), 30)

        compress.set_setting(False)
        tid_off = executor.start_task(
            self.db_path, "压缩测试", cli=str(self.claude_py), mode="只读"
        )
        task_off = self.wait_task(tid_off)
        self.assertEqual(task_off["status"], "done", task_off)
        conn = db.connect(self.db_path)
        try:
            stats_off = db.compress_stats(conn, tid_off)
        finally:
            conn.close()
        self.assertEqual(stats_off["count"], 0)

        chars_on = self._received_chars(task_on)
        chars_off = self._received_chars(task_off)
        self.assertGreater(chars_off, chars_on * 2)
        self.assertLess(task_on["tokens_in"], task_off["tokens_in"])


if __name__ == "__main__":
    unittest.main()
