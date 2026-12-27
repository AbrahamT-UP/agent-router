"""T19b 电脑操作安全阀：高危命令识别与确认开关。

- 高危命令写法清单放在 DANGEROUS_COMMAND_PATTERNS 常量里，方便测试和界面展示。
- find_dangerous_commands(text) 返回命中的每一行（中文标签 + 完整命令行）。
- 高危确认默认开启（配置 features.confirm_dangerous，默认 True）；关掉后照旧直接跑。
- 只用标准库；文案全是中文。
"""

from __future__ import annotations

import re
from typing import Any

from . import config as cfgmod

# 高危命令清单：key 稳定、label 中文、pattern 正则（匹配单行命令文本）
DANGEROUS_COMMAND_PATTERNS: tuple[dict[str, str], ...] = (
    {
        "key": "rm_rf",
        "label": "递归强制删除（rm -rf）",
        "pattern": (
            r"(?:^|[\s;&|(`])rm\s+[^\n;&|]*"
            r"(?:-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r"
            r"|--recursive[^\n;&|]*--force|-r\s+[^\n;&|]*-f|-f\s+[^\n;&|]*-r)"
        ),
    },
    {
        "key": "del_force",
        "label": "强制递归删除目录（del /f /s /q）",
        "pattern": (
            r"(?:^|[\s;&|(`])del\s+"
            r"(?=[^\n;&|]*/s(?:\s|$))"
            r"(?=[^\n;&|]*/q(?:\s|$))"
            r"(?=[^\n;&|]*/f(?:\s|$))"
            r"[^\n;&|]+"
        ),
    },
    {
        "key": "rd_force",
        "label": "强制递归删除目录（rd /s /q）",
        "pattern": (
            r"(?:^|[\s;&|(`])(?:rd|rmdir)\s+"
            r"(?=[^\n;&|]*/s(?:\s|$))"
            r"(?=[^\n;&|]*/q(?:\s|$))"
            r"[^\n;&|]+"
        ),
    },
    {
        "key": "format",
        "label": "格式化磁盘（format）",
        "pattern": r"(?:^|[\s;&|(`])format(?:\.com)?\s+(?:[a-zA-Z]:|\\\\|/|\\)",
    },
    {
        "key": "mkfs",
        "label": "格式化文件系统（mkfs）",
        "pattern": r"(?:^|[\s;&|(`])mkfs(?:\.[a-zA-Z0-9]+)?\b",
    },
    {
        "key": "dd_if",
        "label": "裸写磁盘（dd if=）",
        "pattern": r"(?:^|[\s;&|(`])dd\s+[^\n;&|]*\bif=",
    },
    {
        "key": "shutdown",
        "label": "关机 / 重启（shutdown）",
        "pattern": r"(?:^|[\s;&|(`])shutdown(?:\.exe)?\b",
    },
    {
        "key": "overwrite_system_file",
        "label": "覆盖系统文件（> 重定向）",
        "pattern": (
            r">\s*:?\s*(?:"
            r"[a-zA-Z]:\\(?:windows|system32)\b"
            r"|/(?:etc|bin|sbin|usr|boot|dev|sys|system)/"
            r"|%(?:systemroot|windir)%"
            r")"
        ),
    },
)

_COMPILED_PATTERNS: tuple[tuple[dict[str, str], re.Pattern[str]], ...] = tuple(
    (item, re.compile(item["pattern"], re.IGNORECASE)) for item in DANGEROUS_COMMAND_PATTERNS
)

# 界面提示用：高危确认文案
DANGER_CONFIRM_TITLE = "高危命令确认"
DANGER_CONFIRM_HINT = "这个任务包含可能破坏文件或系统的命令，确认后才会真正执行。"


def find_dangerous_commands(text: Any) -> list[dict[str, str]]:
    """找出文本里命中的高危命令行。

    返回列表，每项：key / label / pattern / command（完整那一行）/ line（行号，从 1 起）。
    输入可以是任务提示词、远程命令或二者拼接的多行文本。
    """
    if not isinstance(text, str) or not text.strip():
        return []
    hits: list[dict[str, str]] = []
    seen: set[tuple[str, int]] = set()
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        for item, regex in _COMPILED_PATTERNS:
            if regex.search(line):
                dedup_key = (item["key"], lineno)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                hits.append(
                    {
                        "key": item["key"],
                        "label": item["label"],
                        "pattern": item["pattern"],
                        "command": line,
                        "line": lineno,
                    }
                )
    return hits


def is_dangerous_command(text: Any) -> bool:
    """文本里是否包含高危命令写法。"""
    return bool(find_dangerous_commands(text))


def dangerous_command_text(hits: list[dict]) -> str:
    """把命中的命令行去重后拼成完整命令文本（给确认框显示，不截断）。"""
    lines: list[str] = []
    for hit in hits or []:
        if not isinstance(hit, dict):
            continue
        cmd = str(hit.get("command") or "").strip()
        if cmd and cmd not in lines:
            lines.append(cmd)
    return "\n".join(lines)


def confirm_enabled() -> bool:
    """是否开启高危命令确认：配置 features.confirm_dangerous，默认开启。"""
    try:
        cfg = cfgmod.load_config()
        features = cfg.get("features")
        if not isinstance(features, dict):
            return True
        raw = features.get("confirm_dangerous", True)
    except Exception:
        return True
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("0", "false", "no", "off", "否", "关", "关闭"):
            return False
        return True
    return True


def set_confirm_enabled(enabled: Any) -> bool:
    """保存高危确认开关到配置，返回保存后的布尔值。"""
    value = bool(enabled)
    cfg = cfgmod.load_config()
    features = cfg.get("features")
    if not isinstance(features, dict):
        features = {}
        cfg["features"] = features
    features["confirm_dangerous"] = value
    cfgmod.save_config(cfg)
    return value


def patterns_info() -> list[dict[str, str]]:
    """给接口/界面看的高危写法清单（中文标签，不带正则避免吓人）。"""
    return [{"key": item["key"], "label": item["label"]} for item in DANGEROUS_COMMAND_PATTERNS]
