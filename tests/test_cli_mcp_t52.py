"""T52 验收：claude CLI 路径使用智能体勾选的 MCP 服务器。

- build_agent_command 按 mcp_ids 生成 0600 临时 --mcp-config 文件
- 只读模式 --allowedTools 带上 mcp__srv_<id>，放开模式不受限
- 任务跑完（成功/失败）删除临时文件
- MCP 工具步骤译成「服务器名/工具名」
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import compress, config as cfgmod  # noqa: E402
from agent_router import db, executor  # noqa: E402

FAKE_CLAUDE = r'''"""测试用假 claude：记录 --mcp-config 内容并输出带 MCP 工具调用的 stream-json。"""
import json, os, sys

argv = sys.argv[1:]
config_path = ""
for i, a in enumerate(argv):
    if a == "--mcp-config" and i + 1 < len(argv):
        config_path = argv[i + 1]
    elif a.startswith("--mcp-config="):
        config_path = a.split("=", 1)[1]

log_path = os.environ.get("T52_LOG", "")
record = {"argv": argv, "config_path": config_path, "config": None}
if config_path and os.path.exists(config_path):
    try:
        with open(config_path, encoding="utf-8") as fh:
            record["config"] = json.load(fh)
    except Exception as exc:
        record["config_error"] = str(exc)
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

prompt = ""
if "-p" in argv and argv.index("-p") + 1 < len(argv):
    prompt = argv[argv.index("-p") + 1]

if "失败" in prompt:
    print(json.dumps({"type": "result", "is_error": True, "result": "故意失败"},
                     ensure_ascii=False), flush=True)
    sys.exit(3)

tool_name = ""
if record.get("config"):
    servers = record["config"].get("mcpServers") or {}
    if servers:
        key = next(iter(servers))
        tool_name = "mcp__" + key + "__read_file"
if not tool_name:
    tool_name = "mcp__srv_demo__read_file"

print(json.dumps({
    "type": "assistant",
    "message": {
        "role": "assistant",
        "content": [{
            "type": "tool_use",
            "id": "toolu_1",
            "name": tool_name,
            "input": {"path": "/tmp/mcp-demo.txt"},
        }],
    },
}, ensure_ascii=False), flush=True)
print(json.dumps({
    "type": "user",
    "message": {
        "role": "user",
        "content": [{
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "content": "MCP 读取成功",
        }],
    },
}, ensure_ascii=False), flush=True)
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "已经用文件系统 MCP 读完文件",
    "num_turns": 2,
    "duration_ms": 10,
    "usage": {"input_tokens": 10, "output_tokens": 5},
}, ensure_ascii=False), flush=True)
'''


def wait_task(db_path: Path, task_id: str, timeout: float = 10.0) -> dict:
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


class CliMcpT52Test(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self._old_log = os.environ.get("T52_LOG")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.db_path = self.home / "test_t52.db"
        self.log_path = self.home / "t52.log"
        os.environ["T52_LOG"] = str(self.log_path)
        self.claude_py = self.home / "claude.py"
        self.claude_py.write_text(FAKE_CLAUDE, encoding="utf-8")

        conn = db.connect(self.db_path)
        try:
            self.stdio_id = db.create_mcp_server(
                conn,
                "文件系统",
                transport="stdio",
                command="/usr/bin/fs-mcp",
                args=["--root", "/tmp"],
                env={"FS_TOKEN": "secret-123"},
                server_id="mcp_fs001",
            )
            self.http_id = db.create_mcp_server(
                conn,
                "远程 HTTP",
                transport="http",
                url="http://127.0.0.1:9000/mcp",
                server_id="mcp_http001",
            )
            self.disabled_id = db.create_mcp_server(
                conn,
                "停用服务器",
                transport="stdio",
                command="/usr/bin/off",
                enabled=False,
                server_id="mcp_off001",
            )
        finally:
            conn.close()

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        if self._old_log is None:
            os.environ.pop("T52_LOG", None)
        else:
            os.environ["T52_LOG"] = self._old_log
        import gc

        gc.collect()
        self.tmp.cleanup()

    def _agent(self, mcp_ids, cli=None):
        return {
            "id": "ag_cli_mcp",
            "name": "命令行 MCP 助手",
            "cli": cli if cli is not None else str(self.claude_py),
            "command": "",
            "provider_id": "deepseek",
            "model": "deepseek-v4-flash",
            "base_url": "",
            "work_dir": "",
            "created_at": 1,
            "mcp_ids": json.dumps(mcp_ids, ensure_ascii=False),
        }

    def _write_agent_config(self, agent: dict) -> None:
        cfg = cfgmod.load_config()
        cfg["agents"] = [agent]
        cfgmod.save_config(cfg)

    def test_build_agent_command_with_mcp_ids(self):
        agent = self._agent([self.stdio_id, self.http_id, self.disabled_id])
        argv, is_stream, is_custom = executor.build_agent_command(
            agent, "读一下文件", "只读", db_path=self.db_path
        )
        self.assertTrue(is_stream)
        self.assertFalse(is_custom)
        self.assertIn("--mcp-config", argv)
        config_path = argv[argv.index("--mcp-config") + 1]
        try:
            self.assertTrue(Path(config_path).is_file())
            mode = stat.S_IMODE(os.stat(config_path).st_mode)
            self.assertEqual(mode, 0o600)
            payload = json.loads(Path(config_path).read_text(encoding="utf-8"))
            servers = payload["mcpServers"]
            self.assertEqual(
                set(servers),
                {"srv_mcp_fs001", "srv_mcp_http001"},
            )
            self.assertEqual(servers["srv_mcp_fs001"]["command"], "/usr/bin/fs-mcp")
            self.assertEqual(servers["srv_mcp_fs001"]["args"], ["--root", "/tmp"])
            self.assertEqual(servers["srv_mcp_fs001"]["env"], {"FS_TOKEN": "secret-123"})
            self.assertEqual(
                servers["srv_mcp_http001"],
                {"type": "http", "url": "http://127.0.0.1:9000/mcp"},
            )
            # 中文名不直接当键
            self.assertNotIn("文件系统", json.dumps(list(servers), ensure_ascii=False))
        finally:
            executor.cleanup_mcp_config_file(config_path)

        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertEqual(allowed[:3], ["Read", "Glob", "Grep"])
        self.assertIn("mcp__srv_mcp_fs001", allowed)
        self.assertIn("mcp__srv_mcp_http001", allowed)
        self.assertNotIn("--strict-mcp-config", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)

        full_argv, _, _full_custom = executor.build_agent_command(
            agent, "读一下文件", "完全放开", db_path=self.db_path
        )
        full_config = full_argv[full_argv.index("--mcp-config") + 1]
        try:
            self.assertIn("--dangerously-skip-permissions", full_argv)
            self.assertNotIn("--allowedTools", full_argv)
            self.assertTrue(Path(full_config).is_file())
        finally:
            executor.cleanup_mcp_config_file(full_config)

    def test_build_agent_command_without_mcp_ids(self):
        agent = self._agent([])
        argv, is_stream, _ = executor.build_agent_command(
            agent, "你好", "只读", db_path=self.db_path
        )
        self.assertTrue(is_stream)
        self.assertNotIn("--mcp-config", argv)
        self.assertNotIn("--strict-mcp-config", argv)
        allowed = argv[argv.index("--allowedTools") + 1]
        self.assertEqual(allowed, "Read,Glob,Grep")
        self.assertNotIn("mcp__", allowed)

    def test_build_command_direct_mcp_params(self):
        agent_servers = executor.load_agent_mcp_servers(
            self._agent([self.stdio_id]), self.db_path
        )
        argv, _ = executor.build_command(
            str(self.claude_py),
            "读文件",
            "只读",
            mcp_servers=agent_servers,
        )
        path = executor.mcp_config_path_from_argv(argv)
        try:
            self.assertTrue(path)
            self.assertTrue(Path(path).is_file())
        finally:
            executor.cleanup_mcp_config_file(path)
        self.assertFalse(Path(path).exists())

    def test_task_generates_config_and_cleans_up(self):
        agent = self._agent([self.stdio_id])
        self._write_agent_config(agent)
        tid = executor.start_task(
            self.db_path,
            "用 MCP 读文件",
            agent_id="ag_cli_mcp",
            cli="claude",
            mode="只读",
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done", task)
        self.assertIn("文件系统 MCP", task["final_answer"])

        records = [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertTrue(records)
        record = records[-1]
        self.assertIn("--mcp-config", record["argv"])
        config_path = record["config_path"]
        self.assertTrue(config_path)
        self.assertFalse(Path(config_path).exists(), "任务跑完临时 MCP 配置应已删除")
        self.assertEqual(record["config"], {
            "mcpServers": {
                "srv_mcp_fs001": {
                    "command": "/usr/bin/fs-mcp",
                    "args": ["--root", "/tmp"],
                    "env": {"FS_TOKEN": "secret-123"},
                }
            }
        })
        allowed = record["argv"][record["argv"].index("--allowedTools") + 1]
        self.assertIn("mcp__srv_mcp_fs001", allowed)
        self.assertNotIn("--strict-mcp-config", record["argv"])

        conn = db.connect(self.db_path)
        try:
            steps = db.list_steps(conn, tid)
        finally:
            conn.close()
        tool_steps = [s for s in steps if s.get("tool", "").startswith("mcp__")]
        self.assertTrue(tool_steps)
        self.assertEqual(tool_steps[0]["action"], "文件系统/read_file")
        self.assertIn("文件系统/read_file", tool_steps[0]["detail"])

    def test_failed_task_also_cleans_up(self):
        agent = self._agent([self.stdio_id])
        self._write_agent_config(agent)
        tid = executor.start_task(
            self.db_path,
            "故意失败",
            agent_id="ag_cli_mcp",
            cli="claude",
            mode="完全放开",
        )
        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "failed", task)
        records = [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        config_path = records[-1]["config_path"]
        self.assertTrue(config_path)
        self.assertFalse(Path(config_path).exists())

    def test_mcp_safe_task_env_avoids_compress_shim_shell(self):
        shim = self.home / "shims"
        env = {"SHELL": str(shim / "bash"), "PATH": "/usr/bin"}
        with mock.patch.object(compress, "shim_dir", return_value=shim):
            out = executor._mcp_safe_task_env(dict(env))
        self.assertIn(out.get("npm_config_script_shell"), ("/bin/bash", "/bin/zsh", "/bin/sh"))
        # 本来就是真 shell 或用户自己配了 script shell 时不乱改
        with mock.patch.object(compress, "shim_dir", return_value=shim):
            unchanged = executor._mcp_safe_task_env({"SHELL": "/bin/zsh"})
            preset = executor._mcp_safe_task_env({
                "SHELL": str(shim / "bash"),
                "npm_config_script_shell": "/bin/custom",
            })
        self.assertNotIn("npm_config_script_shell", unchanged)
        self.assertEqual(preset.get("npm_config_script_shell"), "/bin/custom")

    def test_translate_tool_mcp_name_lookup_and_fallback(self):
        action, detail = executor.translate_tool(
            "mcp__srv_mcp_fs001__read_file",
            {"path": "/tmp/a.txt"},
            {"srv_mcp_fs001": "文件系统"},
        )
        self.assertEqual(action, "文件系统/read_file")
        self.assertIn("文件系统/read_file", detail)
        self.assertIn("/tmp/a.txt", detail)

        # 没传映射时按默认库（当前 AGENT_ROUTER_HOME 的 agent-router.db）查服务器名
        default_conn = db.connect()
        try:
            db.create_mcp_server(
                default_conn,
                "文件系统",
                transport="stdio",
                command="/usr/bin/fs-mcp",
                server_id="mcp_fs001",
            )
        finally:
            default_conn.close()
        action2, _ = executor.translate_tool(
            "mcp__srv_mcp_fs001__read_file", {"path": "/tmp/a.txt"}
        )
        self.assertEqual(action2, "文件系统/read_file")

        # 查不到服务器名时保持原样兜底
        action3, detail3 = executor.translate_tool(
            "mcp__srv_unknown__read_file", {"path": "/tmp/a.txt"}
        )
        self.assertEqual(action3, "调工具")
        self.assertIn("mcp__srv_unknown__read_file", detail3)


if __name__ == "__main__":
    unittest.main()
