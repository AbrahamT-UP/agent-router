"""T16 原始人腔说话档位：四档提示词、保护清单、本地兜底精简与配置读写。

四档键名和中文名固定：
  normal 正常（默认，不加任何约束）
  brief  简明（去客套、去重复，短句，能一句说清就一句）
  terse  极简（只留结论和下一步，不分点不铺垫，像电报）
  wenyan 文言文（文言白话腔，简短古雅，也就是「原始人腔」那一档）

设计约束：
- 只用标准库；提示词和报错都是中文。
- normal 档提示词为空字符串，不改任务提示词一个字节，也不调用本地精简函数。
- 代码块、行内代码、命令行、文件路径、报错信息、数字一律原样保留；
  wenyan 档只换提示词，不做本地过滤（古雅腔交给模型）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import config as cfgmod

# 固定档位定义（顺序即界面展示顺序）
LEVELS: tuple[dict[str, str], ...] = (
    {"key": "normal", "name": "正常", "desc": "默认档位，不加额外约束，跟以前一样"},
    {"key": "brief", "name": "简明", "desc": "去客套、去重复，短句，能一句说清就一句"},
    {"key": "terse", "name": "极简", "desc": "只留结论和下一步，不分点不铺垫，像电报"},
    {"key": "wenyan", "name": "文言文", "desc": "文言白话腔，简短古雅（原始人腔那一档）"},
)
LEVEL_KEYS = tuple(item["key"] for item in LEVELS)
LEVEL_NAMES = {item["key"]: item["name"] for item in LEVELS}
DEFAULT_LEVEL = "normal"

# 保护清单：写进提示词，也供校验函数使用
PROTECTED_KINDS = ("代码块", "命令行", "文件路径", "报错信息", "数字")
PROTECTED_HINT = "不能动的内容：代码块、命令行、文件路径、报错信息、数字，一律照原样写，不改写、不翻译、不省略。"

# 每档的提示词正文；normal 为空，不改任务提示词
_PROMPT_STYLE = {
    "brief": "去掉客套和重复，用短句，能一句说清就一句。",
    "terse": "只留结论和下一步，不分点、不铺垫，像电报一样。",
    "wenyan": "用简短古雅的文言白话腔答复（原始人腔这一档）。",
}


def normalize_level(value: Any, *, strict: bool = False) -> str:
    """把档位名整理成固定键名；strict=True 时非法值抛中文 ValueError。"""
    raw = str(value or "").strip().lower()
    if raw in LEVEL_KEYS:
        return raw
    if strict:
        names = "、".join(f"{item['name']}（{item['key']}）" for item in LEVELS)
        raise ValueError(f"不支持的说话档位：{value!r}，可选：{names}")
    return DEFAULT_LEVEL


def levels_info() -> list[dict[str, str]]:
    """给接口返回的档位列表：[{key,name,desc}...]。"""
    return [dict(item) for item in LEVELS]


def level_name(level: Any) -> str:
    return LEVEL_NAMES.get(normalize_level(level), "正常")


def prompt_for(level: Any) -> str:
    """生成要追加到任务提示词末尾的风格段；normal 返回空字符串。"""
    key = normalize_level(level)
    if key == "normal":
        return ""
    name = LEVEL_NAMES[key]
    return (
        f"【说话档位：{name}】\n"
        f"回复按{name}风格，长话短说，但代码、命令、文件名、报错原文一律原样别改、别翻译、别省略。\n"
        f"{_PROMPT_STYLE[key]}\n"
        f"{PROTECTED_HINT}"
    )


def apply_prompt(prompt: str, level: Any) -> str:
    """按档位把风格段拼到任务提示词末尾；normal 时原样返回（字节不变）。"""
    key = normalize_level(level)
    if key == "normal":
        return prompt
    text = prompt or ""
    style = prompt_for(key)
    if not style:
        return prompt
    if text:
        return text + "\n\n" + style
    return style


# ---------------------------------------------------------------------------
# 保护清单识别：代码块 / 行内代码 / 命令行 / 文件路径 / 报错 / 数字
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_INLINE_CODE_RE = re.compile(r"(`+[^`\n]*?`+)")
_COMMAND_NAMES = (
    "sudo|python3?|py|pip3?|npm|npx|yarn|pnpm|node|git|cd|ls|dir|cat|type|echo|"
    "curl|wget|bash|sh|zsh|powershell|cmd|docker|ssh|scp|rsync|tar|make|cmake|"
    "pytest|unittest|export|set|mkdir|rm|del|cp|copy|mv|move|grep|rg|sed|awk|"
    "find|chmod|chown|systemctl|brew|apt|apt-get|winget"
)
_COMMAND_LINE_RE = re.compile(
    r"^\s*(?:[$>#]\s+|\S+@\S+[:>]\s+|PS\s+[^>]*>\s*|[A-Za-z]:\\[^>]*>\s+)"
    r"|^\s*(?:sudo\s+)?(?:" + _COMMAND_NAMES + r")\b",
    re.IGNORECASE,
)
_PATH_RE = re.compile(
    r"(?:^|[\s'\"(<])(?:~|\.{1,2})?(?:/[\w.@+\-]+){2,}"
    r"|(?:^|[\s'\"(<])(?:[\w.@+\-]+/)+[\w.@+\-]+(?:\.[\w]+)?"
    r"|(?:^|[\s'\"(<])[A-Za-z]:\\[^\s'\"<>|]+"
    r"|(?:^|[\s'\"(<])[\w.\-]+\.(?:py|pyi|js|mjs|cjs|ts|tsx|jsx|json|jsonl|md|txt|"
    r"css|scss|html|htm|sh|bash|zsh|bat|cmd|ps1|yaml|yml|toml|ini|cfg|conf|log|"
    r"xml|sql|csv|tsv|lock|c|cc|cpp|h|hpp|java|kt|go|rs|rb|php|vue|svg|png|jpg|"
    r"jpeg|gif|zip|tar|gz|exe|dll|so|dylib)(?:$|[\s'\"):;,，。；：])",
    re.IGNORECASE,
)
_ERROR_LINE_RE = re.compile(
    r"^\s*Traceback \(most recent call last\)"
    r"|^\s*File \".+\", line \d+"
    r"|^\s*(?:[A-Za-z_][\w.]*)?(?:Error|Exception|Warning)\s*:"
    r"|^\s*[A-Za-z_][\w.]*(?:Error|Exception)\b"
    r"|^\s*(?:E|FAILED|ERROR|FAIL)\b"
    r"|^\s*npm ERR!"
    r"|^\s*at\s+\S.*\(.*:\d+:\d+\)"
    r"|\b(?:ENOENT|EACCES|EPERM|ECONNREFUSED|ETIMEDOUT|ModuleNotFoundError|"
    r"ImportError|SyntaxError|TypeError|ValueError|KeyError|IndexError|"
    r"AttributeError|FileNotFoundError|RuntimeError)\b"
    r"|(?:退出码|exit code|returncode)\s*[:=]?\s*\d+",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(
    r"^[+-]?(?:\d+(?:[.,:]\d+)*)(?:\s*(?:%|ms|s|秒|分|小时|KB|MB|GB|TB|元|个|次|行|条|步))?$",
    re.IGNORECASE,
)
_NUMBER_TOKEN_RE = re.compile(
    r"(?<![\w.])\d+(?:[.,:]\d+)+(?![\w.])"
    r"|(?<![\w.])\d+(?:%|[A-Za-z]+)?(?![\w.])"
)


def is_protected_line(line: Any) -> bool:
    """整行是否属于不许动的保护行（代码围栏、命令行、报错行、纯路径行）。

    自然语言里提到文件名或数字不算整行受保护，交给行内分段保护。
    """
    if not isinstance(line, str):
        return False
    text = line.strip()
    if not text:
        return False
    if _FENCE_RE.match(text):
        return True
    if _ERROR_LINE_RE.search(text):
        return True
    if _COMMAND_LINE_RE.match(text):
        return True
    if _PATH_RE.fullmatch(text):
        return True
    if re.fullmatch(
        r"(?:~|\.{1,2})?(?:/[\w.@+\-]+)+(?:\.[\w]+)?"
        r"|(?:[\w.@+\-]+/)+[\w.@+\-]+(?:\.[\w]+)?"
        r"|[A-Za-z]:\\[^\s'\"<>|]+",
        text,
    ):
        return True
    return False


def is_protected_segment(segment: Any) -> bool:
    """一段文字是否属于保护内容：行内代码、代码块、命令、路径、报错、数字。"""
    if not isinstance(segment, str):
        return False
    text = segment.strip()
    if not text:
        return False
    if _FENCE_RE.match(text):
        return True
    if text.startswith("`") and text.endswith("`") and len(text) >= 2:
        return True
    if _ERROR_LINE_RE.search(text):
        return True
    if _COMMAND_LINE_RE.match(text):
        return True
    if _PATH_RE.search(text):
        return True
    if _NUMBER_RE.fullmatch(text):
        return True
    if _NUMBER_TOKEN_RE.search(text):
        return True
    return False


# ---------------------------------------------------------------------------
# 本地兜底精简：不依赖模型
# ---------------------------------------------------------------------------

# 客套话开头（后面必须跟标点或空白，避免把「好处」这种正常词削掉）
_OPENER_RE = re.compile(
    r"^(?:"
    r"当然可以|当然|没问题|可以的|可以|好呀|好啊|好滴|好的|好吧|好|行吧|行|"
    r"明白了吗|明白了|明白|收到|了解|嗯+|哦+|"
    r"很高兴(?:能|可以)?(?:为你|为您|帮|和|与|跟)?[^，,。.!！；;\n]{0,20}|"
    r"很荣幸[^，,。.!！；;\n]{0,20}|"
    r"感谢(?:你|您)?(?:的)?(?:提问|询问|问题|反馈|耐心)?|"
    r"谢谢(?:你|您)?(?:的)?(?:提问|询问|问题|反馈|耐心)?"
    r")(?:[，,。.!！：:\s]+|$)"
)

# 尾巴客套/总结句式：整句或行首出现时去掉
_TAIL_PREFIX_RE = re.compile(
    r"^(?:总结一下|总结一下就是|总结一下：|总的来说|总而言之|综上所述|综上|"
    r"最后总结一下|小总结|一句话总结)[：:，,\s]*"
)
_TAIL_SENTENCE_RE = re.compile(
    r"^(?:"
    r"希望(?:这|以上|这些|本次|我的回答)?(?:能|可以|能够)?(?:帮到|帮助|对你有帮助|对您有帮助)[^。！!；;\n]*|"
    r"如果(?:你|您)?(?:还)?(?:有|需要|想)(?:其他|任何|别的|更多)?(?:问题|疑问|需要|需求|帮助)[^。！!；;\n]*|"
    r"如有(?:任何)?(?:需要|问题|疑问|其他|疑问)[^。！!；;\n]*|"
    r"随时(?:告诉|联系|找|问|吩咐|叫我)[^。！!；;\n]*|"
    r"请(?:随时)?(?:告诉|联系|让|吩咐)[^。！!；;\n]*|"
    r"祝(?:你|您)[^。！!；;\n]*|"
    r"感谢(?:你|您)?的(?:阅读|查看|使用|耐心|理解|支持)[^。！!；;\n]*|"
    r"谢谢(?:你|您)?的(?:阅读|查看|使用|耐心|理解|支持)[^。！!；;\n]*|"
    r"这(?:就是|是)(?:全部|我的回答|我的答复|答案)[^。！!；;\n]*|"
    r"以上(?:就是|是)(?:全部|我的回答|我的答复|答案)[^。！!；;\n]*|"
    r"（?(?:完|结束)）?"
    r")$"
)
_SENTENCE_SPLIT_RE = re.compile(r"([。！!；;？?])")
_SPACE_RE = re.compile(r"[ \t]{2,}")
_CJK_SPACE_RE = re.compile(r"(?<=[一-鿿])[ \t]+(?=[一-鿿])")
_PUNCT_SPACE_RE = re.compile(r"[ \t]+(?=[，。！？；：、])")
_BULLET_RE = re.compile(r"^\s*(?:[-*•·]|\d+[.)、])\s+")


def _collapse_natural_spaces(text: str) -> str:
    """压掉自然语言里的多余空格，不动行内代码。"""
    if not text:
        return ""
    out: list[str] = []
    pos = 0
    for m in _INLINE_CODE_RE.finditer(text):
        piece = text[pos:m.start()]
        piece = _SPACE_RE.sub(" ", piece)
        piece = _CJK_SPACE_RE.sub("", piece)
        piece = _PUNCT_SPACE_RE.sub("", piece)
        out.append(piece)
        out.append(m.group(0))
        pos = m.end()
    tail = text[pos:]
    tail = _SPACE_RE.sub(" ", tail)
    tail = _CJK_SPACE_RE.sub("", tail)
    tail = _PUNCT_SPACE_RE.sub("", tail)
    out.append(tail)
    return "".join(out)


def _strip_tail_sentences(line: str) -> str:
    """去掉一句句的客套尾巴和「总结一下」类帽子。"""
    if not line:
        return ""
    line = line.strip()
    line = _TAIL_PREFIX_RE.sub("", line).strip()
    parts = _SENTENCE_SPLIT_RE.split(line)
    kept: list[str] = []
    i = 0
    while i < len(parts):
        seg = parts[i]
        punct = parts[i + 1] if i + 1 < len(parts) else ""
        if seg.strip():
            probe = seg.strip()
            if _TAIL_SENTENCE_RE.match(probe):
                i += 2
                continue
            kept.append(seg)
            if punct:
                kept.append(punct)
        elif punct:
            kept.append(punct)
        i += 2
    return "".join(kept).strip()


def _compact_natural_line(line: str, level: str) -> str:
    """处理一行纯自然语言（不含代码围栏/受保护整行）。"""
    text = line.strip()
    if not text:
        return ""
    if level == "terse":
        text = _BULLET_RE.sub("", text)
    # 开头客套话可能连着出现（「好的，当然可以，」），循环剥离
    for _ in range(3):
        new = _OPENER_RE.sub("", text, count=1).strip()
        if new == text:
            break
        text = new
    if not text:
        return ""
    text = _strip_tail_sentences(text)
    if not text:
        return ""
    text = _collapse_natural_spaces(text).strip()
    if level == "terse":
        text = _BULLET_RE.sub("", text)
    return text


def fallback_compact(text: str, level: Any = DEFAULT_LEVEL) -> str:
    """不依赖模型的本地兜底精简。

    - normal：原样返回（executor 里 normal 档根本不会调用）。
    - wenyan：文言档只换提示词，不做本地过滤，原样返回。
    - brief / terse：只压自然语言段；围栏代码块、受保护整行（命令/报错）、
      行内代码原样保留，去掉客套开头和总结尾巴，合并重复空行/多余空格。
    """
    key = normalize_level(level)
    if key not in ("brief", "terse"):
        return text
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""

    raw_lines = text.split("\n")
    out: list[str] = []
    fence_char = ""
    fence_len = 0
    for raw in raw_lines:
        m = _FENCE_RE.match(raw)
        if m:
            marker = m.group(1)
            if not fence_char:
                # 进入围栏：原样保留
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = ""
                fence_len = 0
            out.append(raw)
            continue
        if fence_char:
            # 代码块内部一字不动
            out.append(raw)
            continue
        if is_protected_line(raw):
            out.append(raw)
            continue
        compacted = _compact_natural_line(raw, key)
        if compacted:
            out.append(compacted)

    # 去掉首尾空行
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()

    final: list[str] = []
    prev_blank = False
    prev_line = None
    for line in out:
        if not line.strip():
            if key == "terse":
                continue
            if prev_blank:
                continue
            final.append("")
            prev_blank = True
            prev_line = None
            continue
        prev_blank = False
        # 连续重复的自然语言行去重（受保护行和代码块内容不动）
        if (
            prev_line is not None
            and line.strip() == prev_line.strip()
            and not is_protected_line(line)
        ):
            continue
        final.append(line)
        prev_line = line
    return "\n".join(final)


# ---------------------------------------------------------------------------
# 配置读写：复用 config.json 的 features.style，不动其它已有配置
# ---------------------------------------------------------------------------

def get_level() -> str:
    """读全局说话档位；配置读不了或值不认识就回 normal。"""
    try:
        cfg = cfgmod.load_config()
        features = cfg.get("features")
        raw = features.get("style") if isinstance(features, dict) else ""
        return normalize_level(raw)
    except Exception:
        return DEFAULT_LEVEL


def set_level(level: Any) -> str:
    """保存全局说话档位到配置；非法值抛中文 ValueError，保留其它配置项。"""
    key = normalize_level(level, strict=True)
    cfg = cfgmod.load_config()
    features = cfg.get("features")
    if not isinstance(features, dict):
        features = {}
        cfg["features"] = features
    features["style"] = key
    cfgmod.save_config(cfg)
    return key


def resolve_level(task_meta: dict | None = None) -> str:
    """任务实际使用的档位：任务记录里的临时覆盖优先，否则读全局设置。"""
    if isinstance(task_meta, dict):
        raw = task_meta.get("voice_level")
        if isinstance(raw, str) and raw.strip().lower() in LEVEL_KEYS:
            return raw.strip().lower()
    return get_level()


# ---------------------------------------------------------------------------
# T19b 语音输入：离线转写（whisper.cpp 等本机可执行程序）
# ---------------------------------------------------------------------------

TRANSCRIBE_MAX_BYTES = 10 * 1024 * 1024
NO_TRANSCRIBER_MESSAGE = (
    "本机没装离线转写工具，请用输入法里的语音输入，或在设置里填转写程序路径"
)
_WHISPER_TIMEOUT = 120.0
_TIMESTAMP_PREFIX_RE = re.compile(r"^\s*\[[^\]]*-->\s*[^\]]*\]\s*")


def _config_text(section: str, key: str) -> str:
    try:
        cfg = cfgmod.load_config()
        sec = cfg.get(section)
        if isinstance(sec, dict):
            return str(sec.get(key) or "").strip()
    except Exception:
        pass
    return ""


def _existing_file(path_text: str) -> str:
    raw = (path_text or "").strip()
    if not raw:
        return ""
    path = Path(raw).expanduser()
    try:
        if path.is_file():
            return str(path)
    except OSError:
        return ""
    return ""


def find_transcriber() -> str | None:
    """按顺序找本机离线转写程序：环境变量 → 配置 → PATH 里的 whisper 命令。"""
    env_path = _existing_file(os.environ.get("AGENT_ROUTER_WHISPER", ""))
    if env_path:
        return env_path
    cfg_path = _existing_file(_config_text("voice", "whisper_path"))
    if cfg_path:
        return cfg_path
    for name in ("whisper-cli", "whisper", "whisper.cpp/main"):
        found = shutil.which(name)
        if found:
            return found
    # 当前目录或家目录下的 whisper.cpp/main（源码编译常见位置）
    for candidate in (Path("whisper.cpp") / "main", Path.home() / "whisper.cpp" / "main"):
        try:
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def find_whisper_model() -> str:
    """模型路径：环境变量 AGENT_ROUTER_WHISPER_MODEL 优先，其次配置；可空。"""
    model = (os.environ.get("AGENT_ROUTER_WHISPER_MODEL") or "").strip()
    if model:
        return str(Path(model).expanduser())
    return _config_text("voice", "whisper_model")


def parse_transcript(output: Any) -> str:
    """把 whisper 输出整理成纯文本：去掉时间戳前缀和空行。"""
    if isinstance(output, bytes):
        text = output.decode("utf-8", errors="replace")
    else:
        text = str(output or "")
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.replace("\ufeff", "").strip()
        if not line:
            continue
        line = _TIMESTAMP_PREFIX_RE.sub("", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _run_transcriber(tool: str, audio_path: str, model: str) -> tuple[int, str, str]:
    if tool.lower().endswith(".py"):
        argv = [sys.executable, tool]
    else:
        argv = [tool]
    argv += ["-f", audio_path]
    if model:
        argv += ["-m", model]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=_WHISPER_TIMEOUT,
            env=dict(os.environ),
        )
    except subprocess.TimeoutExpired:
        return -1, "", "转写超时（超过 120 秒）"
    except OSError as exc:
        return -2, "", f"转写程序运行失败：{exc}"
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    err = (proc.stderr or b"").decode("utf-8", errors="replace")
    return int(proc.returncode or 0), out, err


def transcribe_audio(data: bytes, filename: str = "audio.webm") -> dict:
    """把一段录音字节转成中文文本。

    返回 {"ok": True, "text": "...", "message": "..."}；
    找不到本机转写工具时返回 200 级提示：{"ok": False, "message": NO_TRANSCRIBER_MESSAGE}。
    临时音频文件用完就删（成功失败都删）。
    """
    if not data:
        return {"ok": False, "text": "", "message": "录音是空的，请重新录一次"}
    if len(data) > TRANSCRIBE_MAX_BYTES:
        return {"ok": False, "text": "", "message": "音频文件太大，最大 10MB"}
    tool = find_transcriber()
    if not tool:
        return {"ok": False, "text": "", "message": NO_TRANSCRIBER_MESSAGE}
    model = find_whisper_model()
    suffix = Path(str(filename or "")).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix or ""):
        suffix = ".wav"
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as fh:
            fh.write(data)
            tmp_path = fh.name
        code, out, err = _run_transcriber(tool, tmp_path, model)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    if code != 0:
        detail = (err or out or "").strip()[:300]
        if code in (-1, -2):
            message = detail
        else:
            message = "转写失败：" + (detail or f"退出码 {code}")
        return {"ok": False, "text": "", "message": message}
    text = parse_transcript(out)
    if not text:
        return {"ok": False, "text": "", "message": "没有识别出文字，请靠近麦克风再说一次"}
    return {"ok": True, "text": text, "message": "语音识别完成"}
