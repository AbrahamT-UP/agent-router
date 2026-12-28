"""T47 验收：回复文字语音播报（清理纯函数、跨平台命令构造、接口、前端按钮与自动播报开关）。

不真的出声：TTS 子进程用假 Popen 模拟。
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

from agent_router import speech, web  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"
INDEX_HTML = WEB / "index.html"
APP_JS = WEB / "app.js"
STYLE_CSS = WEB / "style.css"


# ---------------------------------------------------------------------------
# 清理函数纯函数用例
# ---------------------------------------------------------------------------

class CleanForSpeechTest(unittest.TestCase):
    def test_long_code_block_replaced_with_line_count(self):
        text = "看这段：\n```python\nline1\nline2\nline3\nline4\n```\n完事"
        cleaned = speech.clean_for_speech(text)
        self.assertIn("（代码块，4 行，不念）", cleaned)
        self.assertNotIn("line1", cleaned)
        self.assertIn("看这段", cleaned)
        self.assertIn("完事", cleaned)

    def test_unclosed_code_block_also_handled(self):
        text = "```\na\nb\nc\nd"
        cleaned = speech.clean_for_speech(text)
        self.assertIn("（代码块，4 行，不念）", cleaned)

    def test_short_code_block_is_read(self):
        text = "```\necho hi\n```"
        cleaned = speech.clean_for_speech(text)
        self.assertIn("echo hi", cleaned)
        self.assertNotIn("代码块", cleaned)

    def test_bold_heading_and_inline_code_removed(self):
        text = "## 标题 **加粗** 和 `code()`\n__另一段__ *斜体*"
        cleaned = speech.clean_for_speech(text)
        self.assertIn("标题 加粗 和 code()", cleaned)
        self.assertIn("另一段 斜体", cleaned)
        self.assertNotIn("##", cleaned)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("__", cleaned)
        self.assertNotIn("`", cleaned)

    def test_links_keep_text_drop_url(self):
        text = "见 [文档](https://example.com/a?b=1) 和 ![截图](https://example.com/x.png) 以及 https://bare.example.com/x"
        cleaned = speech.clean_for_speech(text)
        self.assertIn("文档", cleaned)
        self.assertIn("截图", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("example.com", cleaned)

    def test_table_rows_joined_with_dunhao(self):
        text = "| 名字 | 数量 |\n| --- | ---: |\n| 苹果 | 2 |\n| 香蕉 | 3 |"
        cleaned = speech.clean_for_speech(text)
        lines = [line for line in cleaned.split("\n") if line.strip()]
        self.assertEqual(lines, ["名字、数量", "苹果、2", "香蕉、3"])
        self.assertNotIn("|", cleaned)
        self.assertNotIn("---", cleaned)

    def test_symbol_only_lines_removed(self):
        text = "第一行\n---\n***\n===\n\n最后一行"
        cleaned = speech.clean_for_speech(text)
        self.assertEqual(cleaned, "第一行\n最后一行")

    def test_long_text_truncated_with_notice(self):
        text = "字" * 3000
        cleaned = speech.clean_for_speech(text)
        self.assertTrue(cleaned.endswith(speech.TRUNCATE_SUFFIX))
        self.assertIn("后面还长，先念这么多", cleaned)
        self.assertEqual(len(cleaned), speech.MAX_SPEAK_CHARS + len(speech.TRUNCATE_SUFFIX))
        self.assertTrue(cleaned.startswith("字" * speech.MAX_SPEAK_CHARS))

    def test_short_text_not_truncated(self):
        self.assertEqual(speech.clean_for_speech("你好"), "你好")

    def test_empty_and_symbol_only_text(self):
        self.assertEqual(speech.clean_for_speech(""), "")
        self.assertEqual(speech.clean_for_speech("   \n\n"), "")
        self.assertEqual(speech.clean_for_speech("---\n***\n==="), "")
        self.assertEqual(speech.clean_for_speech(None), "")

    def test_crlf_and_lists(self):
        text = "- 第一项\r\n1. 第二项\r\n> 引用一句"
        cleaned = speech.clean_for_speech(text)
        self.assertEqual(cleaned, "第一项\n第二项\n引用一句")


# ---------------------------------------------------------------------------
# 跨平台命令构造
# ---------------------------------------------------------------------------

class BuildCommandTest(unittest.TestCase):
    def test_mac_prefers_tingting(self):
        with mock.patch.object(speech, "_mac_has_tingting", return_value=True):
            cmd, engine = speech.build_tts_command("darwin", which=lambda name: "/usr/bin/say")
        self.assertEqual(cmd, ["/usr/bin/say", "-v", "Tingting"])
        self.assertEqual(engine, "say")

    def test_mac_falls_back_to_plain_say(self):
        with mock.patch.object(speech, "_mac_has_tingting", return_value=False):
            cmd, engine = speech.build_tts_command("darwin", which=lambda name: "/usr/bin/say")
        self.assertEqual(cmd, ["/usr/bin/say"])
        self.assertEqual(engine, "say")

    def test_windows_uses_powershell_and_stdin(self):
        cmd, engine = speech.build_tts_command(
            "win32", which=lambda name: "C:\\Windows\\powershell.exe" if name == "powershell" else None
        )
        self.assertEqual(engine, "powershell")
        self.assertEqual(cmd[0], "C:\\Windows\\powershell.exe")
        self.assertIn("-NoProfile", cmd)
        self.assertIn("-Command", cmd)
        script = cmd[-1]
        self.assertIn("System.Speech", script)
        self.assertIn("SpeechSynthesizer", script)
        self.assertIn("[Console]::OpenStandardInput()", script)
        self.assertIn("$s.Rate=1", script)
        # 文本不会拼进命令行
        self.assertNotIn("你好", script)

    def test_linux_uses_espeak_or_espeak_ng(self):
        def which(name):
            return "/usr/bin/espeak-ng" if name == "espeak-ng" else None

        cmd, engine = speech.build_tts_command("linux", which=which)
        self.assertEqual(cmd, ["/usr/bin/espeak-ng", "--stdin"])
        self.assertEqual(engine, "espeak-ng")

    def test_linux_without_tts_gives_chinese_error(self):
        with self.assertRaises(speech.NoTTSError) as ctx:
            speech.build_tts_command("linux", which=lambda name: None)
        self.assertEqual(
            str(ctx.exception),
            "这台机器上没有可用的语音播报（需要先装 espeak 或类似工具）",
        )

    def test_other_missing_tools_also_give_chinese_error(self):
        with self.assertRaises(speech.NoTTSError):
            speech.build_tts_command("darwin", which=lambda name: None)
        with self.assertRaises(speech.NoTTSError):
            speech.build_tts_command("win32", which=lambda name: None)


# ---------------------------------------------------------------------------
# 接口用例（服务端真起 HTTP，subprocess 用 mock）
# ---------------------------------------------------------------------------

class FakeStdin:
    def __init__(self):
        self.chunks: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.chunks.append(data)
        return len(data)

    def close(self) -> None:
        self.closed = True

    def data(self) -> bytes:
        return b"".join(self.chunks)


class FakeProc:
    def __init__(self, command, kwargs):
        self.command = command
        self.kwargs = kwargs
        self.pid = 999999999
        self.returncode = None
        self.stdin = FakeStdin()
        self.terminated = False
        self.killed = False
        self._done = threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self._done.wait(timeout if timeout is not None else 5)
        return self.returncode if self.returncode is not None else 0

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self._done.set()

    def kill(self):
        self.killed = True
        self.returncode = -9
        self._done.set()

    def finish(self):
        self.returncode = 0
        self._done.set()


class SpeechApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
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
        if cls._old_env is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_env
        cls.tmp.cleanup()

    def setUp(self):
        old_player = speech._PLAYER
        new_player = speech.SpeechPlayer()
        speech._PLAYER = new_player
        self.addCleanup(lambda: speech.stop())
        self.addCleanup(lambda: setattr(speech, "_PLAYER", old_player))
        self.created: list[FakeProc] = []

        def fake_popen(command, **kwargs):
            proc = FakeProc(command, kwargs)
            self.created.append(proc)
            return proc

        self._popen_patcher = mock.patch.object(speech.subprocess, "Popen", side_effect=fake_popen)
        self._popen_patcher.start()
        self.addCleanup(self._popen_patcher.stop)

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

    def _wait_stdin(self, proc: FakeProc, expected: bytes, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.stdin.data() == expected:
                return
            time.sleep(0.01)
        self.assertEqual(proc.stdin.data(), expected)

    def test_play_no_tts_returns_chinese_error(self):
        with mock.patch.object(
            speech, "build_tts_command", side_effect=speech.NoTTSError(speech.NO_TTS_MESSAGE)
        ):
            status, data, raw = self._request(
                "POST", "/api/speech/play", {"text": "你好", "message_id": "m1"}
            )
        self.assertEqual(status, 400, raw)
        self.assertEqual(data.get("error"), speech.NO_TTS_MESSAGE)
        self.assertIn("没有可用的语音播报", data.get("error", ""))
        self.assertEqual(self.created, [])

    def test_play_cleans_and_passes_text_via_stdin_only(self):
        with mock.patch.object(
            speech, "build_tts_command", return_value=(["/usr/bin/mocktts", "--stdin"], "mock")
        ):
            dangerous = '**注意**\n```py\na\nb\nc\nd\n```\n[链接](https://x.test/a)\n"引号"; $(rm -rf /)'
            status, data, raw = self._request(
                "POST", "/api/speech/play", {"text": dangerous, "message_id": "msg-9"}
            )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))
        self.assertTrue(data.get("playing"))
        self.assertEqual(data.get("message_id"), "msg-9")
        self.assertEqual(data.get("engine"), "mock")
        self.assertIn("（代码块，4 行，不念）", data.get("spoken_text", ""))
        self.assertNotIn("**", data.get("spoken_text", ""))
        self.assertNotIn("https://", data.get("spoken_text", ""))
        self.assertEqual(len(self.created), 1)
        proc = self.created[0]
        # 文本只通过 stdin 传，命令行里只有固定参数
        self.assertEqual(proc.command, ["/usr/bin/mocktts", "--stdin"])
        expected = data["spoken_text"].encode("utf-8")
        self._wait_stdin(proc, expected)
        self.assertTrue(proc.stdin.closed)
        status, status_data, _ = self._request("GET", "/api/speech/status")
        self.assertEqual(status, 200)
        self.assertTrue(status_data.get("playing"))
        self.assertEqual(status_data.get("message_id"), "msg-9")

    def test_play_long_text_truncated_and_explained(self):
        long_text = "长" * 3000
        with mock.patch.object(
            speech, "build_tts_command", return_value=(["/usr/bin/mocktts"], "mock")
        ):
            status, data, raw = self._request("POST", "/api/speech/play", {"text": long_text})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("truncated"))
        self.assertTrue(data.get("input_truncated"))
        self.assertIn("截断", data.get("message", ""))
        self.assertIn("后面还长，先念这么多", data.get("spoken_text", ""))
        self.assertLessEqual(
            len(data.get("spoken_text", "")),
            speech.MAX_SPEAK_CHARS + len(speech.TRUNCATE_SUFFIX),
        )
        self.assertLessEqual(len(long_text[: speech.MAX_INPUT_CHARS]), 2000)

    def test_play_only_truncates_to_1200_when_input_under_2000(self):
        text = "中" * 1500
        with mock.patch.object(
            speech, "build_tts_command", return_value=(["/usr/bin/mocktts"], "mock")
        ):
            status, data, raw = self._request("POST", "/api/speech/play", {"text": text})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("truncated"))
        self.assertFalse(data.get("input_truncated"))
        self.assertIn("1200", data.get("message", ""))

    def test_play_empty_and_bad_payload(self):
        status, data, _ = self._request("POST", "/api/speech/play", {"text": "   "})
        self.assertEqual(status, 400)
        self.assertIn("没有可播报的文字", data.get("error", ""))
        status, data, _ = self._request("POST", "/api/speech/play", {})
        self.assertEqual(status, 400)
        self.assertIn("缺少", data.get("error", ""))
        status, data, _ = self._request("POST", "/api/speech/play", {"text": 123})
        self.assertEqual(status, 400)
        self.assertIn("字符串", data.get("error", ""))

    def test_new_play_stops_previous_process(self):
        with mock.patch.object(
            speech, "build_tts_command", return_value=(["/usr/bin/mocktts"], "mock")
        ):
            status, _, _ = self._request("POST", "/api/speech/play", {"text": "第一条", "message_id": "a"})
            self.assertEqual(status, 200)
            first = self.created[0]
            status, _, _ = self._request("POST", "/api/speech/play", {"text": "第二条", "message_id": "b"})
            self.assertEqual(status, 200)
            second = self.created[1]
        self.assertTrue(first.terminated or first.killed)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not second.stdin.chunks:
            time.sleep(0.01)
        self.assertEqual(second.stdin.data(), "第二条".encode("utf-8"))
        status, data, _ = self._request("GET", "/api/speech/status")
        self.assertTrue(data.get("playing"))
        self.assertEqual(data.get("message_id"), "b")

    def test_stop_without_playing_is_idempotent(self):
        status, data, _ = self._request("POST", "/api/speech/stop", {})
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        self.assertFalse(data.get("playing"))
        self.assertFalse(data.get("stopped"))
        # 再停一次、空 body 也成功
        status, data, _ = self._request("POST", "/api/speech/stop", {})
        self.assertEqual(status, 200)
        self.assertFalse(data.get("stopped"))
        status, data, _ = self._request("POST", "/api/speech/stop")
        self.assertEqual(status, 200)
        self.assertFalse(data.get("playing"))

    def test_stop_kills_running_process_then_status_not_playing(self):
        with mock.patch.object(
            speech, "build_tts_command", return_value=(["/usr/bin/mocktts"], "mock")
        ):
            status, _, _ = self._request("POST", "/api/speech/play", {"text": "念一会儿", "message_id": "x"})
            self.assertEqual(status, 200)
            status, data, _ = self._request("POST", "/api/speech/stop", {})
        self.assertEqual(status, 200)
        self.assertTrue(data.get("stopped"))
        self.assertFalse(data.get("playing"))
        proc = self.created[0]
        self.assertTrue(proc.terminated or proc.killed)
        status, data, _ = self._request("GET", "/api/speech/status")
        self.assertFalse(data.get("playing"))
        # 停完再停还是成功
        status, data, _ = self._request("POST", "/api/speech/stop", {})
        self.assertEqual(status, 200)
        self.assertFalse(data.get("stopped"))

    def test_natural_finish_clears_status(self):
        with mock.patch.object(
            speech, "build_tts_command", return_value=(["/usr/bin/mocktts"], "mock")
        ):
            status, _, _ = self._request("POST", "/api/speech/play", {"text": "马上念完"})
            self.assertEqual(status, 200)
            self.created[0].finish()
            deadline = time.monotonic() + 2
            playing = True
            while time.monotonic() < deadline:
                _, data, _ = self._request("GET", "/api/speech/status")
                playing = data.get("playing")
                if not playing:
                    break
                time.sleep(0.02)
        self.assertFalse(playing)


# ---------------------------------------------------------------------------
# 前端静态检查
# ---------------------------------------------------------------------------

class SpeechUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_settings_has_auto_speak_switch_default_off(self):
        self.assertIn('id="autoSpeakEnabled"', self.html)
        self.assertIn("自动播报回复", self.html)
        self.assertIn('id="speechState"', self.html)
        self.assertIn('id="speechPanel"', self.html)
        # 默认不勾选
        self.assertRegex(self.html, r'<input[^>]*id="autoSpeakEnabled"[^>]*>')
        tag = self.html[self.html.index('id="autoSpeakEnabled"') - 100 : self.html.index('id="autoSpeakEnabled"') + 100]
        self.assertNotIn("checked", tag)
        self.assertIn("AUTO_SPEAK_STORAGE_KEY", self.js)
        self.assertIn("ar-auto-speak-reply", self.js)
        self.assertIn('autoSpeakEnabled.addEventListener("change"', self.js)
        self.assertIn("initAutoSpeakSetting", self.js)
        self.assertIn("saveAutoSpeakSetting", self.js)

    def test_message_action_button_and_handlers(self):
        for needle in (
            "🔊 念",
            "⏹ 停",
            "msg-speak-btn",
            'speakBtn.dataset.action = "speak"',
            "toggleSpeechMessage",
            "playSpeechMessage",
            "stopSpeakRequest",
            "updateSpeechButtons",
            "speechPollTick",
            "handleMessagesSpeech",
            "findAutoSpeakReply",
            "/api/speech/play",
            "/api/speech/stop",
            "/api/speech/status",
            "message_id: id",
            'event.target.closest(".msg-speak-btn")',
            'messageFeed.querySelectorAll(".msg-speak-btn")',
            "msg-actions",
        ):
            self.assertIn(needle, self.js, f"app.js 缺少 T47 逻辑：{needle}")
        self.assertNotIn("innerHTML", self.js)

    def test_stop_old_speech_on_change_or_retry_and_auto_play(self):
        self.assertIn("正在念的回复被改过、重生成或删掉了", self.js)
        self.assertIn("重生成前先停掉旧的朗读", self.js)
        self.assertIn("state.speak.auto", self.js)
        self.assertIn('{ auto: true }', self.js)
        # 切会话/首次加载不自动念历史回复
        self.assertIn("切会话或首次加载", self.js)

    def test_css_uses_theme_variables_not_hardcoded(self):
        self.assertIn(".msg-speak-btn", self.css)
        self.assertIn(".msg-speak-btn.is-playing", self.css)
        block = self.css[self.css.index("/* T47 回复语音播报"):]
        self.assertNotRegex(block, r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d")
        self.assertIn("var(--green)", block)
        self.assertIn("var(--on-green)", block)


if __name__ == "__main__":
    unittest.main()
