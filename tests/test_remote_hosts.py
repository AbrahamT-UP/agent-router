"""T14b 验收：SSH 远程主机管理、测连接、初始化、远程跑命令、远程任务、云主机指引。

全部不联网：所有外部命令（ssh / sshpass / tar）都走注入的假 runner；
系统命令检测函数 _which 在测试里替换成固定表。
"""

from __future__ import annotations

import http.client
import gc
import io
import json
import os
import re
import socket
import sqlite3
import stat
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod  # noqa: E402
from agent_router import db, executor, logs, remote_hosts, review, web  # noqa: E402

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


def emit_lines(on_line, text: str) -> None:
    if not on_line:
        return
    for line in str(text or "").splitlines():
        on_line(line)


def tar_gz_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, content in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(content)
            info.mtime = 0
            tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _extract_tar_to(tar_path: Path, target: Path) -> None:
    if not tar_path.exists() or tar_path.stat().st_size == 0:
        return
    with tarfile.open(str(tar_path), "r:gz") as tf:
        for member in tf.getmembers():
            rel = os.path.normpath(member.name)
            if rel in (".", "") or rel.startswith("..") or os.path.isabs(rel):
                continue
            dest = target / rel
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    dest.write_bytes(src.read())


class FakeRunner:
    """可注入的假 runner：记录所有命令，按 handler 返回结果，绝不真连网。"""

    def __init__(self, ssh_handler=None, local_handler=None):
        self.calls: list[dict] = []
        self.ssh_handler = ssh_handler
        self.local_handler = local_handler

    def __call__(
        self,
        argv,
        *,
        timeout=60.0,
        on_line=None,
        input_bytes=None,
        env=None,
        cwd=None,
        binary=False,
        **kwargs,
    ):
        argv = [str(a) for a in argv]
        ssh_idx = None
        for i, part in enumerate(argv):
            base = os.path.basename(part).lower()
            if base in ("ssh", "ssh.exe"):
                ssh_idx = i
                break
        if ssh_idx is not None:
            dest = None
            remote_cmd = None
            j = ssh_idx + 1
            while j < len(argv):
                part = argv[j]
                if part in ("-o", "-p", "-i", "-l"):
                    j += 2
                    continue
                if part.startswith("-"):
                    j += 1
                    continue
                if dest is None:
                    dest = part
                    j += 1
                    continue
                remote_cmd = part
                break
            call = {
                "kind": "ssh",
                "argv": argv,
                "ssh_index": ssh_idx,
                "dest": dest,
                "remote_cmd": remote_cmd if remote_cmd is not None else "",
                "timeout": timeout,
                "input_bytes": input_bytes,
                "env": dict(env or {}),
                "binary": binary,
                "on_line": on_line,
                "cwd": cwd,
            }
            self.calls.append(call)
            if self.ssh_handler is not None:
                result = self.ssh_handler(call)
            else:
                result = remote_hosts.RunResult(0, stdout="")
            return remote_hosts._coerce_result(result)
        call = {
            "kind": "local",
            "argv": argv,
            "timeout": timeout,
            "on_line": on_line,
            "input_bytes": input_bytes,
            "env": dict(env or {}),
            "binary": binary,
            "cwd": cwd,
        }
        self.calls.append(call)
        if self.local_handler is not None:
            result = self.local_handler(call)
        else:
            result = remote_hosts.RunResult(0)
        return remote_hosts._coerce_result(result)

    def ssh_calls(self) -> list[dict]:
        return [c for c in self.calls if c["kind"] == "ssh"]


class _TempHomeMixin:
    def setUp(self):
        self._old_env = {
            "AGENT_ROUTER_HOME": os.environ.get("AGENT_ROUTER_HOME"),
            "HOME": os.environ.get("HOME"),
        }
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ["HOME"] = str(self.home)
        self.which_map = {
            "ssh": "/usr/bin/ssh",
            "tar": "/usr/bin/tar",
            "sshpass": "/usr/bin/sshpass",
        }
        self._which_patch = mock.patch.object(
            remote_hosts, "_which", side_effect=lambda name: self.which_map.get(name)
        )
        self._which_patch.start()

    def tearDown(self):
        self._which_patch.stop()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# ① 迁移 + 主机增删改
# ---------------------------------------------------------------------------


class MigrationAndCrudTest(_TempHomeMixin, unittest.TestCase):
    def test_01_migrate_v8_to_v9_keeps_data_and_adds_remote_tables(self):
        old_path = self.home / "old.db"
        raw = sqlite3.connect(str(old_path))
        raw.row_factory = sqlite3.Row
        try:
            for ver, sql in db.MIGRATIONS:
                if ver > 8:
                    break
                raw.executescript(sql)
                raw.execute(f"PRAGMA user_version = {ver}")
            raw.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            raw.execute(
                "INSERT INTO messages(id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                ("m_old", "s_old", "user", "老消息不能丢", 1001),
            )
            raw.execute(
                "INSERT INTO tasks(id, session_id, title, prompt, status, created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("t_old", "s_old", "老任务", "老任务内容", "done", 1002),
            )
            raw.commit()
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 8)
        finally:
            raw.close()

        conn = db.connect(old_path)
        try:
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.MIGRATIONS[-1][0])
            self.assertEqual(db.list_sessions(conn)[0]["title"], "老会话")
            self.assertEqual(db.list_messages(conn, "s_old")[0]["content"], "老消息不能丢")
            old_task = db.get_task(conn, "t_old")
            self.assertEqual(old_task["prompt"], "老任务内容")
            self.assertEqual(old_task["remote_host_id"], "")
            self.assertEqual(old_task["remote_dir"], "")
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for name in ("remote_hosts", "remote_runs"):
                self.assertIn(name, tables)
            hid = db.create_remote_host(
                conn,
                "新主机",
                "203.0.113.10",
                port=2222,
                username="ubuntu",
                auth_type="key",
                key_path="~/.ssh/id_ed25519",
            )
            self.assertEqual(db.get_remote_host(conn, hid)["address"], "203.0.113.10")
            rid = db.create_remote_run(conn, hid, cmd="ls", steps=[{"output": "a"}])
            self.assertEqual(db.get_remote_run(conn, rid)["steps"][0]["output"], "a")
            # 可重复初始化
            db.init_db(conn)
            self.assertEqual(db.schema_version(conn), db.MIGRATIONS[-1][0])
        finally:
            conn.close()

    def test_02_remote_host_db_crud_and_task_remote_fields(self):
        conn = db.connect(self.home / "crud.db")
        try:
            self.assertEqual(db.list_remote_hosts(conn), [])
            hid = db.create_remote_host(
                conn,
                "开发机",
                "203.0.113.20",
                port=22,
                username="root",
                auth_type="key",
                key_path="/tmp/id_rsa",
                note="备注",
            )
            got = db.get_remote_host(conn, hid)
            self.assertEqual(got["name"], "开发机")
            self.assertEqual(got["port"], 22)
            self.assertEqual(got["note"], "备注")
            self.assertTrue(
                db.update_remote_host(
                    conn, hid, name="新名字", port=2200, note="改备注"
                )
            )
            got = db.get_remote_host(conn, hid)
            self.assertEqual(got["name"], "新名字")
            self.assertEqual(got["port"], 2200)
            self.assertEqual(len(db.list_remote_hosts(conn)), 1)
            with self.assertRaises(ValueError) as ctx:
                db.update_remote_host(conn, hid, secret="x")
            self.assertRegex(str(ctx.exception), CJK_RE)

            tid = db.create_task(
                conn,
                "远程任务",
                workdir="/tmp/p",
                remote_host_id=hid,
                remote_dir="/srv/app",
            )
            task = db.get_task(conn, tid)
            self.assertEqual(task["remote_host_id"], hid)
            self.assertEqual(task["remote_dir"], "/srv/app")
            db.update_task(conn, tid, remote_dir="/srv/app2")
            self.assertEqual(db.get_task(conn, tid)["remote_dir"], "/srv/app2")

            self.assertTrue(db.delete_remote_host(conn, hid))
            self.assertIsNone(db.get_remote_host(conn, hid))
            self.assertFalse(db.delete_remote_host(conn, hid))
        finally:
            conn.close()

    def test_03_secret_storage_permissions_masking_and_logs(self):
        log_path = logs.configure_logging(self.home / "logs", force=True)
        try:
            password = "SuperSecretPwd9876"
            masked = remote_hosts.save_host_secret("h_secret", "password", password)
            self.assertEqual(masked, "****9876")
            self.assertEqual(remote_hosts.mask_secret(password), "****9876")
            self.assertEqual(remote_hosts.mask_secret("abc"), "****")
            self.assertEqual(remote_hosts.mask_secret(""), "（未设置）")
            self.assertEqual(
                remote_hosts.redact_secret(f"失败：{password} 不对", password),
                "失败：****9876 不对",
            )
            self.assertEqual(remote_hosts.get_host_secret("h_secret", "password"), password)
            self.assertTrue(remote_hosts.has_host_secret("h_secret", "password"))

            secret_path = remote_hosts.remote_secrets_path()
            self.assertEqual(secret_path.name, "remote_secrets.json")
            self.assertTrue(secret_path.exists())
            if os.name != "nt":
                mode = stat.S_IMODE(os.stat(secret_path).st_mode)
                self.assertEqual(mode, 0o600)
            raw_text = secret_path.read_text(encoding="utf-8")
            self.assertIn(password, raw_text)  # 机密文件里当然有
            # config.json 里绝不能有机密
            cfgmod.load_config()
            cfg_path = cfgmod.config_path()
            if cfg_path.exists():
                self.assertNotIn(password, cfg_path.read_text(encoding="utf-8"))

            key_text = "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRETKEYBODY4321\n-----END"
            masked_key = remote_hosts.save_host_secret("h_secret", "private_key", key_text)
            self.assertEqual(masked_key, remote_hosts.mask_secret(key_text))
            self.assertTrue(masked_key.startswith("****"))
            self.assertEqual(len(masked_key), 8)  # **** + 末 4 位
            self.assertEqual(
                remote_hosts.get_host_secret("h_secret", "private_key"), key_text
            )
            log_text = Path(log_path).read_text(encoding="utf-8")
            self.assertIn("****9876", log_text)
            self.assertNotIn(password, log_text)
            self.assertNotIn("SECRETKEYBODY4321", log_text)

            self.assertTrue(remote_hosts.delete_host_secret("h_secret", "password"))
            self.assertEqual(remote_hosts.get_host_secret("h_secret", "password"), "")
            self.assertTrue(remote_hosts.delete_host_secret("h_secret"))
            self.assertEqual(remote_hosts.get_host_secret("h_secret", "private_key"), "")

            with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
                remote_hosts.save_host_secret("h_secret", "password", "")
            self.assertRegex(str(ctx.exception), CJK_RE)
        finally:
            logs.shutdown_logging()


# ---------------------------------------------------------------------------
# 参数校验 / SSH 命令组装 / 缺工具提示
# ---------------------------------------------------------------------------


class UnitValidationTest(_TempHomeMixin, unittest.TestCase):
    def test_04_validators_and_init_plan_errors_are_chinese(self):
        bad_cases = [
            (remote_hosts.validate_host_name, ""),
            (remote_hosts.validate_host_name, None),
            (remote_hosts.validate_address, ""),
            (remote_hosts.validate_address, "http://203.0.113.1"),
            (remote_hosts.validate_address, "a b"),
            (remote_hosts.validate_username, ""),
            (remote_hosts.validate_username, "root@host"),
            (remote_hosts.validate_port, 0),
            (remote_hosts.validate_port, 70000),
            (remote_hosts.validate_port, "abc"),
            (remote_hosts.validate_port, True),
            (remote_hosts.validate_remote_dir, ""),
            (remote_hosts.validate_remote_dir, "/tmp/a\nb"),
            (remote_hosts.validate_cmd, ""),
            (remote_hosts.validate_cmd, 123),
            (remote_hosts.normalize_auth_type, "telnet"),
            (remote_hosts.validate_key_path, 123),
            (remote_hosts.validate_note, 123),
        ]
        for fn, value in bad_cases:
            with self.subTest(fn=fn.__name__, value=value):
                with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
                    fn(value)
                self.assertRegex(str(ctx.exception), CJK_RE)

        self.assertEqual(remote_hosts.normalize_auth_type("密钥文件"), "key")
        self.assertEqual(remote_hosts.normalize_auth_type("密码"), "password")
        self.assertEqual(remote_hosts.validate_port(None), 22)
        self.assertEqual(remote_hosts.validate_remote_dir(" /srv/app "), "/srv/app")

        plan = remote_hosts.build_init_plan(["docker", "node", "git", "python"])
        self.assertEqual([s["item"] for s in plan], ["docker", "node", "git", "python"])
        for item in plan:
            self.assertTrue(item["label"])
            self.assertTrue(item["command"])
            self.assertRegex(item["label"] + item["description"], CJK_RE)
        for bad in ([], None, "docker", ["docker", "rust"]):
            with self.subTest(bad=bad):
                with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
                    remote_hosts.build_init_plan(bad)
                self.assertRegex(str(ctx.exception), CJK_RE)

    def test_05_ssh_argv_flags_password_sshpass_env_and_redaction(self):
        key_host = {
            "id": "h_key",
            "address": "203.0.113.10",
            "port": 2222,
            "username": "ubuntu",
            "auth_type": "key",
            "key_path": "~/.ssh/id_ed25519",
        }
        argv, env, to_redact, temp_dir = remote_hosts.build_ssh_argv(key_host, "echo ok")
        self.assertEqual(temp_dir, "")
        self.assertEqual(env, {})
        self.assertEqual(to_redact, [])
        self.assertTrue(os.path.basename(argv[0]).startswith("ssh"))
        for pair in (
            ["-o", "BatchMode=yes"],
            ["-o", "ConnectTimeout=8"],
            ["-o", "StrictHostKeyChecking=accept-new"],
            ["-p", "2222"],
            ["-i", str(Path("~/.ssh/id_ed25519").expanduser())],
        ):
            joined = " ".join(argv)
            self.assertIn(" ".join(pair), joined)
        self.assertIn("ubuntu@203.0.113.10", argv)
        self.assertEqual(argv[-1], "echo ok")

        password = "PwdForSshpass4321"
        pw_host = {
            "id": "h_pw",
            "address": "203.0.113.11",
            "port": 22,
            "username": "root",
            "auth_type": "password",
        }
        remote_hosts.save_host_secret("h_pw", "password", password)
        # 没装 sshpass：明确中文提示
        self.which_map["sshpass"] = None
        with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
            remote_hosts.build_ssh_argv(pw_host, "echo ok")
        self.assertIn("未装 sshpass", str(ctx.exception))
        self.assertIn("请改用密钥认证", str(ctx.exception))

        # 装了 sshpass：密码只走环境变量，不进 argv
        self.which_map["sshpass"] = "/usr/bin/sshpass"
        argv2, env2, redact2, temp2 = remote_hosts.build_ssh_argv(pw_host, "echo ok")
        self.assertEqual(argv2[0], "/usr/bin/sshpass")
        self.assertEqual(argv2[1], "-e")
        self.assertEqual(env2["SSHPASS"], password)
        self.assertNotIn(password, " ".join(argv2))
        self.assertIn(password, redact2)
        self.assertEqual(temp2, "")

        def fake_ssh(call):
            return remote_hosts.RunResult(
                255,
                stdout=f"out {password}",
                stderr=f"Permission denied for {password}",
            )

        res = remote_hosts.run_ssh(pw_host, "echo ok", runner=FakeRunner(fake_ssh))
        self.assertNotIn(password, res.stdout)
        self.assertNotIn(password, res.stderr)
        self.assertIn("****4321", res.stderr)
        self.assertIn("认证失败", remote_hosts.classify_ssh_error(res.stderr, 255))

        # 粘贴私钥内容：临时写成 0600 文件，用完自动清理
        key_body = "-----BEGIN OPENSSH PRIVATE KEY-----\nBODY-7777\n-----END"
        remote_hosts.save_host_secret("h_pasted", "private_key", key_body)
        pasted_host = {
            "id": "h_pasted",
            "address": "203.0.113.12",
            "port": 22,
            "username": "root",
            "auth_type": "key",
            "key_path": "",
        }
        seen = {}

        def inspect_ssh(call):
            idx = call["argv"].index("-i")
            key_file = Path(call["argv"][idx + 1])
            seen["path"] = key_file
            seen["exists"] = key_file.exists()
            seen["content"] = key_file.read_text(encoding="utf-8") if key_file.exists() else ""
            if os.name != "nt":
                seen["mode"] = stat.S_IMODE(os.stat(key_file).st_mode)
            return remote_hosts.RunResult(0, stdout="ok\n")

        runner = FakeRunner(inspect_ssh)
        res = remote_hosts.run_ssh(pasted_host, "echo ok", runner=runner)
        self.assertEqual(res.returncode, 0)
        self.assertTrue(seen["exists"])
        self.assertIn("BODY-7777", seen["content"])
        if os.name != "nt":
            self.assertEqual(seen["mode"], 0o600)
        self.assertFalse(seen["path"].exists())
        self.assertNotIn(key_body, " ".join(runner.ssh_calls()[0]["argv"]))

    def test_06_missing_ssh_tar_sshpass_messages(self):
        host = {
            "id": "h_missing",
            "address": "203.0.113.13",
            "port": 22,
            "username": "root",
            "auth_type": "key",
            "key_path": "/tmp/id_rsa",
        }
        self.which_map["ssh"] = None
        outcome = remote_hosts.test_connection(host, runner=FakeRunner())
        self.assertFalse(outcome["ok"])
        self.assertIn("没找到 ssh", outcome["message"])
        self.assertIn("OpenSSH", outcome["message"])
        self.assertIn("设置→可选功能", outcome["message"])
        with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
            remote_hosts.run_ssh(host, "echo ok", runner=FakeRunner())
        self.assertRegex(str(ctx.exception), CJK_RE)

        self.which_map["ssh"] = "/usr/bin/ssh"
        self.which_map["tar"] = None
        with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
            remote_hosts.require_tool("tar")
        self.assertIn("没找到 tar", str(ctx.exception))
        self.assertRegex(str(ctx.exception), CJK_RE)


# ---------------------------------------------------------------------------
# Web 接口 + 远程任务
# ---------------------------------------------------------------------------


def default_ssh_handler(call: dict):
    cmd = call["remote_cmd"]
    if "echo ok" in cmd and "uname" not in cmd:
        emit_lines(call["on_line"], "ok")
        return remote_hosts.RunResult(0, stdout="ok\n")
    if "uname -a" in cmd:
        text = "Linux fakehost 6.1.0 x86_64 GNU/Linux\n"
        emit_lines(call["on_line"], text)
        return remote_hosts.RunResult(0, stdout=text)
    return remote_hosts.RunResult(0, stdout="")


class RemoteWebApiTest(_TempHomeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.db_path = self.home / "test.db"
        self.log_path = logs.configure_logging(self.home / "logs", force=True)
        self.runner = FakeRunner(default_ssh_handler)
        self.server = web.create_server(
            "127.0.0.1",
            0,
            db_path=self.db_path,
            attachments_dir=self.home / "attachments",
        )
        self.server.remote_runner = self.runner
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
        remote_hosts.reset_runner()
        logs.shutdown_logging()
        super().tearDown()

    def request(self, method: str, path: str, payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=15)
        try:
            body = None
            headers = {}
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            try:
                data = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                data = {}
            return resp.status, data, raw
        finally:
            conn.close()

    def create_host(self, **overrides) -> dict:
        payload = {
            "name": "开发机",
            "address": "203.0.113.10",
            "port": 2222,
            "username": "ubuntu",
            "auth_type": "key",
            "key_path": "/tmp/id_ed25519",
            "note": "测试机",
        }
        payload.update(overrides)
        status, data, raw = self.request("POST", "/api/remote/hosts", payload)
        self.assertEqual(status, 201, raw)
        return data["host"]

    # ---- ① 主机增删改 + 机密不外泄 ----

    def test_10_host_crud_api_secret_not_exposed_and_log_masked(self):
        status, data, _raw = self.request("GET", "/api/remote/hosts")
        self.assertEqual(status, 200)
        self.assertEqual(data["hosts"], [])
        self.assertEqual(len(data["cloud_presets"]), 4)
        for preset in data["cloud_presets"]:
            self.assertTrue(preset["url"].startswith("https://"))
            self.assertRegex(preset["name"], CJK_RE)

        password = "VerySecretPass9876"
        status, data, raw = self.request(
            "POST",
            "/api/remote/hosts",
            {
                "name": "密码主机",
                "address": "203.0.113.10",
                "port": 2222,
                "username": "ubuntu",
                "auth_type": "password",
                "password": password,
                "note": "备注",
            },
        )
        self.assertEqual(status, 201, raw)
        host = data["host"]
        hid = host["id"]
        self.assertEqual(host["name"], "密码主机")
        self.assertEqual(host["port"], 2222)
        self.assertEqual(host["auth_type"], "password")
        self.assertEqual(host["auth_label"], "密码")
        self.assertTrue(host["credential_configured"])
        self.assertEqual(host["credential_status"], "已配置")
        self.assertNotIn(password.encode("utf-8"), raw)
        self.assertNotIn("password", host)

        status, data, raw = self.request("GET", "/api/remote/hosts")
        self.assertEqual(status, 200)
        self.assertNotIn(password.encode("utf-8"), raw)
        self.assertEqual(remote_hosts.get_host_secret(hid, "password"), password)
        secret_path = remote_hosts.remote_secrets_path()
        self.assertEqual(secret_path.name, "remote_secrets.json")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(secret_path).st_mode), 0o600)
        cfg_path = cfgmod.config_path()
        if cfg_path.exists():
            self.assertNotIn(password, cfg_path.read_text(encoding="utf-8"))
        log_text = Path(self.log_path).read_text(encoding="utf-8")
        self.assertIn("****9876", log_text)
        self.assertNotIn(password, log_text)

        # 更新：改名、换端口、换密码（不回显）
        new_password = "AnotherSecret4321"
        status, data, raw = self.request(
            "POST",
            "/api/remote/hosts",
            {
                "id": hid,
                "name": "改名主机",
                "address": "203.0.113.10",
                "port": 2200,
                "username": "root",
                "auth_type": "password",
                "password": new_password,
                "note": "新备注",
            },
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["host"]["name"], "改名主机")
        self.assertEqual(data["host"]["port"], 2200)
        self.assertEqual(data["host"]["username"], "root")
        self.assertNotIn(new_password.encode("utf-8"), raw)
        self.assertEqual(remote_hosts.get_host_secret(hid, "password"), new_password)
        log_text = Path(self.log_path).read_text(encoding="utf-8")
        self.assertNotIn(password, log_text)
        self.assertNotIn(new_password, log_text)
        self.assertIn("****4321", log_text)

        # 密钥主机
        key_host = self.create_host(name="密钥主机")
        self.assertEqual(key_host["auth_type"], "key")
        self.assertEqual(key_host["credential_status"], "已配置")
        self.assertEqual(key_host["key_path"], "/tmp/id_ed25519")

        # 参数错误回中文
        bad_payloads = [
            {"address": "203.0.113.1", "username": "root"},
            {"name": "x", "username": "root"},
            {"name": "x", "address": "203.0.113.1"},
            {"name": "x", "address": "203.0.113.1", "username": "root", "port": 99999},
            {"name": "x", "address": "203.0.113.1", "username": "root", "auth_type": "telnet"},
            {"name": "x", "address": "203.0.113.1", "username": "root", "password": 123},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                status, data, _raw = self.request("POST", "/api/remote/hosts", payload)
                self.assertEqual(status, 400, data)
                self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request(
            "POST", "/api/remote/hosts", {"id": "h_nope", "name": "x", "address": "a.b", "username": "root"}
        )
        self.assertEqual(status, 404)
        self.assertRegex(data.get("error", ""), CJK_RE)

        # 删除
        status, data, _raw = self.request("DELETE", "/api/remote/hosts")
        self.assertEqual(status, 400)
        self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request("DELETE", "/api/remote/hosts?id=h_nope")
        self.assertEqual(status, 404)
        self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request(f"DELETE", f"/api/remote/hosts?id={hid}")
        self.assertEqual(status, 200)
        self.assertEqual([h["id"] for h in data["hosts"]], [key_host["id"]])
        self.assertEqual(remote_hosts.get_host_secret(hid, "password"), "")

    # ---- ③ 测连接四种原因 + 缺 ssh ----

    def test_11_test_connection_success_timeout_authfail_refused_missing_ssh(self):
        host = self.create_host()
        hid = host["id"]
        self.runner.calls.clear()
        status, data, raw = self.request("POST", "/api/remote/test", {"id": hid})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"], data)
        self.assertIn("成功", data["message"])
        self.assertIn("Linux fakehost", data["system"])
        self.assertEqual(data["system_info"], data["system"])
        cmds = [c["remote_cmd"] for c in self.runner.ssh_calls()]
        self.assertEqual(cmds, ["echo ok", "uname -a"])
        argv_joined = " ".join(self.runner.ssh_calls()[0]["argv"])
        for needle in (
            "-o BatchMode=yes",
            "-o ConnectTimeout=8",
            "-o StrictHostKeyChecking=accept-new",
            "-p 2222",
            "ubuntu@203.0.113.10",
        ):
            self.assertIn(needle, argv_joined)

        cases = [
            ("timeout", remote_hosts.RunResult(255, stderr="Connection timed out", timed_out=True), "超时"),
            ("auth", remote_hosts.RunResult(255, stderr="Permission denied (publickey)."), "认证失败"),
            ("refused", remote_hosts.RunResult(255, stderr="ssh: connect to host x port 22: Connection refused"), "端口不通"),
            ("resolve", remote_hosts.RunResult(255, stderr="ssh: Could not resolve hostname x"), "连不上"),
        ]
        for _name, result, expected in cases:
            with self.subTest(case=_name):
                def handler(call, res=result):
                    return res

                self.server.remote_runner = FakeRunner(handler)
                status, data, _raw = self.request("POST", "/api/remote/test", {"id": hid})
                self.assertEqual(status, 200)
                self.assertFalse(data["ok"])
                self.assertIn(expected, data["message"])
                self.assertEqual(data["reason"], expected)
                self.assertRegex(data["message"], CJK_RE)

        # 缺 ssh
        self.which_map["ssh"] = None
        self.server.remote_runner = self.runner
        status, data, _raw = self.request("POST", "/api/remote/test", {"id": hid})
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("没找到 ssh", data["message"])
        self.assertIn("OpenSSH", data["message"])
        self.assertIn("设置→可选功能", data["message"])
        self.which_map["ssh"] = "/usr/bin/ssh"

        # 缺密钥配置
        status, data, _raw = self.request(
            "POST",
            "/api/remote/hosts",
            {
                "name": "没密钥",
                "address": "203.0.113.30",
                "username": "root",
                "auth_type": "key",
            },
        )
        self.assertEqual(status, 201)
        nokey_id = data["host"]["id"]
        status, data, _raw = self.request("POST", "/api/remote/test", {"id": nokey_id})
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("还没有配置密钥文件", data["message"])
        self.assertRegex(data["message"], CJK_RE)

        # 参数错误
        status, data, _raw = self.request("POST", "/api/remote/test", {})
        self.assertEqual(status, 400)
        self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request("POST", "/api/remote/test", {"id": "h_nope"})
        self.assertEqual(status, 404)
        self.assertRegex(data.get("error", ""), CJK_RE)

    # ---- ⑦ 密码认证但没有 sshpass ----

    def test_12_password_auth_without_sshpass_gets_chinese_hint(self):
        password = "SecretForNoSshpass5555"
        host = self.create_host(
            name="密码机",
            address="203.0.113.40",
            auth_type="password",
            key_path="",
            password=password,
        )
        hid = host["id"]
        self.which_map["sshpass"] = None
        status, data, _raw = self.request("POST", "/api/remote/test", {"id": hid})
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("未装 sshpass", data["message"])
        self.assertIn("请改用密钥认证", data["message"])
        with self.assertRaises(remote_hosts.RemoteHostError) as ctx:
            conn = db.connect(self.db_path)
            try:
                host_row = db.get_remote_host(conn, hid)
            finally:
                conn.close()
            remote_hosts.run_command(
                host_row,
                "/tmp/proj",
                "ls",
                runner=self.runner,
                db_path=self.db_path,
            )
        self.assertIn("未装 sshpass", str(ctx.exception))

        # 装了 sshpass：密码进环境变量，不进 argv
        self.which_map["sshpass"] = "/usr/bin/sshpass"
        self.runner.calls.clear()
        self.server.remote_runner = self.runner
        status, data, _raw = self.request("POST", "/api/remote/test", {"id": hid})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"], data)
        ssh_call = self.runner.ssh_calls()[0]
        self.assertEqual(ssh_call["argv"][0], "/usr/bin/sshpass")
        self.assertEqual(ssh_call["argv"][1], "-e")
        self.assertEqual(ssh_call["env"].get("SSHPASS"), password)
        self.assertNotIn(password, " ".join(ssh_call["argv"]))
        log_text = Path(self.log_path).read_text(encoding="utf-8")
        self.assertNotIn(password, log_text)

    # ---- ④ 初始化清单与执行 ----

    def test_13_init_plan_and_run_confirm_and_steps(self):
        host = self.create_host()
        hid = host["id"]
        items = ["docker", "node", "git", "python"]
        self.runner.calls.clear()
        status, data, raw = self.request(
            "POST", "/api/remote/init-plan", {"id": hid, "items": items}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(len(data["steps"]), 4)
        self.assertEqual([s["item"] for s in data["steps"]], items)
        for step in data["steps"]:
            self.assertTrue(step["command"])
            self.assertTrue(step["label"])
            self.assertTrue(step["description"])
        self.assertEqual(self.runner.calls, [])  # 只生成，不执行

        for bad_items in ([], None, ["rust"], "docker"):
            with self.subTest(bad_items=bad_items):
                status, data, _raw = self.request(
                    "POST", "/api/remote/init-plan", {"id": hid, "items": bad_items}
                )
                self.assertEqual(status, 400, data)
                self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request("POST", "/api/remote/init-plan", {"id": "h_nope", "items": items})
        self.assertEqual(status, 404)

        # 缺 confirm 被拒
        status, data, _raw = self.request(
            "POST", "/api/remote/init-run", {"id": hid, "items": items}
        )
        self.assertEqual(status, 400)
        self.assertIn("需要确认", data.get("error", ""))
        self.assertEqual(self.runner.calls, [])

        # 带 confirm 逐条执行并回显
        def handler(call):
            cmd = call["remote_cmd"]
            text = f"installed via {cmd[:24]}\n"
            emit_lines(call["on_line"], text)
            return remote_hosts.RunResult(0, stdout=text)

        self.server.remote_runner = FakeRunner(handler)
        status, data, raw = self.request(
            "POST", "/api/remote/init-run", {"id": hid, "items": items, "confirm": True}
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"], data)
        self.assertEqual(len(data["steps"]), 4)
        for idx, step in enumerate(data["steps"]):
            self.assertEqual(step["item"], items[idx])
            self.assertEqual(step["status"], "done")
            self.assertEqual(step["exit_code"], 0)
            self.assertTrue(step["command"].startswith('SUDO="";'))
            self.assertIn("installed via", step["output"])
            self.assertIn("完成", step["message"])
        self.assertEqual(len(self.server.remote_runner.ssh_calls()), 4)
        conn = db.connect(self.db_path)
        try:
            runs = db.list_remote_runs(conn, hid)
            self.assertTrue(any(r["kind"] == "init" for r in runs))
        finally:
            conn.close()

        # 某一步失败：标记失败并给中文消息，其余步骤继续显示结果
        def fail_handler(call):
            if "install -y git" in call["remote_cmd"] or "git" in call["remote_cmd"] and "apt-get" in call["remote_cmd"]:
                return remote_hosts.RunResult(1, stderr="E: git install failed\n")
            return remote_hosts.RunResult(0, stdout="ok\n")

        self.server.remote_runner = FakeRunner(fail_handler)
        status, data, _raw = self.request(
            "POST", "/api/remote/init-run", {"id": hid, "items": ["git"], "confirm": True}
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertEqual(data["steps"][0]["status"], "failed")
        self.assertEqual(data["steps"][0]["exit_code"], 1)
        self.assertIn("失败", data["steps"][0]["message"])
        self.assertRegex(data["message"], CJK_RE)

    # ---- ⑤ 远程跑命令：输出做步骤、结束落库 ----

    def test_14_remote_run_command_steps_and_persist(self):
        host = self.create_host()
        hid = host["id"]

        def handler(call):
            cmd = call["remote_cmd"]
            if "ls -la" in cmd:
                text = "total 0\na.txt\nb.txt\n"
                emit_lines(call["on_line"], text)
                return remote_hosts.RunResult(0, stdout=text)
            if "false" in cmd:
                return remote_hosts.RunResult(1, stderr="boom\n")
            if "ssh-refused" in cmd:
                return remote_hosts.RunResult(255, stderr="Connection refused")
            return remote_hosts.RunResult(0, stdout="")

        runner = FakeRunner(handler)
        self.server.remote_runner = runner
        status, data, raw = self.request(
            "POST",
            "/api/remote/run",
            {"id": hid, "remote_dir": "/home/ubuntu/proj", "cmd": "ls -la"},
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"], data)
        self.assertEqual(len(data["steps"]), 3)
        self.assertEqual([s["output"] for s in data["steps"]], ["total 0", "a.txt", "b.txt"])
        for step in data["steps"]:
            self.assertEqual(step["status"], "done")
            self.assertEqual(step["exit_code"], 0)
            self.assertEqual(step["command"], "ls -la")
        self.assertIn("a.txt", data["output"])
        ssh_call = runner.ssh_calls()[0]
        self.assertIn("cd /home/ubuntu/proj && ls -la", ssh_call["remote_cmd"])
        conn = db.connect(self.db_path)
        try:
            runs = db.list_remote_runs(conn, hid)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["kind"], "run")
            self.assertEqual(runs[0]["cmd"], "ls -la")
            self.assertEqual(len(runs[0]["steps"]), 3)
        finally:
            conn.close()

        # 命令失败
        status, data, _raw = self.request(
            "POST",
            "/api/remote/run",
            {"id": hid, "remote_dir": "/home/ubuntu/proj", "cmd": "false"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("退出码 1", data["message"])
        self.assertEqual(data["steps"][0]["status"], "error")

        # SSH 连接错误给人话原因
        status, data, _raw = self.request(
            "POST",
            "/api/remote/run",
            {"id": hid, "remote_dir": "/home/ubuntu/proj", "cmd": "ssh-refused"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("端口不通", data["message"])

        # 参数错误回中文
        for payload in (
            {},
            {"id": hid, "remote_dir": "/tmp", "cmd": ""},
            {"id": hid, "remote_dir": "", "cmd": "ls"},
            {"id": hid, "remote_dir": "/tmp/a\nb", "cmd": "ls"},
            {"id": hid, "remote_dir": "/tmp", "cmd": 123},
        ):
            with self.subTest(payload=payload):
                status, data, _raw = self.request("POST", "/api/remote/run", payload)
                self.assertEqual(status, 400, data)
                self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request(
            "POST", "/api/remote/run", {"id": "h_nope", "remote_dir": "/tmp", "cmd": "ls"}
        )
        self.assertEqual(status, 404)

    # ---- 云主机：22 端口纯 socket 探测（3 秒超时） ----

    def test_15_probe_port_api_and_socket_function(self):
        self.server.remote_probe = lambda addr, port: {
            "ok": True,
            "open": True,
            "message": f"端口可以连通：{addr}:{port}",
        }
        status, data, raw = self.request(
            "POST", "/api/remote/probe-port", {"address": "203.0.113.10", "port": 22}
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"])
        self.assertTrue(data["open"])
        self.assertIn("203.0.113.10:22", data["message"])
        status, data, _raw = self.request("POST", "/api/remote/probe-port", {"address": ""})
        self.assertEqual(status, 400)
        self.assertRegex(data.get("error", ""), CJK_RE)
        status, data, _raw = self.request(
            "POST", "/api/remote/probe-port", {"address": "203.0.113.10", "port": 99999}
        )
        self.assertEqual(status, 400)
        self.assertRegex(data.get("error", ""), CJK_RE)

        # 纯 socket，超时 3 秒
        captured = {}

        class FakeSock:
            def close(self):
                captured["closed"] = True

        def fake_connect(addr, timeout):
            captured["addr"] = addr
            captured["timeout"] = timeout
            return FakeSock()

        with mock.patch.object(remote_hosts.socket, "create_connection", side_effect=fake_connect):
            ok = remote_hosts.probe_port("203.0.113.11", 22)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["port"], 22)
        self.assertEqual(captured["addr"], ("203.0.113.11", 22))
        self.assertEqual(captured["timeout"], 3.0)
        self.assertTrue(captured.get("closed"))

        with mock.patch.object(
            remote_hosts.socket, "create_connection", side_effect=socket.timeout("timed out")
        ):
            timeout_result = remote_hosts.probe_port("203.0.113.12")
        self.assertFalse(timeout_result["ok"])
        self.assertIn("超时", timeout_result["message"])
        self.assertIn("3 秒", timeout_result["message"])
        self.assertIn("安全组", timeout_result["message"])

        with mock.patch.object(
            remote_hosts.socket, "create_connection", side_effect=ConnectionRefusedError()
        ):
            refused = remote_hosts.probe_port("203.0.113.13")
        self.assertFalse(refused["ok"])
        self.assertIn("端口不通", refused["message"])
        self.assertRegex(refused["message"], CJK_RE)

    # ---- ⑥ 远程任务：上传 → 远端跑 → 拉回 → 改动能进审查 ----

    def test_17_remote_task_upload_run_download_and_review(self):
        project = self.home / "project"
        project.mkdir()
        (project / "a.txt").write_text("原始内容\n", encoding="utf-8")

        host = self.create_host(name="构建机", address="203.0.113.50", port=22, username="root")
        hid = host["id"]

        prompt = "请把 a.txt 改成新内容"
        stream_line = json.dumps(
            {
                "type": "result",
                "is_error": False,
                "result": "远程改好了",
                "total_cost_usd": 0.01,
                "num_turns": 1,
                "duration_ms": 12,
                "usage": {"input_tokens": 5, "output_tokens": 7},
            },
            ensure_ascii=False,
        )
        remote_tar = tar_gz_bytes(
            {
                "a.txt": "改过了\n".encode("utf-8"),
                "new.txt": "新文件\n".encode("utf-8"),
            }
        )
        state = {"upload_seen": False, "claude_cmd": ""}

        def local_handler(call):
            argv = call["argv"]
            if "-czf" in argv:
                tar_path = Path(argv[argv.index("-czf") + 1])
                src = Path(argv[argv.index("-C") + 1])
                with tarfile.open(str(tar_path), "w:gz") as tf:
                    for path in sorted(src.rglob("*")):
                        if path.is_file():
                            tf.add(str(path), arcname="./" + path.relative_to(src).as_posix())
                return remote_hosts.RunResult(0)
            if "-xzf" in argv:
                tar_path = Path(argv[argv.index("-xzf") + 1])
                target = Path(argv[argv.index("-C") + 1])
                _extract_tar_to(tar_path, target)
                return remote_hosts.RunResult(0)
            return remote_hosts.RunResult(0)

        def ssh_handler(call):
            cmd = call["remote_cmd"]
            if cmd.startswith("mkdir -p ") and "tar -xzf -" in cmd:
                state["upload_seen"] = bool(call["input_bytes"])
                return remote_hosts.RunResult(0)
            if cmd.startswith("command -v claude"):
                return remote_hosts.RunResult(0, stdout="/usr/local/bin/claude\n")
            if "claude" in cmd and "--output-format stream-json" in cmd:
                state["claude_cmd"] = cmd
                emit_lines(call["on_line"], stream_line)
                return remote_hosts.RunResult(0, stdout=stream_line + "\n")
            if cmd.startswith("tar -czf - -C"):
                return remote_hosts.RunResult(0, stdout_bytes=remote_tar, stdout="")
            return remote_hosts.RunResult(0, stdout="")

        runner = FakeRunner(ssh_handler, local_handler)
        self.server.remote_runner = runner

        status, data, raw = self.request("POST", "/api/sessions", {})
        self.assertEqual(status, 201, raw)
        sid = data["session"]["id"] if "session" in data else data["id"]
        status, data, raw = self.request(
            "POST",
            f"/api/sessions/{sid}/messages",
            {
                "content": prompt,
                "workdir": str(project),
                "cli": "claude",
                "mode": "full",
                "remote_host_id": hid,
                "remote_dir": "/srv/project",
            },
        )
        self.assertEqual(status, 201, raw)
        task_id = data["task"]["id"]
        self.assertEqual(data["task"]["remote_host_id"], hid)
        self.assertEqual(data["task"]["remote_dir"], "/srv/project")

        final = wait_task(self.db_path, task_id)
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(final["remote_host_id"], hid)
        self.assertEqual(final["remote_dir"], "/srv/project")
        self.assertIn("远程改好了", final["final_answer"])
        self.assertIn("a.txt", final["changed_files"])
        self.assertIn("new.txt", final["changed_files"])
        self.assertTrue(state["upload_seen"])
        self.assertIn(prompt, state["claude_cmd"])
        self.assertIn("cd /srv/project &&", state["claude_cmd"])
        self.assertIn("--output-format stream-json", state["claude_cmd"])

        conn = db.connect(self.db_path)
        try:
            steps_text = "\n".join(s["action"] for s in db.list_steps(conn, task_id))
        finally:
            conn.close()
        for keyword in ("上传工作副本到远程主机", "检查远端命令行工具", "在远端执行任务", "拉回远端改动"):
            self.assertIn(keyword, steps_text)

        # 拉回来的改动覆盖了本地工作副本，并能进 T10 审查
        workdir = Path(final["workdir"])
        self.assertEqual((workdir / "a.txt").read_text(encoding="utf-8"), "改过了\n")
        self.assertTrue((workdir / "new.txt").exists())
        rev = review.get_review(self.db_path, task_id)
        self.assertIsNotNone(rev)
        paths = [f["path"] for f in rev["files"]]
        self.assertIn("a.txt", paths)
        self.assertIn("new.txt", paths)
        self.assertIn("改过了", rev["diff"])
        status, data, raw = self.request("GET", f"/api/review?id={task_id}")
        self.assertEqual(status, 200, raw)
        self.assertIn("a.txt", [f["path"] for f in data["files"]])

    def test_18_remote_task_missing_cli_needs_input_and_single_host_validation(self):
        project = self.home / "project2"
        project.mkdir()
        (project / "a.txt").write_text("原始\n", encoding="utf-8")
        host = self.create_host(name="无CLI主机", address="203.0.113.60", port=22, username="root")
        hid = host["id"]

        def local_handler(call):
            argv = call["argv"]
            if "-czf" in argv:
                tar_path = Path(argv[argv.index("-czf") + 1])
                tar_path.write_bytes(b"fake")
                return remote_hosts.RunResult(0)
            if "-xzf" in argv:
                return remote_hosts.RunResult(0)
            return remote_hosts.RunResult(0)

        def ssh_handler(call):
            cmd = call["remote_cmd"]
            if cmd.startswith("command -v claude"):
                return remote_hosts.RunResult(0, stdout="")
            return remote_hosts.RunResult(0)

        runner = FakeRunner(ssh_handler, local_handler)
        self.server.remote_runner = runner
        status, data, _raw = self.request("POST", "/api/sessions", {})
        sid = data["session"]["id"] if "session" in data else data["id"]

        status, data, raw = self.request(
            "POST",
            f"/api/sessions/{sid}/messages",
            {
                "content": "跑一下",
                "workdir": str(project),
                "cli": "claude",
                "mode": "readonly",
                "remote_host_id": hid,
                "remote_dir": "/srv/project2",
            },
        )
        self.assertEqual(status, 201, raw)
        task_id = data["task"]["id"]
        final = wait_task(self.db_path, task_id)
        self.assertEqual(final["status"], "needs_input", final)
        self.assertIn("没有找到", final["error"])
        self.assertIn("remote_command", final["error"])
        self.assertRegex(final["error"], CJK_RE)
        self.assertFalse(any("tar -czf - -C" in c["remote_cmd"] for c in runner.ssh_calls()))

        # 参数校验：单任务只能挂一台主机、远端目录必填、主机必须存在
        cases = [
            {"remote_host_id": [hid, hid], "remote_dir": "/srv/x"},
            {"remote_host_id": hid},
            {"remote_dir": "/srv/x"},
            {"remote_host_id": "h_nope", "remote_dir": "/srv/x"},
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                payload = {"content": "测试", "workdir": str(project), "cli": "claude"}
                payload.update(extra)
                status, data, _raw = self.request(
                    "POST", f"/api/sessions/{sid}/messages", payload
                )
                self.assertEqual(status, 400, data)
                self.assertRegex(data.get("error", ""), CJK_RE)

    def test_19_remote_task_custom_remote_command_runs(self):
        project = self.home / "project3"
        project.mkdir()
        (project / "a.txt").write_text("原始\n", encoding="utf-8")
        host = self.create_host(name="自定义命令机", address="203.0.113.70", port=22, username="root")
        hid = host["id"]
        state = {"custom_seen": False}

        def local_handler(call):
            argv = call["argv"]
            if "-czf" in argv:
                tar_path = Path(argv[argv.index("-czf") + 1])
                tar_path.write_bytes(b"fake")
                return remote_hosts.RunResult(0)
            if "-xzf" in argv:
                return remote_hosts.RunResult(0)
            return remote_hosts.RunResult(0)

        def ssh_handler(call):
            cmd = call["remote_cmd"]
            if cmd.startswith("mkdir -p "):
                return remote_hosts.RunResult(0)
            if "echo custom-ok" in cmd:
                state["custom_seen"] = True
                emit_lines(call["on_line"], "custom-ok\n")
                return remote_hosts.RunResult(0, stdout="custom-ok\n")
            if cmd.startswith("tar -czf - -C"):
                return remote_hosts.RunResult(0, stdout_bytes=b"", stdout="")
            return remote_hosts.RunResult(0)

        runner = FakeRunner(ssh_handler, local_handler)
        self.server.remote_runner = runner
        status, data, _raw = self.request("POST", "/api/sessions", {})
        sid = data["session"]["id"] if "session" in data else data["id"]
        status, data, raw = self.request(
            "POST",
            f"/api/sessions/{sid}/messages",
            {
                "content": "跑自定义命令",
                "workdir": str(project),
                "cli": "claude",
                "mode": "readonly",
                "remote_host_id": hid,
                "remote_dir": "/srv/project3",
                "remote_command": "echo custom-ok",
            },
        )
        self.assertEqual(status, 201, raw)
        final = wait_task(self.db_path, data["task"]["id"])
        self.assertEqual(final["status"], "done", final)
        self.assertIn("custom-ok", final["final_answer"])
        self.assertTrue(state["custom_seen"])
        # 自定义命令不再去探测 claude
        self.assertFalse(
            any(c["remote_cmd"].startswith("command -v claude") for c in runner.ssh_calls())
        )

    # ---- 云主机指引界面 + 安全 ----

    def test_20_ui_has_remote_panel_cloud_guide_and_no_innerhtml(self):
        status, _h, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        for keyword in (
            "远程主机",
            "云主机快速指引",
            "阿里云轻量应用服务器",
            "腾讯云轻量应用服务器",
            "华为云",
            "火山引擎轻量应用服务器",
            "测 22 端口",
            "生成主机记录",
            "安全组",
            "默认用户名",
            "在远程跑命令",
            "初始化",
        ):
            self.assertIn(keyword, html)
        for url in (
            "https://www.aliyun.com/product/swas",
            "https://cloud.tencent.com/act/pro/lighthouse",
            "https://www.huaweicloud.com/product/flexus-l.html",
            "https://www.volcengine.com/product/las",
        ):
            self.assertIn(url, html)
        self.assertIn('rel="noopener noreferrer"', html)
        self.assertIn("最大 100", html.replace("maxlength=\"100\"", "最大 100"))

        status, _h, raw = self.request("GET", "/app.js")
        js = raw.decode("utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("document.write", js)
        self.assertIn("textContent", js)
        for endpoint in (
            "/api/remote/hosts",
            "/api/remote/test",
            "/api/remote/init-plan",
            "/api/remote/init-run",
            "/api/remote/run",
            "/api/remote/probe-port",
        ):
            self.assertIn(endpoint, js)

        status, _h, raw = self.request("GET", "/style.css")
        css = raw.decode("utf-8")
        self.assertIn(".remote-host-list", css)
        self.assertIn(".remote-cloud-link", css)
        self.assertIn("@media (max-width:759px)", css)


if __name__ == "__main__":
    unittest.main()
