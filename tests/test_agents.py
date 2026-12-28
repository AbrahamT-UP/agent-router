"""T30 验收：多智能体数据层、增删改查接口、执行器按智能体取配置。

全部在临时 AGENT_ROUTER_HOME 里跑；外部 CLI 检测 / 网络 / 子进程都 mock 掉，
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
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import agents, clis, config as cfgmod, db, executor, providers, web, wizard  # noqa: E402


BASE_PROVIDER = {
    "label": "DeepSeek",
    "kind": "anthropic",
    "base_url": "https://api.deepseek.com/anthropic",
    "model": "deepseek-v4-flash",
    "api_key": "",
}
KIMI_PROVIDER = {
    "label": "Kimi",
    "kind": "openai",
    "base_url": "https://api.moonshot.cn/v1",
    "model": "kimi-latest",
    "api_key": "",
}


class _FakeResponse:
    """假 HTTP 响应：给向导/测连通逻辑用。"""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self) -> None:
        pass


def make_agent(
    agent_id: str = "ag_aaaaaaaa",
    name: str = "默认智能体",
    cli: str = "claude",
    *,
    command: str = "",
    provider_id: str = "deepseek",
    model: str = "deepseek-v4-flash",
    base_url: str = "",
) -> dict:
    return {
        "id": agent_id,
        "name": name,
        "cli": cli,
        "command": command,
        "provider_id": provider_id,
        "model": model,
        "base_url": base_url,
        "work_dir": "",
        "created_at": 1,
    }


class AgentsApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls._old_key_env = {}
        for preset in providers.PRESETS.values():
            if preset.key_env:
                cls._old_key_env[preset.key_env] = os.environ.pop(preset.key_env, None)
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
        for name, old in cls._old_key_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        cls.tmp.cleanup()

    def setUp(self):
        self.detect_found = set(clis.CLI_REGISTRY.keys())
        self.detect_version = "1.2.3"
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
                    "providers": {
                        "deepseek": dict(BASE_PROVIDER),
                        "kimi": dict(KIMI_PROVIDER),
                    },
                },
                "agents": [make_agent()],
            }
        )
        keys_file = self.data / "keys.json"
        if keys_file.exists():
            keys_file.unlink()
        # 清掉任务表，避免上一个用例的活动任务影响状态判断
        conn = db.connect(self.data / "agent-router.db")
        try:
            conn.execute("DELETE FROM tasks")
            conn.commit()
        finally:
            conn.close()

    # ---- 工具 ----

    def _fake_detect(self, cli_id, registry=None, **kwargs):
        spec = clis.get_cli(cli_id, registry)
        found = spec.id in self.detect_found
        return clis.CliStatus(
            id=spec.id,
            name=spec.name,
            found=found,
            path=f"/usr/local/bin/{spec.executable}" if found else None,
            version=self.detect_version if found else None,
            supported=True,
            install_hint=spec.install_hint(),
        )

    def _write_config(self, cfg: dict) -> None:
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _read_config(self) -> dict:
        return json.loads((self.data / "config.json").read_text(encoding="utf-8"))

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

    def _wait_task(self, tid: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            conn = db.connect(self.data / "agent-router.db")
            try:
                task = db.get_task(conn, tid)
            finally:
                conn.close()
            if task:
                last = task
                if task.get("status") not in ("queued", "running"):
                    return task
            time.sleep(0.03)
        raise AssertionError(f"任务没有在 {timeout} 秒内结束：{last}")

    # ---- 迁移 ----

    def test_default_agent_migrated_when_missing_or_empty(self):
        old_cfg = {
            "cli": "codex",
            "provider": {
                "default": "deepseek",
                "providers": {
                    "deepseek": dict(BASE_PROVIDER, model="deepseek-chat"),
                },
            },
        }
        self._write_config(old_cfg)
        cfg = cfgmod.load_config()
        self.assertEqual(len(cfg["agents"]), 1)
        agent = cfg["agents"][0]
        self.assertRegex(agent["id"], r"^ag_[0-9a-f]{8}$")
        self.assertEqual(agent["name"], "默认智能体")
        self.assertEqual(agent["cli"], "codex")
        self.assertEqual(agent["provider_id"], "deepseek")
        self.assertEqual(agent["model"], "deepseek-chat")
        self.assertIsInstance(agent["created_at"], int)
        # 落盘了，再次读还在
        saved = self._read_config()
        self.assertEqual(saved["agents"][0]["id"], agent["id"])

        # agents 显式为空列表也会迁移
        old_cfg["agents"] = []
        self._write_config(old_cfg)
        cfg2 = cfgmod.load_config()
        self.assertEqual(len(cfg2["agents"]), 1)
        self.assertEqual(cfg2["agents"][0]["name"], "默认智能体")

    # ---- 候选列表 ----

    def test_candidates_include_hermes_and_added_flags(self):
        self.detect_found = {"claude", "hermes"}
        status, data, raw = self._request("GET", "/api/agents/candidates")
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))
        by_cli = {item["cli"]: item for item in data["items"]}
        for cid in ("claude", "qwen", "opencode", "codex", "hermes"):
            self.assertIn(cid, by_cli)
        hermes = by_cli["hermes"]
        self.assertEqual(hermes["name"], "Hermes")
        self.assertTrue(hermes["found"])
        self.assertEqual(hermes["version"], "1.2.3")
        self.assertEqual(hermes["install_hint"], "本机没装 Hermes Agent")
        self.assertTrue(hermes["description"])
        # 默认智能体已用 claude，所以 claude added=True，其它 False
        self.assertTrue(by_cli["claude"]["added"])
        self.assertFalse(hermes["added"])
        self.assertFalse(by_cli["codex"]["added"])

        # 添加 hermes 智能体后，added 变成 True
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {"name": "Hermes 助手", "cli": "hermes", "provider_id": "deepseek"},
        )
        self.assertEqual(status, 200, raw)
        status, data, raw = self._request("GET", "/api/agents/candidates")
        self.assertEqual(status, 200, raw)
        by_cli = {item["cli"]: item for item in data["items"]}
        self.assertTrue(by_cli["hermes"]["added"])

    # ---- 创建 / 改名 / 改 key / 删除 ----

    def test_custom_agent_requires_command_and_valid_provider(self):
        status, data, _raw = self._request(
            "POST",
            "/api/agents",
            {"name": "坏智能体", "cli": "custom", "provider_id": "deepseek"},
        )
        self.assertEqual(status, 400)
        self.assertIn("命令", data.get("error", ""))

        status, data, _raw = self._request(
            "POST",
            "/api/agents",
            {"name": "坏智能体", "cli": "custom", "command": "echo hi", "provider_id": "nope"},
        )
        self.assertEqual(status, 400)
        self.assertIn("供应商", data.get("error", ""))

        status, data, _raw = self._request(
            "POST",
            "/api/agents",
            {"name": " ", "cli": "claude", "provider_id": "deepseek"},
        )
        self.assertEqual(status, 400)
        self.assertIn("名字", data.get("error", ""))

        status, data, _raw = self._request(
            "POST",
            "/api/agents",
            {"name": "怪 CLI", "cli": "not-a-cli", "provider_id": "deepseek"},
        )
        self.assertEqual(status, 400)
        self.assertIn("CLI", data.get("error", ""))

    def test_create_patch_key_masked_and_delete_rules(self):
        key1 = "sk-agent-secret-12345678"
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "自定义小助手",
                "cli": "custom",
                "command": "python3 run.py --fast",
                "provider_id": "kimi",
                "model": "kimi-latest",
                "api_key": key1,
            },
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))
        agent = data["agent"]
        agent_id = agent["id"]
        self.assertRegex(agent_id, r"^ag_[0-9a-f]{8}$")
        self.assertEqual(agent["name"], "自定义小助手")
        self.assertEqual(agent["cli"], "custom")
        self.assertEqual(agent["command"], "python3 run.py --fast")
        self.assertEqual(agent["provider_id"], "kimi")
        self.assertEqual(agent["model"], "kimi-latest")
        self.assertTrue(agent["has_key"])
        self.assertIn("****", agent["key_masked"])
        self.assertNotIn(key1, raw.decode("utf-8"))
        # Key 存在 keys.json 的 agent:<id> 下，不动供应商 key
        self.assertEqual(providers.get_agent_key(agent_id), key1)
        self.assertEqual(providers.get_api_key("kimi"), "")
        stored = json.loads((self.data / "keys.json").read_text(encoding="utf-8"))
        self.assertIn(f"agent:{agent_id}", stored["keys"])
        self.assertNotIn(key1, (self.data / "config.json").read_text(encoding="utf-8"))

        # 改名 + 改 key：只回打码，不回显明文
        key2 = "sk-agent-second-99998888"
        status, data, raw = self._request(
            "PATCH",
            f"/api/agents/{agent_id}",
            {"name": "改过的名字", "api_key": key2},
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["name"], "改过的名字")
        self.assertNotIn(key2, raw.decode("utf-8"))
        self.assertIn("****", data["agent"]["key_masked"])
        self.assertEqual(providers.get_agent_key(agent_id), key2)
        self.assertEqual(providers.get_api_key("kimi"), "")

        # 列表里 default_id 是第一项，返回字段齐全
        status, data, raw = self._request("GET", "/api/agents")
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["default_id"], "ag_aaaaaaaa")
        item = next(it for it in data["items"] if it["id"] == agent_id)
        for field in (
            "id", "name", "cli", "cli_name", "found", "version", "provider_id",
            "provider_name", "model", "has_key", "key_masked", "status",
            "status_text", "running_task_id",
        ):
            self.assertIn(field, item)
        self.assertEqual(item["provider_name"], "Kimi")
        self.assertEqual(item["cli_name"], "自定义命令")
        self.assertNotIn(key2, raw.decode("utf-8"))

        # 删除第二个（非默认）：默认还是第一个
        status, data, _raw = self._request("DELETE", f"/api/agents/{agent_id}")
        self.assertEqual(status, 200)
        self.assertEqual(data["default_id"], "ag_aaaaaaaa")
        self.assertIsNone(agents.find_agent(self._read_config(), agent_id))
        # 删智能体时顺手清掉它的 Key
        self.assertEqual(providers.get_agent_key(agent_id), "")

        # 只剩一个时不让删
        status, data, _raw = self._request("DELETE", "/api/agents/ag_aaaaaaaa")
        self.assertEqual(status, 400)
        self.assertIn("至少保留一个智能体", data.get("error", ""))

        # 建第二个后删默认，剩下第一个自动成为默认
        status, data, _raw = self._request(
            "POST",
            "/api/agents",
            {"name": "第二个", "cli": "claude", "provider_id": "deepseek"},
        )
        self.assertEqual(status, 200)
        new_id = data["agent"]["id"]
        status, data, raw = self._request("PUT", f"/api/agents/{new_id}", {"name": "x"})
        # 未支持 PUT，应 404（这里确认不会误改）
        self.assertEqual(status, 404)
        status, data, _raw = self._request("DELETE", "/api/agents/ag_aaaaaaaa")
        self.assertEqual(status, 200, _raw)
        self.assertEqual(data["default_id"], new_id)
        status, data, _raw = self._request("GET", "/api/agents")
        self.assertEqual(data["default_id"], new_id)

    # ---- 测连通 ----

    def test_agent_test_uses_agent_key_and_mocked_network(self):
        key = "sk-agent-kimi-12345678"
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {"name": "Kimi 智能体", "cli": "claude", "provider_id": "kimi", "api_key": key},
        )
        self.assertEqual(status, 200, raw)
        agent_id = data["agent"]["id"]

        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append((req, timeout))
            return _FakeResponse(200, json.dumps({"data": []}).encode("utf-8"))

        with mock.patch.object(wizard.urllib.request, "urlopen", side_effect=fake_urlopen):
            status, data, raw = self._request("POST", f"/api/agents/{agent_id}/test", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"), data)
        self.assertIn("通了", data.get("message", ""))
        self.assertEqual(len(calls), 1)
        req, _timeout = calls[0]
        self.assertEqual(req.full_url, "https://api.moonshot.cn/v1/models")
        self.assertEqual(req.get_header("Authorization"), f"Bearer {key}")
        self.assertNotIn(key, raw.decode("utf-8"))

        status, data, _raw = self._request("POST", "/api/agents/ag_missing/test", {})
        self.assertEqual(status, 404)
        self.assertIn("智能体不存在", data.get("error", ""))

    def test_agent_test_supports_anthropic_provider(self):
        # T49：DeepSeek 预设 kind=anthropic，/api/agents/<id>/test 要按 Anthropic 协议打桩
        key = "sk-agent-deepseek-12345678"
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {"name": "DeepSeek 智能体", "cli": "claude", "provider_id": "deepseek", "api_key": key},
        )
        self.assertEqual(status, 200, raw)
        agent_id = data["agent"]["id"]

        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append((req, timeout))
            body = json.dumps(
                {
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "pong"}],
                    "stop_reason": "end_turn",
                }
            ).encode("utf-8")
            return _FakeResponse(200, body)

        with mock.patch.object(wizard.urllib.request, "urlopen", side_effect=fake_urlopen):
            status, data, raw = self._request("POST", f"/api/agents/{agent_id}/test", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"), data)
        self.assertIn("通了", data.get("message", ""))
        self.assertEqual(len(calls), 1)
        req, _timeout = calls[0]
        self.assertEqual(req.full_url, "https://api.deepseek.com/anthropic/v1/messages")
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.get_header("X-api-key"), key)
        self.assertEqual(req.get_header("Anthropic-version"), "2023-06-01")
        payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(payload["model"], "deepseek-v4-flash")
        self.assertEqual(payload["max_tokens"], 1)
        self.assertNotIn(key, raw.decode("utf-8"))

    # ---- 状态跟着任务变 ----

    def test_status_reflects_tasks_and_cli_key(self):
        conn = db.connect(self.data / "agent-router.db")
        try:
            tid = db.create_task(conn, "干活", agent_id="ag_aaaaaaaa", cli="claude")
        finally:
            conn.close()
        self.detect_found = {"claude"}
        status, data, raw = self._request("GET", "/api/agents")
        self.assertEqual(status, 200, raw)
        item = data["items"][0]
        self.assertEqual(item["status"], "running")
        self.assertEqual(item["status_text"], "正在干活")
        self.assertEqual(item["running_task_id"], tid)
        self.assertEqual(item["status"], "running")

        conn = db.connect(self.data / "agent-router.db")
        try:
            db.update_task(conn, tid, status="done")
        finally:
            conn.close()
        # 没 key -> no_key
        status, data, _raw = self._request("GET", "/api/agents")
        item = data["items"][0]
        self.assertEqual(item["status"], "no_key")
        self.assertEqual(item["status_text"], "没配 Key")

        # 有 key 但 CLI 没装 -> no_cli
        providers.set_agent_key("ag_aaaaaaaa", "sk-test-1234567890")
        self.detect_found = set()
        status, data, _raw = self._request("GET", "/api/agents")
        item = data["items"][0]
        self.assertEqual(item["status"], "no_cli")
        self.assertEqual(item["status_text"], "没装 CLI")

        # CLI 装了 + 有 key -> idle
        self.detect_found = {"claude"}
        status, data, _raw = self._request("GET", "/api/agents")
        item = data["items"][0]
        self.assertEqual(item["status"], "idle")
        self.assertEqual(item["status_text"], "空闲")
        self.assertEqual(item["running_task_id"], "")

    # ---- 发消息带 agent_id ----

    def test_post_message_accepts_agent_id_and_writes_task(self):
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "自定义回显",
                "cli": "custom",
                "command": "fake-custom --mode fast",
                "provider_id": "deepseek",
            },
        )
        self.assertEqual(status, 200, raw)
        agent_id = data["agent"]["id"]
        status, data, raw = self._request("POST", "/api/sessions", {})
        self.assertEqual(status, 201, raw)
        sid = data["session"]["id"]

        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return executor.runner.RunResult(returncode=0, output="自定义回复")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run):
            status, data, raw = self._request(
                "POST",
                f"/api/sessions/{sid}/messages",
                {"content": "你好呀", "agent_id": agent_id},
            )
            self.assertEqual(status, 201, raw)
            task_id = data["task"]["id"]
            task = self._wait_task(task_id)
        self.assertEqual(task["status"], "done")
        self.assertEqual(task["agent_id"], agent_id)
        self.assertEqual(task["final_answer"], "自定义回复")
        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]
        self.assertEqual(argv, ["fake-custom", "--mode", "fast"])
        self.assertEqual(kwargs.get("stdin_text"), "你好呀")
        self.assertTrue(kwargs.get("capture_stderr"))

        # 不存在的 agent_id 报 400 中文
        status, data, _raw = self._request(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "hi", "agent_id": "ag_missing"},
        )
        self.assertEqual(status, 400)
        self.assertIn("智能体不存在", data.get("error", ""))


class AgentEnvAndExecutorTest(unittest.TestCase):
    """执行器：按 agent 取 provider/base_url/model/key 与选择 CLI。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.cfg = {
            "cli": "claude",
            "provider": {
                "default": "deepseek",
                "providers": {
                    "deepseek": {
                        "label": "DeepSeek",
                        "kind": "openai",
                        "base_url": "https://provider.example/v1",
                        "model": "provider-model",
                        "api_key": "",
                    },
                    "kimi": dict(KIMI_PROVIDER),
                },
            },
            "agents": [
                make_agent(
                    "ag_11111111",
                    "深度助手",
                    "claude",
                    provider_id="deepseek",
                    model="agent-model",
                    base_url="https://agent.example/v1",
                ),
                make_agent(
                    "ag_22222222",
                    "Hermes 助手",
                    "hermes",
                    provider_id="kimi",
                    model="kimi-latest",
                ),
                make_agent(
                    "ag_33333333",
                    "自定义",
                    "custom",
                    command="my-custom --flag 'two words'",
                    provider_id="deepseek",
                    model="agent-model",
                ),
            ],
        }

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        self.tmp.cleanup()

    def test_agent_key_wins_over_provider_key_and_overrides_env(self):
        task = {"id": "t_1", "agent_id": "ag_11111111"}
        with mock.patch.object(executor.cfgmod, "load_config", return_value=self.cfg), \
                mock.patch.object(providers, "get_agent_key", return_value="sk-agent-key-111111"), \
                mock.patch.object(providers, "get_api_key", return_value="sk-provider-key-000000"):
            env = executor._task_env(task)
        self.assertEqual(env.get("OPENAI_API_KEY"), "sk-agent-key-111111")
        self.assertEqual(env.get("OPENAI_BASE_URL"), "https://agent.example/v1")
        self.assertEqual(env.get("OPENAI_MODEL"), "agent-model")
        self.assertNotEqual(env.get("OPENAI_API_KEY"), "sk-provider-key-000000")

    def test_missing_agent_key_falls_back_to_provider_key(self):
        task = {"id": "t_2", "agent_id": "ag_11111111"}
        with mock.patch.object(executor.cfgmod, "load_config", return_value=self.cfg), \
                mock.patch.object(providers, "get_agent_key", return_value=""), \
                mock.patch.object(providers, "get_api_key", return_value="sk-provider-key-222222"):
            env = executor._task_env(task)
        self.assertEqual(env.get("OPENAI_API_KEY"), "sk-provider-key-222222")
        self.assertEqual(env.get("OPENAI_BASE_URL"), "https://agent.example/v1")
        self.assertEqual(env.get("OPENAI_MODEL"), "agent-model")

    def test_no_agent_keeps_old_provider_path(self):
        with mock.patch.object(executor.cfgmod, "load_config", return_value=self.cfg), \
                mock.patch.object(providers, "get_api_key", return_value="sk-provider-key-333333"):
            env = executor._task_env({"id": "t_3", "agent_id": ""})
        self.assertEqual(env.get("OPENAI_API_KEY"), "sk-provider-key-333333")
        self.assertEqual(env.get("OPENAI_BASE_URL"), "https://provider.example/v1")
        self.assertEqual(env.get("OPENAI_MODEL"), "provider-model")

    def test_executor_chooses_cli_by_agent(self):
        cfg_file = self.home / "config.json"
        cfg_file.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
        db_path = self.home / "test.db"

        # hermes：-z prompt，不解析 stream-json
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            if "--fail" in argv:
                return executor.runner.RunResult(returncode=2, output="", stderr="炸了的原因")
            if argv and argv[0] == "my-custom":
                return executor.runner.RunResult(returncode=0, output="自定义输出")
            return executor.runner.RunResult(returncode=0, output="hermes 回复")

        with mock.patch.object(executor.runner, "run_process", side_effect=fake_run), \
                mock.patch.object(clis, "find_executable", return_value="/fake/bin/hermes"):
            tid = executor.start_task(db_path, "查一下", agent_id="ag_22222222", cli="claude")
            task = self._wait(db_path, tid)
            self.assertEqual(task["status"], "done", task)
            self.assertEqual(task["final_answer"], "hermes 回复")
            self.assertEqual(calls[-1][0], ["/fake/bin/hermes", "-z", "查一下"])

            # custom：shlex 拆命令，提示词从 stdin 走
            tid2 = executor.start_task(db_path, "自定义提示", agent_id="ag_33333333", cli="claude")
            task2 = self._wait(db_path, tid2)
            self.assertEqual(task2["status"], "done", task2)
            self.assertEqual(task2["final_answer"], "自定义输出")
            argv, kwargs = calls[-1]
            self.assertEqual(argv, ["my-custom", "--flag", "two words"])
            self.assertEqual(kwargs.get("stdin_text"), "自定义提示")

            # custom 非 0 退出：stderr 尾巴进错误信息
            self.cfg["agents"][2]["command"] = "my-custom --fail"
            cfg_file.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
            tid3 = executor.start_task(db_path, "要失败", agent_id="ag_33333333", cli="claude")
            task3 = self._wait(db_path, tid3)
            self.assertEqual(task3["status"], "failed", task3)
            self.assertIn("炸了的原因", task3["error"])

    def test_hermes_fallback_path_and_install_hint(self):
        spec = clis.get_cli("hermes")
        self.assertEqual(spec.name, "Hermes")
        self.assertEqual(spec.executable, "hermes")
        self.assertEqual(spec.install_hint(), "本机没装 Hermes Agent")
        # PATH 里没有 hermes 时再查 ~/.hermes/hermes-agent/.hermes/bin/hermes
        # 注：Windows 上 expanduser 看 USERPROFILE 而不是 HOME，所以直接把 expanduser 打桩，两端一致
        fake_home = self.home / "fakehome"
        target = fake_home / ".hermes" / "hermes-agent" / ".hermes" / "bin" / "hermes"
        target.parent.mkdir(parents=True)
        target.write_text("#!/bin/sh\n", encoding="utf-8")

        def _fake_path(raw):
            # 不依赖各平台 expanduser 的差异：把 ~ 路径直接映到目标文件
            class _Spot:
                def __init__(self, value):
                    self.value = str(value)

                def expanduser(self_inner):
                    if self_inner.value.startswith("~/"):
                        return target
                    return Path(self_inner.value)

            return _Spot(raw)

        with mock.patch.dict(os.environ, {"PATH": str(self.home / "empty")}), \
                mock.patch.object(clis, "_which", return_value=None), \
                mock.patch.object(clis, "Path", _fake_path):
            self.assertEqual(clis.find_executable(spec), str(target))

    def test_build_command_hermes_uses_z(self):
        with mock.patch.object(clis, "find_executable", return_value="/fake/hermes"):
            argv, is_stream = executor.build_command("hermes", "提示词", "readonly")
        self.assertEqual(argv, ["/fake/hermes", "-z", "提示词"])
        self.assertFalse(is_stream)

    def _wait(self, db_path, tid, timeout=5.0):
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            conn = db.connect(db_path)
            try:
                task = db.get_task(conn, tid)
            finally:
                conn.close()
            if task:
                last = task
                if task.get("status") not in ("queued", "running"):
                    return task
            time.sleep(0.03)
        raise AssertionError(f"任务没有在 {timeout} 秒内结束：{last}")


if __name__ == "__main__":
    unittest.main()
