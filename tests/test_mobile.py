"""T14a 验收：手机接入（手机页/配对/二维码/回话）与通知（四类事件/重试/去重/迁移）。

全程不联网：通知 transport 全部注入假的；CLI 用临时 PATH 里的假 claude。
"""

from __future__ import annotations

import json
import gc
import os
import re
import shlex
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod  # noqa: E402
from agent_router import db, executor, mobile, notifications, qrcode_svg, web  # noqa: E402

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


def http_call(host: str, port: int, method: str, path: str, payload=None, headers=None, timeout=10):
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(
        f"http://{host}:{port}{path}", data=data, method=method, headers=hdrs
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, raw


def parse_json(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))


class FakeNotifyTransport:
    """可注入的假通知 transport：记录调用，可按脚本抛异常/返回状态。"""

    def __init__(self, actions=None, default=None):
        self.calls: list[dict] = []
        self.actions = list(actions or [])
        self.default = default if default is not None else (200, '{"errcode":0,"errmsg":"ok"}')

    def __call__(self, url, data, headers=None, timeout=5.0):
        payload = json.loads(data.decode("utf-8")) if isinstance(data, (bytes, str)) else data
        self.calls.append(
            {
                "url": url,
                "payload": payload,
                "headers": dict(headers or {}),
                "timeout": timeout,
            }
        )
        action = self.actions.pop(0) if self.actions else self.default
        if isinstance(action, BaseException):
            raise action
        if callable(action):
            return action(url, payload)
        return action


# ---------------------------------------------------------------------------
# ① 配对码：生成/校验/过期/一次性
# ---------------------------------------------------------------------------


class PairingStoreTest(unittest.TestCase):
    def test_pairing_code_generate_verify_expire_and_one_time(self):
        clock = [1_000_000]
        store = mobile.PairingStore(
            ttl_ms=5 * 60 * 1000,
            code_fn=lambda: "123456",
            now_fn=lambda: clock[0],
        )
        self.assertIsNone(store.current())
        code = store.generate()
        self.assertEqual(code, "123456")
        self.assertRegex(code, r"^\d{6}$")
        cur = store.current()
        self.assertEqual(cur["code"], "123456")
        self.assertEqual(cur["expires_at"], 1_000_000 + 300_000)

        # 错码不通过，也不算用过
        self.assertFalse(store.verify("000000"))
        self.assertIsNotNone(store.current())
        # 对码通过一次后被作废（一次性）
        self.assertTrue(store.verify("123456"))
        self.assertFalse(store.verify("123456"))
        self.assertIsNone(store.current())

        # 过期作废
        store.generate()
        clock[0] += 300_000
        self.assertFalse(store.verify("123456"))
        self.assertIsNone(store.current())

        # 重新生成会刷新有效期
        store.generate()
        clock[0] += 299_999
        self.assertTrue(store.verify("123456"))

    def test_pairing_code_default_generator_is_six_digits(self):
        store = mobile.PairingStore()
        for _ in range(20):
            code = store.generate()
            self.assertRegex(code, r"^\d{6}$")


# ---------------------------------------------------------------------------
# ②③④ 手机入口与手机页
# ---------------------------------------------------------------------------


class MobileWebTest(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self._old_path = os.environ.get("PATH", "")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test.db"
        self._install_fake_claude()
        self.server = web.create_server(
            "127.0.0.1", 0, db_path=self.db_path, mobile_port=0
        )
        self.server.mobile_manager.addresses_fn = lambda: ["10.1.2.3", "10.1.2.4"]
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()
        self.mobile_port = None

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        deadline = time.monotonic() + 3
        while executor.active_task_ids() and time.monotonic() < deadline:
            time.sleep(0.05)
        os.environ["PATH"] = self._old_path
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def _install_fake_claude(self):
        script = self.home / "fake_claude.py"
        script.write_text(
            "import json\n"
            "print(json.dumps({'type': 'result', 'is_error': False, 'result': '测试完成',"
            " 'total_cost_usd': 0, 'num_turns': 1, 'duration_ms': 5,"
            " 'usage': {'input_tokens': 1, 'output_tokens': 1}}, ensure_ascii=False), flush=True)\n",
            encoding="utf-8",
        )
        bin_dir = self.home / "bin"
        bin_dir.mkdir(exist_ok=True)
        if os.name == "nt":
            cmd = bin_dir / "claude.cmd"
            cmd.write_text(
                f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8"
            )
        else:
            wrapper = bin_dir / "claude"
            wrapper.write_text(
                f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} \"$@\"\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
        os.environ["PATH"] = str(bin_dir) + os.pathsep + self._old_path

    # ---- 小工具 ----

    def api(self, method: str, path: str, payload=None, headers=None):
        return http_call(self.host, self.port, method, path, payload, headers)

    def mobile_api(self, method: str, path: str, payload=None, headers=None):
        return http_call("127.0.0.1", self.mobile_port, method, path, payload, headers)

    def enable(self) -> dict:
        status, _h, raw = self.api("POST", "/api/mobile/enable", {})
        self.assertEqual(status, 200, raw)
        data = parse_json(raw)
        self.assertTrue(data["enabled"])
        self.mobile_port = data["port"]
        return data

    def pair(self, data: dict, name: str = "测试手机") -> dict:
        status, _h, raw = self.mobile_api(
            "POST", "/api/m/pair", {"code": data["pairing_code"], "device_name": name}
        )
        self.assertEqual(status, 201, raw)
        paired = parse_json(raw)
        self.assertTrue(paired["token"])
        return paired

    # ---- ② 默认关、开了才通、无令牌 401、别的路径 404 ----

    def test_mobile_entry_default_off_toggle_auth_and_404(self):
        # 主服务仍只听 127.0.0.1
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

        status, _h, raw = self.api("GET", "/api/mobile/status")
        self.assertEqual(status, 200)
        data = parse_json(raw)
        self.assertFalse(data["enabled"])
        self.assertIsNone(data["port"])
        self.assertEqual(data["urls"], [])

        status, _h, raw = self.api("POST", "/api/mobile/disable", {})
        self.assertEqual(status, 200)
        self.assertFalse(parse_json(raw)["enabled"])

        enabled = self.enable()
        self.assertGreater(enabled["port"], 0)
        self.assertRegex(enabled["pairing_code"], r"^\d{6}$")
        self.assertEqual(enabled["addresses"], ["10.1.2.3", "10.1.2.4"])
        self.assertEqual(
            enabled["urls"],
            [
                f"http://10.1.2.3:{self.mobile_port}/m?pair=1",
                f"http://10.1.2.4:{self.mobile_port}/m?pair=1",
            ],
        )
        self.assertIn("<svg", enabled["qr_svg"])

        # 手机页能打开
        status, headers, raw = self.mobile_api("GET", "/m")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        html = raw.decode("utf-8")
        for keyword in ("手机版", "配对码", "正在跑的任务", "最近消息", "停止任务", "回话"):
            self.assertIn(keyword, html)

        # 无令牌/坏令牌一律 401（中文）
        status, _h, raw = self.mobile_api("GET", "/api/m/status")
        self.assertEqual(status, 401)
        self.assertIn("令牌", parse_json(raw)["error"])
        status, _h, raw = self.mobile_api(
            "GET", "/api/m/status", headers={"X-Mobile-Token": "bad-token"}
        )
        self.assertEqual(status, 401)
        self.assertIn("令牌", parse_json(raw)["error"])
        status, _h, raw = self.mobile_api("POST", "/api/m/message", {"content": "hi"})
        self.assertEqual(status, 401)

        # 别的路径一律 404
        for method, path in (
            ("GET", "/"),
            ("GET", "/style.css"),
            ("GET", "/api/sessions"),
            ("GET", "/api/m/unknown"),
            ("POST", "/api/other"),
            ("DELETE", "/api/m/status"),
        ):
            with self.subTest(method=method, path=path):
                status, _h, _raw = self.mobile_api(method, path)
                self.assertEqual(status, 404)

        # 关闭后手机入口线程停掉
        status, _h, raw = self.api("POST", "/api/mobile/disable", {})
        self.assertEqual(status, 200)
        data = parse_json(raw)
        self.assertFalse(data["enabled"])
        self.assertIsNone(data["port"])
        self.assertFalse(self.server.mobile_manager.is_running())
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.5)
        try:
            self.assertNotEqual(sock.connect_ex(("127.0.0.1", self.mobile_port)), 0)
        finally:
            sock.close()

    # ---- ③ 配对接口 + 令牌可撤销 ----

    def test_pairing_api_token_revoke_and_devices(self):
        data = self.enable()
        code = data["pairing_code"]
        bad_code = "000000" if code != "000000" else "000001"
        status, _h, raw = self.mobile_api(
            "POST", "/api/m/pair", {"code": bad_code, "device_name": "坏手机"}
        )
        self.assertEqual(status, 400)
        self.assertIn("配对码", parse_json(raw)["error"])

        paired = self.pair(data, name="小明手机")
        token = paired["token"]
        self.assertEqual(paired["device"]["device_name"], "小明手机")
        self.assertNotIn("token", paired["device"])

        # 同一个配对码第二次用不了（用一次就废）
        status, _h, raw = self.mobile_api(
            "POST", "/api/m/pair", {"code": code, "device_name": "再来一次"}
        )
        self.assertEqual(status, 400)

        # 有效令牌能访问
        status, _h, raw = self.mobile_api(
            "GET", "/api/m/status", headers={"X-Mobile-Token": token}
        )
        self.assertEqual(status, 200)
        self.assertEqual(parse_json(raw)["device"]["device_name"], "小明手机")

        # 桌面设备列表不返回令牌，删除后令牌立刻失效
        status, _h, raw = self.api("GET", "/api/mobile/devices")
        self.assertEqual(status, 200)
        devices = parse_json(raw)["devices"]
        self.assertEqual(len(devices), 1)
        self.assertNotIn("token", devices[0])
        self.assertEqual(devices[0]["device_name"], "小明手机")

        status, _h, raw = self.api(
            "DELETE", f"/api/mobile/devices?id={paired['device']['id']}"
        )
        self.assertEqual(status, 200)
        self.assertEqual(parse_json(raw)["devices"], [])

        status, _h, raw = self.mobile_api(
            "GET", "/api/m/status", headers={"X-Mobile-Token": token}
        )
        self.assertEqual(status, 401)
        self.assertIn("令牌", parse_json(raw)["error"])

        # 重新生成配对码
        status, _h, raw = self.api("POST", "/api/mobile/pairing-code", {})
        self.assertEqual(status, 200)
        new_data = parse_json(raw)
        self.assertRegex(new_data["pairing_code"], r"^\d{6}$")
        self.assertGreater(new_data["expires_at"], 0)

    # ---- ③④ 手机页状态：任务进度 + 最近 10 条消息 ----

    def test_mobile_page_shows_task_progress_and_recent_10_messages(self):
        conn = db.connect(self.db_path)
        try:
            sid = db.create_session(conn, "手机会话")
            tid = db.create_task(conn, "跑个任务", title="手机看进度", session_id=sid)
            db.update_task(conn, tid, status="running", started_at=db.now_ms() - 4000)
            db.add_step(conn, tid, "读文件", "a.py", kind="tool", tool="Read")
            db.add_step(conn, tid, "跑命令", "pytest -q", kind="tool", tool="Bash")
            for i in range(12):
                db.add_message(conn, sid, "user" if i % 2 else "assistant", f"消息{i}")
        finally:
            conn.close()

        data = self.enable()
        paired = self.pair(data)
        headers = {"X-Mobile-Token": paired["token"]}

        status, _h, raw = self.mobile_api("GET", "/api/m/status", headers=headers)
        self.assertEqual(status, 200)
        payload = parse_json(raw)
        self.assertEqual(len(payload["tasks"]), 1)
        task = payload["tasks"][0]
        self.assertEqual(task["title"], "手机看进度")
        self.assertEqual(task["step_count"], 2)
        self.assertEqual(task["last_step"]["action"], "跑命令")
        self.assertEqual(task["last_step"]["detail"], "pytest -q")

        self.assertEqual(payload["session"]["id"], sid)
        self.assertEqual(len(payload["messages"]), 10)
        self.assertEqual(payload["messages"][0]["content"], "消息2")
        self.assertEqual(payload["messages"][-1]["content"], "消息11")

        # 手机页 HTML 每秒轮询
        status, _h, raw = self.mobile_api("GET", "/m?pair=1")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        self.assertIn("setInterval", html)
        self.assertIn("1000", html)

    # ---- ④ 手机回话写进消息，桌面能看到；停止任务 ----

    def test_mobile_reply_written_to_chat_and_visible_on_desktop(self):
        data = self.enable()
        paired = self.pair(data, name="我的手机")
        token = paired["token"]
        headers = {"X-Mobile-Token": token}

        status, _h, raw = self.mobile_api(
            "POST",
            "/api/m/message",
            {"content": "手机上补一句：顺便改下标题"},
            headers=headers,
        )
        self.assertEqual(status, 201, raw)
        result = parse_json(raw)
        sid = result["session"]["id"]
        task_id = result["task"]["id"]
        user_msg = next(m for m in result["messages"] if m["role"] == "user")
        self.assertEqual(user_msg["content"], "手机上补一句：顺便改下标题")
        self.assertEqual(user_msg["meta"]["from"], "mobile")
        self.assertEqual(user_msg["meta"]["device_name"], "我的手机")
        self.assertEqual(user_msg["meta"]["who"], "主人")

        final_task = wait_task(self.db_path, task_id)
        self.assertEqual(final_task["status"], "done")

        # 桌面接口能看到这条消息，role=user（主人），带着手机来源
        status, _h, raw = self.api("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(status, 200)
        messages = parse_json(raw)["messages"]
        found = [
            m for m in messages
            if m["content"] == "手机上补一句：顺便改下标题"
        ]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["role"], "user")
        self.assertEqual(found[0]["meta"]["from"], "mobile")
        self.assertEqual(found[0]["meta"]["who"], "主人")
        assistant = [m for m in messages if m["role"] == "assistant"]
        # 任务状态先变完成，助手回复落库可能晚一点点：最多等 6 秒，别偶发失败
        for _ in range(60):
            if any("测试完成" in (m.get("content") or "") for m in assistant):
                break
            time.sleep(0.1)
            status, _h, raw = self.api("GET", f"/api/sessions/{sid}/messages")
            messages = parse_json(raw)["messages"]
            assistant = [m for m in messages if m["role"] == "assistant"]
        self.assertTrue(any("测试完成" in (m.get("content") or "") for m in assistant))

        # 手机页状态也能看到这条消息
        status, _h, raw = self.mobile_api(
            "GET", f"/api/m/status?session_id={sid}", headers=headers
        )
        self.assertEqual(status, 200)
        self.assertTrue(
            any("手机上补一句" in (m.get("content") or "") for m in parse_json(raw)["messages"])
        )

        # 停止任务按钮
        conn = db.connect(self.db_path)
        try:
            stuck_id = db.create_task(conn, "要停掉的任务", title="停止测试", session_id=sid)
            db.update_task(conn, stuck_id, status="running", started_at=db.now_ms())
        finally:
            conn.close()
        status, _h, raw = self.mobile_api(
            "POST", f"/api/m/tasks/{stuck_id}/stop", {}, headers=headers
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(parse_json(raw)["task"]["status"], "cancelled")

    # ---- 通知的网页接口 ----

    def test_notifications_web_api_saves_hides_secret_and_tests(self):
        fake = FakeNotifyTransport()
        self.server.notification_transport = fake

        status, _h, raw = self.api("GET", "/api/notifications")
        self.assertEqual(status, 200)
        data = parse_json(raw)
        self.assertEqual(
            [t["kind"] for t in data["targets"]],
            ["wecom", "dingtalk", "feishu"],
        )
        self.assertEqual(data["records"], [])

        secret = "https://qyapi.example.test/cgi-bin/webhook/send?key=SECRET-WEBHOOK-999"
        status, _h, raw = self.api(
            "POST", "/api/notifications/targets", {"kind": "wecom", "url": secret}
        )
        self.assertEqual(status, 200, raw)
        self.assertNotIn(b"SECRET-WEBHOOK-999", raw)
        body = parse_json(raw)
        target = body["target"]
        self.assertEqual(target["status"], "已配置")
        self.assertTrue(target["configured"])
        self.assertNotIn("url", target)

        # 配置文件和对外接口都不含明文地址；令牌单独存机密文件
        cfg_text = cfgmod.config_path().read_text(encoding="utf-8")
        self.assertNotIn("SECRET-WEBHOOK-999", cfg_text)
        webhooks_file = notifications.webhooks_path()
        self.assertTrue(webhooks_file.exists())
        self.assertIn("SECRET-WEBHOOK-999", webhooks_file.read_text(encoding="utf-8"))

        status, _h, raw = self.api("GET", "/api/notifications")
        data = parse_json(raw)
        wecom = next(t for t in data["targets"] if t["id"] == "wecom")
        self.assertTrue(wecom["configured"])

        # 测试通知走注入的假 transport
        status, _h, raw = self.api("POST", "/api/notifications/test", {})
        self.assertEqual(status, 200, raw)
        test_res = parse_json(raw)
        self.assertTrue(test_res["ok"])
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("测试通知", fake.calls[0]["payload"]["text"]["content"])
        self.assertEqual(test_res["records"][0]["event"], "test")
        self.assertTrue(test_res["records"][0]["ok"])

        # 自定义 webhook 增删
        status, _h, raw = self.api(
            "POST",
            "/api/notifications/targets",
            {
                "kind": "custom",
                "name": "家庭群",
                "format": "feishu",
                "url": "https://custom.example.test/hook",
            },
        )
        self.assertEqual(status, 200, raw)
        targets = parse_json(raw)["targets"]
        custom = next(t for t in targets if t["kind"] == "custom")
        self.assertEqual(custom["name"], "家庭群")
        self.assertEqual(custom["format_label"], "飞书")
        status, _h, raw = self.api(
            "DELETE", f"/api/notifications/targets?id={custom['id']}"
        )
        self.assertEqual(status, 200)
        self.assertFalse(
            any(t["id"] == custom["id"] for t in parse_json(raw)["targets"])
        )

        # 清除内置机器人 webhook
        status, _h, raw = self.api(
            "POST", "/api/notifications/targets", {"kind": "wecom", "clear": True}
        )
        self.assertEqual(status, 200)
        wecom = next(t for t in parse_json(raw)["targets"] if t["id"] == "wecom")
        self.assertFalse(wecom["configured"])
        self.assertEqual(wecom["status"], "未配置")


# ---------------------------------------------------------------------------
# ⑤ 二维码 SVG 结构
# ---------------------------------------------------------------------------


class QrCodeTest(unittest.TestCase):
    def _matrix_from_svg(self, svg: str):
        ns = "{http://www.w3.org/2000/svg}"
        root = ET.fromstring(svg)
        self.assertEqual(root.tag, ns + "svg")
        view_box = root.attrib["viewBox"].split()
        dim = int(view_box[2])
        n = int(root.attrib["data-modules"])
        self.assertEqual(int(view_box[3]), dim)
        self.assertEqual(dim, n + 8)  # 四周各 4 格静区
        grid = [[False] * n for _ in range(n)]
        for rect in root.iter(ns + "rect"):
            if rect.attrib.get("fill") != "#000000":
                continue
            x = int(rect.attrib["x"]) - 4
            y = int(rect.attrib["y"]) - 4
            w = int(rect.attrib["width"])
            h = int(rect.attrib["height"])
            self.assertEqual(h, 1)
            for dx in range(w):
                grid[y][x + dx] = True
        return root, grid, n

    def _assert_finder(self, grid, top, left):
        for dr in range(7):
            for dc in range(7):
                expected = (
                    dr in (0, 6)
                    or dc in (0, 6)
                    or (2 <= dr <= 4 and 2 <= dc <= 4)
                )
                self.assertEqual(
                    grid[top + dr][left + dc],
                    expected,
                    f"定位图案不对：({top + dr},{left + dc})",
                )

    def test_qr_svg_structure_finder_size_and_payload(self):
        url = "http://10.1.2.3:8788/m?pair=1"
        svg, version = qrcode_svg.make_svg(url)
        self.assertGreaterEqual(version, 1)
        self.assertLessEqual(version, qrcode_svg.MAX_VERSION)
        root, grid, n = self._matrix_from_svg(svg)
        self.assertEqual(n, 17 + 4 * version)
        self.assertEqual(root.attrib.get("data-version"), str(version))
        self.assertIn("xmlns", svg)

        # 三个定位图案（左上、右上、左下）
        self._assert_finder(grid, 0, 0)
        self._assert_finder(grid, 0, n - 7)
        self._assert_finder(grid, n - 7, 0)
        # 静区：黑模块都在四周各留 4 格的范围内，底色是白色
        ns = "{http://www.w3.org/2000/svg}"
        white = [
            r for r in root.iter(ns + "rect")
            if r.attrib.get("fill") == "#ffffff"
        ]
        self.assertTrue(white)
        self.assertEqual(white[0].attrib.get("width"), str(n + 8))
        for rect in root.iter(ns + "rect"):
            if rect.attrib.get("fill") != "#000000":
                continue
            x = int(rect.attrib["x"])
            y = int(rect.attrib["y"])
            w = int(rect.attrib["width"])
            h = int(rect.attrib["height"])
            self.assertGreaterEqual(x, 4)
            self.assertGreaterEqual(y, 4)
            self.assertLessEqual(x + w, n + 4)
            self.assertLessEqual(y + h, n + 4)

        # 内容编码：字节模式 0100 + 8 位计数 + UTF-8 字节
        _ver, codewords = qrcode_svg.build_data_codewords(url, version)
        bits = "".join(f"{b:08b}" for b in codewords)
        self.assertEqual(bits[:4], "0100")
        length = int(bits[4:12], 2)
        self.assertEqual(length, len(url.encode("utf-8")))
        raw = bytes(
            int(bits[12 + i * 8 : 20 + i * 8], 2) for i in range(length)
        )
        self.assertEqual(raw.decode("utf-8"), url)

    def test_qr_svg_chinese_content_and_version_growth(self):
        # 中文按 UTF-8 字节模式编码
        _ver, codewords = qrcode_svg.build_data_codewords("你好", 1)
        bits = "".join(f"{b:08b}" for b in codewords)
        self.assertEqual(bits[:4], "0100")
        length = int(bits[4:12], 2)
        self.assertEqual(length, 6)
        raw = bytes(int(bits[12 + i * 8 : 20 + i * 8], 2) for i in range(length))
        self.assertEqual(raw.decode("utf-8"), "你好")

        svg_small, ver_small = qrcode_svg.make_svg("a")
        svg_long, ver_long = qrcode_svg.make_svg("abc" * 45)
        self.assertEqual(ver_small, 1)
        self.assertGreater(ver_long, ver_small)
        self.assertNotEqual(svg_small, svg_long)

        # 所有版本 1–10 都能正常生成，内容过长报中文错
        for ver in range(1, 11):
            _v, cws = qrcode_svg.build_data_codewords(b"hello", version=ver)
            self.assertEqual(
                len(cws),
                qrcode_svg._data_capacity_codewords(ver),
            )
        with self.assertRaises(qrcode_svg.QrError) as ctx:
            qrcode_svg.make_svg("x" * 1000)
        self.assertIn("太长", str(ctx.exception))


# ---------------------------------------------------------------------------
# ⑦ 老库迁移到 8 不丢数据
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

    def test_migrate_v7_database_to_v8_keeps_data(self):
        raw = sqlite3.connect(str(self.db_path))
        try:
            for ver, sql in db.MIGRATIONS:
                if ver <= 7:
                    raw.executescript(sql)
                    raw.execute(f"PRAGMA user_version = {ver}")
            raw.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            raw.execute(
                "INSERT INTO messages(id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                ("m_old", "s_old", "user", "老消息不能丢", 1000),
            )
            raw.execute(
                "INSERT INTO tasks(id, session_id, title, prompt, status, created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("t_old", "s_old", "老任务", "老任务内容", "done", 1000),
            )
            raw.commit()
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 7)
        finally:
            raw.close()

        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for name in ("mobile_devices", "notifications", "notification_sent"):
                self.assertIn(name, tables)
            self.assertEqual(db.list_sessions(conn)[0]["title"], "老会话")
            self.assertEqual(db.list_messages(conn, "s_old")[0]["content"], "老消息不能丢")
            self.assertEqual(db.get_task(conn, "t_old")["prompt"], "老任务内容")
            # 新表可用
            device = db.create_mobile_device(conn, "老库新设备")
            self.assertTrue(device["token"])
            self.assertEqual(len(db.list_mobile_devices(conn)), 1)
            # 可重复初始化
            db.init_db(conn)
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# ⑥ 通知：四类事件、payload、失败重试、失败原因落库、同事件不重复
# ---------------------------------------------------------------------------


class NotificationsTest(unittest.TestCase):
    SECRET_URL = "https://qyapi.example.test/cgi-bin/webhook/send?key=SECRET-TOKEN-123"

    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test.db"
        conn = db.connect(self.db_path)
        conn.close()
        notifications.save_target(kind="wecom", url=self.SECRET_URL)

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def _make_task(self, title: str, status: str, **fields) -> str:
        conn = db.connect(self.db_path)
        try:
            tid = db.create_task(conn, "任务原始内容", title=title)
            db.update_task(conn, tid, status=status, **fields)
            return tid
        finally:
            conn.close()

    def _records(self) -> list[dict]:
        conn = db.connect(self.db_path)
        try:
            return db.list_notification_records(conn, limit=50)
        finally:
            conn.close()

    def _send(self, tid: str, fake: FakeNotifyTransport, **kwargs) -> dict:
        conn = db.connect(self.db_path)
        try:
            task = db.get_task(conn, tid)
        finally:
            conn.close()
        return notifications.send_task_event(
            self.db_path, task, transport=fake, **kwargs
        )

    def test_target_storage_keeps_webhook_secret_out_of_config(self):
        cfg_text = cfgmod.config_path().read_text(encoding="utf-8")
        self.assertNotIn("SECRET-TOKEN-123", cfg_text)
        self.assertIn("wecom", cfg_text)
        self.assertTrue(notifications.webhooks_path().exists())
        self.assertIn(
            "SECRET-TOKEN-123",
            notifications.webhooks_path().read_text(encoding="utf-8"),
        )
        pub = notifications.list_targets_public()
        wecom = next(t for t in pub if t["id"] == "wecom")
        self.assertTrue(wecom["configured"])
        self.assertEqual(wecom["status"], "已配置")
        self.assertNotIn("url", wecom)
        self.assertIn("企业微信机器人", wecom["name"])

    def test_event_done_sends_one_chinese_message(self):
        tid = self._make_task(
            "修复登录页",
            "done",
            duration_ms=125000,
            final_answer="已修复登录页报错并补了测试",
        )
        conn = db.connect(self.db_path)
        try:
            db.add_step(conn, tid, "读文件", "login.py")
            db.add_step(conn, tid, "改文件", "login.py")
        finally:
            conn.close()
        fake = FakeNotifyTransport()
        res = self._send(tid, fake)
        self.assertTrue(res["sent"])
        self.assertEqual(res["event"], "done")
        self.assertEqual(len(fake.calls), 1)
        payload = fake.calls[0]["payload"]
        self.assertEqual(payload["msgtype"], "text")
        message = payload["text"]["content"]
        self.assertIn("任务完成", message)
        self.assertIn("修复登录页", message)
        self.assertIn("2 分 5 秒", message)
        self.assertIn("2 步", message)
        self.assertIn("已修复登录页报错", message)
        self.assertTrue(CJK_RE.search(message))
        records = self._records()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["ok"])
        self.assertEqual(records[0]["event"], "done")

    def test_event_failed_sends_one_chinese_message(self):
        tid = self._make_task(
            "跑测试",
            "failed",
            duration_ms=5000,
            error="命令退出码 1：断言失败",
        )
        conn = db.connect(self.db_path)
        try:
            db.add_step(conn, tid, "跑命令", "pytest")
        finally:
            conn.close()
        fake = FakeNotifyTransport()
        res = self._send(tid, fake)
        self.assertTrue(res["sent"])
        self.assertEqual(res["event"], "failed")
        self.assertEqual(len(fake.calls), 1)
        message = fake.calls[0]["payload"]["text"]["content"]
        self.assertIn("任务失败", message)
        self.assertIn("跑测试", message)
        self.assertIn("5 秒", message)
        self.assertIn("1 步", message)
        self.assertIn("断言失败", message)
        self.assertTrue(CJK_RE.search(message))
        self.assertTrue(self._records()[0]["ok"])

    def test_event_needs_human_sends_one_chinese_message(self):
        tid = self._make_task(
            "清理旧数据",
            "needs_input",
            duration_ms=30000,
            final_answer="需要你确认是否删除旧数据",
        )
        fake = FakeNotifyTransport()
        res = self._send(tid, fake)
        self.assertTrue(res["sent"])
        self.assertEqual(res["event"], "needs_human")
        self.assertEqual(len(fake.calls), 1)
        message = fake.calls[0]["payload"]["text"]["content"]
        self.assertIn("需要人工确认", message)
        self.assertIn("清理旧数据", message)
        self.assertIn("30 秒", message)
        self.assertIn("删除旧数据", message)
        self.assertTrue(CJK_RE.search(message))
        self.assertTrue(self._records()[0]["ok"])

    def test_event_stuck_sends_one_chinese_message(self):
        tid = self._make_task("一直跑不完", "running", started_at=1_000_000)
        conn = db.connect(self.db_path)
        try:
            step_id = db.add_step(conn, tid, "跑命令", "sleep 999")
            conn.execute("UPDATE steps SET ts=? WHERE id=?", (1_000_000, step_id))
            conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (1_000_000, tid))
            conn.commit()
        finally:
            conn.close()
        fake = FakeNotifyTransport()
        res = self._send(
            tid, fake, now_ms=1_000_000 + 400_000, stuck_seconds=300
        )
        self.assertTrue(res["sent"])
        self.assertEqual(res["event"], "stuck")
        self.assertEqual(len(fake.calls), 1)
        message = fake.calls[0]["payload"]["text"]["content"]
        self.assertIn("卡住", message)
        self.assertIn("一直跑不完", message)
        self.assertIn("6 分 40 秒", message)
        self.assertIn("1 步", message)
        self.assertIn("sleep 999", message)
        self.assertTrue(CJK_RE.search(message))

    def test_same_task_same_event_not_sent_twice(self):
        tid = self._make_task(
            "只发一次", "done", duration_ms=1000, final_answer="好了"
        )
        fake = FakeNotifyTransport()
        first = self._send(tid, fake)
        second = self._send(tid, fake)
        self.assertTrue(first["sent"])
        self.assertFalse(second["sent"])
        self.assertEqual(second["reason"], "duplicate")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(self._records()), 1)

    def test_failure_retries_once_and_records_reason(self):
        tid = self._make_task(
            "发不出去", "done", duration_ms=1000, final_answer="完成"
        )
        fake = FakeNotifyTransport(
            actions=[RuntimeError("连接被拒绝"), RuntimeError("连接被拒绝")]
        )
        res = self._send(tid, fake)
        self.assertFalse(res["sent"])
        self.assertEqual(len(fake.calls), 2)  # 失败后重试一次
        records = self._records()
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["attempts"], 2)
        self.assertIn("连接被拒绝", rec["error"])

    def test_retry_success_records_two_attempts(self):
        tid = self._make_task(
            "第二次成功", "done", duration_ms=1000, final_answer="完成"
        )
        fake = FakeNotifyTransport(
            actions=[RuntimeError("临时失败"), (200, '{"errcode":0}')]
        )
        res = self._send(tid, fake)
        self.assertTrue(res["sent"])
        self.assertEqual(len(fake.calls), 2)
        rec = self._records()[0]
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["attempts"], 2)
        self.assertEqual(rec["error"], "")

    def test_three_bot_payload_formats_and_custom_text(self):
        notifications.save_target(
            kind="dingtalk", url="https://oapi.dingtalk.example.test/robot/send?access_token=DT"
        )
        notifications.save_target(
            kind="feishu",
            url="https://open.feishu.example.test/open-apis/bot/v2/hook/FS",
        )
        notifications.save_target(
            kind="custom",
            name="家庭群",
            format="text",
            url="https://custom.example.test/hook",
        )
        fake = FakeNotifyTransport()
        result = notifications.send_test_notification(
            transport=fake, db_path=self.db_path
        )
        self.assertTrue(result["ok"])
        self.assertEqual(len(fake.calls), 4)
        by_host = {urlsplit(c["url"]).netloc: c for c in fake.calls}
        wecom_body = by_host["qyapi.example.test"]["payload"]
        ding_body = by_host["oapi.dingtalk.example.test"]["payload"]
        feishu_body = by_host["open.feishu.example.test"]["payload"]
        custom_body = by_host["custom.example.test"]["payload"]
        for body in (wecom_body, ding_body):
            self.assertEqual(body["msgtype"], "text")
            self.assertIn("测试通知", body["text"]["content"])
        self.assertEqual(feishu_body["msg_type"], "text")
        self.assertIn("测试通知", feishu_body["content"]["text"])
        self.assertIn("测试通知", custom_body["text"])
        # 存了 4 条测试发送记录
        self.assertEqual(len(self._records()), 4)

    def test_scan_and_notify_sends_stuck_task_once(self):
        tid = self._make_task("扫描也能发现卡住", "running", started_at=500_000)
        conn = db.connect(self.db_path)
        try:
            conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (500_000, tid))
            conn.commit()
        finally:
            conn.close()
        fake = FakeNotifyTransport()
        outcomes = notifications.scan_and_notify(
            self.db_path,
            transport=fake,
            now_ms=500_000 + 600_000,
            stuck_seconds=300,
        )
        self.assertTrue(any(o.get("event") == "stuck" for o in outcomes))
        self.assertEqual(len(fake.calls), 1)
        # 再扫一遍不会重复发
        outcomes2 = notifications.scan_and_notify(
            self.db_path,
            transport=fake,
            now_ms=500_000 + 700_000,
            stuck_seconds=300,
        )
        self.assertEqual(len(fake.calls), 1)
        self.assertFalse(any(o.get("sent") for o in outcomes2))

    def test_webhook_validation_is_chinese(self):
        with self.assertRaises(notifications.NotificationError) as ctx:
            notifications.validate_webhook_url("ftp://bad")
        self.assertIn("http", str(ctx.exception))
        with self.assertRaises(notifications.NotificationError) as ctx:
            notifications.save_target(kind="custom", name="", url="https://x.test/h", format="text")
        self.assertIn("名字", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
