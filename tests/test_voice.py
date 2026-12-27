"""T16 验收：说话档位（四档提示词、本地兜底精简、配置接口、执行器接入、手机状态）。

不联网：CLI 全部用 tests/fake_cli.py 假脚本。
"""

from __future__ import annotations

import json
import gc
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

from agent_router import config as cfgmod  # noqa: E402
from agent_router import db, executor, mobile, voice, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")

SAMPLE_REPLY = (
    "好的，没问题，我来处理一下。\n"
    "\n"
    "\n"
    "请  看 `a  b` 这个文件，路径 src/agent_router/voice.py。\n"
    "\n"
    "```python\n"
    "def  f( x ):\n"
    "    return  x  +  1\n"
    "```\n"
    "\n"
    "$ python3 -m unittest discover -s tests\n"
    "Traceback (most recent call last):\n"
    '  File "src/agent_router/voice.py", line 12, in <module>\n'
    "ValueError: 出错了  42\n"
    "\n"
    "总结一下：已经修好了。\n"
    "希望对你有帮助！如果还有问题随时告诉我。\n"
)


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


class VoiceHomeMixin:
    """准备临时 AGENT_ROUTER_HOME 和假 claude.py。"""

    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self._old_log = os.environ.get("FAKE_CLI_LOG")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        self.cli_log = self.home / "fake_cli.log"
        os.environ["FAKE_CLI_LOG"] = str(self.cli_log)

    def tearDown(self):
        for key, old in (("AGENT_ROUTER_HOME", self._old_home), ("FAKE_CLI_LOG", self._old_log)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        gc.collect()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# ① 四档提示词与保护清单
# ---------------------------------------------------------------------------

class VoicePromptTest(unittest.TestCase):
    def test_four_levels_fixed_keys_and_names(self):
        info = voice.levels_info()
        self.assertEqual([i["key"] for i in info], ["normal", "brief", "terse", "wenyan"])
        self.assertEqual([i["name"] for i in info], ["正常", "简明", "极简", "文言文"])
        for item in info:
            self.assertTrue(item["desc"])
        self.assertEqual(voice.normalize_level("WENYAN"), "wenyan")
        with self.assertRaises(ValueError) as ctx:
            voice.normalize_level("caveman", strict=True)
        self.assertIn("不支持", str(ctx.exception))
        self.assertIn("文言文", str(ctx.exception))

    def test_normal_prompt_is_empty_and_apply_keeps_bytes(self):
        self.assertEqual(voice.prompt_for("normal"), "")
        self.assertEqual(voice.apply_prompt("原始任务\n带换行", "normal"), "原始任务\n带换行")
        # 字节级完全一致
        original = "看看代码 `x` 和 /tmp/a.py"
        self.assertEqual(
            voice.apply_prompt(original, "normal").encode("utf-8"),
            original.encode("utf-8"),
        )

    def test_non_normal_prompts_have_style_and_protected_list(self):
        for key in ("brief", "terse", "wenyan"):
            text = voice.prompt_for(key)
            self.assertTrue(text)
            name = voice.LEVEL_NAMES[key]
            self.assertIn(f"回复按{name}风格", text)
            self.assertIn("长话短说", text)
            self.assertIn("别改", text)
            self.assertIn("别翻译", text)
            self.assertIn("别省略", text)
            for term in ("代码块", "命令行", "文件路径", "报错信息", "数字"):
                self.assertIn(term, text)
            applied = voice.apply_prompt("任务正文", key)
            self.assertTrue(applied.startswith("任务正文\n\n"))
            self.assertTrue(applied.endswith(text))
        # 四档提示词互不相同
        self.assertEqual(len({voice.prompt_for(k) for k in voice.LEVEL_KEYS}), 4)

    def test_protected_line_and_segment(self):
        for line in (
            "```python",
            "~~~",
            "$ python3 -m unittest discover -s tests",
            "git status --short",
            "Traceback (most recent call last):",
            '  File "src/a.py", line 3, in <module>',
            "ValueError: 出错了",
            "src/agent_router/voice.py",
            "C:\\Users\\me\\app.py",
            "退出码 3",
        ):
            self.assertTrue(voice.is_protected_line(line), line)
        for line in ("好的，我来处理一下。", "已经修好了，请看结果。"):
            self.assertFalse(voice.is_protected_line(line), line)

        for seg in ("`a  b`", "```", "rm -rf build", "src/agent_router/voice.py",
                    "ValueError: bad", "12345", "3.14%", "C:\\tmp\\a.txt"):
            self.assertTrue(voice.is_protected_segment(seg), seg)
        self.assertFalse(voice.is_protected_segment("你好"))
        self.assertFalse(voice.is_protected_segment("普通中文句子"))


# ---------------------------------------------------------------------------
# ② 本地兜底精简
# ---------------------------------------------------------------------------

class VoiceCompactTest(unittest.TestCase):
    def test_brief_removes_polite_openers_tails_and_extra_spaces(self):
        out = voice.fallback_compact(SAMPLE_REPLY, "brief")
        self.assertNotIn("好的", out)
        self.assertNotIn("没问题", out)
        self.assertNotIn("总结一下", out)
        self.assertNotIn("希望对你有帮助", out)
        self.assertNotIn("随时告诉我", out)
        self.assertIn("我来处理一下。", out)
        self.assertIn("已经修好了。", out)
        self.assertIn("请看", out)  # 中文之间多余空格压掉
        self.assertNotIn("请  看", out)
        self.assertNotIn("\n\n\n", out)
        self.assertLess(len(out), len(SAMPLE_REPLY))

    def test_code_blocks_inline_code_commands_errors_preserved(self):
        out = voice.fallback_compact(SAMPLE_REPLY, "brief")
        # 代码块内部一字不动（包括多余空格和缩进）
        code_block = (
            "```python\n"
            "def  f( x ):\n"
            "    return  x  +  1\n"
            "```"
        )
        self.assertIn(code_block, out)
        # 行内代码、命令、报错原样保留
        self.assertIn("`a  b`", out)
        self.assertIn("$ python3 -m unittest discover -s tests", out)
        self.assertIn("Traceback (most recent call last):", out)
        self.assertIn('  File "src/agent_router/voice.py", line 12, in <module>', out)
        self.assertIn("ValueError: 出错了  42", out)

    def test_terse_removes_bullets_and_blank_lines(self):
        text = "好的，请看：\n\n- 第一步完成\n- 第二步完成\n\n希望对你有帮助！"
        out = voice.fallback_compact(text, "terse")
        self.assertNotIn("好的", out)
        self.assertNotIn("- ", out)
        self.assertNotIn("\n\n", out)
        self.assertIn("第一步完成", out)
        self.assertIn("第二步完成", out)
        self.assertNotIn("希望对你有帮助", out)
        self.assertLessEqual(
            len(voice.fallback_compact(SAMPLE_REPLY, "terse")),
            len(voice.fallback_compact(SAMPLE_REPLY, "brief")),
        )

    def test_normal_and_wenyan_do_not_filter(self):
        self.assertEqual(voice.fallback_compact(SAMPLE_REPLY, "normal"), SAMPLE_REPLY)
        self.assertEqual(voice.fallback_compact(SAMPLE_REPLY, "wenyan"), SAMPLE_REPLY)
        # 文言档只换提示词
        self.assertIn("文言", voice.prompt_for("wenyan"))
        self.assertEqual(voice.prompt_for("wenyan"), voice.apply_prompt("", "wenyan"))


# ---------------------------------------------------------------------------
# ③ 接口 GET/POST、非法值中文报错、落盘重读
# ---------------------------------------------------------------------------

class VoiceApiTest(VoiceHomeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # 预置一份已有配置，确认改档位不会破坏其它配置项
        cfg_path = self.home / "config.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "dirs": {"work_dir": "/tmp/keep-me"},
                    "features": {"style": "normal", "custom_flag": "keep"},
                    "custom_top": {"x": 1},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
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
                return exc.code, json.loads(raw.decode("utf-8"))
            finally:
                exc.close()

    def test_get_default_and_levels(self):
        status, data = self.api("GET", "/api/voice")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["level"], "normal")
        self.assertEqual(
            [item["key"] for item in data["levels"]],
            ["normal", "brief", "terse", "wenyan"],
        )
        self.assertEqual(
            [item["name"] for item in data["levels"]],
            ["正常", "简明", "极简", "文言文"],
        )
        for item in data["levels"]:
            self.assertEqual(set(item.keys()), {"key", "name", "desc"})

    def test_post_changes_persists_and_keeps_existing_config(self):
        status, data = self.api("POST", "/api/voice", {"level": "brief"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["level"], "brief")
        status, data = self.api("GET", "/api/voice")
        self.assertEqual(data["level"], "brief")
        # 落盘重读还在
        raw = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["features"]["style"], "brief")
        self.assertEqual(raw["features"]["custom_flag"], "keep")
        self.assertEqual(raw["dirs"]["work_dir"], "/tmp/keep-me")
        self.assertEqual(raw["custom_top"], {"x": 1})
        self.assertEqual(voice.get_level(), "brief")
        # 重新读配置文件也一样
        self.assertEqual(cfgmod.load_config()["features"]["style"], "brief")
        # 再改回正常
        status, data = self.api("POST", "/api/voice", {"level": "wenyan"})
        self.assertEqual(status, 200, data)
        self.assertEqual(voice.get_level(), "wenyan")

    def test_invalid_level_returns_chinese_400(self):
        status, data = self.api("POST", "/api/voice", {"level": "caveman"})
        self.assertEqual(status, 400, data)
        err = data.get("error", "")
        self.assertIn("不支持", err)
        self.assertIn("档位", err)
        # 缺参数
        status, data = self.api("POST", "/api/voice", {})
        self.assertEqual(status, 400, data)
        self.assertIn("缺少", data.get("error", ""))
        # 类型不对
        status, data = self.api("POST", "/api/voice", {"level": 123})
        self.assertEqual(status, 400, data)
        self.assertIn("字符串", data.get("error", ""))
        # 非法值不能改掉配置
        self.assertEqual(voice.get_level(), "normal")

    def test_task_temporary_override_does_not_change_global(self):
        conn = db.connect(self.db_path)
        try:
            sid = db.create_session(conn, "临时覆盖")
            tid = db.create_task(conn, "任务", title="临时", session_id=sid)
        finally:
            conn.close()
        status, data = self.api("POST", "/api/voice", {"level": "terse", "task_id": tid})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["level"], "terse")
        # 全局仍是 normal
        status, data = self.api("GET", "/api/voice")
        self.assertEqual(data["level"], "normal")
        status, data = self.api("GET", f"/api/voice?task_id={tid}")
        self.assertEqual(data["level"], "terse")
        conn = db.connect(self.db_path)
        try:
            task = db.get_task(conn, tid)
        finally:
            conn.close()
        self.assertEqual(task["meta"].get("voice_level"), "terse")


# ---------------------------------------------------------------------------
# ④ 接进 executor：提示词拼接（normal 原样）
# ---------------------------------------------------------------------------

class VoiceExecutorTest(VoiceHomeMixin, unittest.TestCase):
    def _logged_prompts(self) -> list[dict]:
        if not self.cli_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.cli_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _run(self, prompt: str, meta: dict | None = None) -> dict:
        tid = executor.start_task(
            self.db_path,
            prompt,
            cli=str(self.claude_py),
            mode="readonly",
            meta=meta or {},
            timeout=15,
        )
        return wait_task(self.db_path, tid)

    def test_normal_prompt_unchanged_bytes(self):
        task = self._run("正常任务")
        self.assertEqual(task["status"], "done")
        logs = self._logged_prompts()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["prompt"].encode("utf-8"), "正常任务".encode("utf-8"))
        self.assertNotIn("说话档位", logs[0]["prompt"])
        self.assertEqual(task["meta"].get("voice_level"), "normal")

    def test_non_normal_prompt_appended_at_end(self):
        voice.set_level("brief")
        task = self._run("正常任务")
        self.assertEqual(task["status"], "done")
        log = self._logged_prompts()[-1]
        expected = "正常任务\n\n" + voice.prompt_for("brief")
        self.assertEqual(log["prompt"], expected)
        self.assertTrue(log["prompt"].endswith(voice.prompt_for("brief")))
        self.assertEqual(task["meta"].get("voice_level"), "brief")

    def test_task_override_beats_global(self):
        voice.set_level("normal")
        task = self._run("正常任务", meta={"voice_level": "terse"})
        self.assertEqual(task["status"], "done")
        log = self._logged_prompts()[-1]
        self.assertEqual(log["prompt"], "正常任务\n\n" + voice.prompt_for("terse"))
        self.assertEqual(task["meta"].get("voice_level"), "terse")
        # 全局没动
        self.assertEqual(voice.get_level(), "normal")

    def test_wenyan_appends_prompt_but_does_not_filter_reply(self):
        voice.set_level("wenyan")
        task = self._run("说话档位测试")
        self.assertEqual(task["status"], "done")
        log = self._logged_prompts()[-1]
        self.assertIn(voice.prompt_for("wenyan"), log["prompt"])
        self.assertEqual(task["final_answer"], SAMPLE_REPLY)


# ---------------------------------------------------------------------------
# ⑤ 回复落库 meta 带 voice_level，非 normal 压自然语言但代码不动
# ---------------------------------------------------------------------------

class VoiceReplyFlowTest(VoiceHomeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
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
                return exc.code, json.loads(raw.decode("utf-8"))
            finally:
                exc.close()

    def _send_and_wait(self, sid: str, payload: dict | None = None) -> dict:
        body = {"content": "说话档位测试", "cli": str(self.claude_py), "mode": "只读"}
        body.update(payload or {})
        status, data = self.api("POST", f"/api/sessions/{sid}/messages", body)
        self.assertEqual(status, 201, data)
        tid = data["task"]["id"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status, detail = self.api("GET", f"/api/tasks/{tid}")
            if detail["task"]["status"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        else:
            self.fail("任务超时未结束")
        deadline = time.monotonic() + 6
        assistant = None
        while True:
            status, msgs = self.api("GET", f"/api/sessions/{sid}/messages")
            assistant = [m for m in msgs["messages"] if m["role"] == "assistant"][-1]
            content = assistant.get("content") or ""
            if content and not content.startswith("（任务进行中"):
                break
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)
        return {"task": detail["task"], "assistant": assistant}

    def test_normal_reply_meta_and_content_unchanged(self):
        status, data = self.api("POST", "/api/sessions", {})
        sid = data["session"]["id"]
        result = self._send_and_wait(sid)
        self.assertEqual(result["task"]["status"], "done")
        self.assertEqual(result["assistant"]["content"], SAMPLE_REPLY.strip())
        self.assertEqual(result["assistant"]["meta"].get("voice_level"), "normal")

    def test_brief_reply_compacts_prose_keeps_code_and_meta(self):
        voice.set_level("brief")
        status, data = self.api("POST", "/api/sessions", {})
        sid = data["session"]["id"]
        result = self._send_and_wait(sid)
        content = result["assistant"]["content"]
        self.assertEqual(result["assistant"]["meta"].get("voice_level"), "brief")
        self.assertNotIn("好的", content)
        self.assertNotIn("总结一下", content)
        self.assertNotIn("希望对你有帮助", content)
        self.assertLess(len(content), len(SAMPLE_REPLY.strip()))
        self.assertIn(
            "```python\ndef  f( x ):\n    return  x  +  1\n```",
            content,
        )
        self.assertIn("`a  b`", content)
        self.assertIn("$ python3 -m unittest discover -s tests", content)
        self.assertIn("ValueError: 出错了  42", content)

    def test_terse_and_wenyan_and_per_message_override(self):
        # 文言档：只换提示词，落库内容不额外过滤，meta 记 wenyan
        voice.set_level("wenyan")
        status, data = self.api("POST", "/api/sessions", {})
        sid = data["session"]["id"]
        result = self._send_and_wait(sid)
        self.assertEqual(result["assistant"]["meta"].get("voice_level"), "wenyan")
        self.assertEqual(result["assistant"]["content"], SAMPLE_REPLY.strip())

        # 全局改回正常，用单条消息临时覆盖 brief：任务记录生效，全局不变
        voice.set_level("normal")
        status, data = self.api("POST", "/api/sessions", {})
        sid2 = data["session"]["id"]
        result = self._send_and_wait(sid2, {"voice_level": "brief"})
        self.assertEqual(result["assistant"]["meta"].get("voice_level"), "brief")
        self.assertNotIn("好的", result["assistant"]["content"])
        self.assertEqual(voice.get_level(), "normal")
        # 全局接口读出来还是 normal
        status, data = self.api("GET", "/api/voice")
        self.assertEqual(data["level"], "normal")


# ---------------------------------------------------------------------------
# ⑥ 手机页状态里能拿到档位
# ---------------------------------------------------------------------------

class VoiceMobileStatusTest(VoiceHomeMixin, unittest.TestCase):
    def test_mobile_status_contains_global_voice_level(self):
        voice.set_level("terse")
        status = mobile.build_mobile_status(self.db_path)
        self.assertTrue(status.get("ok"))
        self.assertEqual(status.get("voice_level"), "terse")
        self.assertEqual(status.get("voice_name"), "极简")
        self.assertEqual(status.get("voice", {}).get("level"), "terse")
        self.assertEqual(
            [i["key"] for i in status.get("voice", {}).get("levels", [])],
            ["normal", "brief", "terse", "wenyan"],
        )

    def test_mobile_page_reads_voice_badge(self):
        html = (web.WEB_DIR / "m.html").read_text(encoding="utf-8")
        self.assertIn("voiceBadge", html)
        self.assertIn("voice_name", html)


# ---------------------------------------------------------------------------
# 界面静态断言（不需要浏览器）
# ---------------------------------------------------------------------------

class VoiceUiStaticTest(unittest.TestCase):
    def test_index_has_voice_picker_and_no_innerhtml(self):
        html = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
        for text in ("voiceLevel", "说话：", "正常", "简明", "极简", "文言文"):
            self.assertIn(text, html)
        js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn("/api/voice", js)
        self.assertNotIn("innerHTML", js)
        css = (web.WEB_DIR / "style.css").read_text(encoding="utf-8")
        self.assertIn(".voice-picker", css)


if __name__ == "__main__":
    unittest.main()
