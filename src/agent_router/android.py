"""T19b 安卓模拟器并排：检测 adb、列设备/模拟器、截屏、点击与按键。

- 只用标准库（subprocess），不依赖第三方库。
- 所有 adb / emulator 调用都走同一个可注入 runner（set_runner 或接口参数 runner），
  测试注入假 runner 或假 adb 脚本，绝不连真机真模拟器。
- adb 查找顺序：环境变量 AGENT_ROUTER_ADB → 配置 android.adb_path → PATH 里的 adb。
- 所有报错消息都是中文。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import config as cfgmod

ADB_MISSING_MESSAGE = "没找到 adb，请装 Android 平台工具（platform-tools）并把路径填到设置里"
EMULATOR_MISSING_MESSAGE = "没找到 emulator，只能列设备，不能列可用模拟器"

SCREEN_TIMEOUT = 3.0
DEFAULT_TIMEOUT = 8.0
EMULATOR_TIMEOUT = 5.0
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# adb shell input keyevent 键码
KEY_EVENTS: dict[str, str] = {
    "back": "4",
    "home": "3",
    "appswitch": "187",
}
KEY_LABELS = {"back": "返回", "home": "主页", "appswitch": "最近任务"}

STATE_LABELS = {
    "device": "在线",
    "offline": "离线",
    "unauthorized": "未授权",
    "authorizing": "等待授权",
    "recovery": "恢复模式",
    "sideload": "线刷模式",
    "bootloader": "引导模式",
}

_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")


class AndroidError(Exception):
    """安卓接口错误，message 是给用户看的中文，status 是建议的 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class AdbResult:
    """一次 adb / emulator 调用的结果（stdout/stderr 统一成 bytes）。"""

    returncode: int = 0
    stdout: bytes = b""
    stderr: bytes = b""


def default_runner(argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> AdbResult:
    """默认 runner：subprocess.run 捕获二进制输出；.py 假脚本借当前 Python 解释器跑。"""
    actual = [str(x) for x in argv]
    if actual and actual[0].lower().endswith(".py"):
        actual = [sys.executable] + actual
    proc = subprocess.run(actual, capture_output=True, timeout=timeout)
    return AdbResult(
        returncode=int(proc.returncode or 0),
        stdout=proc.stdout or b"",
        stderr=proc.stderr or b"",
    )


_DEFAULT_RUNNER: Callable[..., Any] = default_runner


def set_runner(runner: Callable[..., Any] | None) -> None:
    global _DEFAULT_RUNNER
    _DEFAULT_RUNNER = runner if runner is not None else default_runner


def get_runner(runner: Callable[..., Any] | None = None) -> Callable[..., Any]:
    return runner if runner is not None else _DEFAULT_RUNNER


def reset_runner() -> None:
    set_runner(None)


def _to_bytes(value: Any) -> bytes:
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    return str(value).encode("utf-8", errors="replace")


def _normalize_result(raw: Any) -> AdbResult:
    """兼容 CompletedProcess / AdbResult / (rc, stdout, stderr) 元组。"""
    if isinstance(raw, AdbResult):
        return raw
    if isinstance(raw, tuple):
        rc = int(raw[0]) if len(raw) > 0 and raw[0] is not None else 0
        out = _to_bytes(raw[1]) if len(raw) > 1 else b""
        err = _to_bytes(raw[2]) if len(raw) > 2 else b""
        return AdbResult(rc, out, err)
    if hasattr(raw, "returncode"):
        return AdbResult(
            int(getattr(raw, "returncode", 0) or 0),
            _to_bytes(getattr(raw, "stdout", b"")),
            _to_bytes(getattr(raw, "stderr", b"")),
        )
    raise AndroidError("adb 调用返回值格式不对", 500)


def _call(
    argv: list[str],
    *,
    runner: Callable[..., Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    timeout_message: str = "adb 执行超时",
) -> AdbResult:
    run = get_runner(runner)
    try:
        raw = run(argv, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AndroidError(timeout_message, 504) from exc
    except AndroidError:
        raise
    except OSError as exc:
        raise AndroidError(f"无法运行 adb：{exc}", 500) from exc
    except Exception as exc:  # 注入 runner 自己抛的错也翻成中文
        raise AndroidError(f"adb 调用失败：{exc}", 500) from exc
    return _normalize_result(raw)


def _config_path(section: str, key: str) -> str:
    try:
        cfg = cfgmod.load_config()
        sec = cfg.get(section)
        if isinstance(sec, dict):
            return str(sec.get(key) or "").strip()
    except Exception:
        pass
    return ""


def _resolve_tool(raw: Any, which_fn: Callable[[str], str | None]) -> str:
    """/路径 -> 直接看文件是否存在；裸命令名 -> 交给 which。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    expanded = Path(text).expanduser()
    try:
        if expanded.is_file():
            return str(expanded)
    except OSError:
        pass
    if os.sep not in text and "/" not in text and "\\" not in text:
        found = which_fn(text)
        if found:
            return found
    return ""


def find_adb(
    *,
    env: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    """找 adb：环境变量 AGENT_ROUTER_ADB → 设置 android.adb_path → PATH。"""
    env_map = os.environ if env is None else env
    which_fn = shutil.which if which is None else which
    for raw in (env_map.get("AGENT_ROUTER_ADB", ""), _config_path("android", "adb_path")):
        found = _resolve_tool(raw, which_fn)
        if found:
            return found
    found = which_fn("adb")
    return found or None


def require_adb() -> str:
    adb = find_adb()
    if not adb:
        raise AndroidError(ADB_MISSING_MESSAGE, 503)
    return adb


def find_emulator(
    *,
    env: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    """找 emulator：环境变量 AGENT_ROUTER_EMULATOR → 设置 → PATH。"""
    env_map = os.environ if env is None else env
    which_fn = shutil.which if which is None else which
    for raw in (
        env_map.get("AGENT_ROUTER_EMULATOR", ""),
        _config_path("android", "emulator_path"),
    ):
        found = _resolve_tool(raw, which_fn)
        if found:
            return found
    found = which_fn("emulator")
    return found or None


def run_adb(
    args: list[str],
    *,
    runner: Callable[..., Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    timeout_message: str = "adb 执行超时",
) -> AdbResult:
    """所有 adb 命令的统一入口：自动带上找到的 adb 路径并走注入的 runner。"""
    adb = require_adb()
    return _call(
        [adb] + [str(a) for a in args],
        runner=runner,
        timeout=timeout,
        timeout_message=timeout_message,
    )


def _detail_text(res: AdbResult, limit: int = 300) -> str:
    for raw in (res.stderr, res.stdout):
        text = _to_bytes(raw).decode("utf-8", errors="replace").strip()
        if text:
            return " ".join(text.split())[:limit]
    return ""


def validate_serial(serial: Any) -> str:
    if serial is None:
        raise AndroidError("缺少设备序列号 serial", 400)
    if not isinstance(serial, str):
        raise AndroidError("设备序列号 serial 必须是字符串", 400)
    text = serial.strip()
    if not text:
        raise AndroidError("缺少设备序列号 serial", 400)
    if not _SERIAL_RE.match(text):
        raise AndroidError("设备序列号格式不对（只允许字母、数字、点、冒号、下划线和连字符）", 400)
    return text


def parse_devices_output(text: str) -> list[dict[str, str]]:
    """解析 adb devices 输出：每行「序列号 状态」。"""
    devices: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("*") or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if serial in seen:
            continue
        seen.add(serial)
        devices.append(
            {
                "serial": serial,
                "state": state,
                "status": state,
                "status_label": STATE_LABELS.get(state, state),
            }
        )
    return devices


def parse_avds_output(text: str) -> list[str]:
    avds: list[str] = []
    for raw in (text or "").splitlines():
        name = raw.strip()
        if not name or name.startswith("*") or name.startswith("INFO"):
            continue
        if name not in avds:
            avds.append(name)
    return avds


def list_devices(runner: Callable[..., Any] | None = None) -> dict:
    """列 adb 设备 + 可用模拟器（有 emulator 才跑 -list-avds）。"""
    adb = find_adb()
    if not adb:
        return {
            "ok": False,
            "adb_path": "",
            "emulator_available": False,
            "devices": [],
            "emulators": [],
            "avds": [],
            "message": ADB_MISSING_MESSAGE,
        }
    res = _call(
        [adb, "devices"],
        runner=runner,
        timeout=DEFAULT_TIMEOUT,
        timeout_message="获取 adb 设备列表超时",
    )
    if res.returncode != 0:
        detail = _detail_text(res)
        raise AndroidError("获取设备列表失败：" + (detail or f"退出码 {res.returncode}"), 502)
    text = _to_bytes(res.stdout).decode("utf-8", errors="replace")
    devices = parse_devices_output(text)

    emulators: list[str] = []
    emulator_path = find_emulator()
    emulator_note = ""
    if emulator_path:
        try:
            eres = _call(
                [emulator_path, "-list-avds"],
                runner=runner,
                timeout=EMULATOR_TIMEOUT,
                timeout_message="获取可用模拟器列表超时",
            )
        except AndroidError as exc:
            emulator_note = str(exc)
        else:
            if eres.returncode == 0:
                etext = _to_bytes(eres.stdout).decode("utf-8", errors="replace")
                emulators = parse_avds_output(etext)
            else:
                emulator_note = "读取可用模拟器列表失败：" + (
                    _detail_text(eres) or f"退出码 {eres.returncode}"
                )
    else:
        emulator_note = EMULATOR_MISSING_MESSAGE
    message = f"找到 {len(devices)} 台设备"
    if emulators:
        message += f"，{len(emulators)} 个可用模拟器"
    result = {
        "ok": True,
        "adb_path": adb,
        "emulator_available": bool(emulator_path),
        "emulator_path": emulator_path or "",
        "devices": devices,
        "emulators": emulators,
        "avds": emulators,
        "message": message,
    }
    if emulator_note:
        result["emulator_note"] = emulator_note
    return result


def screenshot(serial: Any, runner: Callable[..., Any] | None = None) -> bytes:
    """截屏：adb -s <serial> exec-out screencap -p，超时 3 秒，返回 PNG 字节。"""
    sid = validate_serial(serial)
    res = run_adb(
        ["-s", sid, "exec-out", "screencap", "-p"],
        runner=runner,
        timeout=SCREEN_TIMEOUT,
        timeout_message="截屏超时（超过 3 秒）",
    )
    if res.returncode != 0:
        detail = _detail_text(res)
        raise AndroidError("截屏失败：" + (detail or f"退出码 {res.returncode}"), 502)
    data = _to_bytes(res.stdout)
    if not data:
        raise AndroidError("截屏失败：没有返回图像数据", 502)
    if not data.startswith(PNG_SIGNATURE):
        raise AndroidError("截屏失败：返回的不是有效的 PNG 图像", 502)
    return data


def _validate_coord(value: Any, name: str) -> int:
    if isinstance(value, bool) or value is None:
        raise AndroidError(f"坐标 {name} 必须是非负整数", 400)
    if isinstance(value, float):
        if not value.is_integer():
            raise AndroidError(f"坐标 {name} 必须是非负整数", 400)
        num = int(value)
    elif isinstance(value, int):
        num = value
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        num = int(value.strip())
    else:
        raise AndroidError(f"坐标 {name} 必须是非负整数", 400)
    if num < 0 or num > 1000000:
        raise AndroidError(f"坐标 {name} 超出范围（0–1000000）", 400)
    return num


def tap(serial: Any, x: Any, y: Any, runner: Callable[..., Any] | None = None) -> dict:
    """点击屏幕像素坐标：adb shell input tap x y。"""
    sid = validate_serial(serial)
    xi = _validate_coord(x, "x")
    yi = _validate_coord(y, "y")
    res = run_adb(
        ["-s", sid, "shell", "input", "tap", str(xi), str(yi)],
        runner=runner,
        timeout=DEFAULT_TIMEOUT,
        timeout_message="点击超时",
    )
    if res.returncode != 0:
        detail = _detail_text(res)
        raise AndroidError("点击失败：" + (detail or f"退出码 {res.returncode}"), 502)
    return {
        "ok": True,
        "serial": sid,
        "x": xi,
        "y": yi,
        "message": f"已点击 ({xi}, {yi})",
    }


def normalize_key(value: Any) -> str:
    if not isinstance(value, str):
        raise AndroidError("按键 key 必须是字符串（back、home、appswitch）", 400)
    key = value.strip().lower()
    if key not in KEY_EVENTS:
        raise AndroidError(f"不支持的按键：{value}（只支持 back、home、appswitch）", 400)
    return key


def key(serial: Any, key_name: Any, runner: Callable[..., Any] | None = None) -> dict:
    """发送安卓按键：back / home / appswitch → adb shell input keyevent。"""
    sid = validate_serial(serial)
    name = normalize_key(key_name)
    code = KEY_EVENTS[name]
    res = run_adb(
        ["-s", sid, "shell", "input", "keyevent", code],
        runner=runner,
        timeout=DEFAULT_TIMEOUT,
        timeout_message="发送按键超时",
    )
    if res.returncode != 0:
        detail = _detail_text(res)
        raise AndroidError("发送按键失败：" + (detail or f"退出码 {res.returncode}"), 502)
    return {
        "ok": True,
        "serial": sid,
        "key": name,
        "keycode": code,
        "message": f"已发送按键：{KEY_LABELS.get(name, name)}",
    }


def status_info() -> dict:
    """给界面用的检测信息（不执行任何 adb 命令）。"""
    adb = find_adb()
    emulator_path = find_emulator()
    return {
        "ok": bool(adb),
        "adb_path": adb or "",
        "emulator_path": emulator_path or "",
        "emulator_available": bool(emulator_path),
        "keys": [{"key": k, "label": KEY_LABELS.get(k, k)} for k in KEY_EVENTS],
        "message": "已找到 adb" if adb else ADB_MISSING_MESSAGE,
    }
