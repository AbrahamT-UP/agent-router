"""T3 验收：跨平台起子进程（不经过 shell）、超时、终止、环境变量拼装。"""

from __future__ import annotations

import os
import gc
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import runner  # noqa: E402

FAKE = textwrap.dedent(
    """
    import sys, time
    mode = sys.argv[1] if len(sys.argv) > 1 else "ok"
    if mode == "ok":
        print("第一行")
        print("第二行")
        sys.exit(0)
    if mode == "fail":
        print("坏了")
        sys.exit(3)
    if mode == "sleep":
        print("开始睡", flush=True)
        time.sleep(30)
        print("睡醒")
    """
)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.fake = Path(self.tmp.name) / "fake_cli.py"
        self.fake.write_text(FAKE, encoding="utf-8")

    def tearDown(self):
        gc.collect()
        self.tmp.cleanup()

    def test_resolve_cli(self):
        self.assertIsNone(runner.resolve_cli("绝对不存在的命令_xyz"))
        self.assertEqual(runner.resolve_cli(str(self.fake)), str(self.fake))
        self.assertIsNotNone(runner.resolve_cli("python3"))

    def test_build_env_anthropic(self):
        env = runner.build_env(
            {"kind": "anthropic", "base_url": "https://api.deepseek.com/anthropic",
             "api_key": "k1", "model": "deepseek-v4-flash"},
            base_env={"PATH": "x", "ANTHROPIC_API_KEY": "旧的"},
        )
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://api.deepseek.com/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "k1")
        self.assertEqual(env["ANTHROPIC_MODEL"], "deepseek-v4-flash")
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["PATH"], "x")

    def test_build_env_openai_and_no_provider(self):
        env = runner.build_env({"kind": "openai", "base_url": "https://x/v1", "api_key": "k2", "model": "m"}, base_env={})
        self.assertEqual(env["OPENAI_BASE_URL"], "https://x/v1")
        self.assertEqual(env["OPENAI_API_KEY"], "k2")
        self.assertEqual(runner.build_env(None, base_env={"A": "1"}), {"A": "1"})
        with self.assertRaises(runner.RunnerError):
            runner.build_env({"kind": "乱的"}, base_env={})

    def test_build_claude_args(self):
        a = runner.build_claude_args("把按钮改红", unrestricted=False, continue_=True, stream=True)
        self.assertEqual(a[0], "-p")
        self.assertEqual(a[1], "把按钮改红")
        self.assertIn("--permission-mode", a)
        self.assertIn("acceptEdits", a)
        self.assertIn("--continue", a)
        self.assertEqual(a[-3:], ["--output-format", "stream-json", "--verbose"])
        b = runner.build_claude_args("x", unrestricted=True, stream=False)
        self.assertIn("--dangerously-skip-permissions", b)
        self.assertNotIn("--permission-mode", b)
        self.assertNotIn("stream-json", b)

    def test_run_success_and_callback(self):
        seen = []
        r = runner.run_process([sys.executable, str(self.fake), "ok"], on_line=seen.append)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.lines, ["第一行", "第二行"])
        self.assertEqual(seen, ["第一行", "第二行"])
        self.assertGreaterEqual(r.duration_ms, 0)

    def test_run_failure_exit_code(self):
        r = runner.run_process([sys.executable, str(self.fake), "fail"])
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.output, "坏了")

    def test_timeout_kills(self):
        t0 = time.monotonic()
        r = runner.run_process([sys.executable, str(self.fake), "sleep"], timeout=1.0)
        self.assertTrue(r.timed_out)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("开始睡", r.output)

    def test_missing_binary_raises(self):
        with self.assertRaises(runner.RunnerError):
            runner.run_process(["/绝对没有这个/命令"])

    def test_build_command_unknown_cli(self):
        with self.assertRaises(runner.RunnerError):
            runner.build_command("不存在的cli", "hi")

    def test_build_command_claude_missing(self):
        old = os.environ.get("PATH")
        os.environ["PATH"] = self.tmp.name  # 空目录，找不到 claude
        try:
            if runner.resolve_cli("claude"):
                self.skipTest("这台机器 PATH 里有 claude")
            with self.assertRaises(runner.RunnerError):
                runner.build_command("claude", "hi")
        finally:
            if old is not None:
                os.environ["PATH"] = old


if __name__ == "__main__":
    unittest.main()
