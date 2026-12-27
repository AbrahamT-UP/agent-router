"""T4 验收：单实例锁、端口自动后移、运行时状态、退出清理、守护生命周期。"""

from __future__ import annotations

import io
import gc
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod  # noqa: E402
from agent_router import lifecycle, logs, procs, runner  # noqa: E402


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(self.root / "home")
        # 确保上一个测试没留下登记进程/日志处理器
        procs.terminate_all(timeout=1.0)
        logs.shutdown_logging()

    def tearDown(self):
        procs.terminate_all(timeout=1.0)
        logs.shutdown_logging()
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    # ---- 1) 单实例 ----

    def test_single_instance_lock_blocks_second_acquire(self):
        lock_file = self.root / "runtime" / "agent-router.lock"
        first = lifecycle.SingleInstanceLock(lock_file)
        self.assertTrue(first.acquire())
        self.assertEqual(first.read_owner().get("pid"), os.getpid())

        second = lifecycle.SingleInstanceLock(lock_file)
        self.assertFalse(second.acquire())
        self.assertEqual(second.read_owner().get("pid"), os.getpid())

        first.release()
        third = lifecycle.SingleInstanceLock(lock_file)
        self.assertTrue(third.acquire())
        third.release()
        self.assertTrue(lock_file.exists())

    def test_single_instance_lock_cross_process(self):
        lock_file = self.root / "agent-router.lock"
        ready = self.root / "ready.txt"
        src = str(Path(__file__).resolve().parents[1] / "src")
        script = textwrap.dedent(
            """
            import sys, time
            sys.path.insert(0, sys.argv[1])
            from agent_router.lifecycle import SingleInstanceLock
            lock = SingleInstanceLock(sys.argv[2])
            ok = lock.acquire()
            open(sys.argv[3], "w", encoding="utf-8").write("1" if ok else "0")
            if ok:
                time.sleep(30)
            """
        )
        child = subprocess.Popen(
            [sys.executable, "-c", script, src, str(lock_file), str(ready)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            self.assertTrue(_wait_until(ready.exists), "子进程没能拿到锁")
            self.assertEqual(ready.read_text(encoding="utf-8"), "1")
            other = lifecycle.SingleInstanceLock(lock_file)
            self.assertFalse(other.acquire())
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        # 子进程退出后系统自动释放锁，不需要手动删锁文件
        reacquired = lifecycle.SingleInstanceLock(lock_file)
        self.assertTrue(_wait_until(reacquired.acquire, timeout=5))
        reacquired.release()

    def test_daemon_second_instance_raises(self):
        cfg = cfgmod.load_config()
        cfg["server"]["port"] = self._free_port()
        first = lifecycle.DaemonRuntime(cfg, install_signals=False)
        first.start()
        try:
            second = lifecycle.DaemonRuntime(cfg, install_signals=False)
            with self.assertRaises(lifecycle.AlreadyRunningError):
                second.start()
            # 重复启动不能把第一个实例的状态删掉
            self.assertIsNotNone(lifecycle.read_state())
            self.assertEqual(lifecycle.read_state()["pid"], os.getpid())
        finally:
            first.cleanup()
        self.assertIsNone(lifecycle.read_state())

    # ---- 2) 端口自动后移 + 状态/日志 ----

    def _free_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _occupy_low_port(self):
        """占一个固定范围的端口（20000 起）；Windows 动态端口段常被系统保留、绑不上，不能拿 0 号端口凑合。"""
        for candidate in range(20000, 24000):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", candidate))
                s.listen(1)
                return s, candidate
            except OSError:
                s.close()
        self.skipTest("本机找不到可用的低位端口")

    def test_find_available_port_skips_occupied(self):
        srv, occupied = self._occupy_low_port()
        try:
            port = lifecycle.find_available_port("127.0.0.1", occupied, max_tries=100)
            self.assertNotEqual(port, occupied)
            self.assertGreater(port, occupied)
            # 返回的端口确实能绑定
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", port))
            with self.assertRaises(lifecycle.PortError):
                lifecycle.find_available_port("127.0.0.1", occupied, max_tries=1)
        finally:
            srv.close()
        with self.assertRaises(lifecycle.PortError):
            lifecycle.find_available_port("127.0.0.1", 70000)

    def test_runtime_auto_port_logs_and_writes_state(self):
        srv, occupied = self._occupy_low_port()
        try:
            cfg = cfgmod.load_config()
            cfg["server"]["host"] = "127.0.0.1"
            cfg["server"]["port"] = occupied
            runtime = lifecycle.DaemonRuntime(cfg, install_signals=False)
            port = runtime.start()
            self.assertNotEqual(port, occupied)
            self.assertGreater(port, occupied)

            state = lifecycle.read_state()
            self.assertIsNotNone(state)
            self.assertEqual(state["port"], port)
            self.assertEqual(state["configured_port"], occupied)
            self.assertEqual(state["pid"], os.getpid())
            self.assertEqual(state["log_dir"], str(logs.default_log_dir()))
            self.assertTrue(Path(state["log_file"]).exists())
            self.assertEqual(Path(state["log_file"]).parent.name, "logs")

            log_text = Path(state["log_file"]).read_text(encoding="utf-8")
            self.assertIn("已被占用", log_text)
            self.assertIn(f"自动改用可用端口 {port}", log_text)
            self.assertIn("运行时状态已写入", log_text)

            runtime.cleanup()
            self.assertIsNone(lifecycle.read_state())
            # 清理也算正常退出，日志里应有记录
            log_text = Path(state["log_file"]).read_text(encoding="utf-8")
            self.assertIn("没有需要清理的子进程", log_text)
            self.assertIn("单实例锁已释放", log_text)
        finally:
            srv.close()

    def test_runtime_uses_configured_port_when_free(self):
        free = self._free_port()
        cfg = cfgmod.load_config()
        cfg["server"]["host"] = "127.0.0.1"
        cfg["server"]["port"] = free
        runtime = lifecycle.DaemonRuntime(cfg, install_signals=False)
        port = runtime.start()
        try:
            self.assertEqual(port, free)
            self.assertEqual(lifecycle.read_state()["port"], free)
            log_text = Path(lifecycle.read_state()["log_file"]).read_text(encoding="utf-8")
            self.assertIn(f"使用配置的端口 {free}", log_text)
        finally:
            runtime.cleanup()

    # ---- 3) 进程登记与退出清理 ----

    def test_procs_registry_and_terminate_all(self):
        child = runner.spawn_process(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            self.assertIn(child.pid, procs.list_pids())
            self.assertGreaterEqual(procs.count(), 1)
            stopped = procs.terminate_all(timeout=2.0)
            self.assertGreaterEqual(stopped, 1)
            self.assertEqual(procs.count(), 0)
            self.assertIsNotNone(child.poll())
            self.assertFalse(lifecycle.process_alive(child.pid))
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            procs.unregister(child)

    def test_run_process_unregisters_after_finish(self):
        before = procs.count()
        r = runner.run_process([sys.executable, "-c", "print('完成')"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(procs.count(), before)

    def test_stop_running_stale_state(self):
        self.assertEqual(lifecycle.stop_running()["reason"], "not_running")
        lifecycle.write_state({"pid": 99999999, "port": 1234})
        res = lifecycle.stop_running()
        self.assertFalse(res["stopped"])
        self.assertEqual(res["reason"], "stale")
        self.assertIsNone(lifecycle.read_state())

    @unittest.skipIf(os.name == "nt", "POSIX 信号测试，Windows 分支另有实现")
    def test_signal_cleanup_kills_children_no_orphan(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        helper = self.root / "daemon_helper.py"
        helper.write_text(
            textwrap.dedent(
                """
                import subprocess, sys
                from pathlib import Path
                sys.path.insert(0, sys.argv[1])
                from agent_router import runner
                from agent_router.lifecycle import DaemonRuntime

                runtime = DaemonRuntime(install_signals=True)
                runtime.start()
                child = runner.spawn_process(
                    [sys.executable, "-c", "import time; time.sleep(60)"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                Path(sys.argv[2]).write_text(str(child.pid), encoding="utf-8")
                try:
                    runtime.wait()
                finally:
                    runtime.cleanup()
                """
            ),
            encoding="utf-8",
        )
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig.name):
                pid_file = self.root / f"child-{sig.name}.pid"
                env = dict(os.environ)
                env["AGENT_ROUTER_HOME"] = str(self.root / f"home-{sig.name}")
                daemon = subprocess.Popen(
                    [sys.executable, str(helper), src, str(pid_file)],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                child_pid = None
                try:
                    self.assertTrue(_wait_until(pid_file.exists), "守护进程没起来")
                    child_pid = int(pid_file.read_text(encoding="utf-8"))
                    self.assertTrue(lifecycle.process_alive(child_pid))

                    os.kill(daemon.pid, sig)
                    out, err = daemon.communicate(timeout=10)
                    self.assertEqual(daemon.returncode, 0, f"stderr: {err}")
                    self.assertTrue(
                        _wait_until(lambda: not lifecycle.process_alive(child_pid)),
                        "退出后子进程还活着（留了孤儿）",
                    )
                    log_file = Path(env["AGENT_ROUTER_HOME"]) / "logs" / "agent-router.log"
                    text = log_file.read_text(encoding="utf-8")
                    self.assertIn(f"收到退出信号 {sig.name}", text)
                    self.assertIn("已终止 1 个子进程", text)
                    self.assertIn("单实例锁已释放", text)
                    state_file = Path(env["AGENT_ROUTER_HOME"]) / "runtime" / "state.json"
                    self.assertFalse(state_file.exists())
                finally:
                    if daemon.poll() is None:
                        daemon.kill()
                        daemon.wait(timeout=5)
                    if child_pid and lifecycle.process_alive(child_pid):
                        try:
                            os.kill(child_pid, signal.SIGKILL)
                        except OSError:
                            pass

    # ---- CLI 起停命令 ----

    def test_cli_start_when_already_running(self):
        from agent_router.__main__ import main

        cfgmod.load_config()  # 确保目录存在
        lock = lifecycle.SingleInstanceLock()
        self.assertTrue(lock.acquire())
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["start"])
            self.assertEqual(rc, 0)
            self.assertIn("已经在运行", buf.getvalue())
            self.assertIsNone(lifecycle.read_state())
        finally:
            lock.release()

    def test_cli_status_and_stop(self):
        from agent_router.__main__ import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status"])
        self.assertEqual(rc, 1)
        self.assertIn("没有在运行", buf.getvalue())

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["stop"])
        self.assertEqual(rc, 0)
        self.assertIn("没有在运行", buf.getvalue())

        lifecycle.write_state({"pid": os.getpid(), "port": 8791, "configured_port": 8790})
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status"])
        self.assertEqual(rc, 0)
        self.assertIn("正在运行", buf.getvalue())
        self.assertIn("8791", buf.getvalue())

        lifecycle.write_state({"pid": -1, "port": 8791})
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["stop"])
        self.assertEqual(rc, 0)
        self.assertIn("过期状态文件", buf.getvalue())
        self.assertIsNone(lifecycle.read_state())


if __name__ == "__main__":
    unittest.main()
