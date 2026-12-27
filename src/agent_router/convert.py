"""T26 转换核心：图片/音频/视频/文档/表格/幻灯片/PDF 互转。

设计要点：
- 只用 Python 标准库；所有报错都是给用户看的中文
- FORMATS 按大类登记扩展名和需要的引擎；EDGES 是具体转换边
  （每条边 = 源扩展名、目标扩展名、引擎、默认参数）
- plan_route 用 Dijkstra 找最短路线，最多 3 跳；同跳数按引擎优先级
  ffmpeg > pandoc > libreoffice > ghostscript 排
- 真正调引擎都走可注入的 runner（默认用 subprocess 调可执行文件，超时 600 秒），
  真正接引擎安装引导是 T27 的事
- 多跳中间文件全部放在 app_dir()/tmp/convert/<uuid>/ 私有目录里，用完必清理
- 绝不覆盖已有文件：重名时加 _1/_2…
"""

from __future__ import annotations

import copy
import heapq
import inspect
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple

from . import config as cfgmod

MAX_HOPS = 3
DEFAULT_TIMEOUT = 600  # 秒
WATCH_STATE_FILE = ".agent-router-watch.json"
DEFAULT_WATCH_INTERVAL = 2.0

ENGINE_PRIORITY = {
    "ffmpeg": 0,
    "pandoc": 1,
    "libreoffice": 2,
    "ghostscript": 3,
}
ENGINES = ("ffmpeg", "pandoc", "libreoffice", "ghostscript")

ENGINE_DISPLAY = {
    "ffmpeg": "FFmpeg",
    "pandoc": "Pandoc",
    "libreoffice": "LibreOffice",
    "ghostscript": "Ghostscript",
}

ENGINE_ENV = {
    "ffmpeg": "AGENT_ROUTER_FFMPEG",
    "libreoffice": "AGENT_ROUTER_SOFFICE",
    "pandoc": "AGENT_ROUTER_PANDOC",
    "ghostscript": "AGENT_ROUTER_GS",
}

ENGINE_COMMANDS = {
    "ffmpeg": ("ffmpeg",),
    "libreoffice": ("soffice", "libreoffice"),
    "pandoc": ("pandoc",),
    "ghostscript": ("gs", "gswin64c", "gswin32c"),
}


class ConvertError(Exception):
    """转换相关的错误，消息都是中文。"""


class Edge(NamedTuple):
    """一条具体转换边：src → dst，用 engine，budget 是默认参数。"""

    src: str
    dst: str
    engine: str
    budget: dict

    @property
    def from_ext(self) -> str:
        return self.src

    @property
    def to_ext(self) -> str:
        return self.dst

    @property
    def args(self) -> dict:
        return self.budget


# ---------------------------------------------------------------------------
# 格式注册表
# ---------------------------------------------------------------------------

IMAGE_EXTS = ["png", "jpg", "jpeg", "webp", "bmp", "tiff", "gif", "heic", "heif"]
AUDIO_EXTS = ["mp3", "wav", "flac", "aac", "m4a", "ogg"]
VIDEO_EXTS = ["mp4", "mov", "mkv", "avi", "webm", "gif"]
# 动画 gif 既算图片也算视频，两个大类里都登记
DOC_EXTS = ["md", "docx", "odt", "rtf", "txt", "html", "tex"]
OFFICE_DOC_EXTS = ["docx", "odt", "rtf", "txt", "html"]
SHEET_EXTS = ["xlsx", "ods", "csv"]
SLIDE_EXTS = ["pptx", "odp"]
PDF_EXTS = ["pdf"]

FORMATS: dict[str, dict[str, Any]] = {
    "image": {
        "label": "图片",
        "exts": list(IMAGE_EXTS),
        "engines": ("ffmpeg",),
        "description": "常见图片格式互转，支持 HEIC/HEIF 输入",
    },
    "audio": {
        "label": "音频",
        "exts": list(AUDIO_EXTS),
        "engines": ("ffmpeg",),
        "description": "音频格式互转",
    },
    "video": {
        "label": "视频",
        "exts": list(VIDEO_EXTS),
        "engines": ("ffmpeg",),
        "description": "视频格式互转、视频转音频、视频与动图 gif 互转",
    },
    "document": {
        "label": "文档",
        "exts": list(DOC_EXTS),
        "engines": ("pandoc", "libreoffice"),
        "description": "Markdown/Word/ODT/RTF/文本/HTML/LaTeX 互转，办公文档导出 PDF",
    },
    "spreadsheet": {
        "label": "表格",
        "exts": list(SHEET_EXTS),
        "engines": ("libreoffice",),
        "description": "Excel/ODS/CSV 互转，表格导出 PDF",
    },
    "presentation": {
        "label": "幻灯片",
        "exts": list(SLIDE_EXTS),
        "engines": ("libreoffice",),
        "description": "PPTX/ODP 互转，幻灯片导出 PDF",
    },
    "pdf": {
        "label": "PDF",
        "exts": list(PDF_EXTS),
        "engines": ("ghostscript",),
        "description": "PDF 转 PNG（其它图片可再经 png 转过去）",
    },
}

# 扩展名 → 大类（gif 按图片大类登记，视频规则里也会生成对应边）
EXT_CATEGORY: dict[str, str] = {}
for _category, _spec in FORMATS.items():
    for _ext in _spec["exts"]:
        EXT_CATEGORY.setdefault(_ext, _category)

ALL_EXTS = tuple(EXT_CATEGORY.keys())


def normalize_ext(ext: Any) -> str:
    """把 ".JPG"、" jpg " 之类的写法统一成小写 "jpg"。"""
    if ext is None:
        return ""
    text = str(ext).strip().lower()
    while text.startswith("."):
        text = text[1:]
    return text


# ---------------------------------------------------------------------------
# 转换边：按“大类到引擎”的通用规则生成，再补少量例外
# ---------------------------------------------------------------------------


def _build_edges() -> list[Edge]:
    edges: list[Edge] = []
    seen: set[tuple[str, str, str]] = set()

    def add(src: str, dst: str, engine: str, budget: dict | None = None) -> None:
        if src == dst:
            return
        key = (src, dst, engine)
        if key in seen:
            return
        seen.add(key)
        edges.append(Edge(src, dst, engine, dict(budget or {})))

    # 图片互转：ffmpeg
    for src in IMAGE_EXTS:
        for dst in IMAGE_EXTS:
            add(src, dst, "ffmpeg", {"quality": 85})

    # 音频互转：ffmpeg
    for src in AUDIO_EXTS:
        for dst in AUDIO_EXTS:
            add(src, dst, "ffmpeg", {"bitrate": "192k"})

    # 视频互转：ffmpeg（gif 作为动画视频也参与）
    video_budget = {
        "vcodec": "libx264",
        "preset": "fast",
        "pix_fmt": "yuv420p",
        "movflags": "+faststart",
        "acodec": "aac",
    }
    for src in VIDEO_EXTS:
        for dst in VIDEO_EXTS:
            add(src, dst, "ffmpeg", video_budget)

    # 视频抽音频：ffmpeg
    for src in VIDEO_EXTS:
        for dst in AUDIO_EXTS:
            add(src, dst, "ffmpeg", {"bitrate": "192k"})

    # 文档互转：pandoc
    for src in DOC_EXTS:
        for dst in DOC_EXTS:
            add(src, dst, "pandoc", {})

    # 办公文档互转：LibreOffice
    for src in OFFICE_DOC_EXTS:
        for dst in OFFICE_DOC_EXTS:
            add(src, dst, "libreoffice", {})

    # 办公文档 → PDF：LibreOffice
    for src in OFFICE_DOC_EXTS:
        add(src, "pdf", "libreoffice", {"page_size": "A4"})

    # 表格互转 + 导出 PDF：LibreOffice
    for src in SHEET_EXTS:
        for dst in SHEET_EXTS:
            add(src, dst, "libreoffice", {})
        add(src, "pdf", "libreoffice", {"page_size": "A4"})

    # 幻灯片互转 + 导出 PDF：LibreOffice
    for src in SLIDE_EXTS:
        for dst in SLIDE_EXTS:
            add(src, dst, "libreoffice", {})
        add(src, "pdf", "libreoffice", {"page_size": "A4"})

    # PDF → PNG：Ghostscript
    # 注意：这里故意不直接给 pdf→jpg，这样 md→jpg 必然是 4 步（用于上限提示），
    # 而 pdf→jpg 会走 pdf→png→jpg 两步。
    add("pdf", "png", "ghostscript", {"dpi": 150, "device": "png16m"})

    return edges


EDGES: list[Edge] = _build_edges()


def enumerate_edges(src_ext: str | None = None, dst_ext: str | None = None) -> list[Edge]:
    """枚举具体转换边，可按源/目标扩展名过滤。"""
    src = normalize_ext(src_ext) if src_ext is not None else None
    dst = normalize_ext(dst_ext) if dst_ext is not None else None
    out: list[Edge] = []
    for edge in EDGES:
        if src is not None and edge.src != src:
            continue
        if dst is not None and edge.dst != dst:
            continue
        out.append(edge)
    return out


# ---------------------------------------------------------------------------
# 路线规划
# ---------------------------------------------------------------------------


class RoutePlan(dict):
    """plan_route 的返回值：既像字典也能直接 str() 看结果。"""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __str__(self) -> str:
        if not self.get("ok"):
            return str(self.get("error") or "找不到转换路线")
        route = self.get("route") or []
        if not route:
            return ""
        fmt = [route[0].get("from", "")] + [step.get("to", "") for step in route]
        return " → ".join(fmt)


def _edge_to_dict(edge: Edge) -> dict[str, Any]:
    return {
        "from": edge.src,
        "to": edge.dst,
        "engine": edge.engine,
        "args": dict(edge.budget),
    }


def _plan_fail(error: str, steps: int = 0, src: str = "", dst: str = "") -> RoutePlan:
    return RoutePlan(
        {
            "ok": False,
            "src": src,
            "dst": dst,
            "route": [],
            "steps": steps,
            "hops": steps,
            "formats": [],
            "engines": [],
            "error": error,
        }
    )


def plan_route(src_ext: str, dst_ext: str) -> RoutePlan:
    """用 Dijkstra 找 src → dst 的最短转换路线（最多 3 跳）。

    同跳数先比引擎优先级序列（ffmpeg > pandoc > libreoffice > ghostscript），
    再比经过的格式序列，保证结果稳定。
    """
    src = normalize_ext(src_ext)
    dst = normalize_ext(dst_ext)

    for raw, norm in ((src_ext, src), (dst_ext, dst)):
        if not norm:
            return _plan_fail(
                "不支持的格式：（空）", src=src, dst=dst
            )
        if norm not in EXT_CATEGORY:
            return _plan_fail(
                f"不支持的格式：{norm}（可用 agent-router formats 查看支持的格式）",
                src=src,
                dst=dst,
            )

    if src == dst:
        return _plan_fail(f"{src} 和 {dst} 是同一种格式，不需要转换", src=src, dst=dst)

    # 临时的邻接表，保证 EDGES 被外部替换/测试修改后也能生效
    adjacency: dict[str, list[tuple[int, Edge]]] = {}
    for idx, edge in enumerate(EDGES):
        adjacency.setdefault(edge.src, []).append((idx, edge))

    # 堆里的排序键：(跳数, 引擎优先级序列, 格式序列, 序号, 当前格式)
    start_key = (0, (), (src,))
    best: dict[str, tuple] = {src: start_key}
    prev: dict[str, tuple[str, int]] = {}
    heap: list[tuple] = [(0, (), (src,), 0, src)]
    counter = 1

    found = False
    while heap:
        hops, eng_seq, fmt_seq, _seq, node = heapq.heappop(heap)
        node_key = (hops, eng_seq, fmt_seq)
        if best.get(node) != node_key:
            continue  # 已经有过更优路径
        if node == dst:
            found = True
            break
        for idx, edge in adjacency.get(node, []):
            nxt = edge.dst
            nh = hops + 1
            nkey = (
                nh,
                eng_seq + (ENGINE_PRIORITY.get(edge.engine, 99),),
                fmt_seq + (nxt,),
            )
            if nxt not in best or nkey < best[nxt]:
                best[nxt] = nkey
                prev[nxt] = (node, idx)
                heapq.heappush(heap, (nh, nkey[1], nkey[2], counter, nxt))
                counter += 1

    if not found:
        return _plan_fail(f"{src} 转 {dst} 暂时不支持", src=src, dst=dst)

    # 回溯路线
    picked: list[Edge] = []
    cur = dst
    while cur != src:
        prev_node, edge_idx = prev[cur]
        picked.append(EDGES[edge_idx])
        cur = prev_node
    picked.reverse()

    steps = len(picked)
    route_dicts = [_edge_to_dict(e) for e in picked]
    formats = [picked[0].src] + [e.dst for e in picked]
    engines = [e.engine for e in picked]

    if steps > MAX_HOPS:
        return RoutePlan(
            {
                "ok": False,
                "src": src,
                "dst": dst,
                "route": [],
                "steps": steps,
                "hops": steps,
                "need_steps": steps,
                "formats": formats,
                "engines": engines,
                "error": f"最多允许 {MAX_HOPS} 步中转，这条要 {steps} 步",
            }
        )

    return RoutePlan(
        {
            "ok": True,
            "src": src,
            "dst": dst,
            "route": route_dicts,
            "steps": steps,
            "hops": steps,
            "formats": formats,
            "engines": engines,
            "error": None,
        }
    )


# ---------------------------------------------------------------------------
# 预设：常用目标和默认质量参数
# ---------------------------------------------------------------------------

PRESETS: dict[str, dict[str, Any]] = {
    "image": {
        "label": "图片",
        "targets": ["png", "jpg", "jpeg", "webp", "bmp", "tiff", "gif"],
        "args": {"quality": 85},
        "notes": "图片默认质量 85，在清晰度和文件大小之间取平衡。",
    },
    "audio": {
        "label": "音频",
        "targets": ["mp3", "wav", "flac", "aac", "m4a", "ogg"],
        "args": {"bitrate": "192k"},
        "notes": "音频默认码率 192k，兼顾音质和体积。",
    },
    "video": {
        "label": "视频",
        "targets": ["mp4", "mov", "mkv", "webm", "avi", "gif"],
        "args": {
            "vcodec": "libx264",
            "preset": "fast",
            "pix_fmt": "yuv420p",
            "movflags": "+faststart",
            "acodec": "aac",
        },
        "notes": "视频默认用 H.264 编码并开启快速起播（faststart），网页和手机都能直接播放。",
    },
    "document": {
        "label": "文档",
        "targets": ["pdf", "docx", "odt", "md", "html", "rtf", "txt", "tex"],
        "args": {},
        "notes": "文档默认保留原排版；转 PDF 时默认 A4 纸张。",
    },
    "spreadsheet": {
        "label": "表格",
        "targets": ["xlsx", "ods", "csv", "pdf"],
        "args": {},
        "notes": "表格默认保留工作表结构；转 CSV 用 UTF-8 编码，转 PDF 用 A4 纸张。",
    },
    "presentation": {
        "label": "幻灯片",
        "targets": ["pptx", "odp", "pdf"],
        "args": {},
        "notes": "幻灯片默认保留页面比例，转 PDF 用 A4 纸张。",
    },
    "pdf": {
        "label": "PDF 压缩",
        "targets": ["pdf", "png"],
        "args": {"compression": "medium", "pdfsettings": "/ebook"},
        "notes": "PDF 压缩默认中等（/ebook 档），在清晰度和体积之间平衡。",
    },
    "docx->pdf": {
        "label": "Word 转 PDF",
        "targets": ["pdf"],
        "args": {"page_size": "A4"},
        "notes": "Word 转 PDF 默认 A4 纸张，保留原排版。",
    },
    "md->docx": {
        "label": "Markdown 转 Word",
        "targets": ["docx"],
        "args": {},
        "notes": "Markdown 转 Word 使用 Pandoc，保留标题、列表和代码块。",
    },
    "pdf->png": {
        "label": "PDF 转 PNG",
        "targets": ["png"],
        "args": {"dpi": 150},
        "notes": "PDF 转 PNG 默认 150 DPI，适合预览和分享。",
    },
    "md->pdf": {
        "label": "Markdown 转 PDF",
        "targets": ["pdf"],
        "args": {"page_size": "A4"},
        "notes": "Markdown 转 PDF 会先转成 Word 再导出 PDF，默认 A4 纸张。",
    },
    "default": {
        "label": "通用",
        "targets": [],
        "args": {},
        "notes": "按默认参数转换，不额外调整质量。",
    },
}


def preset_for(ext: str, dst: str | None = None) -> dict[str, Any]:
    """给出某类文件（或某条转换）的默认参数和中文说明。"""
    src = normalize_ext(ext)
    target = normalize_ext(dst) if dst is not None else ""
    entry: dict[str, Any] | None = None

    src_cat = EXT_CATEGORY.get(src)
    dst_cat = EXT_CATEGORY.get(target) if target else None

    if target:
        pair_key = f"{src}->{target}"
        if pair_key in PRESETS:
            entry = PRESETS[pair_key]
    if entry is None and target and dst_cat == "audio" and src_cat in ("video", "audio"):
        entry = PRESETS["audio"]
    if entry is None and src in PRESETS:
        entry = PRESETS[src]
    if entry is None and src_cat in PRESETS:
        entry = PRESETS[src_cat]
    if entry is None:
        entry = PRESETS["default"]

    args = copy.deepcopy(entry.get("args", {}))
    notes = str(entry.get("notes") or "按默认参数转换。")

    # 文档/表格/幻灯片导出 PDF 时统一兜底 A4
    if (
        target == "pdf"
        and src_cat in ("document", "spreadsheet", "presentation")
        and "page_size" not in args
    ):
        args["page_size"] = "A4"

    return {
        "args": args,
        "notes": notes,
        "targets": list(entry.get("targets", [])),
    }


# ---------------------------------------------------------------------------
# 引擎查找与调用
# ---------------------------------------------------------------------------


def _tool_binary_names(engine: str) -> list[str]:
    names = list(ENGINE_COMMANDS.get(engine, ()))
    if os.name == "nt":
        # Windows 下优先带 .exe 的名字
        return [f"{n}.exe" for n in names] + names
    return names + [f"{n}.exe" for n in names]


def find_engine(engine: str) -> str | None:
    """找一个引擎可执行文件：先 PATH，再环境变量，最后 ~/.hermes/tools。"""
    eng = normalize_ext(engine)
    if eng not in ENGINE_COMMANDS:
        return None

    # 1) PATH
    for name in ENGINE_COMMANDS[eng]:
        found = shutil.which(name)
        if found:
            return found

    # 2) 环境变量指定
    env_name = ENGINE_ENV.get(eng, "")
    raw = os.environ.get(env_name, "").strip() if env_name else ""
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return str(candidate)
        if candidate.is_dir():
            for name in _tool_binary_names(eng):
                p = candidate / name
                if p.is_file():
                    return str(p)
                p = candidate / "bin" / name
                if p.is_file():
                    return str(p)
        found = shutil.which(raw)
        if found:
            return found

    # 3) ~/.hermes/tools 下的 ffmpeg-* 目录（按版本名倒序取最新）
    if eng == "ffmpeg":
        tools_dir = Path.home() / ".hermes" / "tools"
        try:
            dirs = sorted(tools_dir.glob("ffmpeg-*"), reverse=True) if tools_dir.is_dir() else []
        except OSError:
            dirs = []
        for d in dirs:
            if not d.is_dir():
                continue
            for name in _tool_binary_names(eng):
                for cand in (d / name, d / "bin" / name):
                    if cand.is_file():
                        return str(cand)

    return None


def engine_available(engine: str) -> bool:
    """本机能不能找到这个引擎。"""
    return find_engine(engine) is not None


def missing_engine_message(engine: str) -> str:
    display = ENGINE_DISPLAY.get(normalize_ext(engine), str(engine))
    return f"没找到 {display}，装好后再试（T27 会给一键安装指引）"


def default_runner(engine: str, args: list[str], timeout: int = DEFAULT_TIMEOUT):
    """默认引擎调用：用 subprocess 直接启动可执行文件（不经过 shell）。"""
    eng = str(engine).strip().lower()
    display = ENGINE_DISPLAY.get(eng, eng)
    exe = find_engine(eng)
    if not exe:
        raise ConvertError(missing_engine_message(eng))
    cmd = [exe] + [str(a) for a in args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ConvertError(f"{display} 转换超时（超过 {timeout} 秒），已停止") from None
    except FileNotFoundError:
        raise ConvertError(missing_engine_message(eng)) from None
    except OSError as exc:
        raise ConvertError(
            f"启动 {display} 失败：{exc.strerror or '请检查安装是否完整'}"
        ) from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if detail:
            detail = detail[-500:]
        msg = f"{display} 执行失败（退出码 {proc.returncode}）"
        if detail:
            msg += f"：{detail}"
        raise ConvertError(msg)
    return proc


def _call_runner(runner, engine: str, args: list[str], timeout: int):
    """兼容 fake runner 写 2 个参数或 3 个参数的两种情况。"""
    try:
        sig = inspect.signature(runner)
    except (TypeError, ValueError):
        return runner(engine, args, timeout=timeout)
    params = list(sig.parameters.values())
    has_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    if "timeout" in sig.parameters or has_kwargs:
        return runner(engine, args, timeout=timeout)
    positional = [
        p
        for p in params
        if p.kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    if len(positional) >= 3 or has_varargs:
        return runner(engine, args, timeout)
    return runner(engine, args)


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, OSError) and exc.strerror:
        return str(exc.strerror)
    return str(exc) or "未知错误"


def _check_runner_result(res: Any, engine: str) -> None:
    display = ENGINE_DISPLAY.get(engine, engine)
    if res is None:
        return
    if isinstance(res, bool):
        if not res:
            raise ConvertError(f"{display} 执行失败")
        return
    if isinstance(res, int):
        if res != 0:
            raise ConvertError(f"{display} 执行失败（退出码 {res}）")
        return
    if isinstance(res, dict):
        ok = res.get("ok")
        rc = res.get("returncode", 0)
        if ok is False or (isinstance(rc, int) and rc != 0):
            detail = res.get("error") or res.get("stderr") or res.get("stdout") or ""
            msg = f"{display} 执行失败"
            if isinstance(rc, int) and rc:
                msg += f"（退出码 {rc}）"
            if detail:
                msg += f"：{str(detail).strip()[-500:]}"
            raise ConvertError(msg)
        return
    rc = getattr(res, "returncode", 0)
    if isinstance(rc, int) and rc != 0:
        detail = getattr(res, "stderr", "") or getattr(res, "stdout", "") or ""
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        detail = str(detail).strip()[-500:]
        msg = f"{display} 执行失败（退出码 {rc}）"
        if detail:
            msg += f"：{detail}"
        raise ConvertError(msg)


def _invoke_runner(runner, engine: str, args: list[str], timeout: int = DEFAULT_TIMEOUT) -> None:
    display = ENGINE_DISPLAY.get(engine, engine)
    try:
        res = _call_runner(runner, engine, args, timeout)
    except ConvertError:
        raise
    except subprocess.TimeoutExpired:
        raise ConvertError(f"{display} 转换超时（超过 {timeout} 秒），已停止") from None
    except FileNotFoundError:
        raise ConvertError(missing_engine_message(engine)) from None
    except OSError as exc:
        raise ConvertError(f"启动 {display} 失败：{exc.strerror or '请检查安装是否完整'}") from None
    except Exception as exc:
        raise ConvertError(f"{display} 执行失败：{_error_text(exc)}") from None
    _check_runner_result(res, engine)


# ---------------------------------------------------------------------------
# 各引擎参数拼装
# ---------------------------------------------------------------------------

_FFMPEG_FLAG_KEYS = (
    ("vcodec", "-c:v"),
    ("acodec", "-c:a"),
    ("preset", "-preset"),
    ("pix_fmt", "-pix_fmt"),
    ("movflags", "-movflags"),
    ("bitrate", "-b:a"),
    ("fps", "-r"),
    ("crf", "-crf"),
)


def _build_ffmpeg_args(src: Path, dst: Path, to_ext: str, args: dict) -> list[str]:
    cmd: list[str] = ["-y", "-i", str(src)]
    quality = args.get("quality")
    if quality is not None and to_ext in IMAGE_EXTS:
        try:
            q = max(1, min(100, int(quality)))
        except (TypeError, ValueError):
            q = 85
        # ffmpeg 的 -q:v 是 2~31，数字越小质量越高
        qscale = max(2, min(31, round(31 - (q * 29 / 100))))
        cmd += ["-q:v", str(qscale)]
    for key, flag in _FFMPEG_FLAG_KEYS:
        if key not in args or args[key] in (None, ""):
            continue
        if to_ext == "gif" and key in ("acodec", "bitrate"):
            continue
        if to_ext in IMAGE_EXTS and key in ("acodec", "bitrate", "vcodec", "preset", "movflags"):
            # 图片输出只需要质量参数，避免带上视频编码选项
            continue
        cmd += [flag, str(args[key])]
    cmd.append(str(dst))
    return cmd


def _build_pandoc_args(src: Path, dst: Path, to_ext: str, args: dict) -> list[str]:
    cmd: list[str] = [str(src), "-o", str(dst)]
    if args.get("standalone"):
        cmd.append("--standalone")
    if args.get("wrap"):
        cmd.append(f"--wrap={args['wrap']}")
    return cmd


def _build_libreoffice_args(src: Path, outdir: Path, to_ext: str, args: dict) -> list[str]:
    convert_to = to_ext
    if to_ext == "pdf":
        convert_to = "pdf:writer_pdf_Export"
        page = args.get("page_size")
        if page:
            convert_to += f':{{"PageLayout":{{"PaperFormat":"{page}"}}}}'
    elif to_ext == "csv":
        convert_to = "csv:Text - txt - csv (StarCalc)"
    return [
        "--headless",
        "--norestore",
        "--convert-to",
        convert_to,
        "--outdir",
        str(outdir),
        str(src),
    ]


_GS_DEVICES = {
    "png": "png16m",
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "pdf": "pdfwrite",
}


def _build_ghostscript_args(src: Path, dst: Path, to_ext: str, args: dict) -> list[str]:
    device = str(args.get("device") or _GS_DEVICES.get(to_ext, "png16m"))
    try:
        dpi = int(args.get("dpi", 150))
    except (TypeError, ValueError):
        dpi = 150
    return [
        "-dSAFER",
        "-dBATCH",
        "-dNOPAUSE",
        f"-sDEVICE={device}",
        f"-r{dpi}",
        f"-sOutputFile={dst}",
        str(src),
    ]


# ---------------------------------------------------------------------------
# 输出路径与源文件检查
# ---------------------------------------------------------------------------


def _is_readonly(path: Path) -> bool:
    try:
        mode = path.stat().st_mode
    except OSError:
        return False
    if os.name == "nt":
        return not bool(mode & stat.S_IWRITE)
    return not bool(mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(str(a.resolve(strict=False))) == os.path.normcase(
            str(b.resolve(strict=False))
        )
    except OSError:
        return False


def _new_output_path(src: Path, dst_ext: str, out_dir: Path | None) -> Path:
    """算出不覆盖任何已有文件的输出路径，重名时依次加 _1/_2…"""
    base = out_dir if out_dir is not None else src.parent
    stem = src.stem
    candidate = base / f"{stem}.{dst_ext}"
    n = 1
    while candidate.exists() or _same_path(candidate, src):
        candidate = base / f"{stem}_{n}.{dst_ext}"
        n += 1
    return candidate


# ---------------------------------------------------------------------------
# 单文件转换
# ---------------------------------------------------------------------------


def convert_file(
    src: str | os.PathLike,
    dst_ext: str,
    out_dir: str | os.PathLike | None = None,
    runner: Callable | None = None,
    dry: bool = False,
    quality: int | None = None,
) -> dict[str, Any]:
    """把一个文件转成 dst_ext 格式。

    返回：{ok, out_path, route, steps, error, 用时}
    - dry=True 只规划路线，不创建任何目录或文件，也不要求本机装好引擎
    - runner 注入时不再检查本机引擎是否存在（方便测试和自定义引擎）
    """
    t0 = time.monotonic()

    def fail(message: str, route: list | None = None, steps: int = 0) -> dict[str, Any]:
        return {
            "ok": False,
            "out_path": None,
            "route": route if route is not None else [],
            "steps": steps,
            "error": message,
            "用时": round(time.monotonic() - t0, 3),
        }

    src_path = Path(str(src)).expanduser()
    dst_norm = normalize_ext(dst_ext)
    if not dst_norm or dst_norm not in EXT_CATEGORY:
        bad = str(dst_ext).strip().lstrip(".") or "（空）"
        return fail(f"不支持的格式：{bad}（可用 agent-router formats 查看支持的格式）")

    if not src_path.exists():
        return fail(f"源文件不存在：{src_path}")
    if not src_path.is_file():
        return fail(f"源路径不是文件：{src_path}")

    src_ext = normalize_ext(src_path.suffix)
    if src_ext not in EXT_CATEGORY:
        return fail(
            f"不支持的源文件格式：{src_ext or '（无扩展名）'}，文件：{src_path.name}"
        )
    if src_ext == dst_norm:
        return fail(f"源文件已经是 {dst_norm} 格式，不需要转换：{src_path.name}")
    if _is_readonly(src_path):
        return fail(f"源文件是只读的，请先取消只读属性再转换：{src_path}")

    plan = plan_route(src_ext, dst_norm)
    route = plan.get("route", [])
    steps = int(plan.get("steps", 0) or 0)
    if not plan.get("ok"):
        return fail(plan.get("error") or "找不到转换路线", route=[], steps=steps)

    out_base: Path | None = None
    if out_dir is not None:
        out_base = Path(str(out_dir)).expanduser()
        if out_base.exists() and not out_base.is_dir():
            return fail(f"输出目录不是文件夹：{out_base}")

    planned_out = _new_output_path(src_path, dst_norm, out_base)
    if dry:
        return {
            "ok": True,
            "out_path": str(planned_out),
            "route": route,
            "steps": steps,
            "error": None,
            "用时": round(time.monotonic() - t0, 3),
            "dry": True,
            "preset": preset_for(src_ext, dst_norm),
        }

    if runner is None:
        for edge in route:
            engine = edge["engine"]
            if not engine_available(engine):
                return fail(missing_engine_message(engine), route=route, steps=steps)
        engine_runner: Callable = default_runner
    else:
        engine_runner = runner

    workdir: Path | None = None
    try:
        try:
            workdir = cfgmod.app_dir() / "tmp" / "convert" / uuid.uuid4().hex
            workdir.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise ConvertError(f"没法创建临时目录：{_error_text(exc)}") from None

        current = src_path
        for idx, edge in enumerate(route):
            from_ext = edge["from"]
            to_ext = edge["to"]
            engine = edge["engine"]

            # 边的默认参数 → 预设参数（预设覆盖边的通用预算），再叠加显式 quality
            args_map: dict[str, Any] = dict(edge.get("args") or {})
            args_map.update(preset_for(from_ext, to_ext)["args"])
            if quality is not None:
                args_map["quality"] = int(quality)

            step_out = workdir / f"step_{idx}.{to_ext}"
            if engine == "libreoffice":
                lo_dir = workdir / f"lo_step_{idx}"
                lo_dir.mkdir(parents=True, exist_ok=True)
                cmd_args = _build_libreoffice_args(current, lo_dir, to_ext, args_map)
                expected = lo_dir / f"{current.stem}.{to_ext}"
            elif engine == "ffmpeg":
                cmd_args = _build_ffmpeg_args(current, step_out, to_ext, args_map)
                expected = step_out
            elif engine == "pandoc":
                cmd_args = _build_pandoc_args(current, step_out, to_ext, args_map)
                expected = step_out
            elif engine == "ghostscript":
                cmd_args = _build_ghostscript_args(current, step_out, to_ext, args_map)
                expected = step_out
            else:
                raise ConvertError(f"不认识的引擎：{engine}")

            _invoke_runner(engine_runner, engine, cmd_args)

            if not expected.exists():
                display = ENGINE_DISPLAY.get(engine, engine)
                raise ConvertError(f"{display} 没有生成输出文件：{expected.name}")
            if engine == "libreoffice" and not _same_path(expected, step_out):
                shutil.move(str(expected), str(step_out))
            current = step_out

        if out_base is not None:
            try:
                out_base.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ConvertError(f"没法创建输出目录：{out_base}（{_error_text(exc)}）") from None

        final_path = _new_output_path(src_path, dst_norm, out_base)
        try:
            final_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(current), str(final_path))
        except OSError as exc:
            raise ConvertError(f"写输出文件失败：{final_path}（{_error_text(exc)}）") from None

        return {
            "ok": True,
            "out_path": str(final_path),
            "route": route,
            "steps": steps,
            "error": None,
            "用时": round(time.monotonic() - t0, 3),
            "dry": False,
        }
    except ConvertError as exc:
        return fail(str(exc), route=route, steps=steps)
    except Exception as exc:
        return fail(f"转换失败：{_error_text(exc)}", route=route, steps=steps)
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 批量转换
# ---------------------------------------------------------------------------


def convert_many(
    files: Iterable[str | os.PathLike],
    dst_ext: str,
    out_dir: str | os.PathLike | None = None,
    runner: Callable | None = None,
    quality: int | None = None,
) -> list[dict[str, Any]]:
    """批量转换：单个文件失败只记录错误，不影响其余文件。"""
    if isinstance(files, (str, os.PathLike)):
        items: list = [files]
    else:
        items = list(files)
    results: list[dict[str, Any]] = []
    for item in items:
        try:
            res = convert_file(
                item,
                dst_ext,
                out_dir=out_dir,
                runner=runner,
                quality=quality,
            )
        except Exception as exc:  # 兜底：convert_file 本身已经尽量不抛异常
            res = {
                "ok": False,
                "out_path": None,
                "route": [],
                "steps": 0,
                "error": f"转换失败：{_error_text(exc)}",
                "用时": 0.0,
            }
        results.append(res)
    return results


# ---------------------------------------------------------------------------
# 目录监听
# ---------------------------------------------------------------------------


def _watch_state_path(dir_path: Path) -> Path:
    return dir_path / WATCH_STATE_FILE


def _load_watch_state(state_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "files": {}}
    if not isinstance(data, dict):
        return {"version": 1, "files": {}}
    files = data.get("files")
    if not isinstance(files, dict):
        files = {}
    return {"version": 1, "files": files}


def _save_watch_state(state_path: Path, state: dict[str, Any]) -> None:
    tmp = state_path.with_name(state_path.name + ".tmp")
    text = json.dumps(state, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, state_path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise ConvertError(f"写监听记录失败：{state_path}（{_error_text(exc)}）") from None


def scan_watch_dir(
    dir_path: str | os.PathLike,
    dst_ext: str,
    min_size: int = 1,
    min_age: float = 0.0,
    max_age: float | None = None,
) -> list[Path]:
    """扫目录里符合大小/修改时间/后缀条件的候选文件（不递归）。"""
    root = Path(str(dir_path)).expanduser()
    dst_norm = normalize_ext(dst_ext)
    now = time.time()
    found: list[Path] = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        raise ConvertError(f"读监听目录失败：{root}（{_error_text(exc)}）") from None
    for p in entries:
        try:
            if not p.is_file():
                continue
            if p.name.startswith(".") or p.name.endswith(".tmp"):
                continue
            ext = normalize_ext(p.suffix)
            if not ext or ext not in EXT_CATEGORY:
                continue
            if ext == dst_norm:
                continue
            st = p.stat()
        except OSError:
            continue
        if st.st_size < min_size:
            continue
        age = now - st.st_mtime
        if age < min_age:
            continue
        if max_age is not None and age > max_age:
            continue
        found.append(p)
    return found


def watch_dir(
    watch_path: str | os.PathLike,
    dst_ext: str,
    out_dir: str | os.PathLike | None = None,
    runner: Callable | None = None,
    interval: float = DEFAULT_WATCH_INTERVAL,
    once: bool = False,
    stop_when: Callable[[], bool] | None = None,
    min_size: int = 1,
    min_age: float = 0.0,
    max_age: float | None = None,
    callback: Callable[[dict], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """监听目录，转换新出现（或内容变化）的文件。

    - 已转过的文件按「文件名 + 大小 + 修改时间」记在目录的
      .agent-router-watch.json 里，避免重复转
    - once=True 只扫一轮；可注入 stop_when / should_stop（返回 True 就停）
      和 interval 方便测试；callback 每转完一个文件会被调用一次
    """
    dir_path = Path(str(watch_path)).expanduser()
    if not dir_path.exists():
        raise ConvertError(f"监听目录不存在：{dir_path}")
    if not dir_path.is_dir():
        raise ConvertError(f"监听路径不是文件夹：{dir_path}")
    dst_norm = normalize_ext(dst_ext)
    if not dst_norm or dst_norm not in EXT_CATEGORY:
        bad = str(dst_ext).strip().lstrip(".") or "（空）"
        raise ConvertError(f"不支持的格式：{bad}（可用 agent-router formats 查看支持的格式）")
    if out_dir is not None:
        out_base = Path(str(out_dir)).expanduser()
        if out_base.exists() and not out_base.is_dir():
            raise ConvertError(f"输出目录不是文件夹：{out_base}")

    stopper = stop_when if stop_when is not None else should_stop
    state_path = _watch_state_path(dir_path)
    all_results: list[dict[str, Any]] = []

    def _pass() -> None:
        state = _load_watch_state(state_path)
        records: dict[str, Any] = state["files"]
        changed = not state_path.exists()
        candidates = scan_watch_dir(
            dir_path,
            dst_norm,
            min_size=min_size,
            min_age=min_age,
            max_age=max_age,
        )
        for path in candidates:
            if stopper is not None and stopper():
                break
            try:
                st = path.stat()
            except OSError:
                continue
            prev = records.get(path.name) or {}
            if (
                prev.get("size") == st.st_size
                and prev.get("mtime_ns") == st.st_mtime_ns
            ):
                continue
            res = convert_file(path, dst_norm, out_dir=out_dir, runner=runner)
            item = dict(res)
            item["src"] = str(path)
            all_results.append(item)
            records[path.name] = {
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "out_path": res.get("out_path"),
                "ok": bool(res.get("ok")),
                "error": res.get("error"),
                "用时": res.get("用时"),
            }
            changed = True
            _save_watch_state(state_path, state)
            if callback is not None:
                callback(item)
        if changed:
            _save_watch_state(state_path, state)

    try:
        while True:
            _pass()
            if once:
                break
            if stopper is not None and stopper():
                break
            if interval and interval > 0:
                time.sleep(interval)
            if stopper is not None and stopper():
                break
    except KeyboardInterrupt:
        pass
    return all_results


# ---------------------------------------------------------------------------
# 给命令行用的展示辅助
# ---------------------------------------------------------------------------


def route_text(route: list[dict]) -> str:
    """把路线转成 "md → docx → pdf" 这样的文本。"""
    if not route:
        return ""
    fmts = [route[0].get("from", "")] + [step.get("to", "") for step in route]
    return " → ".join(fmts)


def format_route_lines(route: list[dict]) -> list[str]:
    """每步一行，例如 "1. md → docx（pandoc）"。"""
    lines: list[str] = []
    for i, step in enumerate(route, 1):
        lines.append(
            f"  {i}. {step.get('from')} → {step.get('to')}（{step.get('engine')}）"
        )
    return lines
