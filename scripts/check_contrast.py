#!/usr/bin/env python3
"""T41 亮色/暗色主题对比度检查：解析 style.css 的两套变量，按 WCAG 2 计算对比度。

正文/主要文字要求 ≥ 4.5:1，次要文字 ≥ 3:1。
全部达标打印 CONTRAST_OK，退出码 0；有不达标时逐条列出并以 1 退出。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CSS_PATH = REPO_ROOT / "src" / "agent_router" / "web" / "style.css"

# 正文/主要文字阈值与次要文字阈值
TEXT_MIN = 4.5
SECONDARY_MIN = 3.0

# (说明, 前景变量, 背景变量, 阈值)
# 覆盖主界面、侧栏、气泡、代码块、设置、看懂它、群聊、弹窗等主要前景/背景组合
PAIRS: list[tuple[str, str, str, float]] = [
    ("正文/应用底色", "--text", "--bg", TEXT_MIN),
    ("正文/页面外底色", "--text", "--bg-page", TEXT_MIN),
    ("正文/面板", "--text", "--panel", TEXT_MIN),
    ("正文/卡片", "--text", "--surface-card", TEXT_MIN),
    ("标题/面板", "--text-strong", "--panel", TEXT_MIN),
    ("标题/应用底色", "--text-strong", "--bg", TEXT_MIN),
    ("标题/卡片", "--text-strong", "--surface-card", TEXT_MIN),
    ("气泡标题/面板", "--text-title", "--panel", TEXT_MIN),
    ("气泡标题/卡片", "--text-title", "--surface-card", TEXT_MIN),
    ("气泡标题/次级卡片", "--text-title", "--surface-card-2", TEXT_MIN),
    ("气泡正文/面板", "--text-body", "--panel", TEXT_MIN),
    ("气泡正文/卡片", "--text-body", "--surface-card", TEXT_MIN),
    ("气泡正文/次级卡片", "--text-body", "--surface-card-2", TEXT_MIN),
    ("代码正文/代码底", "--text-code", "--surface-0", TEXT_MIN),
    ("代码正文/深色底", "--text-code", "--surface-deep", TEXT_MIN),
    ("代码正文/次级卡片", "--text-code", "--surface-card-2", TEXT_MIN),
    ("浅色文字/面板", "--text-soft", "--panel", TEXT_MIN),
    ("浅色文字/按钮底", "--text-soft", "--surface-raised", TEXT_MIN),
    ("浅色文字/卡片", "--text-soft", "--surface-card", TEXT_MIN),
    ("次要文字/面板", "--text-soft-2", "--panel", TEXT_MIN),
    ("次要文字/卡片", "--text-soft-2", "--surface-card", TEXT_MIN),
    ("次要文字/次级卡片", "--text-soft-2", "--surface-card-2", TEXT_MIN),
    ("弱文字/面板", "--text-faint", "--panel", SECONDARY_MIN),
    ("弱文字/卡片", "--text-faint", "--surface-card", SECONDARY_MIN),
    ("弱文字/应用底色", "--text-faint", "--bg", SECONDARY_MIN),
    ("标签/面板", "--text-label", "--panel", TEXT_MIN),
    ("标签/卡片", "--text-label", "--surface-card", TEXT_MIN),
    ("说明文字/面板", "--text-muted", "--panel", TEXT_MIN),
    ("说明文字/卡片", "--text-muted", "--surface-card", TEXT_MIN),
    ("说明文字2/面板", "--text-muted-2", "--panel", TEXT_MIN),
    ("说明文字2/卡片", "--text-muted-2", "--surface-card", TEXT_MIN),
    ("小字/面板", "--text-muted-3", "--panel", SECONDARY_MIN),
    ("小字/卡片", "--text-muted-3", "--surface-card", SECONDARY_MIN),
    ("弱化文字/面板", "--muted", "--panel", SECONDARY_MIN),
    ("占位符/输入框", "--placeholder", "--surface-0", SECONDARY_MIN),
    ("占位符/输入底", "--placeholder", "--surface-input", SECONDARY_MIN),
    ("绿色强调/面板", "--green-text", "--panel", TEXT_MIN),
    ("绿色主色/面板", "--green", "--panel", TEXT_MIN),
    ("绿色主色/按钮底", "--green", "--surface-raised", TEXT_MIN),
    ("黄色主色/面板", "--yellow", "--panel", TEXT_MIN),
    ("绿色强调/卡片", "--green-text", "--surface-card", TEXT_MIN),
    ("绿色强调/按钮底", "--green-text", "--surface-raised", TEXT_MIN),
    ("绿色浅字/代码底", "--green-pale", "--surface-0", TEXT_MIN),
    ("绿色浅字/深色底", "--green-pale", "--surface-deep", TEXT_MIN),
    ("绿色辅助/卡片", "--green-muted", "--surface-card", SECONDARY_MIN),
    ("黄色强调/面板", "--yellow-text", "--panel", TEXT_MIN),
    ("黄色强调/卡片", "--yellow-text", "--surface-card", TEXT_MIN),
    ("黄色强字/面板", "--yellow-text-strong", "--panel", TEXT_MIN),
    ("黄色弱字/卡片", "--yellow-muted", "--surface-card", SECONDARY_MIN),
    ("红色强调/面板", "--red-text", "--panel", TEXT_MIN),
    ("红色强调/卡片", "--red-text", "--surface-card", TEXT_MIN),
    ("红色主字/面板", "--red", "--panel", TEXT_MIN),
    ("红色浅字/代码底", "--red-pale", "--surface-0", TEXT_MIN),
    ("红色群聊名/面板", "--red-strong", "--panel", TEXT_MIN),
    ("红色弱字/面板", "--red-muted", "--panel", SECONDARY_MIN),
    ("蓝色强调/面板", "--blue-text", "--panel", TEXT_MIN),
    ("蓝色强调/代码底", "--blue-text", "--surface-0", TEXT_MIN),
    ("橙色字符串/代码底", "--orange-text", "--surface-0", TEXT_MIN),
    ("注释文字/代码底", "--code-comment", "--surface-0", SECONDARY_MIN),
    ("行号/代码底", "--code-line-num", "--surface-0", SECONDARY_MIN),
    ("diff行号/代码底", "--diff-linenum", "--surface-0", SECONDARY_MIN),
    ("主按钮文字/强调底", "--on-green", "--green", TEXT_MIN),
]


def _parse_vars(block: str) -> dict[str, str]:
    """把 CSS 块里的 --name:value; 解析成字典。"""
    result: dict[str, str] = {}
    for match in re.finditer(r"(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);", block):
        result[match.group(1).strip()] = match.group(2).strip()
    return result


def load_themes(css_path: Path = CSS_PATH) -> dict[str, dict[str, str]]:
    """读取暗色与亮色两套主题变量。"""
    text = css_path.read_text(encoding="utf-8")
    dark_match = re.search(r":root\s*\{([^}]*)\}", text, re.DOTALL)
    light_match = re.search(r':root\[data-theme="light"\]\s*\{([^}]*)\}', text, re.DOTALL)
    if not dark_match or not light_match:
        raise ValueError("style.css 缺少暗色 :root 或亮色 :root[data-theme=\"light\"] 变量块")
    return {
        "dark": _parse_vars(dark_match.group(1)),
        "light": _parse_vars(light_match.group(1)),
    }


def _parse_color(value: str) -> tuple[int, int, int] | None:
    """支持 #rgb / #rrggbb 以及 rgba(r,g,b,a)，透明色按叠在白色上估算。"""
    value = value.strip().lower()
    m = re.fullmatch(r"#([0-9a-f]{3})", value)
    if m:
        h = m.group(1)
        return int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16)
    m = re.fullmatch(r"#([0-9a-f]{6})", value)
    if m:
        h = m.group(1)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    m = re.fullmatch(r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)", value)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        alpha = float(m.group(4)) if m.group(4) is not None else 1.0
        if alpha < 1:
            # 半透明颜色先和白色混合，得到可计算的近似值
            r = round(r * alpha + 255 * (1 - alpha))
            g = round(g * alpha + 255 * (1 - alpha))
            b = round(b * alpha + 255 * (1 - alpha))
        return r, g, b
    return None


def _luminance(rgb: tuple[int, int, int]) -> float:
    def channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(fg: str, bg: str) -> float:
    """计算两个颜色字符串之间的 WCAG 对比度。"""
    fg_rgb = _parse_color(fg)
    bg_rgb = _parse_color(bg)
    if fg_rgb is None or bg_rgb is None:
        raise ValueError(f"无法解析颜色：{fg} / {bg}")
    l1, l2 = _luminance(fg_rgb), _luminance(bg_rgb)
    if l1 < l2:
        l1, l2 = l2, l1
    return (l1 + 0.05) / (l2 + 0.05)


def check_all(css_path: Path = CSS_PATH) -> list[dict[str, object]]:
    """逐条检查两套主题的对比度，返回结果列表。"""
    themes = load_themes(css_path)
    results: list[dict[str, object]] = []
    for theme_name, variables in themes.items():
        for label, fg_var, bg_var, minimum in PAIRS:
            if fg_var not in variables or bg_var not in variables:
                raise ValueError(f"{theme_name} 缺少变量：{fg_var} / {bg_var}")
            fg_value = variables[fg_var]
            bg_value = variables[bg_var]
            ratio = contrast_ratio(fg_value, bg_value)
            results.append(
                {
                    "theme": theme_name,
                    "label": label,
                    "fg_var": fg_var,
                    "bg_var": bg_var,
                    "fg": fg_value,
                    "bg": bg_value,
                    "ratio": round(ratio, 2),
                    "min": minimum,
                    "ok": ratio >= minimum,
                }
            )
    return results


def main() -> int:
    results = check_all()
    failed = [r for r in results if not r["ok"]]
    for r in results:
        mark = "通过" if r["ok"] else "不达标"
        print(
            f"[{r['theme']:5s}] {r['label']}：{r['fg_var']} {r['fg']} / "
            f"{r['bg_var']} {r['bg']} = {r['ratio']:.2f}:1"
            f"（要求 ≥{r['min']:.1f}）{mark}"
        )
    if failed:
        print(f"有 {len(failed)} 项对比度不达标")
        return 1
    print(f"共检查 {len(results)} 项，全部达标")
    print("CONTRAST_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
