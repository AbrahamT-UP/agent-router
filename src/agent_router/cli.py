"""命令行里的格式转换子命令：convert / watch / formats。

所有参数错误和未知格式都用中文提示；退出码非 0 表示没成功。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from . import convert as convert_mod
from .convert import (
    ENGINE_DISPLAY,
    FORMATS,
    ConvertError,
    engine_available,
    format_route_lines,
    normalize_ext,
    preset_for,
    route_text,
)

__all__ = [
    "ChineseArgumentParser",
    "CliUsageError",
    "add_subparsers",
    "build_parser",
    "cmd_convert",
    "cmd_formats",
    "cmd_watch",
    "main",
    "formats_text",
]


class CliUsageError(Exception):
    """命令行参数不对时抛这个（带退出码）。"""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class ChineseHelpFormatter(argparse.HelpFormatter):
    """让 argparse 的 usage 前缀也显示中文。"""

    def _format_usage(self, usage, actions, groups, prefix):  # type: ignore[override]
        if prefix is None:
            prefix = "用法："
        return super()._format_usage(usage, actions, groups, prefix)


def _translate_arg_error(message: str) -> str:
    """把 argparse 常见的英文报错翻成中文。"""
    text = str(message or "")
    m = re.match(r"the following arguments are required: (.+)", text)
    if m:
        return f"缺少必填参数：{m.group(1)}"
    m = re.match(r"unrecognized arguments: (.+)", text)
    if m:
        return f"认不出的参数：{m.group(1)}"
    m = re.match(r"argument (.+?): expected one argument", text)
    if m:
        return f"参数 {m.group(1)} 后面需要一个值"
    m = re.match(r"argument (.+?): invalid int value: (.+)", text)
    if m:
        return f"参数 {m.group(1)} 需要整数，收到的是 {m.group(2)}"
    m = re.match(r"argument (.+?): invalid float value: (.+)", text)
    if m:
        return f"参数 {m.group(1)} 需要数字，收到的是 {m.group(2)}"
    m = re.match(r"invalid choice: (.+?) \(choose from (.+)\)", text)
    if m:
        return f"不认识的选择：{m.group(1)}（可选：{m.group(2)}）"
    m = re.match(r"argument (.+?): (.+)", text)
    if m:
        return f"参数 {m.group(1)} 有问题：{m.group(2)}"
    return text or "参数不对"


class ChineseArgumentParser(argparse.ArgumentParser):
    """全中文的 ArgumentParser：错误消息中文、帮助标题中文。"""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", ChineseHelpFormatter)
        kwargs.setdefault("add_help", False)
        super().__init__(*args, **kwargs)
        self._positionals.title = "位置参数"
        self._optionals.title = "选项"
        if "-h" not in self._option_string_actions:
            self.add_argument(
                "-h", "--help", action="help", help="显示帮助信息并退出"
            )

    def error(self, message: str):  # type: ignore[override]
        zh = _translate_arg_error(message)
        self.print_usage(sys.stderr)
        print(f"{self.prog}：参数错误：{zh}", file=sys.stderr)
        raise CliUsageError(zh, code=2)


def add_subparsers(sub) -> None:
    """往主解析器挂上 convert / watch / formats 三个子命令。"""
    convert_p = sub.add_parser(
        "convert",
        help="把一个文件转换成另一种格式",
        description=(
            "把一个文件转换成另一种格式。默认输出到源文件同目录、同主名换后缀；"
            "重名时自动加 _1、_2…，绝不覆盖已有文件。"
        ),
    )
    convert_p.add_argument("file", help="要转换的文件路径")
    convert_p.add_argument(
        "--to", required=True, metavar="扩展名", help="目标扩展名，例如 pdf、jpg、mp4"
    )
    convert_p.add_argument(
        "--out", default=None, metavar="目录", help="输出目录（默认和源文件同目录）"
    )
    convert_p.add_argument(
        "--dry-run", action="store_true", help="只规划转换路线，不真正转换"
    )
    convert_p.add_argument(
        "--quality",
        type=int,
        default=None,
        metavar="1-100",
        help="手动指定质量（1~100；图片默认 85）",
    )
    convert_p.set_defaults(func=cmd_convert)

    watch_p = sub.add_parser(
        "watch",
        help="监听目录，自动转换新出现的文件",
        description=(
            "监听一个目录，自动把新出现（或内容变化）的文件转换成目标格式；"
            "转换记录存在目录里的 .agent-router-watch.json，避免重复转换。"
        ),
    )
    watch_p.add_argument("dir", help="要监听的目录")
    watch_p.add_argument(
        "--to", required=True, metavar="扩展名", help="目标扩展名，例如 pdf、jpg、mp4"
    )
    watch_p.add_argument(
        "--out", default=None, metavar="目录", help="输出目录（默认和源文件同目录）"
    )
    watch_p.add_argument(
        "--interval",
        type=float,
        default=convert_mod.DEFAULT_WATCH_INTERVAL,
        metavar="秒",
        help="扫描间隔秒数（默认 2 秒）",
    )
    watch_p.add_argument(
        "--once", action="store_true", help="只扫描一轮就退出（脚本或测试用）"
    )
    watch_p.set_defaults(func=cmd_watch)

    formats_p = sub.add_parser(
        "formats",
        help="列出支持的格式、引擎和常见路线",
        description="列出支持的格式大类、需要的引擎和常见转换路线。",
    )
    formats_p.set_defaults(func=cmd_formats)


def build_parser(prog: str = "agent-router") -> ChineseArgumentParser:
    parser = ChineseArgumentParser(
        prog=prog,
        description="agent router 格式转换：图片、音视频、文档、表格、幻灯片、PDF",
    )
    sub = parser.add_subparsers(dest="command", title="子命令", metavar="子命令")
    add_subparsers(sub)
    return parser


def _check_dst(dst: str) -> str:
    dst_norm = normalize_ext(dst)
    if not dst_norm or dst_norm not in convert_mod.EXT_CATEGORY:
        bad = str(dst).strip().lstrip(".") or "（空）"
        print(
            f"出错：不支持的格式：{bad}（可用 `agent-router formats` 查看支持的格式）",
            file=sys.stderr,
        )
        raise CliUsageError(f"不支持的格式：{bad}", code=2)
    return dst_norm


def cmd_convert(args) -> int:
    dst_norm = _check_dst(args.to)
    if args.quality is not None and not (1 <= int(args.quality) <= 100):
        print("出错：--quality 质量要在 1~100 之间", file=sys.stderr)
        return 2
    result = convert_mod.convert_file(
        args.file,
        dst_norm,
        out_dir=args.out,
        dry=bool(args.dry_run),
        quality=args.quality,
    )
    if not result.get("ok"):
        print(f"出错：{result.get('error') or '转换失败'}", file=sys.stderr)
        return 1
    route = result.get("route") or []
    steps = result.get("steps", len(route))
    if args.dry_run:
        src_name = str(args.file)
        print(f"转换计划：{src_name} → {dst_norm}（{steps} 步）")
        print(f"路线：{route_text(route)}")
        if route:
            print("步骤：")
            for line in format_route_lines(route):
                print(line)
        preset = result.get("preset") or {}
        if preset.get("args"):
            print(f"默认参数：{preset['args']}")
        if preset.get("notes"):
            print(f"说明：{preset['notes']}")
        print(f"预计输出：{result.get('out_path')}")
        print("dry-run：只规划路线，没有生成任何文件。")
        return 0
    print(f"已转换：{args.file} → {result.get('out_path')}")
    print(f"路线：{route_text(route)}（{steps} 步）")
    if route:
        engines = []
        for step in route:
            eng = step.get("engine")
            if eng and eng not in engines:
                engines.append(eng)
        if engines:
            print(f"引擎：{'、'.join(engines)}")
    print(f"用时：{float(result.get('用时', 0.0)):.2f} 秒")
    return 0


def cmd_watch(args) -> int:
    dst_norm = _check_dst(args.to)
    if args.interval < 0:
        print("出错：--interval 不能是负数", file=sys.stderr)
        return 2

    def _on_result(item: dict) -> None:
        if item.get("ok"):
            print(f"已转换：{item.get('src')} → {item.get('out_path')}", flush=True)
        else:
            print(
                f"转换失败：{item.get('src')}：{item.get('error')}",
                file=sys.stderr,
                flush=True,
            )

    try:
        results = convert_mod.watch_dir(
            args.dir,
            dst_norm,
            out_dir=args.out,
            interval=args.interval,
            once=bool(args.once),
            callback=_on_result,
        )
    except CliUsageError:
        raise
    except ConvertError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已停止监听", flush=True)
        return 0
    ok_count = sum(1 for r in results if r.get("ok"))
    fail_count = len(results) - ok_count
    print(
        f"监听结束：成功 {ok_count} 个，失败 {fail_count} 个"
        if args.once
        else f"已停止监听：本次成功 {ok_count} 个，失败 {fail_count} 个",
        flush=True,
    )
    return 0 if fail_count == 0 else 1


def formats_text() -> str:
    lines: list[str] = []
    lines.append("支持的格式：")
    for cat, spec in FORMATS.items():
        engines = []
        for eng in spec.get("engines", ()):
            found = engine_available(eng)
            engines.append(f"{eng}（{'已找到' if found else '没找到'}）")
        lines.append(
            f"  {spec.get('label', cat)}（{cat}）：{'、'.join(spec.get('exts', []))}"
        )
        if engines:
            lines.append(f"    引擎：{'、'.join(engines)}")
    lines.append("")
    lines.append("直接转换规则：")
    lines.append("  图片互转（png/jpg/jpeg/webp/bmp/tiff/gif/heic/heif）：ffmpeg")
    lines.append("  音频互转（mp3/wav/flac/aac/m4a/ogg）：ffmpeg")
    lines.append(
        "  视频互转（mp4/mov/mkv/avi/webm/gif）及视频转音频：ffmpeg"
    )
    lines.append(
        "  文档互转（md/docx/odt/rtf/txt/html/tex）：pandoc；"
        "docx/odt/rtf/txt/html 导出 PDF：libreoffice"
    )
    lines.append("  表格互转（xlsx/ods/csv）及导出 PDF：libreoffice")
    lines.append("  幻灯片互转（pptx/odp）及导出 PDF：libreoffice")
    lines.append("  PDF 转 PNG（pdf → png）：ghostscript")
    lines.append("")
    lines.append("常见路线示例：")
    examples = [
        ("heic", "jpg"),
        ("mov", "mp4"),
        ("md", "docx"),
        ("md", "pdf"),
        ("pdf", "png"),
        ("xlsx", "csv"),
    ]
    for src, dst in examples:
        plan = convert_mod.plan_route(src, dst)
        if plan.get("ok"):
            lines.append(
                f"  {src} → {dst}：{route_text(plan['route'])}"
                f"（{' → '.join(plan['engines'])}，{plan['steps']} 步）"
            )
    lines.append(f"最多允许 {convert_mod.MAX_HOPS} 步中转，超过会提示需要几步。")
    lines.append("")
    lines.append("预设说明：")
    for key in ("image", "audio", "video", "pdf", "docx->pdf"):
        p = preset_for(key.split("->")[0], key.split("->")[1] if "->" in key else None)
        lines.append(f"  {key}：{p['notes']}")
    return "\n".join(lines)


def cmd_formats(args) -> int:
    print(formats_text())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except CliUsageError as exc:
        return exc.code
    except SystemExit as exc:
        return int(exc.code or 0)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0
    try:
        return int(func(args))
    except CliUsageError as exc:
        return exc.code
    except ConvertError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
