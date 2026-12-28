"""T47 回复文字语音播报：Markdown 清理（纯函数）+ 跨平台系统 TTS 进程管理。

设计约束：
- 只用标准库；界面文案和报错都是中文。
- 播报走服务端本地进程，不依赖浏览器的 speechSynthesis（pywebview 里不一定有）。
  macOS  : say -v Tingting（找不到 Tingting 中文嗓音就退回 say）
  Windows: powershell + System.Speech.Synthesis.SpeechSynthesizer
  Linux  : espeak-ng / espeak（没有就返回中文提示）
- 要念的文本一律从 stdin 传给子进程，绝不拼进命令行，避免引号/换行/命令符号注入。
- 播报是长进程，启动后立刻返回；写 stdin 和等待进程结束都在后台线程里做，不卡 web 服务。
- 一次只念一条：新请求先停掉旧的再启动新的。
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Callable

# 接口允许的最大输入长度（原始文本，按字符数算）
MAX_INPUT_CHARS = 2000
# 清理后真正送去念的最大长度
MAX_SPEAK_CHARS = 1200
# 清理后超长时追加的提示
TRUNCATE_SUFFIX = "（后面还长，先念这么多）"
# 没有任何可用语音工具时的统一中文提示
NO_TTS_MESSAGE = "这台机器上没有可用的语音播报（需要先装 espeak 或类似工具）"

# 短代码块规则：不超过 3 行且总字符数不超过 120 时直接念内容；
# 超过这个大小就换成「（代码块，N 行，不念）」提示，避免把整段代码念出来。
SHORT_CODE_MAX_LINES = 3
SHORT_CODE_MAX_CHARS = 120

_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
# 行内 Markdown 处理
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_REF_LINK_RE = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_AUTOLINK_RE = re.compile(r"<https?://[^>]+>", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`+([^`]*)`+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_UNDERSCORE_BOLD_RE = re.compile(r"__([^_]+)__")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*")
_HEADING_TAIL_RE = re.compile(r"\s*#+\s*$")
_BLOCKQUOTE_RE = re.compile(r"^\s*(?:>\s*)+")
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
_HAS_SPEAKABLE_CHAR_RE = re.compile(r"[0-9A-Za-z㐀-䶿一-鿿]")
_SPACES_RE = re.compile(r"[ \t　]+")


class NoTTSError(Exception):
    """本机找不到可用的语音播报工具。"""


def _is_table_separator(line: str) -> bool:
    text = line.strip()
    if "|" not in text:
        return False
    cells = [c.strip() for c in text.strip("|").split("|")]
    if not cells:
        return False
    return all(_TABLE_SEP_CELL_RE.match(cell) for cell in cells if cell != "") and any(
        cell for cell in cells
    )


def _looks_like_table(line: str) -> bool:
    if "|" not in line:
        return False
    stripped = line.strip()
    if not stripped:
        return False
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    if len(cells) >= 2:
        return True
    # 单列表格 | 内容 | 也算表格
    return stripped.startswith("|") and stripped.endswith("|")


def _clean_inline(text: str) -> str:
    """清掉一行里的链接、加粗、行内代码等行内 Markdown，URL 不念。"""
    line = text
    # 图片：有 alt 就留 alt，没有就不念
    line = _IMAGE_RE.sub(lambda m: m.group(1).strip(), line)
    # 链接：只留链接文字，去掉 URL
    line = _LINK_RE.sub(lambda m: m.group(1).strip(), line)
    line = _REF_LINK_RE.sub(lambda m: m.group(1).strip(), line)
    # 尖括号自动链接和裸链接直接去掉
    line = _AUTOLINK_RE.sub("", line)
    line = _BARE_URL_RE.sub("", line)
    # 行内代码去掉反引号，保留内容
    line = _INLINE_CODE_RE.sub(lambda m: m.group(1), line)
    # HTML 标签去掉
    line = _HTML_TAG_RE.sub("", line)
    # 加粗 / 斜体 / 删除线
    line = _BOLD_RE.sub(lambda m: m.group(1), line)
    line = _UNDERSCORE_BOLD_RE.sub(lambda m: m.group(1), line)
    line = _ITALIC_RE.sub(lambda m: m.group(1), line)
    line = line.replace("**", "").replace("__", "").replace("~~", "")
    line = _SPACES_RE.sub(" ", line).strip()
    return line


def _clean_table_line(line: str) -> str:
    """表格一行：按列拆开，用顿号连读。"""
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    cleaned = [_clean_inline(cell) for cell in cells if cell.strip()]
    cleaned = [cell for cell in cleaned if cell]
    return "、".join(cleaned)


def _is_symbol_only(line: str) -> bool:
    """没有汉字/字母/数字的纯符号行（如 ---、***、===）。"""
    return not _HAS_SPEAKABLE_CHAR_RE.search(line)


def clean_markdown_for_speech(text: str) -> str:
    """把 Markdown 清理成适合朗读的纯文字（不截断）。

    规则：
    - 代码围栏 ``` / ~~~：短代码块（<=3 行且 <=120 字）念内容；
      长代码块换成「（代码块，N 行，不念）」。
    - 标题去掉 #，引用去掉 >，列表去掉 - / 1. 前缀。
    - 链接只留文字去掉 URL，图片留 alt 文字。
    - 加粗 **、__、斜体 *、行内代码反引号、HTML 标签都去掉。
    - 表格每行按列拆开用顿号「、」连读，分隔行 |---|---| 跳过。
    - 纯符号行（---、***、=== 等）删掉。
    """
    if not isinstance(text, str) or not text:
        return ""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    total = len(raw_lines)
    while i < total:
        line = raw_lines[i]
        fence = _FENCE_OPEN_RE.match(line)
        if fence:
            marker = fence.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            code_lines: list[str] = []
            i += 1
            while i < total:
                close = _FENCE_OPEN_RE.match(raw_lines[i])
                if close:
                    cm = close.group(1)
                    # 闭合围栏：同一种字符且长度不短于开头，后面没有多余内容
                    if cm[0] == fence_char and len(cm) >= fence_len and not close.group(2).strip():
                        i += 1
                        break
                code_lines.append(raw_lines[i])
                i += 1
            # 去掉首尾空行后再判断行数和长度
            while code_lines and not code_lines[0].strip():
                code_lines.pop(0)
            while code_lines and not code_lines[-1].strip():
                code_lines.pop()
            code_text = "\n".join(code_lines).strip()
            if (
                len(code_lines) <= SHORT_CODE_MAX_LINES
                and len(code_text) <= SHORT_CODE_MAX_CHARS
            ):
                if code_text:
                    out.append(code_text)
            else:
                out.append(f"（代码块，{len(code_lines)} 行，不念）")
            continue

        i += 1
        if _is_table_separator(line):
            continue
        if _looks_like_table(line):
            table_text = _clean_table_line(line)
            if table_text and not _is_symbol_only(table_text):
                out.append(table_text)
            continue

        cleaned = line
        # 标题、引用、列表前缀
        if _HEADING_RE.match(cleaned) and cleaned.lstrip().startswith("#"):
            cleaned = _HEADING_RE.sub("", cleaned, count=1)
            cleaned = _HEADING_TAIL_RE.sub("", cleaned)
        cleaned = _BLOCKQUOTE_RE.sub("", cleaned, count=1)
        cleaned = _LIST_MARKER_RE.sub("", cleaned, count=1)
        cleaned = _clean_inline(cleaned)
        if not cleaned:
            continue
        if _is_symbol_only(cleaned):
            continue
        out.append(cleaned)
    return "\n".join(out).strip()


def truncate_spoken_text(text: str, max_chars: int = MAX_SPEAK_CHARS) -> str:
    """超过 max_chars 时截断并追加中文提示。"""
    if not text:
        return ""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + TRUNCATE_SUFFIX


def clean_for_speech(text: str, max_chars: int = MAX_SPEAK_CHARS) -> str:
    """清理 Markdown 并截断到适合朗读的长度（纯函数，无副作用）。"""
    return truncate_spoken_text(clean_markdown_for_speech(text), max_chars=max_chars)


# ---------------------------------------------------------------------------
# 跨平台 TTS 命令构造（文本走 stdin，命令本身固定）
# ---------------------------------------------------------------------------

def _mac_has_tingting(say_path: str) -> bool:
    """检测 macOS 是否装了 Tingting 中文嗓音；检测失败就退回默认 say。"""
    try:
        proc = subprocess.run(
            [say_path, "-v", "?"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
    except Exception:
        return False
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    return bool(re.search(r"\bTingting\b", output, re.IGNORECASE))


WIN_RATE = 1
# PowerShell 从 stdin 按 UTF-8 读文本，再用 System.Speech 念；文本不拼进命令。
WIN_PS_SCRIPT = (
    "$stdin=[Console]::OpenStandardInput();"
    "$reader=New-Object System.IO.StreamReader($stdin,[System.Text.Encoding]::UTF8);"
    "$text=$reader.ReadToEnd();"
    "Add-Type -AssemblyName System.Speech;"
    "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    f"$s.Rate={WIN_RATE};"
    "$s.Speak($text)"
)


def build_tts_command(
    platform_name: str | None = None,
    which: Callable[[str], str | None] | None = None,
) -> tuple[list[str], str]:
    """返回 (命令列表, 引擎标记)；找不到任何 TTS 工具时抛 NoTTSError（中文）。"""
    plat = platform_name if platform_name is not None else sys.platform
    finder = which or shutil.which
    if plat == "darwin":
        say = finder("say")
        if not say:
            raise NoTTSError(NO_TTS_MESSAGE)
        if _mac_has_tingting(say):
            return [say, "-v", "Tingting"], "say"
        return [say], "say"
    if plat.startswith("win"):
        ps = finder("powershell") or finder("powershell.exe") or finder("pwsh")
        if not ps:
            raise NoTTSError(NO_TTS_MESSAGE)
        return [ps, "-NoProfile", "-Command", WIN_PS_SCRIPT], "powershell"
    # Linux 及其他类 Unix：espeak-ng / espeak 从 stdin 读文本
    for name in ("espeak-ng", "espeak"):
        path = finder(name)
        if path:
            return [path, "--stdin"], name
    raise NoTTSError(NO_TTS_MESSAGE)


# ---------------------------------------------------------------------------
# 播报进程管理
# ---------------------------------------------------------------------------

def _kill_process_tree(proc: subprocess.Popen) -> None:
    """停掉播报进程（POSIX 杀进程组，Windows 直接结束进程），不阻塞调用方。"""
    try:
        if proc.poll() is not None:
            return
    except Exception:
        pass
    if os.name == "nt":
        try:
            proc.kill()
        except Exception:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass

    def _late_kill() -> None:
        time.sleep(0.5)
        try:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    proc.kill()
        except Exception:
            pass

    threading.Thread(target=_late_kill, daemon=True).start()


class SpeechPlayer:
    """一次只念一条：管理当前 TTS 子进程，新请求先停旧的。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._message_id = ""
        self._engine = ""
        self._started_at = 0.0

    def stop(self) -> bool:
        """停止当前播报；没在念也返回成功（幂等）。返回值表示之前是否在念。"""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._message_id = ""
            self._engine = ""
            self._started_at = 0.0
        if proc is None:
            return False
        was_playing = False
        try:
            was_playing = proc.poll() is None
        except Exception:
            was_playing = True
        _kill_process_tree(proc)
        return was_playing

    def _feed_stdin(self, proc: subprocess.Popen, data: bytes) -> None:
        """后台线程：把文本写进 stdin 并关闭，然后等进程结束。"""
        try:
            if proc.stdin is not None:
                proc.stdin.write(data)
                proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            proc.wait()
        except Exception:
            pass
        with self._lock:
            if self._proc is proc:
                self._proc = None
                self._message_id = ""
                self._engine = ""
                self._started_at = 0.0

    def start(self, text: str, message_id: str = "") -> dict:
        """开始播报清理后的文本；启动后立刻返回，不等念完。"""
        data = (text or "").encode("utf-8")
        # 先确认命令可用（失败时不打断正在念的旧内容），再停旧的起新的
        command, engine = build_tts_command()
        self.stop()
        popen_kwargs: dict = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name != "nt":
            # POSIX 下单独进程组，停止时整组 kill（Windows 用 proc.kill）
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(command, **popen_kwargs)
        with self._lock:
            self._proc = proc
            self._message_id = str(message_id or "")
            self._engine = engine
            self._started_at = time.time()
        threading.Thread(
            target=self._feed_stdin,
            args=(proc, data),
            daemon=True,
            name="ar-speech-feed",
        ).start()
        return {"engine": engine, "pid": getattr(proc, "pid", 0)}

    def status(self) -> dict:
        """查询当前是否正在播报。"""
        with self._lock:
            proc = self._proc
            message_id = self._message_id
            engine = self._engine
            started_at = self._started_at
        playing = False
        if proc is not None:
            try:
                playing = proc.poll() is None
            except Exception:
                playing = False
        if not playing and proc is not None:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._message_id = ""
                    self._engine = ""
                    self._started_at = 0.0
        return {
            "ok": True,
            "playing": bool(playing),
            "message_id": message_id if playing else "",
            "engine": engine if playing else "",
            "started_at": started_at if playing else 0.0,
        }


_PLAYER = SpeechPlayer()


def play_text(text: str, message_id: str = "") -> dict:
    """清理 + 截断 + 启动播报（由接口层调用）。

    返回结构：
      {"ok": True, "playing": True, "engine": ..., "message_id": ...,
       "spoken_text": ..., "chars": N, "truncated": bool,
       "input_truncated": bool, "message": "中文说明"}
    文本超过 MAX_INPUT_CHARS 先截断；清理后超过 MAX_SPEAK_CHARS 再截断。
    text 不是字符串或清理后为空时抛 ValueError（中文）。
    """
    if not isinstance(text, str):
        raise ValueError("要播报的文本必须是字符串")
    raw = text
    input_truncated = False
    if len(raw) > MAX_INPUT_CHARS:
        raw = raw[:MAX_INPUT_CHARS]
        input_truncated = True
    cleaned_full = clean_markdown_for_speech(raw)
    speech_truncated = len(cleaned_full) > MAX_SPEAK_CHARS
    spoken = truncate_spoken_text(cleaned_full, MAX_SPEAK_CHARS)
    if not spoken.strip():
        raise ValueError("没有可播报的文字")
    info = _PLAYER.start(spoken, message_id=message_id)
    truncated = bool(input_truncated or speech_truncated)
    if input_truncated and speech_truncated:
        note = (
            f"文本超过 {MAX_INPUT_CHARS} 字，已截断；"
            f"播报内容也只念前 {MAX_SPEAK_CHARS} 字，后面还长，先念这么多"
        )
    elif input_truncated:
        note = f"文本超过 {MAX_INPUT_CHARS} 字，已截断"
    elif speech_truncated:
        note = f"内容较长，只念前 {MAX_SPEAK_CHARS} 字，后面还长，先念这么多"
    else:
        note = f"开始播报（共 {len(spoken)} 字）"
    return {
        "ok": True,
        "playing": True,
        "engine": info.get("engine", ""),
        "message_id": str(message_id or ""),
        "spoken_text": spoken,
        "chars": len(spoken),
        "truncated": truncated,
        "input_truncated": input_truncated,
        "message": note,
    }


def stop() -> bool:
    """停止当前播报（幂等）。"""
    return _PLAYER.stop()


def status() -> dict:
    """当前播报状态。"""
    return _PLAYER.status()


atexit.register(lambda: _PLAYER.stop())
