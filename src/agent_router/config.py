"""agent router 的配置读写。

配置文件是用户目录下的 config.json：
  Windows : %LOCALAPPDATA%\\agent-router\\config.json
  macOS   : ~/Library/Application Support/agent-router/config.json
  Linux   : ~/.config/agent-router/config.json
设置环境变量 AGENT_ROUTER_HOME 可以指到别的目录（测试和绿色版用）。
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

CONFIG_VERSION = 1

# 全部配置项的默认值。加新项就往这里加，旧的配置文件会自动补齐。
DEFAULTS: dict = {
    "version": CONFIG_VERSION,
    # 网页服务：只监听本机，别人碰不到
    "server": {"host": "127.0.0.1", "port": 8790},
    # 目录：工作目录是所有任务的默认落脚点
    "dirs": {
        "work_dir": str(Path.home() / "agent-router-work"),
        # T19a 文件浏览额外允许的目录列表（当前会话项目目录和主目录白名单之外）
        "allowed_dirs": [],
    },
    # T29 设置页里选的默认命令行 AI（claude / codex / opencode / qwen），留空表示没设
    "cli": "",
    # T30 多智能体列表；为空时 load_config 会按现有 cli/供应商自动补一条默认智能体
    "agents": [],
    # 模型供应商：默认用 DeepSeek，key 由首次向导填
    "provider": {
        "default": "deepseek",
        "providers": {
            "deepseek": {
                "label": "DeepSeek",
                "kind": "anthropic",  # 兼容 Anthropic 报文格式的地址
                "base_url": "https://api.deepseek.com/anthropic",
                "model": "deepseek-v4-flash",
                "api_key": "",
            }
        },
    },
    # 功能开关（做对应任务时用得上）
    "features": {
        "compress": True,      # J 省 token 引擎
        "style": "normal",     # T16 说话档位: normal / brief / terse / wenyan
        "code_map": True,      # K 代码地图
        "auto_model": False,   # 按任务自动挑模型
        # T19b 电脑操作安全阀：高危命令执行前先停「等待确认」（默认开启）
        "confirm_dangerous": True,
    },
    # T19b 语音输入离线转写工具路径（留空则用环境变量或 PATH 查找）
    "voice": {
        "whisper_path": "",
        "whisper_model": "",
    },
    # T19b 安卓模拟器 adb / emulator 路径（留空则用环境变量或 PATH 查找）
    "android": {
        "adb_path": "",
        "emulator_path": "",
    },
    # T15 省 token 引擎：总开关（默认开）与按任务关闭（tasks 里 task_id: false）
    "compress": {
        "enabled": True,
        "tasks": {},
    },
    "ui": {"language": "zh", "theme": "dark"},
    # 任务执行器：单个任务最长运行时间（秒），默认 30 分钟，超时整组终止
    "tasks": {
        "timeout_seconds": 1800,
        # T8：同时跑的任务数上限，超出的排队等空位
        "max_workers": 3,
    },
    # T11：Git 平台默认接口地址（自建实例可在具体远程仓库配置里改 base_url）
    "git": {
        "base_urls": {
            "github": "https://api.github.com",
            "gitee": "https://gitee.com/api/v5",
            "gitlab": "https://gitlab.com/api/v4",
        }
    },
    # 日志：数据目录 logs/ 下，按大小滚动（默认 5MB x 3 份）
    "log": {
        "max_bytes": 5 * 1024 * 1024,
        "backup_count": 3,
        "level": "INFO",
    },
    # T14a 手机接入：默认关闭，界面点「允许手机接入」才临时起手机入口
    "mobile": {
        "port": 8788,
    },
    # T14a 通知：机器人元数据放这里，webhook 地址（含密钥）单独存在数据目录的
    # notification_webhooks.json（0600），界面只显示「已配置 / 未配置」
    "notifications": {
        "targets": [],
        "stuck_seconds": 300,
    },
    # T20 首次向导：没走完时打开首页自动显示向导；走完点「开始用」置 true
    "wizard_done": False,
    "wizard": {
        "step": 1,          # 下一步要完成的步骤（1~4）
        "cli": "",          # 第 2 步选中的 CLI，留空表示稍后配置
        "cli_later": False,
        "provider": "deepseek",
    },
    # T20 升级检查：更新地址默认空，界面「关于」里可以填 latest.json 的地址
    "update": {
        "url": "",
    },
    # T27 格式转换：md→docx 可选的 Pandoc 参考模板（.docx），留空用 Pandoc 默认
    "convert": {
        "pandoc_reference_doc": "",
    },
}


class ConfigError(Exception):
    """配置读写出错时抛这个。"""


def app_dir() -> Path:
    """配置和数据的落脚目录。"""
    env = os.environ.get("AGENT_ROUTER_HOME", "").strip()
    if env:
        return Path(env).expanduser()
    if sys.platform.startswith("win"):
        # T20：打包成 exe 后写 LocalAppData，不需要管理员权限，也不写 exe 同目录
        base = (
            os.environ.get("LOCALAPPDATA")
            or os.environ.get("APPDATA")
            or str(Path.home() / "AppData" / "Local")
        )
        return Path(base) / "agent-router"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "agent-router"
    return Path.home() / ".config" / "agent-router"


def config_path() -> Path:
    return app_dir() / "config.json"


def _deep_merge(defaults: dict, overrides: dict) -> dict:
    """把用户配的东西盖到默认值上，缺的键用默认值补齐。"""
    out = copy.deepcopy(defaults)
    for key, val in (overrides or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def load_config(path: Path | None = None) -> dict:
    """读配置；没有文件就用默认值新建一份。"""
    p = Path(path) if path else config_path()
    if not p.exists():
        cfg = _deep_merge(DEFAULTS, {})
        _migrate_agents(cfg)
        save_config(cfg, p)
        return cfg
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"配置文件读不了：{p}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"配置文件格式不对（应该是 JSON 对象）：{p}")
    cfg = _deep_merge(DEFAULTS, raw)
    changed = _migrate_agents(cfg)
    if raw.get("version") != CONFIG_VERSION:
        cfg["version"] = CONFIG_VERSION
        changed = True
    if changed:
        save_config(cfg, p)
    return cfg


def _migrate_agents(cfg: dict) -> bool:
    """T30：老配置没有 agents 或为空时按现有 cli/供应商补一条默认智能体。"""
    try:
        from . import agents as agents_mod

        return agents_mod.migrate_agents(cfg)
    except Exception:
        # 配置读取不能因为智能体迁移失败而整体挂掉
        return False


def save_config(cfg: dict, path: Path | None = None) -> None:
    p = Path(path) if path else config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def get_value(cfg: dict, dotted: str):
    """按 a.b.c 取一项，没有就报错。"""
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ConfigError(f"没有这项配置：{dotted}")
        cur = cur[part]
    return cur


def _parse_value(text: str):
    """把命令行里写的值转成 JSON 类型，转不了就当字符串。"""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def set_value(cfg: dict, dotted: str, text: str) -> dict:
    """改一项配置，返回改后的整份。"""
    parts = dotted.split(".")
    if not parts or any(not x for x in parts):
        raise ConfigError(f"配置项名字不对：{dotted}")
    cur = cfg
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            raise ConfigError(f"没有这项配置：{dotted}")
        cur = cur[part]
    if parts[-1] not in cur:
        raise ConfigError(f"没有这项配置：{dotted}")
    cur[parts[-1]] = _parse_value(text)
    return cfg
