"""T21a 文档核对：README / 手册 / 常见问题 / 开发者文档与真实界面和代码一致。

断言：
- 文档文件齐全、LICENSE 是完整 MIT、截图占位存在；
- 文档里没有「TODO」「待写」这类没写完的占位词；
- README 和使用手册提到的关键界面词真的在 index.html / app.js / shortcuts.py 里；
- 文档里出现的接口路径在 web.py 等源码里有对应；
- 常见问题不少于 25 条，CHANGELOG 覆盖 T1–T28 且只有 0.1.0 一个版本段。
"""

from __future__ import annotations

import html
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
WEB = ROOT / "src" / "agent_router" / "web"
SRC = ROOT / "src" / "agent_router"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class DocsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.readme = read_text(ROOT / "README.md")
        cls.manual = read_text(DOCS / "使用手册.md")
        cls.faq = read_text(DOCS / "常见问题.md")
        cls.dev = read_text(DOCS / "开发者.md")
        cls.changelog = read_text(ROOT / "CHANGELOG.md")
        cls.license_text = read_text(ROOT / "LICENSE")
        cls.index_html = read_text(WEB / "index.html")
        cls.app_js = read_text(WEB / "app.js")
        cls.mobile_html = read_text(WEB / "m.html")
        cls.shortcuts_py = read_text(SRC / "shortcuts.py")
        cls.web_py = read_text(SRC / "web.py")
        cls.mobile_py = read_text(SRC / "mobile.py")
        cls.engines_py = read_text(SRC / "engines.py")
        cls.ui_text = html.unescape(cls.index_html) + "\n" + cls.app_js

    # ---- 文件与许可 ----

    def test_required_docs_exist(self):
        for rel in (
            "README.md",
            "LICENSE",
            "CHANGELOG.md",
            "docs/使用手册.md",
            "docs/常见问题.md",
            "docs/开发者.md",
            "docs/images/.gitkeep",
        ):
            path = ROOT / rel
            self.assertTrue(path.is_file(), f"缺少文档文件：{rel}")
            self.assertGreater(path.stat().st_size if rel != "docs/images/.gitkeep" else 1, 0)

    def test_license_is_mit(self):
        text = self.license_text
        self.assertIn("MIT License", text)
        self.assertIn("Copyright (c) 2026 agent router contributors", text)
        self.assertIn("Permission is hereby granted, free of charge", text)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', text)
        self.assertIn("SOFTWARE.", text)
        self.assertNotIn("TODO", text)

    def test_readme_has_four_screenshot_placeholders(self):
        self.assertTrue((DOCS / "images").is_dir())
        for name in ("main.png", "wizard.png", "convert.png", "engines.png"):
            self.assertIn(f"docs/images/{name}", self.readme)
        for label in ("主界面", "首次向导", "转换面板", "引擎状态"):
            self.assertIn(label, self.readme)

    def test_docs_have_no_unfinished_placeholders(self):
        for label, text in (
            ("README.md", self.readme),
            ("docs/使用手册.md", self.manual),
            ("docs/常见问题.md", self.faq),
            ("docs/开发者.md", self.dev),
            ("CHANGELOG.md", self.changelog),
        ):
            for bad in ("TODO", "待写", "TBD", "FIXME"):
                self.assertNotIn(bad, text, f"{label} 里还有没写完的占位词：{bad}")

    # ---- README 和界面一致 ----

    def test_readme_ui_terms_exist_in_frontend(self):
        terms = (
            "多 AI 干活工作台",
            "工作区",
            "转换",
            "浏览器",
            "自动化",
            "手机",
            "电脑操作",
            "Git",
            "手机接入",
            "设置",
            "分屏",
            "? 快捷键",
            "首次向导",
            "开始用",
            "测试连通",
            "选择文件转换…",
            "重新检测引擎",
            "开始转换",
            "转换 / 压缩 / 拆页",
            "任务总览",
            "步骤条",
            "一句话自动拆任务",
            "省 token",
            "转换引擎",
            "允许手机接入",
            "发一条测试通知",
            "检查更新",
            "任务面板",
            "工作区",
        )
        for term in terms:
            self.assertIn(term, self.ui_text, f"README 提到的界面词在 index.html/app.js 里找不到：{term}")

    def test_readme_engine_names_exist_in_engine_module(self):
        for name in ("FFmpeg", "LibreOffice", "Pandoc", "PyMuPDF"):
            self.assertIn(name, self.engines_py, f"引擎检测模块里找不到：{name}")
        # README 里写的四引擎安装命令也应该能在引擎模块里找到
        for module_text in (self.engines_py,):
            for cmd in (
                "winget install --id Gyan.FFmpeg -e",
                "winget install --id TheDocumentFoundation.LibreOffice -e",
                "winget install --id JohnMacFarlane.Pandoc -e",
                "pip install pymupdf",
                "brew install ffmpeg",
                "brew install --cask libreoffice",
                "brew install pandoc",
                "pip3 install pymupdf",
            ):
                self.assertIn(cmd, module_text)

    def test_readme_required_sections(self):
        for heading in (
            "功能清单",
            "三步安装",
            "五步上手",
            "转换引擎说明",
            "数据放在哪",
            "常见问题",
            "许可",
            "参与贡献",
        ):
            self.assertIn(heading, self.readme)
        self.assertIn("%LOCALAPPDATA%\\agent-router", self.readme)
        self.assertIn("~/Library/Application Support/agent-router", self.readme)
        self.assertIn("python -m agent_router", self.readme)
        self.assertIn("MIT", self.readme)

    # ---- 使用手册和界面一致 ----

    def test_manual_ui_terms_exist_in_frontend(self):
        terms = (
            "多 AI 干活工作台",
            "本地服务",
            "会话",
            "聊天",
            "任务",
            "工作区",
            "转换",
            "浏览器",
            "地图",
            "自动化",
            "手机",
            "电脑操作",
            "Git",
            "设置",
            "分屏",
            "? 快捷键",
            "＋ 新建",
            "搜索会话",
            "改名",
            "删除",
            "附件",
            "一句话自动拆任务",
            "说话：",
            "正常",
            "简明",
            "极简",
            "文言文",
            "语音",
            "发送",
            "任务面板",
            "任务总览",
            "看原文",
            "本任务关闭压缩",
            "停止",
            "重试",
            "改动",
            "把批注发回给它",
            "提交信息草稿",
            "复制",
            "建分支",
            "PR 草稿",
            "查 CI",
            "创建 PR",
            "步骤条",
            "原文回查",
            "上一条",
            "下一条",
            "首次向导",
            "第 1 步：选工作目录",
            "第 2 步：选干活工具（CLI）",
            "第 3 步：填模型接口 Key",
            "第 4 步：完成",
            "测试目录",
            "浏览…",
            "上一级",
            "选这个目录",
            "重新检测",
            "稍后配置，先跳过这一步",
            "DeepSeek（默认）",
            "Kimi（月之暗面）",
            "通义千问",
            "自定义接口",
            "接口地址 base_url",
            "模型名",
            "API Key",
            "测试连通",
            "刷新汇总",
            "开始用",
            "项目目录",
            "打开目录",
            "刷新",
            "文件树",
            "在浏览器里打开",
            "转换 / 压缩 / 拆页…",
            "选择文件转换…",
            "重新检测引擎",
            "最近转换记录",
            "转换格式",
            "压缩 PDF",
            "拆分 PDF",
            "删除页",
            "旋转页",
            "PDF 转 Word",
            "合并 PDF",
            "图片合成 PDF",
            "加水印",
            "PDF 加密",
            "PDF 去密码",
            "目标格式",
            "质量",
            "图片 DPI",
            "页码范围",
            "旋转角度",
            "输出目录（默认同目录）",
            "水印文字",
            "密码",
            "开始转换",
            "取消",
            "打开所在文件夹",
            "打开文件",
            "后退",
            "前进",
            "打开",
            "在外层浏览器打开",
            "设计模式",
            "元素 HTML（截断）",
            "关键计算样式",
            "复制给智能体",
            "未选中元素",
            "已生成的地图",
            "生成/更新地图",
            "搜索符号或文件名，回车高亮",
            "打开 report.md 报告",
            "节点详情",
            "被谁调用",
            "调用了谁",
            "定时任务",
            "任务模板",
            "智能体记忆文件",
            "全局",
            "项目",
            "触发规则",
            "目录文件变动",
            "任务完成",
            "任务失败",
            "Webhook",
            "监控目录",
            "后缀",
            "防抖秒数",
            "Webhook 令牌",
            "带记忆文件",
            "启用",
            "立即运行",
            "编辑",
            "生成命令清单",
            "选择安卓设备",
            "刷新设备",
            "暂停画面",
            "返回键",
            "主页键",
            "最近任务",
            "高危命令先确认",
            "停止当前任务",
            "高危命令确认",
            "确认执行",
            "远程仓库",
            "＋ 添加",
            "GitHub",
            "Gitee",
            "GitLab",
            "仓库 owner",
            "仓库名 repo",
            "访问令牌",
            "默认分支",
            "Issue 列表",
            "未关闭",
            "已关闭",
            "全部",
            "任务目录",
            "先建分支 ar-任务号",
            "测连接",
            "省 token",
            "通知",
            "远程主机（SSH）",
            "关于",
            "总开关：开启省 token 压缩",
            "允许手机接入",
            "关闭手机接入",
            "重新生成配对码",
            "企业微信机器人",
            "钉钉机器人",
            "飞书机器人",
            "自定义 webhook",
            "通用文本",
            "添加自定义",
            "发一条测试通知",
            "最近发送记录",
            "公网 IP",
            "测 22 端口",
            "主机名称",
            "用户名",
            "认证方式",
            "密钥文件",
            "生成主机记录",
            "主机列表",
            "＋ 添加主机",
            "初始化",
            "我已确认要在远程主机上执行这些安装命令",
            "确认并执行",
            "在远程跑命令",
            "远端目录",
            "运行",
            "更新地址（latest.json）",
            "保存更新地址",
            "检查更新",
            "去下载",
            "复制命令",
            "没有压缩记录",
        )
        for term in terms:
            self.assertIn(term, self.ui_text, f"使用手册提到的界面词在 index.html/app.js 里找不到：{term}")

    def test_manual_task_statuses_and_shortcuts_match_code(self):
        for status in (
            "排队中",
            "跑着",
            "等待输入",
            "等待确认",
            "完成",
            "失败",
            "已停止",
            "已中断",
            "超时",
        ):
            self.assertIn(status, self.app_js, f"任务状态文字不在 app.js 里：{status}")
            self.assertIn(status, self.manual, f"手册没有说明任务状态：{status}")
        for status in ("排队", "处理中", "完成", "失败"):
            self.assertIn(status, self.app_js)
            self.assertIn(status, self.manual)
        for keys in (
            "Ctrl+Enter",
            "Ctrl+K",
            "Ctrl+1…Ctrl+9",
            "Esc",
            "Ctrl+Shift+S",
        ):
            self.assertIn(keys, self.shortcuts_py)
            self.assertIn(keys, self.manual)
        # 分屏快捷键在源码里是 JS 字符串的 Ctrl+\\，手册里写成 Ctrl+\
        self.assertIn(r"Ctrl+\\", self.app_js)
        self.assertIn("Ctrl+\\", self.manual)

    def test_manual_covers_settings_logs_backup_and_voice(self):
        for card in ("省 token", "手机", "通知", "远程主机（SSH）", "转换引擎", "关于"):
            self.assertIn(card, self.index_html)
            self.assertIn(card, self.manual)
        for topic in (
            "agent-router.log",
            "备份",
            "恢复",
            "voice.whisper_path",
            "voice.whisper_model",
            "AGENT_ROUTER_HOME",
            "%LOCALAPPDATA%\\agent-router",
            "~/Library/Application Support/agent-router",
            "手机接入",
            "安卓模拟器",
            "高危命令",
            "定时任务",
            "转换引擎",
            "常见问题",
        ):
            self.assertIn(topic, self.manual, f"手册缺少说明内容：{topic}")
        # 手机版页面确实能回话和停止任务
        for term in ("回话", "停止任务", "配对码"):
            self.assertIn(term, self.mobile_html)

    # ---- 接口路径 ----

    def test_documented_api_paths_exist_in_source(self):
        corpus = self.readme + "\n" + self.manual + "\n" + self.faq + "\n" + self.dev
        source = self.web_py + "\n" + self.mobile_py + "\n" + self.engines_py
        paths = re.findall(r"/api/[A-Za-z0-9_\-/<>]+", corpus)
        self.assertTrue(paths, "文档里应该至少提到一个接口路径")
        for raw in paths:
            normalized = raw.rstrip("<>").rstrip("/")
            if not normalized or normalized.endswith("/api"):
                continue
            # 带占位符的路径（如 /api/hooks/<任务编号>）取到占位符之前的前缀
            prefix = re.split(r"<", raw)[0].rstrip("/")
            needle = prefix if prefix else normalized
            self.assertIn(
                needle,
                source,
                f"文档里提到的接口路径在源码里找不到：{raw}（核对前缀：{needle}）",
            )

    # ---- 常见问题 ----

    def test_faq_has_at_least_25_questions_and_required_topics(self):
        questions = re.findall(r"^### \d+\.\s+\S+", self.faq, flags=re.MULTILINE)
        self.assertGreaterEqual(len(questions), 25, f"常见问题只有 {len(questions)} 条，要求至少 25 条")
        for topic in (
            "装不上",
            "杀毒",
            "端口",
            "找不到",
            "转换失败",
            "Key",
            "上传",
            "断网",
            "备份",
            "卸载",
        ):
            self.assertIn(topic, self.faq, f"常见问题里缺少主题：{topic}")

    # ---- 更新记录 ----

    def test_changelog_covers_t1_to_t28_with_single_version(self):
        headings = re.findall(r"^##\s+(.+)$", self.changelog, flags=re.MULTILINE)
        self.assertEqual(headings, ["0.1.0"])
        for num in range(1, 29):
            pattern = rf"^- T{num}\s+\S+"
            self.assertRegex(
                self.changelog,
                re.compile(pattern, flags=re.MULTILINE),
                f"CHANGELOG 缺少 T{num} 这一行",
            )
        self.assertIn("T21 ", self.changelog)
        self.assertIn("T23 ", self.changelog)
        self.assertIn("T28 ", self.changelog)
        self.assertNotIn("TODO", self.changelog)

    # ---- 开发者文档 ----

    def test_developer_doc_has_test_packaging_and_extension_guides(self):
        for needle in (
            "python -m unittest discover -s tests",
            "packaging/ar.spec",
            "build_win.bat",
            "build_mac.sh",
            "requirements-pack.txt",
            "venv",
            "PyInstaller",
        ):
            self.assertIn(needle, self.dev, f"开发者文档缺少：{needle}")
        for needle in (
            "3.11",
            "标准库",
            "try import",
            "中文",
            "convert.py",
            "engines.py",
            "pdfedit.py",
            "FORMATS",
            "_build_edges",
            "plan_route",
            "ENGINE_IDS",
            "INSTALL_COMMANDS",
            "test_docs.py",
            "check_inline_js.py",
            "tests/",
        ):
            self.assertIn(needle, self.dev, f"开发者文档缺少：{needle}")
        # 目录结构里列出的关键源码文件要真实存在
        for rel in (
            "src/agent_router/web.py",
            "src/agent_router/convert.py",
            "src/agent_router/pdfedit.py",
            "src/agent_router/engines.py",
            "packaging/ar.spec",
            "packaging/build_win.bat",
            "packaging/build_mac.sh",
            "scripts/check_inline_js.py",
        ):
            self.assertTrue((ROOT / rel).is_file(), f"开发者文档提到的文件不存在：{rel}")


if __name__ == "__main__":
    unittest.main()
