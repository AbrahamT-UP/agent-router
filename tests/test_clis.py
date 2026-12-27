"""T12 验收：CLI 注册表、Node/CLI 检测、版本解析、安装命令拼装（假可执行文件，不真装）。"""

from __future__ import annotations

import contextlib
import gc
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import __main__ as cli_main  # noqa: E402
from agent_router import clis, logs  # noqa: E402


class ClisTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self._old_path = os.environ.get("PATH")
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ["PATH"] = str(self.bin)
        logs.shutdown_logging()

    def tearDown(self):
        logs.shutdown_logging()
        if self._old_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = self._old_path
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def use_bin_only(self):
        """PATH 只留临时 bin 目录，避免碰到本机真实安装的工具。"""
        os.environ["PATH"] = str(self.bin)

    def make_fake(self, name: str, output: str = "", record: Path | None = None, exit_code: int = 0) -> Path:
        """在临时 bin 目录造一个假可执行文件（Windows 用 .cmd，其他用 sh 脚本）。"""
        if os.name == "nt":
            p = self.bin / f"{name}.cmd"
            lines = ["@echo off"]
            if record is not None:
                lines.append('echo %*>"' + str(record) + '"')
            if output:
                lines.append(f"echo {output}")
            lines.append(f"exit /b {int(exit_code)}")
            p.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
            return p
        p = self.bin / name
        lines = ["#!/bin/sh"]
        if record is not None:
            lines.append(f"printf '%s\\n' \"$@\" > {shlex.quote(str(record))}")
        if output:
            lines.append(f"printf '%s\\n' {shlex.quote(output)}")
        lines.append(f"exit {int(exit_code)}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        p.chmod(0o755)
        return p

    def recorded_args(self, record: Path) -> list[str]:
        self.assertTrue(record.exists(), f"假命令没被调用，没有生成 {record}")
        return record.read_text(encoding="utf-8", errors="replace").split()

    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main.main(argv)
        return code, out.getvalue(), err.getvalue()


class RegistryTest(ClisTestBase):
    def test_builtin_registry_has_required_clis_and_fields(self):
        reg = clis.default_registry()
        for required in ("claude", "qwen", "opencode", "codex"):
            self.assertIn(required, reg)
        for cid, expected_exe in (
            ("claude", "claude"),
            ("qwen", "qwen"),
            ("opencode", "opencode"),
            ("codex", "codex"),
        ):
            spec = reg[cid]
            self.assertEqual(spec.id, cid)
            self.assertIn("name", clis.EDITABLE_FIELDS)
            self.assertTrue(spec.name)
            self.assertEqual(spec.executable, expected_exe)
            self.assertEqual(spec.version_args, ["--version"])
            self.assertEqual(spec.install_type, "npm")
            self.assertTrue(spec.install_source)
            self.assertIn("windows", spec.platforms)
            self.assertIn("macos", spec.platforms)
            self.assertTrue(spec.description)
            self.assertIsInstance(spec.verified, bool)
            if not spec.verified:
                # 没核实的装法必须写清楚原因
                self.assertTrue(spec.notes)

    def test_verified_npm_packages(self):
        reg = clis.default_registry()
        expected = {
            "claude": "@anthropic-ai/claude-code",
            "qwen": "@qwen-code/qwen-code",
            "opencode": "opencode-ai",
            "codex": "@openai/codex",
        }
        for cid, package in expected.items():
            self.assertEqual(reg[cid].install_source, package)
            self.assertTrue(reg[cid].verified)
            self.assertIn("已核实", reg[cid].notes)

    def test_fields_can_be_updated(self):
        reg = clis.default_registry()
        spec = clis.update_cli(
            "claude",
            registry=reg,
            name="Claude 新版",
            executable="claude2",
            version_args=["-V"],
            install_source="@someone/claude",
            verified=False,
            notes="没核实",
        )
        self.assertEqual(spec.name, "Claude 新版")
        self.assertEqual(spec.executable, "claude2")
        self.assertEqual(spec.version_args, ["-V"])
        self.assertEqual(spec.install_source, "@someone/claude")
        self.assertFalse(spec.verified)
        # 改的是这份注册表，不动内置模板
        fresh = clis.default_registry()
        self.assertEqual(fresh["claude"].name, "Claude Code")
        self.assertEqual(fresh["claude"].install_source, "@anthropic-ai/claude-code")
        self.assertIn("未核实", clis.install_method_text(spec))

    def test_update_rejects_unknown_field_or_cli(self):
        reg = clis.default_registry()
        with self.assertRaises(clis.CliError):
            clis.update_cli("claude", registry=reg, 不存在的字段="x")
        with self.assertRaises(clis.CliError):
            clis.update_cli("不存在", registry=reg, name="x")
        with self.assertRaises(clis.CliError):
            clis.update_cli("claude", registry=reg, install_type="乱写")

    def test_overrides_file_and_save(self):
        path = self.root / "clis.json"
        p = clis.save_overrides(
            {
                "claude": {
                    "name": "改过的 Claude",
                    "install_source": "@custom/claude",
                    "verified": False,
                    "version_args": ["-v"],
                }
            },
            path,
        )
        self.assertEqual(p, path)
        reg = clis.load_registry(path)
        self.assertEqual(reg["claude"].name, "改过的 Claude")
        self.assertEqual(reg["claude"].install_source, "@custom/claude")
        self.assertFalse(reg["claude"].verified)
        self.assertEqual(reg["claude"].version_args, ["-v"])
        # 没覆盖的保持内置值
        self.assertEqual(reg["codex"].install_source, "@openai/codex")

    def test_bad_overrides_file_raises(self):
        path = self.root / "clis.json"
        path.write_text("{坏的 json", encoding="utf-8")
        with self.assertRaises(clis.CliError):
            clis.load_registry(path)

    def test_parse_version(self):
        self.assertEqual(clis.parse_version("1.2.3"), "1.2.3")
        self.assertEqual(clis.parse_version("v20.11.1\n"), "20.11.1")
        self.assertEqual(clis.parse_version("Claude Code 2.1.358"), "2.1.358")
        self.assertEqual(clis.parse_version("opencode 0.5.0-beta"), "0.5.0")
        self.assertIsNone(clis.parse_version("没有版本号"))
        self.assertIsNone(clis.parse_version(""))


class DetectionTest(ClisTestBase):
    def test_missing_node_gives_chinese_hint(self):
        self.use_bin_only()
        node = clis.detect_node()
        self.assertFalse(node.found)
        self.assertIn("Node.js", node.message)
        self.assertIn("安装", node.message)
        self.assertIn("cli install node", node.message)

    def test_detect_node_version(self):
        self.make_fake("node", output="v20.11.1")
        self.use_bin_only()
        node = clis.detect_node()
        self.assertTrue(node.found)
        self.assertEqual(node.version, "20.11.1")
        self.assertIsNotNone(node.path)
        self.assertTrue(Path(node.path).name.lower().startswith("node"))

    def test_detect_cli_found_and_missing(self):
        self.make_fake("claude", output="Claude Code 2.1.358")
        self.use_bin_only()
        found = clis.detect_cli("claude")
        self.assertTrue(found.found)
        self.assertEqual(found.version, "2.1.358")
        self.assertTrue(found.path)
        self.assertFalse(clis.detect_cli("qwen").found)
        missing = clis.detect_cli("qwen")
        self.assertIsNone(missing.version)
        self.assertIn("npm install -g @qwen-code/qwen-code", missing.install_hint)

    def test_detect_cli_does_not_install_anything(self):
        record = self.root / "npm_called.txt"
        self.make_fake("npm", output="fake npm ok", record=record)
        self.use_bin_only()
        status = clis.detect_cli("claude")
        self.assertFalse(status.found)
        self.assertFalse(record.exists())
        report = clis.detect_all()
        self.assertFalse(report.node.found)
        self.assertTrue(report.hints)
        self.assertIn("Node.js", report.hints[0])
        self.assertFalse(record.exists())

    def test_detect_all_ok(self):
        self.make_fake("node", output="v20.11.1")
        self.make_fake("claude", output="Claude Code 2.1.358")
        self.use_bin_only()
        report = clis.detect_all()
        self.assertTrue(report.node.found)
        self.assertTrue(report.all_ready())
        by_id = {c.id: c for c in report.clis}
        self.assertTrue(by_id["claude"].found)
        self.assertFalse(by_id["codex"].found)
        self.assertEqual(report.hints, [])

    def test_old_node_gets_upgrade_hint(self):
        self.make_fake("node", output="v16.20.0")
        self.use_bin_only()
        report = clis.detect_all()
        self.assertTrue(report.node.found)
        self.assertTrue(any("偏低" in h for h in report.hints))


class InstallTest(ClisTestBase):
    def test_install_cli_runs_npm_with_full_path_and_logs(self):
        record = self.root / "npm_args.txt"
        npm = self.make_fake("npm", output="fake npm ok", record=record)
        self.use_bin_only()
        result = clis.install_cli("claude", clis.default_registry())
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.returncode, 0)
        # 用 shutil.which 拿到的完整路径，argv 列表不走 shell
        self.assertEqual(os.path.realpath(result.command[0]), os.path.realpath(npm))
        self.assertEqual(result.command[1:], ["install", "-g", "@anthropic-ai/claude-code"])
        self.assertEqual(
            self.recorded_args(record), ["install", "-g", "@anthropic-ai/claude-code"]
        )
        self.assertTrue(result.log_path)
        log_text = Path(result.log_path).read_text(encoding="utf-8")
        self.assertIn("开始安装", log_text)
        self.assertIn("@anthropic-ai/claude-code", log_text)
        self.assertIn("fake npm ok", log_text)

    def test_install_cli_missing_npm_hints_node(self):
        self.use_bin_only()
        result = clis.install_cli("qwen", clis.default_registry())
        self.assertFalse(result.ok)
        self.assertEqual(result.command, [])
        self.assertIn("npm", result.message)
        self.assertIn("Node.js", result.message)

    def test_install_cli_failure_exit_code(self):
        self.make_fake("npm", output="npm failed", exit_code=7)
        self.use_bin_only()
        result = clis.install_cli("codex", clis.default_registry())
        self.assertFalse(result.ok)
        self.assertEqual(result.returncode, 7)
        self.assertIn("退出码 7", result.message)
        log_text = Path(result.log_path).read_text(encoding="utf-8")
        self.assertIn("npm failed", log_text)

    def test_install_cli_manual_entry_not_run(self):
        reg = clis.default_registry()
        clis.update_cli(
            "opencode",
            registry=reg,
            install_type="manual",
            install_source="去官网下载",
            verified=False,
        )
        result = clis.install_cli("opencode", reg)
        self.assertFalse(result.ok)
        self.assertIn("手动", result.message)
        self.assertEqual(result.command, [])

    def test_install_cli_unknown_raises(self):
        with self.assertRaises(clis.CliError):
            clis.install_cli("不存在", clis.default_registry())

    def test_install_node_windows_uses_winget(self):
        record = self.root / "winget_args.txt"
        winget = self.make_fake("winget", output="fake winget ok", record=record)
        self.use_bin_only()
        result = clis.install_node(platform_name="windows")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(os.path.realpath(result.command[0]), os.path.realpath(winget))
        self.assertEqual(
            result.command[1:],
            [
                "install",
                "--id",
                "OpenJS.NodeJS.LTS",
                "-e",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ],
        )
        self.assertEqual(
            self.recorded_args(record),
            [
                "install",
                "--id",
                "OpenJS.NodeJS.LTS",
                "-e",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ],
        )

    def test_install_node_windows_without_winget(self):
        self.use_bin_only()
        result = clis.install_node(platform_name="windows")
        self.assertFalse(result.ok)
        self.assertIn("winget", result.message)
        self.assertIn("nodejs.org", result.message)

    def test_install_node_macos_uses_brew(self):
        record = self.root / "brew_args.txt"
        brew = self.make_fake("brew", output="fake brew ok", record=record)
        self.use_bin_only()
        result = clis.install_node(platform_name="macos")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(os.path.realpath(result.command[0]), os.path.realpath(brew))
        self.assertEqual(result.command[1:], ["install", "node"])
        self.assertEqual(self.recorded_args(record), ["install", "node"])

    def test_install_node_macos_without_brew(self):
        self.use_bin_only()
        result = clis.install_node(platform_name="macos")
        self.assertFalse(result.ok)
        self.assertIn("Homebrew", result.message)

    def test_install_node_linux_gives_manual_hint(self):
        record = self.root / "brew_args.txt"
        self.make_fake("brew", output="should not run", record=record)
        self.use_bin_only()
        result = clis.install_node(platform_name="linux")
        self.assertFalse(result.ok)
        self.assertIn("Node.js", result.message)
        self.assertIn("apt", result.message)
        self.assertFalse(record.exists())

    def test_install_target_resolves_node_and_cli(self):
        record = self.root / "npm_args.txt"
        self.make_fake("npm", output="ok", record=record)
        self.use_bin_only()
        result = clis.install_target("Claude")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.command[-1], "@anthropic-ai/claude-code")
        with self.assertRaises(clis.CliError):
            clis.install_target("乱写的目标")


class CliCommandTest(ClisTestBase):
    def test_list_table(self):
        self.make_fake("node", output="v20.11.1")
        self.make_fake("claude", output="Claude Code 2.1.358")
        self.use_bin_only()
        code, out, _err = self.run_main(["cli", "list"])
        self.assertEqual(code, 0)
        for header in ("名字", "有没有", "版本", "装法"):
            self.assertIn(header, out)
        self.assertIn("Claude Code", out)
        self.assertIn("2.1.358", out)
        self.assertIn("npm install -g @anthropic-ai/claude-code", out)
        self.assertIn("没有", out)
        self.assertIn("Node.js", out)

    def test_check_command(self):
        self.make_fake("node", output="v20.11.1")
        self.use_bin_only()
        code, out, _err = self.run_main(["cli", "check"])
        self.assertEqual(code, 0)
        self.assertIn("Node.js：有，版本 20.11.1", out)
        self.assertIn("Claude Code（claude）：没有", out)
        self.assertIn("不会自动安装", out)

    def test_check_without_node_shows_hint(self):
        self.use_bin_only()
        code, out, _err = self.run_main(["cli", "check"])
        self.assertEqual(code, 0)
        self.assertIn("Node.js：没有", out)
        self.assertIn("没有检测到 Node.js", out)

    def test_install_command_with_fake_npm(self):
        record = self.root / "npm_args.txt"
        self.make_fake("npm", output="fake npm ok", record=record)
        self.use_bin_only()
        code, out, _err = self.run_main(["cli", "install", "claude"])
        self.assertEqual(code, 0, out)
        self.assertIn("执行：", out)
        self.assertIn("安装完成", out)
        self.assertIn("日志：", out)
        self.assertEqual(
            self.recorded_args(record), ["install", "-g", "@anthropic-ai/claude-code"]
        )

    def test_install_command_missing_target_and_unknown(self):
        self.use_bin_only()
        code, _out, err = self.run_main(["cli", "install"])
        self.assertEqual(code, 2)
        self.assertIn("用法", err)
        code, _out, err = self.run_main(["cli", "install", "不存在"])
        self.assertEqual(code, 2)
        self.assertIn("不认识", err)


if __name__ == "__main__":
    unittest.main()
