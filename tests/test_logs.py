"""T4 验收：日志写到数据目录 logs/，中文不乱码，按大小滚动（5MB x 3 默认）。"""

from __future__ import annotations

import logging
import gc
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import logs  # noqa: E402


class LogsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        logs.shutdown_logging()

    def tearDown(self):
        logs.shutdown_logging()
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    def test_default_dir_is_data_dir_logs(self):
        os.environ["AGENT_ROUTER_HOME"] = str(self.root / "data")
        self.assertEqual(logs.default_log_dir(), self.root / "data" / "logs")
        self.assertEqual(logs.DEFAULT_MAX_BYTES, 5 * 1024 * 1024)
        self.assertEqual(logs.DEFAULT_BACKUP_COUNT, 3)

    def test_writes_chinese_log_to_file(self):
        log_path = logs.configure_logging(self.root / "logs", force=True)
        self.assertEqual(log_path, self.root / "logs" / "agent-router.log")
        self.assertTrue(log_path.exists())
        logger = logging.getLogger(logs.LOGGER_NAME)
        logger.info("启动成功，端口 %s", 8790)
        logger.warning("配置的端口已被占用")
        for h in logger.handlers:
            h.flush()
        text = log_path.read_text(encoding="utf-8")
        self.assertIn("启动成功，端口 8790", text)
        self.assertIn("配置的端口已被占用", text)
        self.assertIn("[信息]", text)
        self.assertIn("[警告]", text)

    def test_rotates_by_size_and_keeps_backup_count(self):
        log_path = logs.configure_logging(
            self.root / "logs",
            max_bytes=300,
            backup_count=2,
            force=True,
        )
        logger = logging.getLogger(logs.LOGGER_NAME)
        for i in range(40):
            logger.info("第 %02d 条中文日志，用来把日志文件撑大到需要滚动", i)
        for h in logger.handlers:
            h.flush()

        base = log_path.parent
        names = sorted(p.name for p in base.iterdir())
        self.assertIn("agent-router.log", names)
        self.assertIn("agent-router.log.1", names)
        self.assertIn("agent-router.log.2", names)
        self.assertNotIn("agent-router.log.3", names)
        # 当前文件不会无限增长
        self.assertLessEqual(log_path.stat().st_size, 300)
        # 最新的日志在当前文件里
        self.assertIn("第 39 条", log_path.read_text(encoding="utf-8"))

    def test_reconfigure_with_force_switches_directory(self):
        first = logs.configure_logging(self.root / "a", force=True)
        second = logs.configure_logging(self.root / "b", force=True)
        self.assertNotEqual(first, second)
        logger = logging.getLogger(logs.LOGGER_NAME)
        file_handlers = [h for h in logger.handlers if getattr(h, "baseFilename", None)]
        self.assertEqual(len(file_handlers), 1)
        self.assertEqual(Path(file_handlers[0].baseFilename), second)
        logger.info("切换目录后的中文日志")
        for h in logger.handlers:
            h.flush()
        self.assertIn("切换目录后的中文日志", second.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
