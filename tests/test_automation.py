"""T18 验收：自动化（定时/事件触发、调度器、模板、记忆文件、接口与迁移）。

全部不联网，用 tests/fake_cli.py 当命令行智能体；每个测试独立临时
AGENT_ROUTER_HOME / 数据库。
"""

from __future__ import annotations

import gc
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import automation, db, executor, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")


def wait_task(db_path, task_id: str, timeout: float = 15.0) -> dict:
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


def wait_run(db_path, run_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        conn = db.connect(db_path)
        try:
            run = automation.get_run(conn, run_id)
        finally:
            conn.close()
        if run:
            last = run
            if run["status"] not in ("running",):
                return run
        time.sleep(0.05)
    raise AssertionError(f"运行记录没有在 {timeout} 秒内结束：{last}")


def wait_until(check, timeout: float = 10.0, message: str = "条件"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = check()
        if last:
            return last
        time.sleep(0.05)
    raise AssertionError(f"{message} 在 {timeout} 秒内没有满足")


class FakeCliMixin:
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self._old_log = os.environ.get("FAKE_CLI_LOG")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        self.log_path = self.home / "fake_cli.log"
        os.environ["FAKE_CLI_LOG"] = str(self.log_path)
        self.project_dir = self.home / "project"
        self.project_dir.mkdir()

    def tearDown(self):
        deadline = time.monotonic() + 5
        while executor.active_task_ids() and time.monotonic() < deadline:
            time.sleep(0.05)
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        if self._old_log is None:
            os.environ.pop("FAKE_CLI_LOG", None)
        else:
            os.environ["FAKE_CLI_LOG"] = self._old_log
        gc.collect()
        self.tmp.cleanup()

    def read_cli_prompts(self) -> list[str]:
        if not self.log_path.exists():
            return []
        lines = self.log_path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines:
            try:
                out.append(json.loads(line).get("prompt") or "")
            except (ValueError, TypeError):
                continue
        return out

    def job_with(self, conn, **kwargs):
        base = {
            "name": "测试任务",
            "prompt": "自动化正常任务",
            "project_dir": "",
            "cli": str(self.claude_py),
            "voice_level": "normal",
            "trigger_type": "schedule",
            "rule": "每天 09:30",
            "now_dt": datetime(2026, 1, 5, 9, 0),
        }
        base.update(kwargs)
        return automation.create_job(conn, **base)


# ---------------------------------------------------------------------------
# ① 规则解析 + ② next_runs 给 5 个时间
# ---------------------------------------------------------------------------


class RuleParseTest(unittest.TestCase):
    def test_chinese_and_cron_rules_match_expected_times(self):
        base = datetime(2026, 1, 5, 10, 0)  # 周一
        cases = [
            ("每天 09:30", datetime(2026, 1, 6, 9, 30)),
            ("每周一 08:00", datetime(2026, 1, 12, 8, 0)),
            ("每 15 分钟", datetime(2026, 1, 5, 10, 15)),
            ("每小时", datetime(2026, 1, 5, 11, 0)),
            ("工作日 09:00", datetime(2026, 1, 6, 9, 0)),
            ("30 9 * * *", datetime(2026, 1, 6, 9, 30)),
            ("*/5 * * * *", datetime(2026, 1, 5, 10, 5)),
            ("0 8 * * 1-5", datetime(2026, 1, 6, 8, 0)),
        ]
        for rule_text, expected in cases:
            with self.subTest(rule=rule_text):
                rule = automation.parse_rule(rule_text)
                self.assertEqual(rule.next_after(base), expected)

        # 工作日跳过周末：周五 09:00 之后是下周一
        rule = automation.parse_rule("工作日 09:00")
        self.assertEqual(
            rule.next_after(datetime(2026, 1, 9, 10, 0)),
            datetime(2026, 1, 12, 9, 0),
        )
        # 每 15 分钟严格间隔 15 分钟
        every = automation.parse_rule("每 15 分钟")
        t1 = every.next_after(base)
        t2 = every.next_after(t1)
        self.assertEqual((t2 - t1).total_seconds(), 15 * 60)
        # cron 周日 0 和 7 等价
        self.assertEqual(
            automation.parse_rule("0 7 * * 7").next_after(datetime(2026, 1, 5, 10, 0)),
            datetime(2026, 1, 11, 7, 0),
        )

    def test_invalid_rules_report_chinese_errors(self):
        bad_rules = [
            "",
            "随便写",
            "每天 25:00",
            "每天 09:99",
            "每周八 08:00",
            "每 0 分钟",
            "每月 1 号",
            "60 * * * *",
            "0 24 * * *",
            "0 0 32 * *",
            "0 0 * 13 *",
            "0 0 * * 8",
            "0 0 31 2 *",
            "* * *",
        ]
        for rule in bad_rules:
            with self.subTest(rule=rule):
                with self.assertRaises(ValueError) as ctx:
                    automation.parse_rule(rule)
                msg = str(ctx.exception)
                self.assertTrue(
                    any("一" <= ch <= "鿿" for ch in msg),
                    f"报错应该是中文：{msg}",
                )

    def test_next_runs_returns_five_times(self):
        times = automation.next_runs(
            "每天 09:30", after=datetime(2026, 1, 5, 10, 0), count=5
        )
        self.assertEqual(len(times), 5)
        self.assertEqual(
            [automation.format_dt(t) for t in times],
            [
                "2026-01-06 09:30",
                "2026-01-07 09:30",
                "2026-01-08 09:30",
                "2026-01-09 09:30",
                "2026-01-10 09:30",
            ],
        )
        every = automation.next_runs(
            "每 15 分钟", after=datetime(2026, 1, 5, 10, 0), count=5
        )
        self.assertEqual(len(every), 5)
        self.assertEqual(
            [automation.format_dt(t) for t in every],
            [
                "2026-01-05 10:15",
                "2026-01-05 10:30",
                "2026-01-05 10:45",
                "2026-01-05 11:00",
                "2026-01-05 11:15",
            ],
        )


# ---------------------------------------------------------------------------
# ③ 调度器：注入时钟、只派一次、同分钟不重复、停用不跑、错过记一条
# ---------------------------------------------------------------------------


class SchedulerTest(FakeCliMixin, unittest.TestCase):
    def test_due_runs_once_and_not_twice_in_same_minute(self):
        conn = db.connect(self.db_path)
        try:
            job_id = self.job_with(
                conn, name="九点半任务", prompt="定时成功任务",
                rule="每天 09:30", now_dt=datetime(2026, 1, 5, 9, 0),
            )
        finally:
            conn.close()
        clock_now = {"now": datetime(2026, 1, 5, 9, 29)}
        sched = automation.Scheduler(self.db_path, clock=lambda: clock_now["now"])

        # 没到点不跑
        self.assertEqual(sched.tick(), [])
        clock_now["now"] = datetime(2026, 1, 5, 9, 30)
        actions = sched.tick()
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["action"], "ran")
        task_id = actions[0]["task_id"]
        self.assertTrue(task_id)

        # 同一分钟再 tick，不允许重复触发
        clock_now["now"] = datetime(2026, 1, 5, 9, 30, 20)
        self.assertEqual(sched.tick(), [])
        clock_now["now"] = datetime(2026, 1, 5, 9, 30, 45)
        self.assertEqual(sched.tick(), [])

        conn = db.connect(self.db_path)
        try:
            runs = automation.list_runs(conn, job_id)
            self.assertEqual(len(runs), 1)
            job = automation.get_job(conn, job_id)
            self.assertEqual(
                automation.format_ts(job["next_run_at"]), "2026-01-06 09:30"
            )
        finally:
            conn.close()
        task = wait_task(self.db_path, task_id)
        self.assertEqual(task["status"], "done")
        conn = db.connect(self.db_path)
        try:
            tasks = db.list_tasks(conn)
            self.assertEqual(len(tasks), 1)
            sid = tasks[0]["session_id"]
            msgs = db.list_messages(conn, sid)
            self.assertEqual([m["role"] for m in msgs][:2], ["user", "assistant"])
        finally:
            conn.close()

    def test_disabled_job_does_not_run(self):
        conn = db.connect(self.db_path)
        try:
            job_id = self.job_with(
                conn, name="停用任务", prompt="停用不该跑",
                rule="每天 09:30", now_dt=datetime(2026, 1, 5, 9, 0),
            )
            automation.toggle_job(conn, job_id, False)
        finally:
            conn.close()
        sched = automation.Scheduler(self.db_path)
        actions = sched.tick(now=datetime(2026, 1, 5, 9, 30))
        self.assertEqual(actions, [])
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(automation.list_runs(conn, job_id), [])
            self.assertEqual(db.list_tasks(conn), [])
        finally:
            conn.close()

    def test_missed_occurrence_recorded_not_caught_up(self):
        conn = db.connect(self.db_path)
        try:
            job_id = self.job_with(
                conn, name="错过任务", prompt="错过不该跑",
                rule="每天 09:30", now_dt=datetime(2026, 1, 5, 9, 0),
            )
        finally:
            conn.close()
        sched = automation.Scheduler(self.db_path)
        # 服务 11:00 才重启，09:30 已经错过
        actions = sched.tick(now=datetime(2026, 1, 5, 11, 0))
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["action"], "missed")
        conn = db.connect(self.db_path)
        try:
            runs = automation.list_runs(conn, job_id)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["status"], "missed")
            self.assertIn("错过", runs[0]["result"])
            self.assertEqual(db.list_tasks(conn), [])
            job = automation.get_job(conn, job_id)
            self.assertEqual(job["last_status"], "missed")
            self.assertEqual(
                automation.format_ts(job["next_run_at"]), "2026-01-06 09:30"
            )
        finally:
            conn.close()
        # 下一轮 tick 不会补跑，也不会重复记错过
        self.assertEqual(sched.tick(now=datetime(2026, 1, 5, 11, 1)), [])
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(len(automation.list_runs(conn, job_id)), 1)
            self.assertEqual(db.list_tasks(conn), [])
        finally:
            conn.close()

    def test_tick_now_parameter_overrides_clock(self):
        conn = db.connect(self.db_path)
        try:
            job_id = self.job_with(
                conn, name="参数时钟", prompt="参数时钟任务",
                rule="每小时", now_dt=datetime(2026, 1, 5, 9, 0),
            )
        finally:
            conn.close()
        # clock 给一个不相干的时间，用 tick(now=...) 注入到 10:00
        sched = automation.Scheduler(self.db_path, clock=lambda: datetime(2020, 1, 1))
        actions = sched.tick(now=datetime(2026, 1, 5, 10, 0))
        self.assertEqual(len(actions), 1)
        self.assertTrue(actions[0]["task_id"])
        wait_task(self.db_path, actions[0]["task_id"])


# ---------------------------------------------------------------------------
# ④ 模板 CRUD + 从模板起任务
# ---------------------------------------------------------------------------


class TemplateTest(FakeCliMixin, unittest.TestCase):
    def test_presets_and_template_crud_run(self):
        conn = db.connect(self.db_path)
        try:
            templates = automation.list_templates(conn)
            names = [t["name"] for t in templates]
            for expected in ("逐步检查待办", "跑一遍测试并总结失败", "整理今天改动说明"):
                self.assertIn(expected, names)
            self.assertEqual(len(templates), 3)

            tpl_id = automation.create_template(
                conn,
                name="自定义模板",
                description="说明",
                project_dir=str(self.project_dir),
                prompt="模板正常任务",
                cli=str(self.claude_py),
                use_memory=False,
            )
            tpl = automation.get_template(conn, tpl_id)
            self.assertEqual(tpl["name"], "自定义模板")
            self.assertFalse(tpl["use_memory"])
            self.assertEqual(tpl["run_count"], 0)

            automation.update_template(
                conn, tpl_id, name="改过的模板", description="新说明", use_memory=True
            )
            tpl = automation.get_template(conn, tpl_id)
            self.assertEqual(tpl["name"], "改过的模板")
            self.assertTrue(tpl["use_memory"])
            self.assertEqual(len(automation.list_templates(conn)), 4)
        finally:
            conn.close()

        res = automation.run_template(self.db_path, tpl_id)
        self.assertTrue(res["task_id"])
        self.assertEqual(res["run_count"], 1)
        task = wait_task(self.db_path, res["task_id"])
        self.assertEqual(task["status"], "done", task)
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(automation.get_template(conn, tpl_id)["run_count"], 1)
            ids = [t["id"] for t in db.list_tasks(conn)]
            self.assertIn(res["task_id"], ids)
            self.assertTrue(automation.delete_template(conn, tpl_id))
            self.assertIsNone(automation.get_template(conn, tpl_id))
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# ⑤ 记忆文件：全局/项目分开、拼到提示词前、限长、关开关不拼
# ---------------------------------------------------------------------------


class MemoryTest(FakeCliMixin, unittest.TestCase):
    def test_global_and_project_memory_are_separate(self):
        automation.save_memory("global", "", "全局约定：先跑测试")
        automation.save_memory("project", str(self.project_dir), "项目约定：用 Python 3.11")
        g = automation.memory_info("global")
        p = automation.memory_info("project", str(self.project_dir))
        self.assertEqual(g["text"], "全局约定：先跑测试")
        self.assertEqual(p["text"], "项目约定：用 Python 3.11")
        self.assertTrue(g["updated_at"] > 0)
        self.assertIn("更新", g["updated_text"])
        self.assertNotEqual(
            automation.memory_file_path("global"),
            automation.memory_file_path("project", str(self.project_dir)),
        )
        self.assertIn("projects", str(automation.memory_file_path("project", str(self.project_dir))))
        # 清空项目不影响全局
        automation.clear_memory("project", str(self.project_dir))
        self.assertEqual(automation.memory_info("project", str(self.project_dir))["text"], "")
        self.assertEqual(automation.memory_info("global")["text"], "全局约定：先跑测试")

    def test_memory_prepended_to_prompt_seen_by_fake_cli(self):
        automation.save_memory("global", "", "长期约定：改动前先读代码")
        automation.save_memory("project", str(self.project_dir), "项目约定：测试命令是 unittest")
        conn = db.connect(self.db_path)
        try:
            job_id = self.job_with(
                conn,
                name="带记忆任务",
                prompt="请检查项目状态",
                project_dir=str(self.project_dir),
                use_memory=True,
            )
        finally:
            conn.close()
        res = automation.run_job(self.db_path, job_id, trigger="manual")
        self.assertTrue(res["task_id"], res)
        wait_task(self.db_path, res["task_id"])
        prompts = self.read_cli_prompts()
        self.assertTrue(prompts, "fake_cli 没有收到提示词")
        prompt = prompts[-1]
        self.assertIn("项目记忆 / 长期约定", prompt)
        self.assertIn("长期约定：改动前先读代码", prompt)
        self.assertIn("项目约定：测试命令是 unittest", prompt)
        self.assertLess(prompt.index("长期约定：改动前先读代码"), prompt.index("请检查项目状态"))
        self.assertLess(prompt.index("项目约定：测试命令是 unittest"), prompt.index("请检查项目状态"))

    def test_memory_limit_and_switch_off(self):
        long_text = "开头标记" + ("甲" * 10000) + "结尾标记"
        automation.save_memory("global", "", long_text)
        prompt = automation.build_task_prompt("原任务", "", enabled=True)
        self.assertIn("开头标记", prompt)
        self.assertNotIn("结尾标记", prompt)
        block = automation.memory_prompt_block("", max_chars=automation.MEMORY_MAX_CHARS)
        body = block.split("\n", 1)[1]
        self.assertLessEqual(len(body), automation.MEMORY_MAX_CHARS)

        # 关掉开关就不拼
        conn = db.connect(self.db_path)
        try:
            job_id = self.job_with(
                conn,
                name="不带记忆任务",
                prompt="关开关任务",
                use_memory=False,
            )
        finally:
            conn.close()
        res = automation.run_job(self.db_path, job_id, trigger="manual")
        wait_task(self.db_path, res["task_id"])
        prompts = self.read_cli_prompts()
        self.assertTrue(prompts)
        self.assertEqual(prompts[-1], "关开关任务")
        self.assertNotIn("开头标记", prompts[-1])


# ---------------------------------------------------------------------------
# ⑥ 事件触发：目录变动（防抖）、任务完成、webhook
# ---------------------------------------------------------------------------


class EventTriggerTest(FakeCliMixin, unittest.TestCase):
    def test_file_change_triggers_once_after_debounce(self):
        watch_dir = self.home / "watch"
        watch_dir.mkdir()
        target = watch_dir / "a.txt"
        target.write_text("v1", encoding="utf-8")
        (watch_dir / "ignore.bin").write_text("x", encoding="utf-8")
        conn = db.connect(self.db_path)
        try:
            job_id = automation.create_job(
                conn,
                name="目录监听",
                prompt="目录变动任务",
                project_dir=str(watch_dir),
                cli=str(self.claude_py),
                trigger_type="event",
                event_type="file_change",
                event_config={"dir": str(watch_dir), "extensions": [".txt"], "debounce_seconds": 2},
                use_memory=False,
            )
        finally:
            conn.close()
        sched = automation.Scheduler(self.db_path)
        self.assertEqual(sched.tick(now=datetime(2026, 1, 5, 10, 0, 0)), [])  # 建基线

        target.write_text("v2 内容变了", encoding="utf-8")
        # 刚变动还在防抖窗口里，不触发
        self.assertEqual(sched.tick(now=datetime(2026, 1, 5, 10, 0, 1)), [])
        # 防抖窗口内又变了一次，重新计时，同一批只算一次
        target.write_text("v3 又变了", encoding="utf-8")
        self.assertEqual(sched.tick(now=datetime(2026, 1, 5, 10, 0, 2)), [])
        actions = sched.tick(now=datetime(2026, 1, 5, 10, 0, 4))
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["action"], "ran")
        task_id = actions[0]["task_id"]
        # 同一批已经触发过，后续 tick 不再触发
        self.assertEqual(sched.tick(now=datetime(2026, 1, 5, 10, 0, 5)), [])
        self.assertEqual(sched.tick(now=datetime(2026, 1, 5, 10, 0, 10)), [])
        wait_task(self.db_path, task_id)
        conn = db.connect(self.db_path)
        try:
            runs = automation.list_runs(conn, job_id)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["trigger"], "file_change")
        finally:
            conn.close()

    def test_task_done_event_triggers_matching_project_rule(self):
        conn = db.connect(self.db_path)
        try:
            job_id = automation.create_job(
                conn,
                name="完成后跟进",
                prompt="完成后跟进正常任务",
                project_dir=str(self.project_dir),
                cli=str(self.claude_py),
                trigger_type="event",
                event_type="task_done",
                use_memory=False,
            )
        finally:
            conn.close()
        tid = executor.start_task(
            self.db_path,
            "普通成功任务",
            cli=str(self.claude_py),
            workdir=str(self.project_dir),
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done")
        conn = db.connect(self.db_path)
        try:
            run = wait_until(
                lambda: next(
                    (r for r in automation.list_runs(conn, job_id) if r.get("task_id")),
                    None,
                ),
                message="任务完成事件没有触发运行记录",
            )
            self.assertEqual(run["trigger"], "task_done")
            self.assertTrue(run["task_id"])
        finally:
            conn.close()
        follow = wait_task(self.db_path, run["task_id"])
        self.assertEqual(follow["status"], "done")
        # 没匹配到项目的事件规则不触发
        other_conn = db.connect(self.db_path)
        try:
            other_job = automation.create_job(
                other_conn,
                name="别的项目",
                prompt="不该触发",
                project_dir=str(self.home / "another-project"),
                cli=str(self.claude_py),
                trigger_type="event",
                event_type="task_done",
                use_memory=False,
            )
        finally:
            other_conn.close()
        automation.on_task_finished(
            self.db_path,
            {"id": "t_dummy", "status": "done", "base_dir": str(self.project_dir), "workdir": str(self.project_dir), "meta": {}},
        )
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(automation.list_runs(conn, other_job), [])
        finally:
            conn.close()

    def test_task_failed_event_triggers(self):
        conn = db.connect(self.db_path)
        try:
            job_id = automation.create_job(
                conn,
                name="失败后处理",
                prompt="异常事件跟进正常任务",
                cli=str(self.claude_py),
                trigger_type="event",
                event_type="task_failed",
                use_memory=False,
            )
        finally:
            conn.close()
        tid = executor.start_task(
            self.db_path, "会失败的任务", cli=str(self.claude_py), workdir=""
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "failed")
        conn = db.connect(self.db_path)
        try:
            run = wait_until(
                lambda: next(
                    (r for r in automation.list_runs(conn, job_id) if r.get("task_id")),
                    None,
                ),
                message="任务失败事件没有触发",
            )
            self.assertEqual(run["trigger"], "task_failed")
        finally:
            conn.close()
        wait_task(self.db_path, run["task_id"])

    def test_webhook_token_check_and_trigger(self):
        conn = db.connect(self.db_path)
        try:
            job_id = automation.create_job(
                conn,
                name="外部触发",
                prompt="webhook 正常任务",
                cli=str(self.claude_py),
                trigger_type="webhook",
                use_memory=False,
            )
            job = automation.get_job(conn, job_id)
        finally:
            conn.close()
        self.assertTrue(job["hook_token"])
        with self.assertRaises(automation.WebhookError) as ctx:
            automation.trigger_webhook(self.db_path, job_id, "错的令牌")
        self.assertEqual(ctx.exception.status, 401)
        res = automation.trigger_webhook(self.db_path, job_id, job["hook_token"])
        self.assertTrue(res["task_id"])
        wait_task(self.db_path, res["task_id"])


# ---------------------------------------------------------------------------
# ⑦ 运行历史有成功 / 失败记录
# ---------------------------------------------------------------------------


class RunHistoryTest(FakeCliMixin, unittest.TestCase):
    def test_success_and_failed_runs_recorded(self):
        conn = db.connect(self.db_path)
        try:
            ok_job = self.job_with(conn, name="成功任务", prompt="运行历史成功任务")
            fail_job = self.job_with(conn, name="失败任务", prompt="这个任务会失败")
        finally:
            conn.close()
        ok_res = automation.run_job(self.db_path, ok_job, trigger="manual")
        fail_res = automation.run_job(self.db_path, fail_job, trigger="manual")
        ok_run = wait_run(self.db_path, ok_res["run_id"])
        fail_run = wait_run(self.db_path, fail_res["run_id"])
        self.assertEqual(ok_run["status"], "success")
        self.assertEqual(ok_run["task_id"], ok_res["task_id"])
        self.assertIn("任务完成", ok_run["result"])
        self.assertEqual(fail_run["status"], "failed")
        self.assertTrue(fail_run["error"])
        conn = db.connect(self.db_path)
        try:
            runs = automation.list_runs(conn, ok_job)
            self.assertEqual(runs[0]["status"], "success")
            self.assertEqual(automation.public_run(runs[0])["status_label"], "成功")
            runs_fail = automation.list_runs(conn, fail_job)
            self.assertEqual(runs_fail[0]["status"], "failed")
            self.assertEqual(automation.public_run(runs_fail[0])["status_label"], "失败")
            ok_j = automation.get_job(conn, ok_job)
            self.assertEqual(ok_j["last_status"], "success")
            fail_j = automation.get_job(conn, fail_job)
            self.assertEqual(fail_j["last_status"], "failed")
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# ⑧ 接口全部走通
# ---------------------------------------------------------------------------


class AutomationApiTest(FakeCliMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.server = web.create_server(
            "127.0.0.1", 0, db_path=self.db_path, scheduler_tick_seconds=3600
        )
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        super().tearDown()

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

    def test_jobs_cron_runs_api(self):
        status, data = self.api("GET", "/api/automation/jobs")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["jobs"], [])

        # 非法规则中文报错
        status, data = self.api(
            "POST",
            "/api/automation/jobs",
            {"name": "坏规则", "prompt": "x", "rule": "每天 99:99"},
        )
        self.assertEqual(status, 400)
        self.assertIn("小时", data["error"])

        status, data = self.api("POST", "/api/automation/test-cron", {"rule": "每天 09:30"})
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data["next_runs"]), 5)
        for item in data["next_runs"]:
            self.assertRegex(item, r"^\d{4}-\d{2}-\d{2} 09:30$")
        status, data = self.api("POST", "/api/automation/test-cron", {"rule": "瞎写"})
        self.assertEqual(status, 400)
        self.assertTrue(data["error"])

        status, data = self.api(
            "POST",
            "/api/automation/jobs",
            {
                "name": "接口定时",
                "project_dir": str(self.project_dir),
                "prompt": "接口正常任务",
                "cli": str(self.claude_py),
                "voice_level": "brief",
                "rule": "每天 09:30",
                "use_memory": False,
            },
        )
        self.assertEqual(status, 201, data)
        job = data["job"]
        job_id = job["id"]
        self.assertTrue(job["enabled"])
        self.assertTrue(job["next_run_at"])
        self.assertEqual(job["voice_level"], "brief")
        self.assertEqual(job["rule"], "每天 09:30")

        status, data = self.api("GET", "/api/automation/jobs")
        self.assertEqual([j["id"] for j in data["jobs"]], [job_id])

        # 修改任务（只传要改的字段，其余沿用旧的）
        status, data = self.api(
            "POST",
            "/api/automation/jobs",
            {"id": job_id, "name": "接口定时改", "rule": "每天 10:15"},
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["job"]["name"], "接口定时改")
        self.assertEqual(data["job"]["rule"], "每天 10:15")
        self.assertEqual(data["job"]["prompt"], "接口正常任务")
        self.assertTrue(data["job"]["next_run_text"].endswith("10:15"))

        status, data = self.api(
            "POST", "/api/automation/jobs/toggle", {"id": job_id, "enabled": False}
        )
        self.assertEqual(status, 200, data)
        self.assertFalse(data["job"]["enabled"])
        status, data = self.api(
            "POST", "/api/automation/jobs/toggle", {"id": job_id, "enabled": True}
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["job"]["enabled"])

        status, data = self.api("POST", "/api/automation/run", {"id": job_id})
        self.assertEqual(status, 200, data)
        task_id = data["task_id"]
        self.assertTrue(task_id)
        self.assertTrue(data["run_id"])
        wait_task(self.db_path, task_id)
        run = wait_run(self.db_path, data["run_id"])
        self.assertEqual(run["status"], "success")

        status, data = self.api("GET", f"/api/automation/runs?job_id={job_id}")
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data["runs"]), 1)
        self.assertEqual(data["runs"][0]["status"], "success")
        self.assertEqual(data["runs"][0]["status_label"], "成功")

        status, data = self.api("DELETE", f"/api/automation/jobs?id={job_id}")
        self.assertEqual(status, 200, data)
        status, data = self.api("GET", "/api/automation/jobs")
        self.assertEqual(data["jobs"], [])
        status, data = self.api("DELETE", f"/api/automation/jobs?id={job_id}")
        self.assertEqual(status, 404)

    def test_templates_api(self):
        status, data = self.api("GET", "/api/templates")
        self.assertEqual(status, 200, data)
        names = [t["name"] for t in data["templates"]]
        for expected in ("逐步检查待办", "跑一遍测试并总结失败", "整理今天改动说明"):
            self.assertIn(expected, names)

        status, data = self.api(
            "POST",
            "/api/templates",
            {
                "name": "接口模板",
                "description": "说明",
                "project_dir": str(self.project_dir),
                "prompt": "模板接口正常任务",
                "cli": str(self.claude_py),
                "use_memory": False,
            },
        )
        self.assertEqual(status, 201, data)
        tpl_id = data["template"]["id"]

        status, data = self.api("POST", "/api/templates/run", {"id": tpl_id})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["run_count"], 1)
        self.assertTrue(data["task_id"])
        task = wait_task(self.db_path, data["task_id"])
        self.assertEqual(task["status"], "done")

        status, data = self.api("GET", "/api/templates")
        found = next(t for t in data["templates"] if t["id"] == tpl_id)
        self.assertEqual(found["run_count"], 1)

        status, data = self.api("DELETE", f"/api/templates?id={tpl_id}")
        self.assertEqual(status, 200, data)
        status, data = self.api("DELETE", f"/api/templates?id={tpl_id}")
        self.assertEqual(status, 404)

    def test_memory_api(self):
        status, data = self.api("GET", "/api/memory?scope=global")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["text"], "")
        self.assertEqual(data["limit"], automation.MEMORY_MAX_CHARS)

        status, data = self.api(
            "POST", "/api/memory", {"scope": "global", "text": "接口全局记忆"}
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["text"], "接口全局记忆")
        self.assertTrue(data["updated_at"])
        self.assertIn("更新", data["updated_text"])
        status, data = self.api("GET", "/api/memory?scope=global")
        self.assertEqual(data["text"], "接口全局记忆")

        status, data = self.api(
            "POST", "/api/memory", {"scope": "project", "text": "缺目录"}
        )
        self.assertEqual(status, 400)
        self.assertIn("项目目录", data["error"])
        status, data = self.api(
            "POST",
            "/api/memory",
            {"scope": "project", "project_dir": str(self.project_dir), "text": "接口项目记忆"},
        )
        self.assertEqual(status, 200, data)
        status, data = self.api(
            "GET", f"/api/memory?scope=project&project_dir={urllib.parse.quote(str(self.project_dir))}"
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["text"], "接口项目记忆")
        # 清空
        status, data = self.api("POST", "/api/memory", {"scope": "global", "text": ""})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["text"], "")
        status, data = self.api("GET", "/api/memory?scope=global")
        self.assertEqual(data["text"], "")

    def test_webhook_api_wrong_token_401_and_correct_triggers(self):
        status, data = self.api(
            "POST",
            "/api/automation/jobs",
            {
                "name": "接口 webhook",
                "prompt": "webhook 接口任务",
                "cli": str(self.claude_py),
                "trigger_type": "webhook",
                "use_memory": False,
            },
        )
        self.assertEqual(status, 201, data)
        job = data["job"]
        self.assertTrue(job["hook_token"])
        hook_path = f"/api/hooks/{job['id']}"

        status, data = self.api("POST", hook_path, {"token": "错令牌"})
        self.assertEqual(status, 401, data)
        self.assertIn("令牌", data["error"])

        status, data = self.api("POST", hook_path, {"token": job["hook_token"]})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["task_id"])
        wait_task(self.db_path, data["task_id"])

        # 也支持请求头带令牌
        status, data = self.api(
            "POST", hook_path, {}, headers={"X-Hook-Token": job["hook_token"]}
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["task_id"])
        wait_task(self.db_path, data["task_id"])


# ---------------------------------------------------------------------------
# ⑨ 迁移在老库上跑不丢数据
# ---------------------------------------------------------------------------


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "old.db"

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def test_upgrade_from_version_10_keeps_data_and_adds_automation(self):
        # 用旧迁移（1–10）造一个 T17 之前的老库，再塞点数据
        raw = sqlite3.connect(str(self.db_path))
        try:
            for ver, sql in db.MIGRATIONS:
                if ver <= 10:
                    raw.executescript(sql)
            raw.execute("PRAGMA user_version = 10")
            raw.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            raw.execute(
                "INSERT INTO messages(id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                ("m_old", "s_old", "user", "老消息", 1001),
            )
            raw.execute(
                "INSERT INTO tasks(id, session_id, title, prompt, status, created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("t_old", "s_old", "老任务", "老提示词", "done", 1002),
            )
            raw.commit()
        finally:
            raw.close()

        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
            self.assertEqual(db.get_session(conn, "s_old")["title"], "老会话")
            msgs = db.list_messages(conn, "s_old")
            self.assertEqual(msgs[0]["content"], "老消息")
            self.assertEqual(db.get_task(conn, "t_old")["prompt"], "老提示词")

            # 新表都在，预置模板有 3 个
            names = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for table in ("automation_jobs", "automation_runs", "automation_templates"):
                self.assertIn(table, names)
            templates = automation.list_templates(conn)
            self.assertEqual(len(templates), 3)
            job_id = automation.create_job(
                conn, name="迁移后任务", prompt="迁移后提示词", rule="每天 09:30"
            )
            self.assertEqual(automation.get_job(conn, job_id)["name"], "迁移后任务")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
