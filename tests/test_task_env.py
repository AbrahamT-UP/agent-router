"""回归用例：向导把 Key 存在单独密钥文件时，任务环境变量也要带上（否则 claude 报 Not logged in）。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import executor  # noqa: E402
from agent_router import providers as provmod  # noqa: E402


class TaskEnvKeyFileTest(unittest.TestCase):
    CFG = {
        "provider": {
            "default": "deepseek",
            "providers": {
                "deepseek": {
                    "label": "DeepSeek",
                    "kind": "anthropic",
                    "base_url": "https://api.deepseek.com/anthropic",
                    "model": "deepseek-v4-flash",
                    "api_key": "",
                }
            },
        }
    }

    def test_key_from_separate_file_goes_into_env(self):
        with mock.patch.object(executor.cfgmod, "load_config", return_value=self.CFG), \
                mock.patch.object(provmod, "get_api_key", return_value="sk-test-123456"):
            env = executor._task_env()
        self.assertIsNotNone(env)
        self.assertEqual(env.get("ANTHROPIC_AUTH_TOKEN"), "sk-test-123456")
        self.assertEqual(env.get("ANTHROPIC_BASE_URL"), "https://api.deepseek.com/anthropic")
        self.assertEqual(env.get("ANTHROPIC_MODEL"), "deepseek-v4-flash")
        self.assertNotIn("ANTHROPIC_API_KEY", env)

    def test_inline_key_still_wins(self):
        cfg = {
            "provider": {
                "default": "deepseek",
                "providers": {
                    "deepseek": {
                        "kind": "anthropic",
                        "base_url": "https://api.deepseek.com/anthropic",
                        "model": "deepseek-v4-flash",
                        "api_key": "sk-inline-999",
                    }
                },
            }
        }
        with mock.patch.object(executor.cfgmod, "load_config", return_value=cfg), \
                mock.patch.object(provmod, "get_api_key", return_value="sk-other"):
            env = executor._task_env()
        self.assertEqual(env.get("ANTHROPIC_AUTH_TOKEN"), "sk-inline-999")

    def test_no_key_keeps_current_env(self):
        # 去掉外部环境可能带的 token，保证用例在任何机器上都能验证“没配 Key 不塞空 token”
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
            os.environ.pop("ANTHROPIC_API_KEY", None)
            with mock.patch.object(executor.cfgmod, "load_config", return_value=self.CFG), \
                    mock.patch.object(provmod, "get_api_key", return_value=""):
                env = executor._task_env()
        # 没配 Key 就沿用当前环境（官方登录态），不能塞空 token
        env = env or {}
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)


if __name__ == "__main__":
    unittest.main()
