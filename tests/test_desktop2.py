"""T19b 验收：分屏/快捷键/命令面板、语音输入、电脑操作安全阀、安卓模拟器并排。

不联网、不碰真机真模拟器：adb/emulator 用临时 .py 脚本或注入 runner 模拟，
whisper 用临时 .py 脚本模拟，高危任务用 tests/fake_cli.py 跑。
"""

from __future__ import annotations

import base64
import gc
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import android, config as cfgmod, db, executor, safety, shortcuts, voice, web  # noqa: E402

FAKE_CLI = Path(__file__).resolve().parent / "fake_cli.py"
CJK_RE = re.compile(r"[一-鿿]")


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def make_png_bytes() -> bytes:
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )


FAKE_ADB_SCRIPT = r'''import base64
import json
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_ADB_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args, ensure_ascii=False) + "\n")

if args == ["devices"]:
    sys.stdout.write(
        "List of devices attached\n"
        "emulator-5554\tdevice\n"
        "R58M123\tunauthorized\n"
        "\n"
    )
    sys.exit(0)
if "screencap" in args:
    if "bad-device" in args:
        sys.stderr.write("error: device 'bad-device' not found\n")
        sys.exit(1)
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    sys.stdout.buffer.write(png)
    sys.exit(0)
if "tap" in args or "keyevent" in args:
    sys.stdout.write("ok\n")
    sys.exit(0)
sys.stderr.write("unknown fake adb args\n")
sys.exit(2)
'''

FAKE_EMULATOR_SCRIPT = r'''import json
import os
import sys

log = os.environ.get("FAKE_EMULATOR_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
sys.stdout.write("Pixel_8_API_34\nSmall_Phone\n")
'''

FAKE_WHISPER_SCRIPT = r'''import json
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_WHISPER_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": args}, ensure_ascii=False) + "\n")
    audio = args[args.index("-f") + 1] if "-f" in args else ""
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "audio": audio,
            "audio_exists": bool(audio) and os.path.exists(audio),
            "audio_size": os.path.getsize(audio) if audio and os.path.exists(audio) else -1,
        }, ensure_ascii=False) + "\n")
sys.stdout.write(
    "[00:00:00.000 --> 00:00:02.000] 你好世界\n"
    "[00:00:02.000 --> 00:00:04.000] 这是语音测试\n"
)
'''


class WebCaseBase(unittest.TestCase):
    """每个测试类一个临时 home + 本地服务；所有请求只走 127.0.0.1。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls.ar_home = cls.root / "ar_home"
        cls.work_dir = cls.root / "work"
        cls.ar_home.mkdir(parents=True, exist_ok=True)
        cls.work_dir.mkdir(parents=True, exist_ok=True)
        cls._old_env = {
            key: os.environ.get(key)
            for key in (
                "AGENT_ROUTER_HOME",
                "AGENT_ROUTER_WHISPER",
                "AGENT_ROUTER_WHISPER_MODEL",
                "AGENT_ROUTER_ADB",
                "AGENT_ROUTER_EMULATOR",
            )
        }
        os.environ["AGENT_ROUTER_HOME"] = str(cls.ar_home)
        cfg = cfgmod.load_config()
        cfg["dirs"]["work_dir"] = str(cls.work_dir)
        cfg["features"]["confirm_dangerous"] = True
        cfgmod.save_config(cfg)
        cls.db_path = cls.root / "test.db"
        conn = db.connect(cls.db_path)
        conn.close()
        cls.server = web.create_server("127.0.0.1", 0, db_path=cls.db_path)
        cls.host, cls.port = cls.server.server_address
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        for tid in list(executor.active_task_ids()) + list(executor.queued_task_ids()):
            try:
                executor.stop_task(tid, db_path=cls.db_path, wait=2)
            except Exception:
                pass
        deadline = time.monotonic() + 3
        while (executor.active_task_ids() or executor.queued_task_ids()) and time.monotonic() < deadline:
            time.sleep(0.05)
        try:
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
        except Exception:
            pass
        android.reset_runner()
        for key, value in cls._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        cls.tmp.cleanup()

    def request(self, method: str, path: str, payload=None, raw_body=None, content_type=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=20)
        try:
            headers = {}
            body = None
            if raw_body is not None:
                body = raw_body
                if content_type:
                    headers["Content-Type"] = content_type
            elif payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            data = {}
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    data = {}
            return resp.status, hdrs, data, raw
        finally:
            conn.close()

    def json_req(self, method: str, path: str, payload=None):
        status, _headers, data, raw = self.request(method, path, payload=payload)
        return status, data, raw

    def create_session(self, title: str = "T19b 会话") -> str:
        status, data, raw = self.json_req("POST", "/api/sessions", {"title": title})
        self.assertEqual(status, 201, raw)
        return data["session"]["id"]

    def start_chat_task(self, content: str, mode: str = "完全放开") -> tuple[str, str]:
        sid = self.create_session()
        status, data, raw = self.json_req(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": content, "cli": str(FAKE_CLI), "mode": mode},
        )
        self.assertEqual(status, 201, raw)
        return sid, data["task"]["id"]

    def wait_task(self, tid: str, statuses: tuple[str, ...], timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            status, data, _raw = self.json_req("GET", f"/api/tasks/{tid}")
            self.assertEqual(status, 200)
            last = data.get("task") or {}
            if last.get("status") in statuses:
                return data
            time.sleep(0.05)
        self.fail(f"任务 {tid} 没有在 {timeout} 秒内进入 {statuses}，最后状态：{last.get('status')}")

    def stop_all_active(self):
        for tid in list(executor.active_task_ids()) + list(executor.queued_task_ids()):
            try:
                executor.stop_task(tid, db_path=self.db_path, wait=2)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# ① 命令面板动作清单与快捷键表；⑧ 分屏比例纯函数；⑦ 界面 id 检查
# ---------------------------------------------------------------------------


class DesktopMetaTest(WebCaseBase):
    def test_shortcuts_and_palette_constants_and_api_are_chinese(self):
        status, data, raw = self.json_req("GET", "/api/desktop/shortcuts")
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))
        self.assertTrue(has_chinese(data.get("message", "")))

        shortcut_list = data["shortcuts"]
        keys = [item["keys"] for item in shortcut_list]
        for expected in ("Ctrl+Enter", "Ctrl+K", "Ctrl+1…Ctrl+9", "Ctrl+\\", "Esc", "Ctrl+Shift+S"):
            self.assertIn(expected, keys)
        for item in shortcut_list:
            self.assertTrue(has_chinese(item["desc"]), item)
        self.assertEqual(shortcut_list, shortcuts.shortcuts_info())

        palette = data["palette"]
        ids = [item["id"] for item in palette]
        for expected in (
            "new_session",
            "toggle_split",
            "toggle_design",
            "toggle_autoscroll",
            "run_template",
            "switch_tab:chat",
            "switch_tab:files",
            "switch_tab:browser",
            "switch_tab:map",
            "switch_tab:automation",
            "switch_tab:phone",
            "switch_tab:computer",
        ):
            self.assertIn(expected, ids)
        for item in palette:
            self.assertTrue(has_chinese(item["title"]), item)
            self.assertTrue(has_chinese(item["desc"]), item)
        self.assertEqual(palette, shortcuts.palette_actions())

        tabs = data["tabs"]
        self.assertEqual(
            [t["view"] for t in tabs],
            ["chat", "files", "browser", "map", "automation", "phone", "computer", "git", "settings"],
        )
        for tab in tabs:
            self.assertTrue(tab["label"], tab)
            if tab["view"] != "git":
                self.assertTrue(has_chinese(tab["label"]), tab)

    def test_split_ratio_clamp_pure_function(self):
        self.assertEqual(shortcuts.clamp_split_ratio(0), 20.0)
        self.assertEqual(shortcuts.clamp_split_ratio(-30), 20.0)
        self.assertEqual(shortcuts.clamp_split_ratio(19.9), 20.0)
        self.assertEqual(shortcuts.clamp_split_ratio(20), 20.0)
        self.assertEqual(shortcuts.clamp_split_ratio(50), 50.0)
        self.assertEqual(shortcuts.clamp_split_ratio(57.5), 57.5)
        self.assertEqual(shortcuts.clamp_split_ratio("65"), 65.0)
        self.assertEqual(shortcuts.clamp_split_ratio(80), 80.0)
        self.assertEqual(shortcuts.clamp_split_ratio(80.1), 80.0)
        self.assertEqual(shortcuts.clamp_split_ratio(999), 80.0)
        self.assertEqual(shortcuts.clamp_split_ratio(None), 50.0)
        self.assertEqual(shortcuts.clamp_split_ratio(""), 50.0)
        self.assertEqual(shortcuts.clamp_split_ratio("abc"), 50.0)
        self.assertEqual(shortcuts.clamp_split_ratio(True), 50.0)
        self.assertEqual(shortcuts.clamp_split_ratio(float("nan")), 50.0)
        self.assertEqual(shortcuts.clamp_split_ratio(float("inf")), 80.0)
        self.assertEqual(shortcuts.clamp_split_ratio(float("-inf")), 20.0)

    def test_index_ids_and_frontend_tokens(self):
        html = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
        required_ids = (
            "splitToggleBtn",
            "shortcutsBtn",
            "shortcutsModal",
            "shortcutList",
            "commandPaletteModal",
            "commandPaletteInput",
            "commandPaletteList",
            "voiceMicBtn",
            "dangerConfirmModal",
            "dangerConfirmTitle",
            "dangerConfirmCommand",
            "dangerConfirmOkBtn",
            "dangerConfirmCancelBtn",
            "panel-phone",
            "panel-computer",
            "phoneOpenBtn",
            "phoneBackBtn",
            "phoneStatus",
            "phoneDeviceSelect",
            "phonePauseBtn",
            "phoneScreenImg",
            "phoneKeyBackBtn",
            "phoneKeyHomeBtn",
            "phoneKeyAppSwitchBtn",
            "computerOpenBtn",
            "computerBackBtn",
            "computerStatus",
            "computerConfirmToggle",
            "computerStopBtn",
            "computerSteps",
            "splitRoot",
            "splitDivider",
        )
        for element_id in required_ids:
            self.assertRegex(
                html,
                r'id="' + re.escape(element_id) + r'"',
                f"index.html 缺少 id={element_id}",
            )
        for keyword in ("分屏", "快捷键", "命令面板", "高危命令确认", "确认执行", "取消", "手机", "电脑操作"):
            self.assertIn(keyword, html)
        self.assertIn('data-view="phone"', html)
        self.assertIn('data-view="computer"', html)

        css = (web.WEB_DIR / "style.css").read_text(encoding="utf-8")
        for token in (
            ".workspace.is-split",
            ".split-root",
            ".split-divider",
            ".split-tabs",
            "@media (max-width:900px)",
            ".mic-btn.is-listening",
            ".shortcut-list",
            ".palette-modal",
            ".danger-modal",
            ".phone-main",
            ".computer-main",
        ):
            self.assertIn(token, css, token)

        js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        for token in (
            "function clampSplitRatio",
            "webkitSpeechRecognition",
            "SpeechRecognition",
            "MediaRecorder",
            "/api/voice/transcribe",
            "正在听…",
            "Ctrl+K",
            "Ctrl+Shift+S",
            "/api/desktop/shortcuts",
            "/api/android/devices",
            "/api/android/screen",
            "/api/android/tap",
            "/api/android/key",
            "/api/computer/status",
            "/api/tasks/",
            "autoScroll",
        ):
            self.assertIn(token, js, token)


# ---------------------------------------------------------------------------
# ② 高危命令识别、等待确认 → 确认执行 / 取消
# ---------------------------------------------------------------------------


class SafetyTest(WebCaseBase):
    def test_dangerous_patterns_hit_and_miss(self):
        keys = {item["key"] for item in safety.DANGEROUS_COMMAND_PATTERNS}
        self.assertTrue(
            {"rm_rf", "del_force", "rd_force", "format", "mkfs", "dd_if", "shutdown", "overwrite_system_file"}
            <= keys
        )
        for item in safety.DANGEROUS_COMMAND_PATTERNS:
            self.assertTrue(has_chinese(item["label"]), item)
            self.assertTrue(item["pattern"], item)

        hits = [
            "rm -rf /tmp/demo",
            "sudo rm -fr /var/tmp/x",
            "rm -r -f build",
            "del /f /s /q C:\\temp\\demo",
            "del /q /s /f old",
            "rd /s /q C:\\old",
            "rmdir /s /q olddir",
            "format C: /q",
            "mkfs.ext4 /dev/sdb1",
            "dd if=/dev/zero of=/dev/sda",
            "shutdown /s /t 0",
            "echo bad > C:\\Windows\\System32\\drivers\\etc\\hosts",
            "echo bad > /etc/passwd",
            "echo bad >: /etc/shadow",
        ]
        for text in hits:
            with self.subTest(text=text):
                found = safety.find_dangerous_commands(text)
                self.assertTrue(found, text)
                self.assertTrue(safety.is_dangerous_command(text), text)
                for hit in found:
                    self.assertTrue(has_chinese(hit["label"]), hit)
                    self.assertTrue(hit["command"], hit)

        misses = [
            "",
            "git status",
            "python3 -m unittest discover -s tests",
            "ls -la /tmp",
            "echo hello > out.txt",
            "rm single.txt",
            "del single.txt",
            "format json output",
            "解释一下 shutdown_script.py 的作用",
            "git commit -m 'update docs'",
        ]
        for text in misses:
            with self.subTest(text=text):
                self.assertFalse(safety.is_dangerous_command(text), text)
                self.assertEqual(safety.find_dangerous_commands(text), [])

        found = safety.find_dangerous_commands("请执行 rm -rf /tmp/a\n然后 del /f /s /q C:\\x")
        self.assertEqual(len(found), 2)
        self.assertIn("rm -rf /tmp/a", safety.dangerous_command_text(found))
        self.assertIn("del /f /s /q C:\\x", safety.dangerous_command_text(found))

    def test_high_risk_task_waits_then_confirm_runs(self):
        sid, tid = self.start_chat_task(
            "请清理目录 rm -rf /tmp/ar_test_only_very_long_command_tail_1234567890"
        )
        data = self.wait_task(tid, ("waiting_confirm",))
        task = data["task"]
        self.assertEqual(task["status"], "waiting_confirm")
        self.assertEqual(task["status_label"], "等待确认")
        pending = task["meta"]["pending_confirm"]
        self.assertIn("rm -rf /tmp/ar_test_only_very_long_command_tail_1234567890", pending["command"])
        self.assertTrue(has_chinese(pending["title"]))
        self.assertTrue(has_chinese(pending["hint"]))
        # 这一步还没跑 CLI：任务记录里没有完成时间
        self.assertIsNone(task.get("finished_at"))

        # 电脑操作接口：步骤字段齐全、输出截断到 300 字、带待确认信息
        status, comp, raw = self.json_req("GET", "/api/computer/status")
        self.assertEqual(status, 200, raw)
        self.assertTrue(comp.get("ok"))
        self.assertTrue(comp.get("confirm_enabled"))
        self.assertTrue(has_chinese(comp.get("message", "")))
        self.assertIsNotNone(comp.get("pending_confirm"))
        self.assertEqual(comp["pending_confirm"]["task_id"], tid)
        self.assertIn("rm -rf", comp["pending_confirm"]["command"])
        steps = comp.get("steps") or []
        self.assertTrue(steps)
        waiting_step = next((s for s in steps if "确认" in s["action"]), None)
        self.assertIsNotNone(waiting_step)
        for key in ("time", "action", "command", "status", "status_label", "output"):
            self.assertIn(key, waiting_step)
        self.assertIn("rm -rf", waiting_step["command"])
        self.assertTrue(has_chinese(waiting_step["status_label"]))
        self.assertLessEqual(len(waiting_step["output"]), 300)
        self.assertEqual(comp["task"]["id"], tid)
        self.assertTrue(comp["tasks"])
        self.assertTrue(comp["dangerous_patterns"])

        # 确认后真的跑起来，并完成占位消息回填
        status, conf, raw = self.json_req("POST", f"/api/tasks/{tid}/confirm", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(conf.get("ok"))
        self.assertEqual(conf["task"]["status"], "queued")
        done = self.wait_task(tid, ("done", "failed", "cancelled", "timeout"))
        self.assertEqual(done["task"]["status"], "done", done["task"])

        # 确认后 pending_confirm 清掉；电脑操作步骤能看到执行内容
        status, comp2, _raw = self.json_req("GET", f"/api/computer/status?task_id={tid}")
        self.assertEqual(status, 200)
        self.assertIsNone(comp2.get("pending_confirm"))
        actions = [s["action"] for s in comp2.get("steps") or []]
        self.assertTrue(any("确认" in a for a in actions))

        # 占位回复已回填成最终答复，不再是 pending
        status, msgs, raw = self.json_req("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(status, 200, raw)
        assistant = [m for m in msgs["messages"] if m["role"] == "assistant"]
        self.assertTrue(assistant)
        self.assertFalse(assistant[-1]["meta"].get("pending"))

        # 再确认一次：不在等待确认状态，中文报错
        status, err, _raw = self.json_req("POST", f"/api/tasks/{tid}/confirm", {})
        self.assertEqual(status, 409)
        self.assertTrue(has_chinese(err.get("error", "")))

    def test_high_risk_task_reject_marks_cancelled(self):
        sid, tid = self.start_chat_task("执行 rd /s /q C:\\Windows\\Temp\\demo")
        self.wait_task(tid, ("waiting_confirm",))
        status, rej, raw = self.json_req("POST", f"/api/tasks/{tid}/reject", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(rej.get("ok"))
        task = rej["task"]
        self.assertEqual(task["status"], "cancelled")
        self.assertEqual(task["status_label"], "已停止")
        self.assertIn("取消", task.get("error", ""))
        self.assertNotIn("pending_confirm", task.get("meta") or {})
        self.assertIsNotNone(task.get("finished_at"))

        status, comp, _raw = self.json_req("GET", f"/api/computer/status?task_id={tid}")
        self.assertEqual(status, 200)
        self.assertIsNone(comp.get("pending_confirm"))

        # 会话里的占位回复也变成已停止
        status, msgs, raw = self.json_req("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(status, 200, raw)
        assistant = [m for m in msgs["messages"] if m["role"] == "assistant"]
        self.assertTrue(assistant)
        self.assertFalse(assistant[-1]["meta"].get("pending"))

        # 再次取消：409 中文
        status, err, _raw = self.json_req("POST", f"/api/tasks/{tid}/reject", {})
        self.assertEqual(status, 409)
        self.assertTrue(has_chinese(err.get("error", "")))

    def test_high_risk_check_can_be_disabled(self):
        status, data, raw = self.json_req(
            "POST", "/api/computer/setting", {"confirm_dangerous": False}
        )
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["confirm_enabled"])
        self.assertTrue(has_chinese(data.get("message", "")))
        try:
            _sid, tid = self.start_chat_task("请执行 rm -rf /tmp/ar_disabled_check")
            done = self.wait_task(tid, ("done", "failed", "cancelled", "timeout"))
            self.assertNotEqual(done["task"]["status"], "waiting_confirm")
            self.assertEqual(done["task"]["status"], "done", done["task"])
        finally:
            status, data, raw = self.json_req(
                "POST", "/api/computer/setting", {"confirm_dangerous": True}
            )
            self.assertEqual(status, 200, raw)
            self.assertTrue(data["confirm_enabled"])

    def test_computer_stop_waiting_and_running_tasks(self):
        # 等待确认的任务可以被停止
        _sid, tid = self.start_chat_task("执行 del /f /s /q D:\\tmp\\x")
        self.wait_task(tid, ("waiting_confirm",))
        status, comp, _raw = self.json_req("GET", "/api/computer/status")
        self.assertEqual(status, 200)
        active_ids = [t["id"] for t in comp["tasks"] if t["status"] in ("waiting_confirm", "running", "queued")]
        self.assertIn(tid, active_ids)
        status, stopped, raw = self.json_req("POST", f"/api/tasks/{tid}/stop", {})
        self.assertEqual(status, 200, raw)
        self.assertEqual(stopped["task"]["status"], "cancelled")

        # 确认后长时间运行的任务也能被停止
        _sid2, tid2 = self.start_chat_task("rm -rf /tmp/ar_slow_task 慢")
        self.wait_task(tid2, ("waiting_confirm",))
        status, _conf, raw = self.json_req("POST", f"/api/tasks/{tid2}/confirm", {})
        self.assertEqual(status, 200, raw)
        self.wait_task(tid2, ("running",))
        status, comp2, _raw = self.json_req("GET", "/api/computer/status")
        self.assertEqual(status, 200)
        self.assertIn(tid2, [t["id"] for t in comp2["tasks"] if t["status"] == "running"])
        status, stopped2, raw = self.json_req("POST", f"/api/tasks/{tid2}/stop", {})
        self.assertEqual(status, 200, raw)
        self.assertEqual(stopped2["task"]["status"], "cancelled")
        self.stop_all_active()

    def test_new_api_errors_are_chinese(self):
        status, data, _raw = self.json_req("POST", "/api/computer/setting", {})
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data, _raw = self.json_req(
            "POST", "/api/computer/setting", {"confirm_dangerous": "yes"}
        )
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data, _raw = self.json_req("GET", "/api/computer/status?task_id=t_not_exist")
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data, _raw = self.json_req("GET", "/api/computer/status?task_id=" + ("x" * 80))
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data, _raw = self.json_req("POST", "/api/tasks/t_not_exist/confirm", {})
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data, _raw = self.json_req("POST", "/api/tasks/t_not_exist/reject", {})
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(data.get("error", "")))


# ---------------------------------------------------------------------------
# ③ 语音：无 whisper 的中文提示 + 假 whisper 脚本转写
# ---------------------------------------------------------------------------


class VoiceTranscribeTest(WebCaseBase):
    def tearDown(self):
        for key in ("AGENT_ROUTER_WHISPER", "AGENT_ROUTER_WHISPER_MODEL"):
            os.environ.pop(key, None)
        for key in ("FAKE_WHISPER_LOG",):
            os.environ.pop(key, None)
        gc.collect()

    def test_no_whisper_returns_chinese_hint(self):
        os.environ.pop("AGENT_ROUTER_WHISPER", None)
        with mock.patch.object(voice, "find_transcriber", return_value=None):
            status, data, raw = self.json_req(
                "POST",
                "/api/voice/transcribe",
                {"audio_base64": base64.b64encode(b"RIFFfake").decode("ascii"), "filename": "a.wav"},
            )
        self.assertEqual(status, 200, raw)
        self.assertFalse(data.get("ok"))
        self.assertEqual(
            data.get("message"),
            "本机没装离线转写工具，请用输入法里的语音输入，或在设置里填转写程序路径",
        )
        self.assertTrue(has_chinese(data.get("message", "")))

    def test_parse_transcript_and_limits(self):
        text = voice.parse_transcript(
            "[00:00:00.000 --> 00:00:02.000] 你好\n\n[00:00:02.000 --> 00:00:04.000] 世界\n"
        )
        self.assertEqual(text, "你好\n世界")
        result = voice.transcribe_audio(b"x" * (voice.TRANSCRIBE_MAX_BYTES + 1))
        self.assertFalse(result["ok"])
        self.assertIn("10MB", result["message"])
        self.assertTrue(has_chinese(result["message"]))

    def test_fake_whisper_script_base64_and_multipart(self):
        script = self.root / "fake_whisper.py"
        script.write_text(FAKE_WHISPER_SCRIPT, encoding="utf-8")
        log_path = self.root / "whisper_log.jsonl"
        model_path = self.root / "ggml-model.bin"
        os.environ["AGENT_ROUTER_WHISPER"] = str(script)
        os.environ["AGENT_ROUTER_WHISPER_MODEL"] = str(model_path)
        os.environ["FAKE_WHISPER_LOG"] = str(log_path)

        status, data, raw = self.json_req(
            "POST",
            "/api/voice/transcribe",
            {
                "audio_base64": base64.b64encode(b"RIFFfake-audio-bytes").decode("ascii"),
                "filename": "voice.wav",
            },
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"), data)
        self.assertIn("你好世界", data.get("text", ""))
        self.assertIn("这是语音测试", data.get("text", ""))
        self.assertTrue(has_chinese(data.get("message", "")))

        records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertGreaterEqual(len(records), 2)
        argv = records[0]["argv"]
        self.assertIn("-f", argv)
        self.assertIn("-m", argv)
        self.assertEqual(argv[argv.index("-m") + 1], str(model_path))
        audio_path = records[1]["audio"]
        self.assertTrue(records[1]["audio_exists"])
        self.assertEqual(records[1]["audio_size"], len(b"RIFFfake-audio-bytes"))
        # 临时音频文件用完就删
        self.assertFalse(os.path.exists(audio_path))

        # multipart 也能用
        boundary = "----ar-voice-boundary"
        audio_bytes = b"RIFF-multipart-audio"
        body = (
            ("--" + boundary + "\r\n").encode()
            + b'Content-Disposition: form-data; name="file"; filename="voice.wav"\r\n'
            + b"Content-Type: audio/wav\r\n\r\n"
            + audio_bytes
            + ("\r\n--" + boundary + "--\r\n").encode()
        )
        status, _headers, data, raw = self.request(
            "POST",
            "/api/voice/transcribe",
            raw_body=body,
            content_type="multipart/form-data; boundary=" + boundary,
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"), data)
        self.assertIn("你好世界", data.get("text", ""))
        records2 = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        last_audio = records2[-1]
        self.assertEqual(last_audio["audio_size"], len(audio_bytes))
        self.assertFalse(os.path.exists(last_audio["audio"]))

    def test_transcribe_errors_are_chinese(self):
        cases = [
            ("POST", "/api/voice/transcribe", {"payload": None}, None, None),
            ("POST", "/api/voice/transcribe", {"audio_base64": "!!!not-base64!!!"}, None, None),
            ("POST", "/api/voice/transcribe", {"audio_base64": ""}, None, None),
            ("POST", "/api/voice/transcribe", None, b"not json at all", "application/json"),
            ("POST", "/api/voice/transcribe", None, b"plain", "text/plain"),
        ]
        with mock.patch.object(voice, "find_transcriber", return_value=None):
            for _method, url, payload, raw_body, ctype in cases:
                with self.subTest(payload=payload, ctype=ctype):
                    if raw_body is not None:
                        status, _headers, data, _raw = self.request(
                            "POST", url, raw_body=raw_body, content_type=ctype
                        )
                    else:
                        status, data, _raw = self.json_req("POST", url, payload)
                    self.assertGreaterEqual(status, 400)
                    self.assertTrue(has_chinese(data.get("error", "")), data)


# ---------------------------------------------------------------------------
# ④⑤⑥ 安卓：adb 不存在提示、假 adb 脚本、接口错误中文
# ---------------------------------------------------------------------------


class AndroidTest(WebCaseBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.png = make_png_bytes()
        cls.adb_script = cls.root / "fake_adb.py"
        cls.adb_script.write_text(FAKE_ADB_SCRIPT, encoding="utf-8")
        cls.emu_script = cls.root / "fake_emulator.py"
        cls.emu_script.write_text(FAKE_EMULATOR_SCRIPT, encoding="utf-8")
        cls.adb_log = cls.root / "adb_log.jsonl"
        cls.emu_log = cls.root / "emu_log.jsonl"
        cls.request_counter = 0

    def setUp(self):
        for key in ("AGENT_ROUTER_ADB", "AGENT_ROUTER_EMULATOR"):
            os.environ.pop(key, None)
        for key in ("FAKE_ADB_LOG", "FAKE_EMULATOR_LOG"):
            os.environ.pop(key, None)
        android.reset_runner()

    def tearDown(self):
        for key in (
            "AGENT_ROUTER_ADB",
            "AGENT_ROUTER_EMULATOR",
            "FAKE_ADB_LOG",
            "FAKE_EMULATOR_LOG",
        ):
            os.environ.pop(key, None)
        android.reset_runner()
        gc.collect()

    def use_fake_adb(self):
        os.environ["AGENT_ROUTER_ADB"] = str(self.adb_script)
        os.environ["FAKE_ADB_LOG"] = str(self.adb_log)
        if self.adb_log.exists():
            self.adb_log.unlink()

    def adb_calls(self):
        if not self.adb_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.adb_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_adb_missing_chinese_message(self):
        self.assertEqual(
            android.ADB_MISSING_MESSAGE,
            "没找到 adb，请装 Android 平台工具（platform-tools）并把路径填到设置里",
        )
        self.assertIsNone(android.find_adb(env={}, which=lambda name: None))
        self.assertIsNone(android.find_emulator(env={}, which=lambda name: None))

        with mock.patch.object(android.shutil, "which", return_value=None):
            status, data, raw = self.json_req("GET", "/api/android/devices")
            self.assertEqual(status, 200, raw)
            self.assertFalse(data.get("ok"))
            self.assertFalse(data.get("devices"))
            self.assertEqual(data.get("message"), android.ADB_MISSING_MESSAGE)
            self.assertTrue(has_chinese(data.get("message", "")))

            status, data, _raw = self.json_req(
                "GET", "/api/android/screen?serial=emulator-5554"
            )
            self.assertGreaterEqual(status, 400)
            self.assertIn("没找到 adb", data.get("error", ""))
            self.assertTrue(has_chinese(data.get("error", "")))

            status, data, _raw = self.json_req(
                "POST", "/api/android/tap", {"serial": "emulator-5554", "x": 1, "y": 2}
            )
            self.assertGreaterEqual(status, 400)
            self.assertTrue(has_chinese(data.get("error", "")))

            status, data, _raw = self.json_req(
                "POST", "/api/android/key", {"serial": "emulator-5554", "key": "back"}
            )
            self.assertGreaterEqual(status, 400)
            self.assertTrue(has_chinese(data.get("error", "")))

    def test_fake_adb_devices_screen_tap_key_and_emulators(self):
        self.use_fake_adb()
        os.environ["AGENT_ROUTER_EMULATOR"] = str(self.emu_script)
        os.environ["FAKE_EMULATOR_LOG"] = str(self.emu_log)
        if self.emu_log.exists():
            self.emu_log.unlink()
        with mock.patch.object(android.shutil, "which", return_value=None):
            status, data, raw = self.json_req("GET", "/api/android/devices")
            self.assertEqual(status, 200, raw)
            self.assertTrue(data.get("ok"), data)
            self.assertEqual(data.get("adb_path"), str(self.adb_script))
            devices = data["devices"]
            self.assertEqual([d["serial"] for d in devices], ["emulator-5554", "R58M123"])
            self.assertEqual(devices[0]["state"], "device")
            self.assertEqual(devices[0]["status_label"], "在线")
            self.assertEqual(devices[1]["state"], "unauthorized")
            self.assertEqual(devices[1]["status_label"], "未授权")
            self.assertTrue(has_chinese(data.get("message", "")))
            self.assertTrue(data.get("emulator_available"))
            self.assertEqual(data.get("emulators"), ["Pixel_8_API_34", "Small_Phone"])
            self.assertEqual(data.get("avds"), ["Pixel_8_API_34", "Small_Phone"])
            self.assertEqual(self.adb_calls()[-1], ["devices"])
            emu_calls = [
                json.loads(line)
                for line in self.emu_log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(emu_calls, [["-list-avds"]])

            # 截屏：PNG 字节、不缓存、3 秒超时
            status, headers, data, body = self.request(
                "GET", "/api/android/screen?serial=emulator-5554"
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(headers.get("content-type"), "image/png")
            self.assertEqual(headers.get("cache-control"), "no-store")
            self.assertEqual(body, self.png)
            self.assertIn(
                ["-s", "emulator-5554", "exec-out", "screencap", "-p"],
                self.adb_calls(),
            )

            # 点击：参数用屏幕像素坐标原样传
            status, data, raw = self.json_req(
                "POST", "/api/android/tap", {"serial": "emulator-5554", "x": 120, "y": 340}
            )
            self.assertEqual(status, 200, raw)
            self.assertTrue(data.get("ok"))
            self.assertTrue(has_chinese(data.get("message", "")))
            self.assertIn(
                ["-s", "emulator-5554", "shell", "input", "tap", "120", "340"],
                self.adb_calls(),
            )

            # 三个按键
            for key_name, code in (("back", "4"), ("home", "3"), ("appswitch", "187")):
                status, data, raw = self.json_req(
                    "POST",
                    "/api/android/key",
                    {"serial": "emulator-5554", "key": key_name},
                )
                self.assertEqual(status, 200, raw)
                self.assertTrue(data.get("ok"))
                self.assertEqual(data.get("keycode"), code)
                self.assertTrue(has_chinese(data.get("message", "")))
                self.assertIn(
                    ["-s", "emulator-5554", "shell", "input", "keyevent", code],
                    self.adb_calls(),
                )

            # 截屏失败（假 adb 返回非零）：中文报错
            status, data, _raw = self.json_req(
                "GET", "/api/android/screen?serial=bad-device"
            )
            self.assertGreaterEqual(status, 400)
            self.assertIn("截屏失败", data.get("error", ""))
            self.assertTrue(has_chinese(data.get("error", "")))

    def test_android_validation_errors_are_chinese(self):
        self.use_fake_adb()
        with mock.patch.object(android.shutil, "which", return_value=None):
            bad_cases = [
                ("GET", "/api/android/screen", None),
                ("GET", "/api/android/screen?serial=", None),
                ("GET", "/api/android/screen?serial=bad/id", None),
                ("POST", "/api/android/tap", {"serial": "emulator-5554", "x": -1, "y": 5}),
                ("POST", "/api/android/tap", {"serial": "emulator-5554", "x": "abc", "y": 5}),
                ("POST", "/api/android/tap", {"x": 1, "y": 2}),
                ("POST", "/api/android/key", {"serial": "emulator-5554", "key": "volume"}),
                ("POST", "/api/android/key", {"serial": "emulator-5554"}),
                ("POST", "/api/android/key", {"key": "back"}),
            ]
            for method, url, payload in bad_cases:
                with self.subTest(method=method, url=url, payload=payload):
                    if method == "GET":
                        status, data, _raw = self.json_req(method, url)
                    else:
                        status, data, _raw = self.json_req(method, url, payload)
                    self.assertGreaterEqual(status, 400)
                    self.assertTrue(data.get("error"), data)
                    self.assertTrue(has_chinese(data.get("error", "")), data)
        # 参数错误时不调用 adb
        self.assertEqual(self.adb_calls(), [])

    def test_android_screen_timeout_three_seconds_and_injectable_runner(self):
        self.use_fake_adb()
        calls = []

        def timeout_runner(argv, timeout=None):
            calls.append((argv, timeout))
            raise subprocess.TimeoutExpired(argv, timeout)

        with self.assertRaises(android.AndroidError) as ctx:
            android.screenshot("emulator-5554", runner=timeout_runner)
        self.assertIn("超时", str(ctx.exception))
        self.assertTrue(has_chinese(str(ctx.exception)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], 3.0)
        self.assertEqual(
            calls[0][0],
            [str(self.adb_script), "-s", "emulator-5554", "exec-out", "screencap", "-p"],
        )

        # 通过服务的 android_runner 注入假 runner：不碰真 adb
        recorded = []

        def fake_runner(argv, timeout=None):
            recorded.append((argv, timeout))
            if argv[-1] == "devices":
                return android.AdbResult(0, b"List of devices attached\nemu-1\tdevice\n", b"")
            if "screencap" in argv:
                return android.AdbResult(0, self.png, b"")
            return android.AdbResult(0, b"ok\n", b"")

        self.server.android_runner = fake_runner
        try:
            with mock.patch.object(android.shutil, "which", return_value=None):
                status, data, raw = self.json_req("GET", "/api/android/devices")
                self.assertEqual(status, 200, raw)
                self.assertTrue(data.get("ok"))
                self.assertEqual(data["devices"][0]["serial"], "emu-1")
                status, headers, data, body = self.request(
                    "GET", "/api/android/screen?serial=emu-1"
                )
                self.assertEqual(status, 200, data)
                self.assertEqual(body, self.png)
                status, data, raw = self.json_req(
                    "POST", "/api/android/tap", {"serial": "emu-1", "x": 7, "y": 8}
                )
                self.assertEqual(status, 200, raw)
                self.assertEqual(
                    recorded[-1][0],
                    [str(self.adb_script), "-s", "emu-1", "shell", "input", "tap", "7", "8"],
                )
        finally:
            self.server.android_runner = None
        # 注入的 runner 下也应该走假 adb 路径，而不是真 adb
        self.assertTrue(all(str(self.adb_script) in call[0][0] for call in recorded))


if __name__ == "__main__":
    unittest.main()
