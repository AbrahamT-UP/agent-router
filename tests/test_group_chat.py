"""T32 验收：群聊会话、@名字派活、多成员并行跑与带身份的聊天记录。

全部在临时 AGENT_ROUTER_HOME 里跑；外部 CLI 检测 / 子进程执行都 mock 掉，
不发真实网络请求、不真起 CLI。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import agents, clis, db, executor, groupchat, web  # noqa: E402

BASE_PROVIDER = {
    "label": "DeepSeek",
    "kind": "anthropic",
    "base_url": "https://api.deepseek.com/anthropic",
    "model": "deepseek-v4-flash",
    "api_key": "",
}


def make_agent(
    agent_id: str,
    name: str,
    cli: str = "custom",
    *,
    command: str = "fake-cli",
    provider_id: str = "deepseek",
    model: str = "deepseek-v4-flash",
) -> dict:
    return {
        "id": agent_id,
        "name": name,
        "cli": cli,
        "command": command,
        "provider_id": provider_id,
        "model": model,
        "base_url": "",
        "work_dir": "",
        "created_at": 1,
    }


AGENT_CLAUDE = make_agent("ag_claude", "Claude")
AGENT_CCODE = make_agent("ag_ccode", "Claude Code")
AGENT_KIMI = make_agent("ag_kimi", "小 K")


class MentionParseTest(unittest.TestCase):
    """@ 解析纯函数：单个/多个/全员/改名/带空格/群外/长名字优先。"""

    def test_single_multiple_and_dedupe(self):
        members = [AGENT_CLAUDE, AGENT_CCODE, AGENT_KIMI]
        hits = groupchat.find_mentions("@小 K 帮我看看", members)
        self.assertEqual([a["id"] for a in hits], ["ag_kimi"])

        hits = groupchat.find_mentions("@Claude @小 K 一起上", members)
        self.assertEqual([a["id"] for a in hits], ["ag_claude", "ag_kimi"])

        # 同一个名字 @ 多次只算一次
        hits = groupchat.find_mentions("@小 K @小 K 重复点名", members)
        self.assertEqual([a["id"] for a in hits], ["ag_kimi"])

    def test_no_mention_or_unknown_mention_falls_back_to_all(self):
        members = [AGENT_CLAUDE, AGENT_CCODE, AGENT_KIMI]
        self.assertEqual(groupchat.find_mentions("大家好", members), [])
        self.assertEqual(groupchat.resolve_targets("大家好", members), members)

        # @ 群里不存在的人当作没提 → 默认全员
        self.assertEqual(groupchat.find_mentions("@路人甲 你好", members), [])
        self.assertEqual(
            [a["id"] for a in groupchat.resolve_targets("@路人甲 你好", members)],
            ["ag_claude", "ag_ccode", "ag_kimi"],
        )

    def test_name_with_space_and_optional_space_after_at(self):
        members = [AGENT_CLAUDE, AGENT_CCODE, AGENT_KIMI]
        hits = groupchat.find_mentions("@Claude Code 写代码", members)
        self.assertEqual([a["id"] for a in hits], ["ag_ccode"])

        # @ 后允许一个空格
        hits = groupchat.find_mentions("@ Claude Code 写代码", members)
        self.assertEqual([a["id"] for a in hits], ["ag_ccode"])
        hits = groupchat.find_mentions("@ 小 K 在吗", members)
        self.assertEqual([a["id"] for a in hits], ["ag_kimi"])

    def test_rename_uses_current_name(self):
        members = [AGENT_CLAUDE, AGENT_CCODE, AGENT_KIMI]
        renamed = [dict(a) for a in members]
        renamed[2]["name"] = "改名后的助手"
        self.assertEqual(groupchat.find_mentions("@改名后的助手 你好", members), [])
        hits = groupchat.find_mentions("@改名后的助手 你好", renamed)
        self.assertEqual([a["id"] for a in hits], ["ag_kimi"])
        # 旧名字不再命中
        self.assertEqual(groupchat.find_mentions("@小 K 你好", renamed), [])

    def test_longest_name_wins_over_shorter_prefix(self):
        # 故意把短名字放前面，解析内部也要按名字长度从长到短匹配
        members = [AGENT_CLAUDE, AGENT_CCODE]
        hits = groupchat.find_mentions("@Claude Code 帮我", members)
        self.assertEqual([a["id"] for a in hits], ["ag_ccode"])

        # 同时点名两个时两个都命中
        hits = groupchat.find_mentions("@Claude 和 @Claude Code 都来", members)
        self.assertEqual([a["id"] for a in hits], ["ag_claude", "ag_ccode"])


class GroupChatApiTest(unittest.TestCase):
    """群聊接口：建会话、发消息派活、并行执行、回写消息与 agent_name。"""

    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls._old_workers = os.environ.get("AGENT_ROUTER_MAX_WORKERS")
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.data = Path(cls.tmp.name) / "data"
        cls.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
        cls.server = web.create_server("127.0.0.1", 0)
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
        for key, old in (
            ("AGENT_ROUTER_HOME", cls._old_env),
            ("AGENT_ROUTER_MAX_WORKERS", cls._old_workers),
        ):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        cls.tmp.cleanup()

    def setUp(self):
        self._detect_patcher = mock.patch.object(
            clis, "detect_cli", side_effect=self._fake_detect
        )
        self._detect_patcher.start()
        self.addCleanup(self._detect_patcher.stop)
        self._write_config(
            {
                "cli": "claude",
                "provider": {
                    "default": "deepseek",
                    "providers": {"deepseek": dict(BASE_PROVIDER)},
                },
                "agents": [dict(AGENT_CLAUDE), dict(AGENT_CCODE), dict(AGENT_KIMI)],
            }
        )
        conn = db.connect(self.data / "agent-router.db")
        try:
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM tasks")
            conn.commit()
        finally:
            conn.close()

    def _fake_detect(self, cli_id, registry=None, **kwargs):
        spec = clis.get_cli(cli_id, registry)
        return clis.CliStatus(
            id=spec.id,
            name=spec.name,
            found=True,
            path=f"/fake/bin/{spec.executable}",
            version="1.0.0",
            supported=True,
            install_hint=spec.install_hint(),
        )

    def _write_config(self, cfg: dict) -> None:
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _request(self, method: str, path: str, payload=None):
        import http.client

        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, data, raw
        finally:
            conn.close()

    def _create_group(self, members, title=None) -> dict:
        payload: dict = {"kind": "group", "members": members}
        if title is not None:
            payload["title"] = title
        status, data, raw = self._request("POST", "/api/sessions", payload)
        self.assertEqual(status, 201, raw)
        return data["session"]

    def _wait_messages(
        self,
        sid: str,
        count: int,
        timeout: float = 6.0,
        task_ids: set[str] | None = None,
    ) -> list[dict]:
        """等会话里出现至少 count 条 assistant 消息，返回 GET messages 的完整列表。"""
        deadline = time.monotonic() + timeout
        last: list[dict] = []
        while time.monotonic() < deadline:
            status, data, raw = self._request("GET", f"/api/sessions/{sid}/messages")
            self.assertEqual(status, 200, raw)
            last = data.get("messages") or []
            assistant_count = sum(
                1
                for m in last
                if m.get("role") == "assistant"
                and (task_ids is None or (m.get("meta") or {}).get("task_id") in task_ids)
            )
            if assistant_count >= count:
                return last
            time.sleep(0.03)
        raise AssertionError(f"没有等到 {count} 条 assistant 消息：{last}")

    # ---- 建会话 ----

    def test_group_session_validation_and_default_title(self):
        # members 为空报 400 中文
        status, data, _raw = self._request(
            "POST", "/api/sessions", {"kind": "group", "members": []}
        )
        self.assertEqual(status, 400)
        self.assertIn("群", data.get("error", ""))
        self.assertIn("成员", data.get("error", ""))

        # 无效 agent id 报 400 中文
        status, data, _raw = self._request(
            "POST",
            "/api/sessions",
            {"kind": "group", "members": ["ag_claude", "ag_missing"]},
        )
        self.assertEqual(status, 400)
        self.assertIn("智能体", data.get("error", ""))

        # members 不是数组
        status, data, _raw = self._request(
            "POST", "/api/sessions", {"kind": "group", "members": "ag_claude"}
        )
        self.assertEqual(status, 400)
        self.assertIn("数组", data.get("error", ""))

        # 未知 kind
        status, data, _raw = self._request(
            "POST", "/api/sessions", {"kind": "weird"}
        )
        self.assertEqual(status, 400)
        self.assertIn("会话类型", data.get("error", ""))

        # 合法群聊：title 空时默认「群聊 · N 人」
        session = self._create_group(["ag_claude", "ag_ccode"])
        self.assertEqual(session["kind"], "group")
        self.assertEqual(session["members"], ["ag_claude", "ag_ccode"])
        self.assertEqual(session["title"], "群聊 · 2 人")

        # 指定 title 保留
        session2 = self._create_group(["ag_kimi"], title="我的小群")
        self.assertEqual(session2["title"], "我的小群")

        # single 兼容：不给 kind 就是 single，空 title 不变
        status, data, raw = self._request("POST", "/api/sessions", {})
        self.assertEqual(status, 201, raw)
        single = data["session"]
        self.assertEqual(single["kind"], "single")
        self.assertEqual(single["members"], [])
        self.assertEqual(single["title"], "")

        # 列表接口每条都带 kind、members（list）
        status, data, raw = self._request("GET", "/api/sessions")
        self.assertEqual(status, 200, raw)
        by_id = {s["id"]: s for s in data["sessions"]}
        self.assertEqual(by_id[session["id"]]["kind"], "group")
        self.assertEqual(by_id[session["id"]]["members"], ["ag_claude", "ag_ccode"])
        self.assertIsInstance(by_id[session["id"]]["members"], list)
        self.assertEqual(by_id[single["id"]]["kind"], "single")
        self.assertEqual(by_id[single["id"]]["members"], [])

    # ---- 发消息派活 ----

    def test_mention_creates_task_only_for_named_member_with_prompt_history(self):
        session = self._create_group(["ag_claude", "ag_ccode", "ag_kimi"])
        sid = session["id"]
        # 先塞几条历史，检查提示词里带上最近 20 条（名字：内容，用户写「我」）
        conn = db.connect(self.data / "agent-router.db")
        try:
            db.add_message(conn, sid, "user", "之前的提问")
            db.add_message(
                conn,
                sid,
                "assistant",
                "之前的回答",
                meta={"agent_id": "ag_claude", "agent_name": "Claude", "task_id": "t_old"},
            )
        finally:
            conn.close()

        prompts: list[str] = []

        def fake_run(argv, **kwargs):
            prompts.append(kwargs.get("stdin_text") or "")
            return executor.runner.RunResult(returncode=0, output=f"来自任务{len(prompts)}")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
            status, data, raw = self._request(
                "POST",
                f"/api/sessions/{sid}/messages",
                {"content": "@Claude Code 帮我查一下"},
            )
            self.assertEqual(status, 201, raw)
            self.assertTrue(data.get("ok"))
            self.assertEqual(data["session"]["kind"], "group")
            tasks = data["tasks"]
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["agent_id"], "ag_ccode")
            self.assertTrue(tasks[0]["task_id"].startswith("t_"))
            # 本次新增的用户消息也在返回里
            self.assertTrue(any(m.get("role") == "user" for m in data["messages"]))

            # 任务记录里 agent_id 正确
            conn = db.connect(self.data / "agent-router.db")
            try:
                task = db.get_task(conn, tasks[0]["task_id"])
            finally:
                conn.close()
            self.assertEqual(task["agent_id"], "ag_ccode")
            self.assertEqual(task["cli"], "custom")

            messages = self._wait_messages(
                sid, 1, task_ids={tasks[0]["task_id"]}
            )

        self.assertEqual(len(prompts), 1)
        prompt = prompts[0]
        self.assertIn("群聊", prompt)
        self.assertIn("Claude Code", prompt)
        self.assertIn("Claude", prompt)
        self.assertIn("小 K", prompt)
        self.assertIn("只回本次内容", prompt)
        self.assertIn("别替其他成员说话", prompt)
        self.assertIn("我：之前的提问", prompt)
        self.assertIn("Claude：之前的回答", prompt)
        self.assertIn("@Claude Code 帮我查一下", prompt)

        # 完成任务回写 assistant 消息，meta 带 agent_id/agent_name/task_id
        assistant = [m for m in messages if m["role"] == "assistant" and m["meta"].get("task_id") == tasks[0]["task_id"]]
        self.assertEqual(len(assistant), 1)
        msg = assistant[0]
        self.assertEqual(msg["meta"]["agent_id"], "ag_ccode")
        self.assertEqual(msg["meta"]["agent_name"], "Claude Code")
        self.assertEqual(msg["content"], "来自任务1")
        self.assertEqual(msg["agent_name"], "Claude Code")

        # 用户消息 agent_name 为空字符串
        user_msgs = [m for m in messages if m["role"] == "user"]
        self.assertTrue(user_msgs)
        for um in user_msgs:
            self.assertEqual(um["agent_name"], "")

    def test_no_mention_dispatches_to_all_members(self):
        session = self._create_group(["ag_claude", "ag_ccode", "ag_kimi"])
        sid = session["id"]

        def fake_run(argv, **kwargs):
            return executor.runner.RunResult(returncode=0, output="大家都好")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
            status, data, raw = self._request(
                "POST", f"/api/sessions/{sid}/messages", {"content": "大家好"}
            )
            self.assertEqual(status, 201, raw)
            tasks = data["tasks"]
            self.assertEqual(len(tasks), 3)
            self.assertEqual(
                {t["agent_id"] for t in tasks},
                {"ag_claude", "ag_ccode", "ag_kimi"},
            )
            # 每个任务各自带自己的 agent_id
            conn = db.connect(self.data / "agent-router.db")
            try:
                for t in tasks:
                    task = db.get_task(conn, t["task_id"])
                    self.assertEqual(task["agent_id"], t["agent_id"])
            finally:
                conn.close()

            messages = self._wait_messages(sid, 3)

        assistants = [m for m in messages if m["role"] == "assistant"]
        self.assertEqual(len(assistants), 3)
        self.assertEqual(
            {m["agent_name"] for m in assistants},
            {"Claude", "Claude Code", "小 K"},
        )
        self.assertEqual(
            {m["meta"]["agent_id"] for m in assistants},
            {"ag_claude", "ag_ccode", "ag_kimi"},
        )
        for m in assistants:
            self.assertEqual(m["meta"]["agent_name"], m["agent_name"])
            self.assertTrue(m["meta"]["task_id"].startswith("t_"))
            self.assertEqual(m["content"], "大家都好")

    def test_renamed_agent_matched_by_new_name(self):
        session = self._create_group(["ag_claude", "ag_kimi"])
        sid = session["id"]
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_kimi", {"name": "改名后的助手"}
        )
        self.assertEqual(status, 200, raw)

        def fake_run(argv, **kwargs):
            return executor.runner.RunResult(returncode=0, output="收到")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
            status, data, raw = self._request(
                "POST",
                f"/api/sessions/{sid}/messages",
                {"content": "@改名后的助手 在吗"},
            )
            self.assertEqual(status, 201, raw)
            self.assertEqual(len(data["tasks"]), 1)
            self.assertEqual(data["tasks"][0]["agent_id"], "ag_kimi")
            self._wait_messages(sid, 1)

    def test_failed_task_still_writes_message_with_error(self):
        session = self._create_group(["ag_kimi"])
        sid = session["id"]

        def fake_run(argv, **kwargs):
            return executor.runner.RunResult(returncode=2, output="", stderr="")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
            status, data, raw = self._request(
                "POST", f"/api/sessions/{sid}/messages", {"content": "@小 K 干活"}
            )
            self.assertEqual(status, 201, raw)
            messages = self._wait_messages(sid, 1)

        assistants = [m for m in messages if m["role"] == "assistant"]
        self.assertEqual(len(assistants), 1)
        msg = assistants[0]
        self.assertEqual(msg["content"], "")
        self.assertEqual(msg["meta"]["agent_id"], "ag_kimi")
        self.assertEqual(msg["meta"]["agent_name"], "小 K")
        self.assertTrue(msg["meta"].get("error"))
        self.assertEqual(msg["meta"].get("status"), "failed")
        self.assertEqual(msg["agent_name"], "小 K")

    def test_group_tasks_parallel_even_with_one_worker_limit(self):
        os.environ["AGENT_ROUTER_MAX_WORKERS"] = "1"
        try:
            session = self._create_group(["ag_claude", "ag_kimi"])
            sid = session["id"]
            barrier = threading.Barrier(2)

            def fake_run(argv, **kwargs):
                # 两个群聊任务必须同时在跑才能一起过栅栏；串行排队会超时
                barrier.wait(timeout=3.0)
                return executor.runner.RunResult(returncode=0, output="并行完成")

            with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
                status, data, raw = self._request(
                    "POST", f"/api/sessions/{sid}/messages", {"content": "大家同时干"}
                )
                self.assertEqual(status, 201, raw)
                self.assertEqual(len(data["tasks"]), 2)
                messages = self._wait_messages(sid, 2)

            assistants = [m for m in messages if m["role"] == "assistant"]
            self.assertEqual(len(assistants), 2)
            for m in assistants:
                self.assertEqual(m["content"], "并行完成")
                self.assertEqual(m["meta"].get("status"), "done")
                self.assertNotIn("error", m["meta"])
        finally:
            if self._old_workers is None:
                os.environ.pop("AGENT_ROUTER_MAX_WORKERS", None)
            else:
                os.environ["AGENT_ROUTER_MAX_WORKERS"] = self._old_workers

    def test_single_session_still_returns_task_field(self):
        status, data, raw = self._request("POST", "/api/sessions", {"title": "单聊"})
        self.assertEqual(status, 201, raw)
        sid = data["session"]["id"]

        def fake_run(argv, **kwargs):
            return executor.runner.RunResult(returncode=0, output="单聊回复")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
            status, data, raw = self._request(
                "POST", f"/api/sessions/{sid}/messages", {"content": "你好"}
            )
            self.assertEqual(status, 201, raw)
            self.assertIn("task", data)
            self.assertNotIn("tasks", data)
            self.assertEqual(data["task"]["agent_id"], "ag_claude")
            self._wait_messages(sid, 1)


if __name__ == "__main__":
    unittest.main()
