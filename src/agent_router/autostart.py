"""开机自启：生成/删除 macOS LaunchAgent plist 和 Windows 启动文件夹 .bat。

- macOS：~/Library/LaunchAgents/com.agentrouter.app.plist
- Windows：%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\agent-router.bat
- 所有路径都可以通过参数覆盖（测试时指到临时目录，不碰本机真实位置）
- 只生成/删除文件；不在安装时偷偷执行 launchctl 或注册表命令
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from . import config as cfgmod

LABEL = "com.agentrouter.app"
BAT_NAME = "agent-router.bat"


class AutostartError(Exception):
    """开机自启相关的错误，消息是给用户看的中文。"""


def default_launch_argv() -> list[str]:
    """默认启动命令：用当前 Python 解释器跑 python -m agent_router start。"""
    exe = sys.executable
    if os.name == "nt":  # pragma: no cover - Windows 分支
        # 有 pythonw 就用它，开机时不弹黑框
        cand = Path(exe).with_name("pythonw.exe")
        if cand.exists():
            exe = str(cand)
    return [exe, "-m", "agent_router", "start"]


def default_launch_env() -> dict:
    """从源码目录直接运行（没 pip 安装）时，把 src 加进 PYTHONPATH。"""
    here = Path(__file__).resolve()
    # src/agent_router/autostart.py -> parents[1] 是 src
    src = here.parents[1]
    if src.name == "src" and (src / "agent_router").is_dir():
        return {"PYTHONPATH": str(src)}
    return {}


def macos_plist_path(home: Path | str | None = None) -> Path:
    base = Path(home) if home else Path.home()
    return base / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def windows_startup_path(appdata: Path | str | None = None) -> Path:
    if appdata:
        base = Path(appdata)
    else:
        raw = os.environ.get("APPDATA")
        base = Path(raw) if raw else Path.home() / "AppData" / "Roaming"
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / BAT_NAME


def target_path(
    platform: str | None = None,
    *,
    home: Path | str | None = None,
    appdata: Path | str | None = None,
) -> Path:
    """当前平台开机自启文件的位置。"""
    plat = (platform or sys.platform).lower()
    if plat.startswith("darwin"):
        return macos_plist_path(home)
    if plat.startswith("win"):
        return windows_startup_path(appdata)
    raise AutostartError("当前系统不支持开机自启（只支持 macOS / Windows，macOS 用 LaunchAgent，Windows 用启动文件夹）")


def build_macos_plist(
    argv: list[str],
    *,
    label: str = LABEL,
    working_dir: Path | str | None = None,
    data_dir: Path | str | None = None,
    env: dict | None = None,
) -> bytes:
    """生成 LaunchAgent plist 内容（bytes，XML）。"""
    payload: dict = {
        "Label": label,
        "ProgramArguments": [str(x) for x in argv],
        "RunAtLoad": True,
        "KeepAlive": True,
    }
    if working_dir:
        payload["WorkingDirectory"] = str(working_dir)
    if data_dir:
        log_dir = Path(data_dir) / "logs"
        payload["StandardOutPath"] = str(log_dir / "launchd.out.log")
        payload["StandardErrorPath"] = str(log_dir / "launchd.err.log")
    if env:
        payload["EnvironmentVariables"] = {str(k): str(v) for k, v in env.items()}
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False)


def build_windows_bat(
    argv: list[str],
    *,
    working_dir: Path | str | None = None,
) -> str:
    """生成启动文件夹 .bat 内容（CRLF 换行）。"""
    lines = ["@echo off", "chcp 65001 >nul"]
    if working_dir:
        lines.append(f'cd /d "{Path(working_dir)}"')
    cmdline = subprocess.list2cmdline([str(x) for x in argv])
    lines.append(f'start "" /min {cmdline}')
    return "\r\n".join(lines) + "\r\n"


def install(
    *,
    platform: str | None = None,
    home: Path | str | None = None,
    appdata: Path | str | None = None,
    data_dir: Path | str | None = None,
    argv: list[str] | None = None,
    env: dict | None = None,
    working_dir: Path | str | None = None,
    dry_run: bool = False,
) -> Path:
    """安装开机自启，返回写入的文件路径；dry_run=True 只算路径不写文件。"""
    plat = (platform or sys.platform).lower()
    if not plat.startswith(("darwin", "win")):
        raise AutostartError("当前系统不支持开机自启（只支持 macOS / Windows）")
    if argv is None:
        argv = default_launch_argv()
    if env is None:
        env = default_launch_env()
    if data_dir is None:
        data_dir = cfgmod.app_dir()
    path = target_path(plat, home=home, appdata=appdata)

    if plat.startswith("darwin"):
        content = build_macos_plist(
            argv,
            working_dir=working_dir,
            data_dir=data_dir,
            env=env,
        )
        if not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            (Path(data_dir) / "logs").mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    else:  # Windows：启动文件夹里的 .bat
        content = build_windows_bat(argv, working_dir=working_dir).encode("utf-8")
        if not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return path


def uninstall(
    *,
    platform: str | None = None,
    home: Path | str | None = None,
    appdata: Path | str | None = None,
    dry_run: bool = False,
) -> bool:
    """删除开机自启；删掉了返回 True，本来就没有返回 False。dry_run 不删。"""
    path = target_path(platform, home=home, appdata=appdata)
    if not path.exists():
        return False
    if dry_run:
        return True
    try:
        path.unlink()
    except OSError as exc:
        raise AutostartError(f"删除开机自启失败：{path}（{exc}）") from exc
    return True
