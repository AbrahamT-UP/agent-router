"""T19b 桌面体验（下半）：快捷键表、命令面板动作清单与分屏比例纯函数。

- 快捷键表和命令面板动作清单都放常量里，接口 /api/desktop/shortcuts 原样返回，
  前端命令面板和「? 快捷键」弹窗也从同一份数据渲染（中文）。
- clamp_split_ratio 是分屏比例的纯函数：夹紧在 20%–80%，坏值回落到默认 50%。
- 只用标准库；注释和报错都是中文。
"""

from __future__ import annotations

from typing import Any

SPLIT_MIN = 20.0
SPLIT_MAX = 80.0
SPLIT_DEFAULT = 50.0

# 快捷键表：界面「? 快捷键」弹窗按这个顺序展示
SHORTCUTS: tuple[dict[str, str], ...] = (
    {
        "keys": "Ctrl+Enter",
        "action": "send",
        "desc": "发送输入框内容",
    },
    {
        "keys": "Ctrl+K",
        "action": "command_palette",
        "desc": "打开命令面板（搜页签与动作，回车执行）",
    },
    {
        "keys": "Ctrl+1…Ctrl+9",
        "action": "switch_tab",
        "desc": "切换主面板页签（输入框聚焦时不抢占）",
    },
    {
        "keys": "Ctrl+\\",
        "action": "toggle_split",
        "desc": "开关分屏",
    },
    {
        "keys": "Esc",
        "action": "escape",
        "desc": "关闭弹窗 / 退出设计模式",
    },
    {
        "keys": "Ctrl+Shift+S",
        "action": "toggle_autoscroll",
        "desc": "开关自动滚动",
    },
)

# 命令面板动作清单：id 由前端执行，title/keywords/desc 都是中文
PALETTE_ACTIONS: tuple[dict[str, str], ...] = (
    {
        "id": "new_session",
        "title": "新建会话",
        "keywords": "新建 会话 聊天",
        "desc": "新建一个会话并切到聊天",
    },
    {
        "id": "toggle_split",
        "title": "开关分屏",
        "keywords": "分屏 左右 并排",
        "desc": "打开或关闭左右分屏",
    },
    {
        "id": "toggle_design",
        "title": "开关设计模式",
        "keywords": "设计模式 浏览器 抓元素",
        "desc": "在浏览器页签里进入或退出设计模式",
    },
    {
        "id": "toggle_autoscroll",
        "title": "开关自动滚动",
        "keywords": "自动滚动 滚动 聊天",
        "desc": "开关聊天区收到新消息时自动滚到底部",
    },
    {
        "id": "run_template",
        "title": "立即跑当前模板",
        "keywords": "模板 运行 自动化 立即跑",
        "desc": "立即运行自动化页签里选中的任务模板",
    },
    {
        "id": "stop_task",
        "title": "停止当前任务",
        "keywords": "停止 取消 任务 电脑操作",
        "desc": "停止正在跑的任务",
    },
    {
        "id": "voice_input",
        "title": "语音输入",
        "keywords": "语音 麦克风 听写 转写",
        "desc": "打开或关闭语音输入",
    },
    {
        "id": "show_shortcuts",
        "title": "打开快捷键清单",
        "keywords": "快捷键 帮助 说明 ?",
        "desc": "显示全部快捷键",
    },
    {
        "id": "switch_tab:chat",
        "title": "切到聊天页",
        "keywords": "聊天 会话 页签",
        "desc": "主面板显示聊天",
    },
    {
        "id": "switch_tab:files",
        "title": "切到工作区页",
        "keywords": "工作区 文件 预览 页签",
        "desc": "主面板显示工作区文件树",
    },
    {
        "id": "switch_tab:browser",
        "title": "切到浏览器页",
        "keywords": "浏览器 网页 页签",
        "desc": "主面板显示内置浏览器",
    },
    {
        "id": "switch_tab:map",
        "title": "切到地图页",
        "keywords": "地图 代码地图 页签",
        "desc": "主面板显示代码地图",
    },
    {
        "id": "switch_tab:automation",
        "title": "切到自动化页",
        "keywords": "自动化 定时 模板 页签",
        "desc": "主面板显示自动化",
    },
    {
        "id": "switch_tab:phone",
        "title": "切到手机页",
        "keywords": "手机 安卓 模拟器 adb 页签",
        "desc": "主面板显示安卓模拟器",
    },
    {
        "id": "switch_tab:computer",
        "title": "切到电脑操作页",
        "keywords": "电脑操作 步骤 高危确认 页签",
        "desc": "主面板显示电脑操作步骤",
    },
    {
        "id": "switch_tab:git",
        "title": "切到 Git 页",
        "keywords": "git 仓库 issue 页签",
        "desc": "主面板显示 Git 集成",
    },
    {
        "id": "switch_tab:settings",
        "title": "切到设置页",
        "keywords": "设置 通知 远程 页签",
        "desc": "主面板显示设置",
    },
)

# 主面板页签顺序（Ctrl+1…Ctrl+9 对应前 9 个；也用于前端页签切换）
MAIN_TABS: tuple[dict[str, str], ...] = (
    {"view": "chat", "label": "聊天"},
    {"view": "files", "label": "工作区"},
    {"view": "browser", "label": "浏览器"},
    {"view": "map", "label": "地图"},
    {"view": "automation", "label": "自动化"},
    {"view": "phone", "label": "手机"},
    {"view": "computer", "label": "电脑操作"},
    {"view": "git", "label": "Git"},
    {"view": "settings", "label": "设置"},
)


def shortcuts_info() -> list[dict[str, str]]:
    """快捷键清单（返回副本，避免被调用方改坏常量）。"""
    return [dict(item) for item in SHORTCUTS]


def palette_actions() -> list[dict[str, str]]:
    """命令面板动作清单（中文）。"""
    return [dict(item) for item in PALETTE_ACTIONS]


def main_tabs() -> list[dict[str, str]]:
    return [dict(item) for item in MAIN_TABS]


def clamp_split_ratio(value: Any, default: float = SPLIT_DEFAULT) -> float:
    """分屏比例纯函数：数值按百分比夹紧到 20–80；空值/坏值回落到 default（50）。

    边界：None / "" / 非数字 / NaN / 无穷 → default；
    小于 20（包括 0、负数）→ 20；大于 80 → 80。
    """
    try:
        if isinstance(value, bool):
            return default
        if value is None or (isinstance(value, str) and not value.strip()):
            return default
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    if num == float("inf"):
        return SPLIT_MAX
    if num == float("-inf"):
        return SPLIT_MIN
    if num < SPLIT_MIN:
        return SPLIT_MIN
    if num > SPLIT_MAX:
        return SPLIT_MAX
    return num


def desktop_info() -> dict:
    """给 /api/desktop/shortcuts 的完整负载。"""
    return {
        "ok": True,
        "message": "快捷键与命令面板动作清单已就绪",
        "shortcuts": shortcuts_info(),
        "palette": palette_actions(),
        "tabs": main_tabs(),
        "split": {
            "min": SPLIT_MIN,
            "max": SPLIT_MAX,
            "default": SPLIT_DEFAULT,
        },
    }
