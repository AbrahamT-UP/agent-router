"""托盘接口（先留壳，具体实现在 T20 的 pywebview 桌面外壳里）。

T4 只定义接口和一个空实现 NullTray：
- 现在没有图形界面时用 NullTray，调用不会报错也不会弹东西
- T20 的 pywebview 外壳实现 TrayInterface，然后通过 install_tray() 注入
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class TrayInterface(ABC):
    """系统托盘的最小接口。T20 的 pywebview 壳实现它。"""

    @abstractmethod
    def start(self) -> None:
        """创建并显示托盘图标。"""

    @abstractmethod
    def stop(self) -> None:
        """移除托盘图标并释放资源。"""

    @abstractmethod
    def set_status(self, text: str) -> None:
        """更新托盘提示文字（比如「运行中 · 端口 8790」）。"""

    @abstractmethod
    def notify(self, title: str, message: str) -> None:
        """弹一条系统通知。"""

    @abstractmethod
    def show_window(self) -> None:
        """显示主窗口。"""

    @abstractmethod
    def hide_window(self) -> None:
        """隐藏主窗口到托盘。"""

    @abstractmethod
    def set_menu(self, items: list[tuple[str, str]]) -> None:
        """设置托盘菜单：[(菜单项 id, 显示文字), ...]。"""


class NullTray(TrayInterface):
    """空实现：没有托盘环境时的默认值，所有方法都是无操作。"""

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_status(self, text: str) -> None:
        return None

    def notify(self, title: str, message: str) -> None:
        return None

    def show_window(self) -> None:
        return None

    def hide_window(self) -> None:
        return None

    def set_menu(self, items: list[tuple[str, str]]) -> None:
        return None


_current_tray: TrayInterface = NullTray()


def create_tray() -> TrayInterface:
    """创建托盘实现；T4 阶段先返回 NullTray，T20 在这里换成 pywebview 实现。"""
    return NullTray()


def get_tray() -> TrayInterface:
    """取当前全局托盘对象。"""
    return _current_tray


def install_tray(tray: TrayInterface | None = None) -> TrayInterface:
    """注入托盘实现（T20 外壳启动时用）；传 None 则换回 NullTray。"""
    global _current_tray
    _current_tray = tray if tray is not None else NullTray()
    return _current_tray
