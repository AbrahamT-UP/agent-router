"""T41 验收：亮色 / 暗色主题切换按钮、变量双套定义、切换逻辑与对比度。"""

from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "src" / "agent_router" / "web"
STYLE_CSS = WEB_DIR / "style.css"
INDEX_HTML = WEB_DIR / "index.html"
APP_JS = WEB_DIR / "app.js"
CONTRAST_SCRIPT = REPO_ROOT / "scripts" / "check_contrast.py"


def _load_contrast_module():
    """用文件路径加载对比度检查脚本，避免依赖 scripts 包导入。"""
    spec = importlib.util.spec_from_file_location("ar_check_contrast", CONTRAST_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ThemeUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")

    # ---- 页面结构与首屏脚本 ----

    def test_index_has_theme_toggle_button_next_to_shortcuts(self):
        self.assertRegex(self.html, r'<button[^>]*id="themeToggleBtn"[^>]*>☀ 亮色</button>')
        self.assertRegex(
            self.html,
            r'<button[^>]*class="top-git-btn"[^>]*id="themeToggleBtn"[^>]*title="切换亮色 / 暗色界面"',
        )
        self.assertIn("☀ 亮色", self.html)
        # 放在「? 快捷键」旁边：快捷键按钮之后紧跟着主题按钮
        shortcuts_pos = self.html.index('id="shortcutsBtn"')
        toggle_pos = self.html.index('id="themeToggleBtn"')
        self.assertGreater(toggle_pos, shortcuts_pos)
        between = self.html[shortcuts_pos:toggle_pos]
        self.assertNotIn("</div>", between)

    def test_index_reads_saved_theme_before_stylesheet(self):
        # 内联脚本要在样式表之前执行，避免先闪一下暗色
        inline_pos = self.html.index('localStorage.getItem("ar-theme")')
        css_pos = self.html.index('/style.css')
        self.assertLess(inline_pos, css_pos)
        self.assertIn('dataset.theme = "light"', self.html)
        self.assertIn('name="color-scheme" content="dark light"', self.html)

    def test_settings_page_also_has_theme_toggle(self):
        # 窄屏顶栏按钮会藏起来，设置页里要有同一个开关
        self.assertIn('id="themeSettingsBtn"', self.html)
        self.assertIn('id="themeState"', self.html)
        self.assertIn('themeSettingsBtn.addEventListener("click", toggleTheme)', self.js)
        self.assertIn("切换为亮色", self.js)

    # ---- style.css 双主题变量 ----

    def test_style_css_has_dark_and_light_variable_blocks_with_matching_names(self):
        dark_match = re.search(r":root\s*\{([^}]*)\}", self.css, re.DOTALL)
        light_match = re.search(r':root\[data-theme="light"\]\s*\{([^}]*)\}', self.css, re.DOTALL)
        self.assertIsNotNone(dark_match, "style.css 缺少暗色 :root 变量块")
        self.assertIsNotNone(light_match, 'style.css 缺少亮色 :root[data-theme="light"] 变量块')

        def parse_names(block: str) -> list[str]:
            return re.findall(r"(--[a-zA-Z0-9-]+)\s*:", block)

        dark_names = parse_names(dark_match.group(1))
        light_names = parse_names(light_match.group(1))
        self.assertTrue(dark_names)
        self.assertEqual(len(dark_names), len(light_names), "暗色与亮色定义的变量数量不一致")
        self.assertEqual(len(set(dark_names)), len(dark_names), "暗色主题存在重复变量名")
        self.assertEqual(set(dark_names), set(light_names), "暗色与亮色变量名不一致")

    def test_style_css_rules_use_variables_instead_of_hardcoded_colors(self):
        # 去掉两个变量定义块后，规则区不应再有写死的 #hex 或 rgba(数字...)
        rest = re.sub(r":root\s*\{[^}]*\}", "", self.css, count=1, flags=re.DOTALL)
        rest = re.sub(r':root\[data-theme="light"\]\s*\{[^}]*\}', "", rest, count=1, flags=re.DOTALL)
        hardcoded = re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", rest)
        self.assertEqual(hardcoded, [], f"style.css 规则区仍有写死颜色：{hardcoded[:10]}")
        # 亮色强调绿要比暗色更深
        light_block = re.search(r':root\[data-theme="light"\]\s*\{([^}]*)\}', self.css, re.DOTALL)
        assert light_block
        self.assertRegex(light_block.group(1), r"--green:#(?:1[0-9a-f]|[0-2][0-9a-f])[0-9a-f]{4};")
        self.assertNotIn("invert(", self.css)
        self.assertNotIn("hue-rotate(", self.css)

    def test_light_theme_defines_key_palette_different_from_dark(self):
        dark_match = re.search(r":root\s*\{([^}]*)\}", self.css, re.DOTALL)
        light_match = re.search(r':root\[data-theme="light"\]\s*\{([^}]*)\}', self.css, re.DOTALL)
        assert dark_match and light_match

        def parse_vars(block: str) -> dict[str, str]:
            return {
                m.group(1): m.group(2).strip()
                for m in re.finditer(r"(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);", block)
            }

        dark_vars = parse_vars(dark_match.group(1))
        light_vars = parse_vars(light_match.group(1))
        for name in (
            "--bg",
            "--panel",
            "--text",
            "--text-muted",
            "--line",
            "--green",
            "--yellow",
            "--red",
        ):
            self.assertIn(name, dark_vars)
            self.assertIn(name, light_vars)
            self.assertNotEqual(dark_vars[name], light_vars[name], f"{name} 在亮色下没有换值")

    # ---- app.js 切换逻辑 ----

    def test_js_has_theme_state_toggle_and_persistence(self):
        for token in (
            'THEME_STORAGE_KEY = "ar-theme"',
            'getElementById("themeToggleBtn")',
            "function currentTheme",
            "function applyTheme",
            "function toggleTheme",
            "function initTheme",
            "dataset.theme",
            "localStorage.setItem(THEME_STORAGE_KEY",
            "localStorage.getItem(THEME_STORAGE_KEY",
            "🌙 暗色",
            "☀ 亮色",
            "themeToggleBtn.addEventListener",
            "initTheme();",
        ):
            self.assertIn(token, self.js, f"app.js 缺少主题逻辑：{token}")
        # 默认暗色，不跟随系统
        self.assertNotIn("prefers-color-scheme", self.js)
        self.assertNotIn("prefers-color-scheme", self.css)

    # ---- 对比度脚本 ----

    def test_contrast_script_passes_for_major_foreground_background_pairs(self):
        module = _load_contrast_module()
        results = module.check_all()
        self.assertGreater(len(results), 100)
        failed = [r for r in results if not r["ok"]]
        self.assertEqual(failed, [], f"对比度不达标：{failed[:5]}")
        # 正文类必须达到 4.5:1，次要文字必须达到 3:1
        for r in results:
            if r["min"] >= 4.5:
                self.assertGreaterEqual(r["ratio"], 4.5, f"{r['theme']} {r['label']} 不达标")
            else:
                self.assertGreaterEqual(r["ratio"], 3.0, f"{r['theme']} {r['label']} 不达标")
        # 暗色和亮色都要覆盖
        themes = {r["theme"] for r in results}
        self.assertEqual(themes, {"dark", "light"})
        # 关键主色对必须存在
        labels = {(r["theme"], r["fg_var"], r["bg_var"]) for r in results}
        self.assertIn(("light", "--text", "--panel"), labels)
        self.assertIn(("light", "--green-text", "--panel"), labels)
        self.assertIn(("light", "--red-text", "--panel"), labels)
        self.assertIn(("light", "--yellow-text", "--panel"), labels)
        self.assertIn(("light", "--on-green", "--green"), labels)


if __name__ == "__main__":
    unittest.main()
