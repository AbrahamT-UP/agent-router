"""T9 验收：协调者（一句话拆任务 → 派多个 CLI → 汇总结果）。

不联网：模型调用全部用注入的假实现；CLI 用 tests/fake_cli.py 的副本。
"""

from __future__ import annotations

import json
import gc
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import coordinator, db, executor, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")


def split_reply(tasks: list[dict]) -> str:
    return json.dumps(tasks, ensure_ascii=False)


def make_split_model(tasks: list[dict], summary: str = "总结：都完成了。", log: list | None = None):
    def _model(prompt: str) -> str:
        if log is not None:
            log.append(prompt)
        if "拆成 2 到 3 个互不重叠的子任务" in prompt:
            return split_reply(tasks)
        return summary
    return _model


class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {
            "AGENT_ROUTER_HOME": os.environ.get("AGENT_ROUTER_HOME"),
            "HOME": os.environ.get("HOME"),
            "AGENT_ROUTER_MAX_WORKERS": os.environ.get("AGENT_ROUTER_MAX_WORKERS"),
            "DEEPSEEK_API_KEY": os.environ.get("DEEPSEEK_API_KEY"),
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
        self.base = self.home / "project"
        self.base.mkdir(parents=True, exist_ok=True)
        (self.base / "keep.txt").write_text("原内容\n", encoding="utf-8")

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
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()

    def run_group(self, text: str, model_fn, **kwargs) -> dict:
        return coordinator.run(
            text,
            str(self.base),
            db_path=self.db_path,
            cli=str(self.claude_py),
            mode="readonly",
            model_fn=model_fn,
            wait_timeout=15,
            **kwargs,
        )

    # ---------- 拆任务 ----------

    def test_model_split_creates_and_runs_two_or_three_tasks(self):
        tasks = [
            {"title": "写甲文件", "goal": "写文件 a.txt"},
            {"title": "写乙文件", "goal": "写文件 b.txt"},
        ]
        calls: list[str] = []

        def model(prompt: str) -> str:
            calls.append(prompt)
            if "拆成 2 到 3 个互不重叠的子任务" in prompt:
                return split_reply(tasks)
            # 汇总调用故意失败，退化拼接每个子任务结论
            raise RuntimeError("汇总挂了")

        result = self.run_group("做两件事", model)
        self.assertTrue(result["used_model"])
        self.assertEqual(len(result["tasks"]), 2)
        self.assertEqual([t["title"] for t in result["tasks"]], ["写甲文件", "写乙文件"])
        self.assertTrue(all(t["status"] == "done" for t in result["tasks"]))
        # 汇总里包含每个子任务的结论与改动文件
        self.assertIn("写好了：a.txt", result["summary"])
        self.assertIn("写好了：b.txt", result["summary"])
        self.assertIn("a.txt", result["summary"])
        # 落库的协调者记录也完整
        group = coordinator.get_group(self.db_path, result["group_id"])
        self.assertEqual(group["status"], "done")
        self.assertEqual(group["status_label"], "完成")
        self.assertEqual(len(group["task_ids"]), 2)
        self.assertEqual(group["summary"], result["summary"])

    def test_model_summary_used_and_limited_to_five_lines(self):
        tasks = [
            {"title": "任务一", "goal": "写文件 c.txt"},
            {"title": "任务二", "goal": "写文件 d.txt"},
            {"title": "任务三", "goal": "写文件 e.txt"},
        ]
        summary = "\n".join(f"第{i}行总结" for i in range(1, 8))
        calls: list[str] = []

        def model(prompt: str) -> str:
            calls.append(prompt)
            if "拆成 2 到 3 个互不重叠的子任务" in prompt:
                return split_reply(tasks)
            return summary

        result = self.run_group("做三件事", model)
        self.assertTrue(result["used_model"])
        self.assertEqual(len(result["tasks"]), 3)
        lines = result["summary"].splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], "第1行总结")
        self.assertEqual(lines[-1], "第5行总结")
        # 汇总提示里带上了每个子任务的结果
        summary_prompt = [p for p in calls if "请用中文写一段 5 行以内的总结" in p][0]
        for title in ("任务一", "任务二", "任务三"):
            self.assertIn(title, summary_prompt)

    def test_parse_retries_once_then_succeeds(self):
        tasks = [
            {"title": "任务甲", "goal": "写文件 r1.txt"},
            {"title": "任务乙", "goal": "写文件 r2.txt"},
        ]
        split_calls = {"n": 0}

        def model(prompt: str) -> str:
            if "拆成 2 到 3 个互不重叠的子任务" in prompt:
                split_calls["n"] += 1
                if split_calls["n"] == 1:
                    return "这不是 JSON，只是一段废话"
                return split_reply(tasks)
            return "总结：完成。"

        result = self.run_group("随便做点", model)
        self.assertEqual(split_calls["n"], 2)
        self.assertTrue(result["used_model"])
        self.assertEqual(len(result["tasks"]), 2)

    def test_garbage_model_reply_falls_back_to_local_rules(self):
        def model(prompt: str) -> str:
            if "拆成 2 到 3 个互不重叠的子任务" in prompt:
                return "我觉得应该先做这个然后做那个，不是 JSON 哦。"
            return "总结：已处理。"

        result = self.run_group("写文档和写测试", model)
        self.assertFalse(result["used_model"])
        self.assertEqual(len(result["tasks"]), 2)
        self.assertEqual([t["title"] for t in result["tasks"]], ["写文档", "写测试"])
        self.assertTrue(all(t["status"] == "done" for t in result["tasks"]))
        self.assertIn("没用模型，按本地规则拆的", result["summary"])
        self.assertTrue(result["summary"].strip())
        # 本地规则也应在模型不可用时被用作兜底
        self.assertIn("总结", result["summary"])

    def test_local_split_handles_single_sentence_and_separators(self):
        single = coordinator.local_split("做 X")
        self.assertGreaterEqual(len(single), 2)
        self.assertEqual([x["title"] for x in single], ["任务甲", "任务乙"])

        multi = coordinator.local_split("写接口然后写页面；补测试")
        self.assertEqual(len(multi), 3)
        self.assertEqual([x["title"] for x in multi], ["写接口", "写页面", "补测试"])

        and_split = coordinator.local_split("写文档和写测试")
        self.assertEqual(len(and_split), 2)

    def test_model_exception_does_not_crash_and_used_model_false(self):
        def boom(prompt: str) -> str:
            raise RuntimeError("网络断了")

        result = self.run_group("做点什么", boom)
        self.assertFalse(result["used_model"])
        self.assertTrue(result["summary"].strip())
        self.assertIn("没用模型，按本地规则拆的", result["summary"])
        self.assertEqual(len(result["tasks"]), 2)
        self.assertTrue(all(t["status"] == "done" for t in result["tasks"]))

    def test_missing_api_key_does_not_network_and_marks_fallback(self):
        # 临时配置里没有 api_key，call_model 应在发请求前就失败
        result = self.run_group("做点什么", None)
        self.assertFalse(result["used_model"])
        self.assertTrue(result["summary"].strip())
        self.assertIn("没用模型，按本地规则拆的", result["summary"])
        self.assertEqual(len(result["tasks"]), 2)

    def test_failed_subtask_still_counts_as_finished(self):
        tasks = [
            {"title": "会失败", "goal": "失败任务"},
            {"title": "正常", "goal": "写文件 ok.txt"},
        ]
        reply = split_reply(tasks)

        def model(prompt: str) -> str:
            if "拆成 2 到 3 个互不重叠的子任务" in prompt:
                return reply
            raise RuntimeError("汇总不可用")

        result = self.run_group("一个失败一个正常", model)
        statuses = [t["status"] for t in result["tasks"]]
        self.assertIn("failed", statuses)
        self.assertIn("done", statuses)
        self.assertIn("写好了：ok.txt", result["summary"])
        group = coordinator.get_group(self.db_path, result["group_id"])
        self.assertEqual(group["status_label"], "完成")

    def test_subtask_dir_and_group_meta(self):
        (self.base / "sub1").mkdir(exist_ok=True)
        tasks = [
            {"title": "子目录一", "goal": "写文件 s1.txt", "dir": "sub1"},
            {"title": "根目录", "goal": "写文件 s2.txt"},
        ]
        result = self.run_group("分目录做", make_split_model(tasks))
        conn = db.connect(self.db_path)
        try:
            for tid in [t["id"] for t in result["tasks"]]:
                task = db.get_task(conn, tid)
                self.assertEqual(task["meta"].get("group_id"), result["group_id"])
                self.assertTrue(task["meta"].get("coordinator"))
                if task["title"] == "子目录一":
                    self.assertEqual(Path(task["base_dir"]).resolve(), (self.base / "sub1").resolve())
                else:
                    self.assertEqual(Path(task["base_dir"]).resolve(), self.base.resolve())
        finally:
            conn.close()

    # ---------- 网页接口 ----------

    def _start_server(self, model_fn=None):
        server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
        server.coordinator_cli = str(self.claude_py)
        server.coordinator_model_fn = model_fn
        host, port = server.server_address[0], server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(self._stop_server, server, thread)
        return server, host, port

    def _stop_server(self, server, thread):
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def api(self, host: str, port: int, method: str, path: str, payload=None):
        url = f"http://{host}:{port}{path}"
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw.decode("utf-8")) if raw else {}

    def _wait_group_done(self, host, port, group_id, timeout=15.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            status, data = self.api(host, port, "GET", f"/api/coordinator?id={group_id}")
            self.assertEqual(status, 200)
            last = data
            if data.get("status") == "完成":
                return data
            time.sleep(0.05)
        raise AssertionError(f"协调者没有在 {timeout} 秒内完成：{last}")

    def test_web_coordinator_endpoints(self):
        tasks = [
            {"title": "网页甲", "goal": "写文件 w1.txt"},
            {"title": "网页乙", "goal": "写文件 w2.txt"},
        ]
        model = make_split_model(tasks, summary="总结：网页子任务都完成了。")
        _server, host, port = self._start_server(model)

        status, data = self.api(
            host, port, "POST", "/api/coordinator/run",
            {"text": "做两件网页任务", "dir": str(self.base)},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        group_id = data.get("group_id")
        self.assertTrue(group_id)

        done = self._wait_group_done(host, port, group_id)
        self.assertTrue(done.get("ok"))
        self.assertEqual(done.get("status"), "完成")
        self.assertEqual(len(done.get("tasks") or []), 2)
        self.assertEqual(
            {t["title"] for t in done["tasks"]}, {"网页甲", "网页乙"}
        )
        self.assertTrue(all(t["status"] == "done" for t in done["tasks"]))
        self.assertEqual(done.get("summary"), "总结：网页子任务都完成了。")

    def test_web_coordinator_errors_are_chinese(self):
        _server, host, port = self._start_server(make_split_model([
            {"title": "甲", "goal": "写文件 x.txt"},
            {"title": "乙", "goal": "写文件 y.txt"},
        ]))
        status, data = self.api(host, port, "POST", "/api/coordinator/run", {"text": "  "})
        self.assertEqual(status, 400)
        self.assertIn("原话", data.get("error", ""))

        status, data = self.api(host, port, "POST", "/api/coordinator/run", {"text": 123})
        self.assertEqual(status, 400)
        self.assertIn("原话", data.get("error", ""))

        status, data = self.api(
            host, port, "POST", "/api/coordinator/run",
            {"text": "做点事", "dir": 456},
        )
        self.assertEqual(status, 400)
        self.assertIn("目录", data.get("error", ""))

        status, data = self.api(host, port, "GET", "/api/coordinator")
        self.assertEqual(status, 400)
        self.assertIn("id", data.get("error", ""))

        status, data = self.api(host, port, "GET", "/api/coordinator?id=g_not_exist")
        self.assertEqual(status, 404)
        self.assertIn("不存在", data.get("error", ""))

    def test_web_existing_message_flow_unchanged_when_toggle_off(self):
        # 开关关着时，前端依然走原接口；后端原有发消息接口行为不变
        html = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("coordinatorToggle", html)
        self.assertIn("一句话自动拆任务", html)
        self.assertNotRegex(html, r'id="coordinatorToggle"[^>]*checked')
        app_js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn("coordinatorToggle.checked", app_js)
        self.assertIn("/api/sessions/", app_js)

        _server, host, port = self._start_server()
        status, created = self.api(host, port, "POST", "/api/sessions", {"title": "旧流程"})
        self.assertEqual(status, 201)
        sid = created["session"]["id"]
        status, data = self.api(
            host, port, "POST", f"/api/sessions/{sid}/messages",
            {"content": "正常任务", "cli": str(self.claude_py), "mode": "只读"},
        )
        self.assertEqual(status, 201)
        self.assertIn("task", data)
        self.assertIn("messages", data)
        tid = data["task"]["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            conn = db.connect(self.db_path)
            try:
                task = db.get_task(conn, tid)
            finally:
                conn.close()
            if task and task["status"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        self.assertEqual(task["status"], "done")
        conn = db.connect(self.db_path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM coordinator_runs").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
