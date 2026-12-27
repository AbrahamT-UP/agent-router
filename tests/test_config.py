"""T1 验收：配置文件读写、默认值补齐、改一项就生效。"""

from __future__ import annotations

import json
import gc
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ["AGENT_ROUTER_HOME"] = self.tmp.name

    def tearDown(self):
        os.environ.pop("AGENT_ROUTER_HOME", None)
        gc.collect()
        self.tmp.cleanup()

    def test_first_load_creates_config_with_defaults(self):
        p = cfgmod.config_path()
        self.assertFalse(p.exists())
        cfg = cfgmod.load_config()
        self.assertTrue(p.exists())
        self.assertEqual(cfg["server"]["port"], 8790)
        self.assertEqual(cfg["provider"]["default"], "deepseek")
        self.assertEqual(cfg["features"]["style"], "normal")
        # 新建的文件内容跟返回的一致
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), cfg)

    def test_set_value_survives_reload(self):
        cfg = cfgmod.load_config()
        cfgmod.set_value(cfg, "server.port", "9000")
        cfgmod.save_config(cfg)
        again = cfgmod.load_config()
        self.assertEqual(again["server"]["port"], 9000)

    def test_old_config_gets_missing_keys_filled(self):
        p = cfgmod.config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"server": {"port": 8123}}), encoding="utf-8")
        cfg = cfgmod.load_config()
        self.assertEqual(cfg["server"]["port"], 8123)
        self.assertEqual(cfg["server"]["host"], "127.0.0.1")  # 补上的默认值
        self.assertIn("compress", cfg["features"])

    def test_unknown_key_reports_error(self):
        cfg = cfgmod.load_config()
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.get_value(cfg, "server.nope")
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.set_value(cfg, "server.nope", "1")

    def test_bad_json_reports_error(self):
        p = cfgmod.config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.load_config()

    def test_cli_roundtrip(self):
        from agent_router.__main__ import main

        self.assertEqual(main(["config", "set", "server.port", "9001"]), 0)
        cfg = cfgmod.load_config()
        self.assertEqual(cfg["server"]["port"], 9001)


if __name__ == "__main__":
    unittest.main()
