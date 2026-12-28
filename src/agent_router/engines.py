"""T27 转换引擎检测与安装指引。

检测四个转换引擎：ffmpeg / libreoffice / pandoc / pdf（PyMuPDF，缺了退回 Ghostscript）；
另检测 jadx（「看懂它」拆 APK 用的外部工具，不列入转换页的引擎列表）。
查找顺序：环境变量 → PATH → 固定安装路径 → python 包 pymupdf。

设计要点：
- 只用标准库，报错和提示都是中文
- 检测结果在进程内缓存，传 force=True 可强制重查（环境变量/PATH 变了也会自动重查）
- 版本号只读一次（子进程调用，超时 8 秒，失败不影响 found，只把版本留空）
- LibreOffice 在 Windows 上一律走 soffice.com，绝不用会弹窗卡死的 soffice.exe
- PyMuPDF 是 PDF 的首选后端，没有时才退回 gs 可执行文件
"""

from __future__ import annotations

import copy
import importlib
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

# 转换页只展示这 4 个转换引擎；jadx 是「看懂它」拆 APK 用的外部工具，不进转换列表
ENGINE_IDS = ("ffmpeg", "libreoffice", "pandoc", "pdf")
EXTRA_ENGINE_IDS = ("jadx",)
ALL_ENGINE_IDS = ENGINE_IDS + EXTRA_ENGINE_IDS

ENGINE_DISPLAY = {
    "ffmpeg": "FFmpeg",
    "libreoffice": "LibreOffice",
    "pandoc": "Pandoc",
    "pdf": "PDF（PyMuPDF）",
    "jadx": "jadx（APK 反编译）",
}

# 旧名字/别名统一归到四个引擎 id
ENGINE_ALIASES = {
    "gs": "pdf",
    "ghostscript": "pdf",
    "pymupdf": "pdf",
    "fitz": "pdf",
    "soffice": "libreoffice",
    "lo": "libreoffice",
    "jadx": "jadx",
}

ENGINE_ENV = {
    "ffmpeg": "AGENT_ROUTER_FFMPEG",
    "libreoffice": "AGENT_ROUTER_SOFFICE",
    "pandoc": "AGENT_ROUTER_PANDOC",
    "pdf": "AGENT_ROUTER_GS",
    "jadx": "AGENT_ROUTER_JADX",
}

# pandoc 额外支持一个库/可执行文件路径环境变量（兼容旧配置）
EXTRA_ENV = {
    "pandoc": ("AGENT_ROUTER_PANDOC_LIB",),
}

_OTHER_ENV_KEYS = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "AGENT_ROUTER_PANDOC_LIB",
    "AGENT_ROUTER_PANDOC_REFERENCE_DOC",
)

_ALL_ENV_KEYS = tuple(ENGINE_ENV.values()) + _OTHER_ENV_KEYS

INSTALL_COMMANDS = {
    "windows": {
        "ffmpeg": "winget install --id Gyan.FFmpeg -e",
        "libreoffice": "winget install --id TheDocumentFoundation.LibreOffice -e",
        "pandoc": "winget install --id JohnMacFarlane.Pandoc -e",
        "pdf": "pip install pymupdf",
        "jadx": "到 https://github.com/skylot/jadx/releases 下载 zip 解压，把 bin 目录加进 PATH",
    },
    "mac": {
        "ffmpeg": "brew install ffmpeg",
        "libreoffice": "brew install --cask libreoffice",
        "pandoc": "brew install pandoc",
        "pdf": "pip3 install pymupdf",
        "jadx": "brew install jadx",
    },
    "linux": {
        "ffmpeg": "sudo apt install ffmpeg",
        "libreoffice": "sudo apt install libreoffice",
        "pandoc": "sudo apt install pandoc",
        "pdf": "pip3 install pymupdf",
        "jadx": "sudo apt install jadx",
    },
}

VERSION_TIMEOUT = 8  # 秒

# 按「平台 + 环境变量 + 平台函数 + 检测的引擎集合」分别缓存
_CACHE: dict[tuple, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()


def current_platform(platform: str | None = None) -> str:
    """把 sys.platform / 测试传的字符串统一成 windows / mac / linux。"""
    raw = str(platform if platform is not None else sys.platform).strip().lower()
    if raw.startswith("win"):
        return "windows"
    if raw.startswith("darwin") or raw.startswith("mac"):
        return "mac"
    return "linux"


def normalize_engine(engine: Any) -> str:
    key = str(engine or "").strip().lower()
    key = ENGINE_ALIASES.get(key, key)
    return key if key in ALL_ENGINE_IDS else ""


def install_command(engine: Any, platform: str | None = None) -> str:
    """给某个引擎返回当前平台唯一一条可直接复制的安装命令。"""
    eng = normalize_engine(engine) or "pdf"
    plat = current_platform(platform)
    table = INSTALL_COMMANDS.get(plat) or INSTALL_COMMANDS["linux"]
    return table.get(eng, "")


def missing_message(engine: Any, platform: str | None = None) -> str:
    """缺引擎时的中文提示：说清缺哪个、给出安装命令、提醒重启。"""
    eng = normalize_engine(engine) or "pdf"
    cmd = install_command(eng, platform)
    display = ENGINE_DISPLAY.get(eng, str(engine))
    if eng == "pdf":
        return (
            f"没找到 PDF 引擎（你缺的是 PDF 引擎）。"
            f"PDF 需要 PyMuPDF：{cmd}，装完请重启 agent router 后再试。"
        )
    if eng == "jadx":
        return (
            f"没找到 jadx（APK 反编译引擎，你缺的是 jadx）。"
            f"分析 APK 需要 jadx，请先安装：{cmd}，装完请重启 agent router 后再试。"
        )
    return (
        f"没找到 {display}（你缺的是 {display} 引擎）。"
        f"请先安装：{cmd}，装完请重启 agent router 后再试。"
    )


def load_pymupdf():
    """加载 pymupdf 模块；没有就返回 None。"""
    try:
        return importlib.import_module("pymupdf")
    except Exception:
        return None


def pymupdf_version(mod: Any = None) -> str:
    module = mod if mod is not None else load_pymupdf()
    if module is None:
        return ""
    for attr in ("__version__", "VersionBind", "version"):
        val = getattr(module, attr, None)
        if val:
            return str(val).strip()
    return ""


# ---------------------------------------------------------------------------
# 路径候选
# ---------------------------------------------------------------------------


def _env_map(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _env_get(env: Mapping[str, str], key: str) -> str:
    try:
        return str(env.get(key) or "").strip()
    except Exception:
        return ""


def _home_path(home: str | os.PathLike | None, env: Mapping[str, str]) -> Path:
    if home is not None:
        return Path(str(home)).expanduser()
    raw = _env_get(env, "HOME") or _env_get(env, "USERPROFILE")
    if raw:
        return Path(raw).expanduser()
    return Path.home()


def _binary_names(kind: str, platform: str) -> list[str]:
    if kind == "ffmpeg":
        return ["ffmpeg.exe", "ffmpeg"] if platform == "windows" else ["ffmpeg"]
    if kind == "libreoffice":
        if platform == "windows":
            # 只用 soffice.com；soffice.exe 会弹窗卡死
            return ["soffice.com"]
        return ["soffice", "libreoffice"]
    if kind == "pandoc":
        return ["pandoc.exe", "pandoc"] if platform == "windows" else ["pandoc"]
    if kind == "pdf":  # Ghostscript 可执行文件
        if platform == "windows":
            return ["gswin64c.exe", "gswin32c.exe", "gs.exe"]
        return ["gs"]
    if kind == "jadx":
        if platform == "windows":
            return ["jadx.bat", "jadx.exe", "jadx"]
        return ["jadx"]
    return []


def _normalize_executable(path: str, kind: str, platform: str) -> str:
    """校正候选可执行文件路径，Windows 的 LibreOffice 强制换成 soffice.com。"""
    raw = str(path or "").strip()
    if not raw:
        return ""
    if kind == "libreoffice" and platform == "windows":
        p = Path(raw)
        if p.name.lower() == "soffice.exe":
            com = p.with_name("soffice.com")
            try:
                if com.is_file():
                    return str(com)
            except OSError:
                pass
            # 绝不能把 soffice.exe 交给调用方
            return ""
    return raw


def _resolve_from_value(
    raw: str,
    kind: str,
    platform: str,
    which_fn: Callable[[str], str | None] | None,
) -> str:
    """环境变量值可能是文件、目录或命令名。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    p = Path(text).expanduser()
    try:
        if p.is_file():
            return _normalize_executable(str(p), kind, platform)
        if p.is_dir():
            for name in _binary_names(kind, platform):
                for cand in (p / name, p / "bin" / name):
                    try:
                        if cand.is_file():
                            hit = _normalize_executable(str(cand), kind, platform)
                            if hit:
                                return hit
                    except OSError:
                        continue
    except OSError:
        pass
    if which_fn is not None:
        try:
            hit = which_fn(text)
        except Exception:
            hit = None
        if hit:
            return _normalize_executable(str(hit), kind, platform)
    return ""


def _glob_candidates(patterns: list[Path]) -> list[Path]:
    out: list[Path] = []
    for pattern in patterns:
        try:
            matches = sorted(pattern.parent.glob(pattern.name), reverse=True)
        except OSError:
            matches = []
        out.extend(matches)
    return out


def _fixed_candidates(
    kind: str,
    platform: str,
    env: Mapping[str, str],
    home: Path,
) -> list[str]:
    """固定安装路径（按优先级排序）。"""
    cands: list[Path | str] = []
    if kind == "ffmpeg":
        if platform == "windows":
            local = _env_get(env, "LOCALAPPDATA")
            local_dir = Path(local) if local else home / "AppData" / "Local"
            winget = local_dir / "Microsoft" / "WinGet" / "Packages"
            try:
                packages = sorted(winget.glob("Gyan.FFmpeg_*"), reverse=True)
            except OSError:
                packages = []
            for pkg in packages:
                try:
                    builds = sorted(pkg.glob("ffmpeg-*-full_build"), reverse=True)
                except OSError:
                    builds = []
                for build in builds:
                    cands.append(build / "bin" / "ffmpeg.exe")
                cands.append(pkg / "bin" / "ffmpeg.exe")
            links = local_dir / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
            cands.append(links)
            pf = _env_get(env, "ProgramFiles") or r"C:\Program Files"
            cands.append(Path(pf) / "ffmpeg" / "bin" / "ffmpeg.exe")
        elif platform == "mac":
            tools = home / ".hermes" / "tools"
            for d in _glob_candidates([tools / "ffmpeg-*"]):
                cands.extend([d / "ffmpeg", d / "bin" / "ffmpeg"])
        else:
            tools = home / ".hermes" / "tools"
            for d in _glob_candidates([tools / "ffmpeg-*"]):
                cands.extend([d / "ffmpeg", d / "bin" / "ffmpeg"])
            cands.extend([Path("/usr/bin/ffmpeg"), Path("/usr/local/bin/ffmpeg")])
    elif kind == "libreoffice":
        if platform == "windows":
            pf = _env_get(env, "ProgramFiles") or r"C:\Program Files"
            pf86 = _env_get(env, "ProgramFiles(x86)") or r"C:\Program Files (x86)"
            local = _env_get(env, "LOCALAPPDATA")
            cands.extend(
                [
                    Path(pf) / "LibreOffice" / "program" / "soffice.com",
                    Path(pf86) / "LibreOffice" / "program" / "soffice.com",
                ]
            )
            if local:
                cands.append(
                    Path(local) / "Programs" / "LibreOffice" / "program" / "soffice.com"
                )
        elif platform == "mac":
            cands.extend(
                [
                    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
                    home / "Applications/LibreOffice.app/Contents/MacOS/soffice",
                ]
            )
        else:
            cands.extend(
                [
                    Path("/usr/bin/soffice"),
                    Path("/usr/lib/libreoffice/program/soffice"),
                ]
            )
    elif kind == "pandoc":
        if platform == "windows":
            local = _env_get(env, "LOCALAPPDATA")
            pf = _env_get(env, "ProgramFiles") or r"C:\Program Files"
            cands.append(home / "bin" / "pandoc.exe")
            if local:
                cands.append(Path(local) / "Pandoc" / "pandoc.exe")
            cands.append(Path(pf) / "Pandoc" / "pandoc.exe")
        elif platform == "mac":
            cands.extend(
                [
                    home / ".local/bin/pandoc",
                    home / "bin/pandoc",
                    Path("/opt/homebrew/bin/pandoc"),
                    Path("/usr/local/bin/pandoc"),
                ]
            )
        else:
            cands.extend(
                [
                    home / ".local/bin/pandoc",
                    Path("/usr/bin/pandoc"),
                    Path("/usr/local/bin/pandoc"),
                ]
            )
    elif kind == "pdf":
        if platform == "windows":
            pf = _env_get(env, "ProgramFiles") or r"C:\Program Files"
            gs_root = Path(pf) / "gs"
            for d in _glob_candidates([gs_root / "*"]):
                cands.extend(
                    [
                        d / "bin" / "gswin64c.exe",
                        d / "bin" / "gswin32c.exe",
                    ]
                )
        elif platform == "mac":
            cands.extend(
                [
                    Path("/opt/homebrew/bin/gs"),
                    Path("/usr/local/bin/gs"),
                ]
            )
        else:
            cands.extend([Path("/usr/bin/gs"), Path("/usr/local/bin/gs")])
    elif kind == "jadx":
        if platform == "windows":
            local = _env_get(env, "LOCALAPPDATA")
            cands.append(home / "bin" / "jadx.bat")
            if local:
                cands.append(Path(local) / "jadx" / "bin" / "jadx.bat")
        elif platform == "mac":
            cands.extend(
                [
                    Path("/opt/homebrew/bin/jadx"),
                    Path("/usr/local/bin/jadx"),
                    home / "bin" / "jadx",
                    home / ".local/bin/jadx",
                ]
            )
        else:
            cands.extend(
                [
                    Path("/usr/bin/jadx"),
                    Path("/usr/local/bin/jadx"),
                    home / ".local/bin/jadx",
                ]
            )

    out: list[str] = []
    seen: set[str] = set()
    for item in cands:
        text = str(item)
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


# ---------------------------------------------------------------------------
# 版本号
# ---------------------------------------------------------------------------


def _version_args(kind: str) -> list[str]:
    if kind == "ffmpeg":
        return ["-version"]
    if kind == "libreoffice":
        return ["--version"]
    if kind == "pandoc":
        return ["--version"]
    return ["--version"]


def _parse_version(kind: str, text: str) -> str:
    body = str(text or "")
    if not body.strip():
        return ""
    if kind == "ffmpeg":
        m = re.search(r"ffmpeg\s+version\s+([^\s]+)", body, re.I)
        if m:
            return m.group(1).strip()
    elif kind == "libreoffice":
        m = re.search(r"LibreOffice\s+([0-9][0-9A-Za-z.\-]*)", body, re.I)
        if m:
            return m.group(1).strip()
    elif kind == "pandoc":
        m = re.search(r"pandoc(?:\.exe)?\s+(?:v)?([0-9][^\s]*)", body, re.I)
        if m:
            return m.group(1).strip()
    elif kind == "pdf":
        m = re.search(r"([0-9]+(?:\.[0-9]+)+)", body)
        if m:
            return m.group(1)
    elif kind == "jadx":
        m = re.search(r"([0-9]+(?:\.[0-9]+)+)", body)
        if m:
            return m.group(1)
    m = re.search(r"([0-9]+(?:\.[0-9]+)+)", body)
    return m.group(1) if m else ""


def _probe_version(
    exe: str,
    kind: str,
    version_runner: Callable | None = None,
) -> str:
    """读版本号，只读一次；任何失败都返回空字符串，不抛错。"""
    cmd = [exe] + _version_args(kind)
    try:
        if version_runner is not None:
            try:
                res = version_runner(exe, kind)
            except TypeError:
                res = version_runner(cmd)
        else:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=VERSION_TIMEOUT,
                shell=False,
            )
    except Exception:
        return ""
    if isinstance(res, str):
        return _parse_version(kind, res)
    if isinstance(res, (tuple, list)):
        text = " ".join(str(x) for x in res if x is not None)
        return _parse_version(kind, text)
    if isinstance(res, dict):
        text = res.get("stdout") or res.get("output") or res.get("text") or ""
        return _parse_version(kind, str(text))
    raw = getattr(res, "stdout", None) or getattr(res, "stderr", None) or ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    return _parse_version(kind, str(raw))


# ---------------------------------------------------------------------------
# 检测主逻辑
# ---------------------------------------------------------------------------


def _detect_one(
    kind: str,
    platform: str,
    env: Mapping[str, str],
    home: Path,
    which_fn: Callable[[str], str | None] | None,
    probe_version: bool,
    version_runner: Callable | None,
) -> dict[str, Any]:
    display = ENGINE_DISPLAY[kind]
    cmd = install_command(kind, platform)
    found_path = ""
    source = ""
    backend = ""

    # 1) 环境变量
    env_names = [ENGINE_ENV[kind]] + list(EXTRA_ENV.get(kind, ()))
    for env_name in env_names:
        raw = _env_get(env, env_name)
        if not raw:
            continue
        hit = _resolve_from_value(raw, kind, platform, which_fn)
        if hit:
            found_path = hit
            source = "env"
            break

    # 2) PATH
    if not found_path and which_fn is not None:
        for name in _binary_names(kind, platform):
            try:
                hit = which_fn(name)
            except Exception:
                hit = None
            if hit:
                norm = _normalize_executable(str(hit), kind, platform)
                if norm:
                    found_path = norm
                    source = "path"
                    break

    # 3) 固定安装路径
    if not found_path:
        for cand in _fixed_candidates(kind, platform, env, home):
            try:
                if Path(cand).is_file():
                    norm = _normalize_executable(cand, kind, platform)
                    if norm:
                        found_path = norm
                        source = "fixed"
                        break
            except OSError:
                continue

    # 4) PDF 还可以用 python 包 pymupdf
    pymupdf_mod = None
    if kind == "pdf":
        pymupdf_mod = load_pymupdf()
        if not found_path and pymupdf_mod is not None:
            mod_file = getattr(pymupdf_mod, "__file__", "") or "pymupdf"
            found_path = str(mod_file)
            source = "package"
            backend = "pymupdf"
        elif found_path:
            # 只要装了 PyMuPDF，实际转换优先用它；但报告的路径/来源仍按查找顺序
            backend = "pymupdf" if pymupdf_mod is not None else "gs"

    found = bool(found_path)
    version = ""
    if found:
        if kind == "pdf" and source == "package":
            version = pymupdf_version(pymupdf_mod)
        elif probe_version:
            version = _probe_version(found_path, kind, version_runner)

    if found:
        if kind == "pdf" and backend == "pymupdf":
            msg = f"已找到 {display}：{found_path}"
        else:
            msg = f"已找到 {display}：{found_path}"
        if version:
            msg += f"（版本 {version}）"
    else:
        msg = missing_message(kind, platform)

    info: dict[str, Any] = {
        "found": found,
        "path": found_path if found else "",
        "version": version,
        "source": source if found else "",
        "display_name": display,
        "status_text": "已找到" if found else "没找到",
        "mark": "✓" if found else "✗",
        "install_command": cmd,
        "install_hint": cmd,
        "message": msg,
    }
    if kind == "pdf":
        info["backend"] = backend if found else ""
    return info


def _cache_key(
    platform_raw: str | None,
    env: Mapping[str, str] | None,
    home: Any,
    which_fn: Callable | None,
    version_runner: Callable | None,
    probe_version: bool,
    kinds: tuple[str, ...] = ENGINE_IDS,
) -> tuple:
    env_map = _env_map(env)
    env_snapshot = tuple((key, _env_get(env_map, key)) for key in _ALL_ENV_KEYS)
    return (
        current_platform(platform_raw),
        env_snapshot,
        str(home) if home is not None else "",
        id(which_fn) if which_fn is not None else None,
        id(version_runner) if version_runner is not None else None,
        bool(probe_version),
        env is not None,
        tuple(kinds),
    )


def clear_engine_cache() -> None:
    """测试或需要强制刷新时清空进程内缓存。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def _detect_kinds(
    kinds: tuple[str, ...],
    force: bool = False,
    *,
    platform: str | None = None,
    which: Callable | None = None,
    env: Mapping[str, str] | None = None,
    home: str | os.PathLike | None = None,
    version_runner: Callable | None = None,
    probe_version: bool = True,
) -> dict[str, dict[str, Any]]:
    """按给定引擎集合检测，沿用同一套缓存、查找顺序和缺引擎提示。"""
    plat = current_platform(platform)
    env_map = _env_map(env)
    key = _cache_key(
        platform, env, home, which, version_runner, probe_version, kinds
    )
    if not force:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached is not None:
                return copy.deepcopy(cached)

    which_fn = which if which is not None else shutil.which
    home_path = _home_path(home, env_map)
    result: dict[str, dict[str, Any]] = {}
    for kind in kinds:
        result[kind] = _detect_one(
            kind,
            plat,
            env_map,
            home_path,
            which_fn,
            probe_version,
            version_runner,
        )
    with _CACHE_LOCK:
        _CACHE[key] = copy.deepcopy(result)
    return result


def detect_engines(
    force: bool = False,
    *,
    platform: str | None = None,
    which: Callable | None = None,
    env: Mapping[str, str] | None = None,
    home: str | os.PathLike | None = None,
    version_runner: Callable | None = None,
    probe_version: bool = True,
) -> dict[str, dict[str, Any]]:
    """检测四个转换引擎，返回 {ffmpeg, libreoffice, pandoc, pdf}。

    - 查找顺序：环境变量 → PATH → 固定路径 → python 包 pymupdf
    - 结果按「平台 + 相关环境变量 + PATH」缓存在进程内；force=True 强制重查
    - which 默认 shutil.which，测试可以注入假函数
    - version_runner(exe, kind) 可注入假版本输出，避免测试起子进程
    """
    return _detect_kinds(
        ENGINE_IDS,
        force=force,
        platform=platform,
        which=which,
        env=env,
        home=home,
        version_runner=version_runner,
        probe_version=probe_version,
    )


def detect_engine(
    engine: Any,
    force: bool = False,
    *,
    platform: str | None = None,
    which: Callable | None = None,
    env: Mapping[str, str] | None = None,
    home: str | os.PathLike | None = None,
    version_runner: Callable | None = None,
    probe_version: bool = True,
) -> dict[str, Any]:
    """检测单个引擎（含 jadx 这类非转换引擎），复用同一套缓存与提示。"""
    eng = normalize_engine(engine)
    if not eng:
        return {
            "found": False,
            "path": "",
            "version": "",
            "source": "",
            "display_name": str(engine),
            "status_text": "没找到",
            "mark": "✗",
            "install_command": "",
            "install_hint": "",
            "message": f"不认识的引擎：{engine}",
        }
    kinds = ENGINE_IDS if eng in ENGINE_IDS else (eng,)
    result = _detect_kinds(
        kinds,
        force=force,
        platform=platform,
        which=which,
        env=env,
        home=home,
        version_runner=version_runner,
        probe_version=probe_version,
    )
    return result.get(eng, {})


def engine_info(engine: Any, force: bool = False) -> dict[str, Any]:
    """按引擎名取单个检测结果。"""
    return detect_engine(engine, force=force)


def engines_api_payload(force: bool = False) -> dict[str, Any]:
    """给 GET /api/engines 用的中文结构。"""
    detected = detect_engines(force=force)
    platform = current_platform()
    platform_label = {
        "windows": "Windows 系统",
        "mac": "macOS 系统",
        "linux": "Linux 系统",
    }.get(platform, "未知系统")
    items: list[dict[str, Any]] = []
    found: list[str] = []
    missing: list[str] = []
    for eid in ENGINE_IDS:
        info = dict(detected.get(eid) or {})
        info["id"] = eid
        info["name"] = ENGINE_DISPLAY[eid]
        items.append(info)
        if info.get("found"):
            found.append(eid)
        else:
            missing.append(eid)

    if missing:
        missing_names = "、".join(ENGINE_DISPLAY[eid] for eid in missing)
        message = (
            f"检测完成：已找到 {len(found)} 个引擎，缺少 {len(missing)} 个"
            f"（{missing_names}）。按提示安装后请重启 agent router。"
        )
    else:
        message = "检测完成：四个转换引擎都已找到。"

    return {
        "ok": True,
        "platform": platform,
        "platform_label": platform_label,
        "engines": detected,
        "items": items,
        "found": found,
        "missing": missing,
        "found_count": len(found),
        "missing_count": len(missing),
        "message": message,
    }


# ---------------------------------------------------------------------------
# LibreOffice / PDF 辅助
# ---------------------------------------------------------------------------


def libreoffice_user_installation(
    profile_dir: str | os.PathLike,
    platform: str | None = None,
) -> str:
    """生成 LibreOffice 私有用户配置参数，避免多个任务互抢配置目录。"""
    raw = str(Path(str(profile_dir)).expanduser().resolve())
    plat = current_platform(platform)
    if plat == "windows":
        # Windows 用 file:///D:/... 这种写法
        body = raw.replace("\\", "/")
        if re.match(r"^[A-Za-z]:", body):
            uri = "file:///" + body
        else:
            uri = "file:///" + body.lstrip("/")
    else:
        body = raw.replace("\\", "/")
        uri = "file://" + (body if body.startswith("/") else "/" + body)
    # 路径里有空格或中文时按 URI 规则转义，但保留 : / 便于 LibreOffice 识别盘符
    try:
        from urllib.parse import quote

        prefix = "file:///"
        if uri.startswith(prefix):
            rest = uri[len(prefix):]
            uri = prefix + quote(rest, safe="/:")
    except Exception:
        pass
    return "-env:UserInstallation=" + uri


def libreoffice_executable() -> str:
    """返回当前可用的 LibreOffice 可执行文件，Windows 保证是 soffice.com。"""
    info = detect_engines().get("libreoffice") or {}
    if info.get("found") and info.get("path"):
        return str(info["path"])
    return ""


def resolve_pdf_backend(force: bool = False) -> dict[str, Any]:
    """返回当前 PDF 实际使用的后端：pymupdf 优先，其次 gs，都没有返回空。"""
    mod = load_pymupdf()
    if mod is not None:
        mod_file = getattr(mod, "__file__", "") or "pymupdf"
        return {
            "backend": "pymupdf",
            "path": str(mod_file),
            "version": pymupdf_version(mod),
            "module": mod,
        }
    info = detect_engines(force=force).get("pdf") or {}
    if info.get("found"):
        return {
            "backend": "gs",
            "path": str(info.get("path") or ""),
            "version": str(info.get("version") or ""),
            "module": None,
        }
    return {"backend": "", "path": "", "version": "", "module": None}
