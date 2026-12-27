"""T28 PDF 编辑与 PDF 相关转换。

用 PyMuPDF 做合并、拆分、删页、旋转、压缩、PDF 转图片、图片转 PDF、
加水印、加密/去密码、PDF 转 Word；docx/md/html 转 PDF 复用 T27 的转换引擎。

约定：
- 没装 PyMuPDF 时，所有操作都返回中文提示「PDF 操作需要 PyMuPDF：pip install pymupdf」
- 所有操作都返回统一结构：
  {ok, out_path, out_paths, error, size_before, size_after}
- 绝不覆盖已有文件或源文件：重名时按 convert.py 的规则加 _1/_2…
- 输出必须存在且非空；失败时清理半成品
- 所有报错都是给用户看的中文
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any, Iterable

from . import convert as conv
from . import engines

PYMUPDF_MISSING = "PDF 操作需要 PyMuPDF：pip install pymupdf"

CJK_RE = re.compile(r"[\u3400-\u9fff]")

# 常见系统中文字体（按优先级）
CJK_FONT_CANDIDATES = {
    "darwin": [
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ],
    "win32": [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyh.ttf",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\simsun.ttf",
        r"C:\Windows\Fonts\Deng.ttf",
        r"C:\Windows\Fonts\msjh.ttc",
    ],
    "linux": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ],
}


class PdfEditError(ValueError):
    """PDF 编辑错误，消息都是中文。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _load_pymupdf():
    """运行时加载 pymupdf；测试可以打补丁模拟没装。"""
    return engines.load_pymupdf()


def _require_pymupdf():
    mod = _load_pymupdf()
    if mod is None:
        raise PdfEditError(PYMUPDF_MISSING)
    return mod


def _file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size) if path.is_file() else 0
    except OSError:
        return 0


def _fail(message: str, size_before: int = 0) -> dict[str, Any]:
    return {
        "ok": False,
        "out_path": None,
        "out_paths": [],
        "error": str(message),
        "size_before": int(size_before or 0),
        "size_after": 0,
    }


def _ok(out_paths: Iterable[Path], size_before: int, **extra: Any) -> dict[str, Any]:
    paths = [Path(p) for p in out_paths]
    size_after = sum(_file_size(p) for p in paths)
    result: dict[str, Any] = {
        "ok": True,
        "out_path": str(paths[0]) if paths else None,
        "out_paths": [str(p) for p in paths],
        "error": None,
        "size_before": int(size_before or 0),
        "size_after": int(size_after),
    }
    result.update(extra)
    return result


def _path_key(path: Path) -> str:
    try:
        resolved = str(path.resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        resolved = str(path)
    return os.path.normcase(resolved)


def _same_path(a: Path, b: Path) -> bool:
    return _path_key(a) == _path_key(b)


def _unique_path(
    candidate: Path,
    protected: Iterable[Path] = (),
    reserved: set[str] | None = None,
) -> Path:
    """沿用 convert.py 的不覆盖规则：重名时依次加 _1/_2…"""
    candidate = Path(candidate).expanduser()
    suffix = candidate.suffix
    stem = candidate.name[: -len(suffix)] if suffix else candidate.name
    parent = candidate.parent
    protected_list = [Path(p) for p in protected]

    def clash(p: Path) -> bool:
        if p.exists():
            return True
        if any(_same_path(p, q) for q in protected_list):
            return True
        if reserved is not None and _path_key(p) in reserved:
            return True
        return False

    chosen = candidate
    n = 1
    while clash(chosen):
        chosen = parent / f"{stem}_{n}{suffix}"
        n += 1
    if reserved is not None:
        reserved.add(_path_key(chosen))
    return chosen


def _resolve_out(
    out: Any,
    src_paths: Iterable[Path],
    default_dir: Path,
    default_name: str,
    *,
    force_suffix: str | None = None,
) -> Path:
    """算出最终输出路径：不覆盖已有文件，也不覆盖源文件。"""
    protected = [Path(p) for p in src_paths]
    default_dir = Path(default_dir).expanduser()
    candidate: Path
    if out is None or (isinstance(out, str) and not out.strip()):
        candidate = default_dir / default_name
    else:
        raw = Path(str(out)).expanduser()
        if raw.exists() and raw.is_dir():
            candidate = raw / default_name
        else:
            candidate = raw
            if not candidate.suffix:
                candidate = candidate / default_name if candidate.is_dir() else candidate.with_suffix(
                    force_suffix or Path(default_name).suffix or ".pdf"
                )
    if force_suffix is not None:
        candidate = candidate.with_suffix(force_suffix)
    if not candidate.suffix:
        candidate = candidate.with_suffix(Path(default_name).suffix or ".pdf")
    return _unique_path(candidate, protected)


def _tmp_for(final: Path, suffix: str | None = None) -> Path:
    tail = suffix if suffix is not None else final.suffix
    return final.with_name(f".{final.stem}.{uuid.uuid4().hex}.tmp{tail}")


def _cleanup_paths(paths: Iterable[Path]) -> None:
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def _check_nonempty(path: Path, label: str = "输出") -> None:
    if not path.exists():
        raise PdfEditError(f"{label}没有生成文件：{path.name}")
    if not path.is_file():
        raise PdfEditError(f"{label}不是文件：{path.name}")
    if _file_size(path) <= 0:
        raise PdfEditError(f"{label}是空文件（0 字节）：{path.name}")


def _open_pdf(mod, path: Path):
    if not path.exists():
        raise PdfEditError(f"源文件不存在：{path}")
    if not path.is_file():
        raise PdfEditError(f"源路径不是文件：{path}")
    try:
        doc = mod.open(str(path))
    except Exception as exc:
        raise PdfEditError(f"打不开 PDF：{path.name}（{_short_error(exc)}）") from None
    try:
        if doc.needs_pass:
            doc.close()
            raise PdfEditError(f"PDF 已加密，需要先去掉密码：{path.name}")
        total = int(getattr(doc, "page_count", 0) or 0)
        if total <= 0:
            doc.close()
            raise PdfEditError(f"PDF 没有页面：{path.name}")
    except PdfEditError:
        raise
    except Exception as exc:
        try:
            doc.close()
        except Exception:
            pass
        raise PdfEditError(f"读不了 PDF：{path.name}（{_short_error(exc)}）") from None
    return doc


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip()
    if not text:
        return "未知错误"
    return text[-240:]


def _save_pdf(doc, final: Path, **kwargs: Any) -> None:
    tmp = _tmp_for(final)
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        save_kwargs = {"garbage": 4, "deflate": True}
        save_kwargs.update(kwargs)
        doc.save(str(tmp), **save_kwargs)
        _check_nonempty(tmp)
        try:
            os.replace(tmp, final)
        except OSError as exc:
            raise PdfEditError(f"写输出文件失败：{final}（{_short_error(exc)}）") from None
    except PdfEditError:
        _cleanup_paths([tmp])
        raise
    except Exception as exc:
        _cleanup_paths([tmp])
        raise PdfEditError(f"保存 PDF 失败：{_short_error(exc)}") from None


# ---------------------------------------------------------------------------
# 页码范围解析
# ---------------------------------------------------------------------------


def parse_pages(spec: Any, total: int) -> list[int]:
    """把 "1-3,5,8-10" 解析成 1 起始的页码列表。

    支持中文逗号、空格分隔；错误写法（空、乱码、倒序、超范围）都抛中文报错。
    """
    _require_pymupdf()
    try:
        total_n = int(total)
    except (TypeError, ValueError):
        raise PdfEditError("总页数不合法") from None
    if total_n <= 0:
        raise PdfEditError("PDF 没有页面")
    if spec is None:
        raise PdfEditError("页码范围不能为空，例如 1-3,5,8-10")
    if isinstance(spec, bool):
        raise PdfEditError("页码范围写错了，例如 1-3,5,8-10")
    if isinstance(spec, int):
        parts = [str(spec)]
    elif isinstance(spec, (list, tuple)):
        if not spec:
            raise PdfEditError("页码范围不能为空，例如 1-3,5,8-10")
        parts = []
        for item in spec:
            if isinstance(item, bool):
                raise PdfEditError("页码范围写错了，例如 1-3,5,8-10")
            text = str(item if item is not None else "").strip()
            if not text:
                raise PdfEditError("页码范围不能为空，例如 1-3,5,8-10")
            parts.append(text)
    else:
        text = str(spec).strip()
        if not text:
            raise PdfEditError("页码范围不能为空，例如 1-3,5,8-10")
        parts = [p for p in re.split(r"[,，\s]+", text) if p]

    if not parts:
        raise PdfEditError("页码范围不能为空，例如 1-3,5,8-10")

    pages: list[int] = []
    seen: set[int] = set()

    def add(n: int) -> None:
        if n < 1:
            raise PdfEditError(f"页码必须从 1 开始：{n}")
        if n > total_n:
            raise PdfEditError(f"页码超出范围：第 {n} 页（这个 PDF 一共 {total_n} 页）")
        if n not in seen:
            seen.add(n)
            pages.append(n)

    for raw in parts:
        part = raw.strip()
        if not part:
            continue
        if re.search(r"[^0-9\-－–—]", part):
            raise PdfEditError(
                f"页码范围写错了：{raw}（正确写法如 1-3,5,8-10）"
            )
        normalized = part.replace("－", "-").replace("–", "-").replace("—", "-")
        if "-" in normalized:
            bits = normalized.split("-")
            if len(bits) != 2 or not bits[0] or not bits[1]:
                raise PdfEditError(
                    f"页码范围写错了：{raw}（正确写法如 1-3,5,8-10）"
                )
            try:
                start = int(bits[0])
                end = int(bits[1])
            except ValueError:
                raise PdfEditError(
                    f"页码范围写错了：{raw}（正确写法如 1-3,5,8-10）"
                ) from None
            if start < 1 or end < 1:
                raise PdfEditError(f"页码必须从 1 开始：{raw}")
            if start > end:
                raise PdfEditError(f"页码范围倒序了：{raw}（起始页不能大于结束页）")
            if start > total_n or end > total_n:
                bad = end if end > total_n else start
                raise PdfEditError(
                    f"页码超出范围：第 {bad} 页（这个 PDF 一共 {total_n} 页）"
                )
            for n in range(start, end + 1):
                add(n)
        else:
            try:
                n = int(normalized)
            except ValueError:
                raise PdfEditError(
                    f"页码范围写错了：{raw}（正确写法如 1-3,5,8-10）"
                ) from None
            add(n)

    if not pages:
        raise PdfEditError("页码范围不能为空，例如 1-3,5,8-10")
    return pages


def _split_ranges(ranges: Any) -> list[str]:
    """把拆分范围整理成一段段页码范围（多段用分号或逗号隔开）。"""
    if ranges is None:
        raise PdfEditError("拆分需要填写页码范围，例如 1-2;3")
    if isinstance(ranges, (list, tuple)):
        if not ranges:
            raise PdfEditError("拆分需要填写页码范围，例如 1-2;3")
        parts: list[str] = []
        for item in ranges:
            text = str(item if item is not None else "").strip()
            if not text:
                continue
            pieces = re.split(r"[;；|]+", text)
            parts.extend(p.strip() for p in pieces if p.strip())
        if not parts:
            raise PdfEditError("拆分需要填写页码范围，例如 1-2;3")
        return parts
    text = str(ranges).strip()
    if not text:
        raise PdfEditError("拆分需要填写页码范围，例如 1-2;3")
    if re.search(r"[;；|]", text):
        parts = [p.strip() for p in re.split(r"[;；|]+", text) if p.strip()]
    else:
        parts = [p.strip() for p in re.split(r"[,，]+", text) if p.strip()]
    if not parts:
        raise PdfEditError("拆分需要填写页码范围，例如 1-2;3")
    return parts


def _range_label(pages: list[int]) -> str:
    if len(pages) == 1:
        return f"页{pages[0]}"
    if pages == list(range(pages[0], pages[-1] + 1)):
        return f"页{pages[0]}-{pages[-1]}"
    return "页" + "_".join(str(n) for n in pages)


# ---------------------------------------------------------------------------
# PDF 编辑操作
# ---------------------------------------------------------------------------


def pdf_merge(files: Iterable[str | os.PathLike] | str | os.PathLike, out: Any = None) -> dict[str, Any]:
    """合并多个 PDF；不覆盖已有文件。"""
    before = 0
    tmp: Path | None = None
    try:
        mod = _require_pymupdf()
        if isinstance(files, (str, os.PathLike)):
            items: list[Any] = [files]
        else:
            items = list(files or [])
        if not items:
            raise PdfEditError("合并 PDF 至少需要一个文件")
        srcs = [Path(str(p)).expanduser() for p in items]
        for p in srcs:
            if not p.exists():
                raise PdfEditError(f"源文件不存在：{p}")
            if not p.is_file():
                raise PdfEditError(f"源路径不是文件：{p}")
        before = sum(_file_size(p) for p in srcs)
        out_path = _resolve_out(
            out, srcs, srcs[0].parent, f"{srcs[0].stem}_合并.pdf"
        )
        merged = mod.open()
        try:
            for p in srcs:
                src_doc = _open_pdf(mod, p)
                try:
                    merged.insert_pdf(src_doc)
                finally:
                    try:
                        src_doc.close()
                    except Exception:
                        pass
            if int(getattr(merged, "page_count", 0) or 0) <= 0:
                raise PdfEditError("合并后的 PDF 没有页面")
            tmp = _tmp_for(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            merged.save(str(tmp), garbage=4, deflate=True)
        finally:
            try:
                merged.close()
            except Exception:
                pass
        _check_nonempty(tmp)
        os.replace(tmp, out_path)
        return _ok([out_path], before)
    except PdfEditError as exc:
        if tmp is not None:
            _cleanup_paths([tmp])
        return _fail(str(exc), before)
    except Exception as exc:
        if tmp is not None:
            _cleanup_paths([tmp])
        return _fail(f"合并 PDF 失败：{_short_error(exc)}", before)


def pdf_split(
    src: str | os.PathLike,
    ranges: Any,
    out_dir: str | os.PathLike | None = None,
) -> dict[str, Any]:
    """按页码范围拆成多个文件，文件名：源名_页1-3.pdf。"""
    before = _file_size(Path(str(src)).expanduser())
    planned: list[tuple[Path, Path]] = []
    moved: list[Path] = []
    try:
        mod = _require_pymupdf()
        src_path = Path(str(src)).expanduser()
        doc = _open_pdf(mod, src_path)
        try:
            total = int(doc.page_count)
            parts = _split_ranges(ranges)
            base_dir = (
                Path(str(out_dir)).expanduser() if out_dir is not None else src_path.parent
            )
            if base_dir.exists() and not base_dir.is_dir():
                raise PdfEditError(f"输出目录不是文件夹：{base_dir}")
            reserved: set[str] = set()
            for part in parts:
                pages = parse_pages(part, total)
                label = _range_label(pages)
                final = _unique_path(
                    base_dir / f"{src_path.stem}_{label}.pdf",
                    protected=[src_path],
                    reserved=reserved,
                )
                tmp = _tmp_for(final)
                dst = mod.open()
                try:
                    for n in pages:
                        dst.insert_pdf(doc, from_page=n - 1, to_page=n - 1)
                    if int(getattr(dst, "page_count", 0) or 0) <= 0:
                        raise PdfEditError(f"拆分范围没有页面：{part}")
                    final.parent.mkdir(parents=True, exist_ok=True)
                    dst.save(str(tmp), garbage=4, deflate=True)
                finally:
                    try:
                        dst.close()
                    except Exception:
                        pass
                _check_nonempty(tmp)
                planned.append((tmp, final))
            for tmp, final in planned:
                os.replace(tmp, final)
                moved.append(final)
            return _ok(moved, before)
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        _cleanup_paths([t for t, _ in planned] + moved)
        return _fail(str(exc), before)
    except Exception as exc:
        _cleanup_paths([t for t, _ in planned] + moved)
        return _fail(f"拆分 PDF 失败：{_short_error(exc)}", before)


def pdf_delete_pages(
    src: str | os.PathLike,
    pages: Any,
    out: Any = None,
) -> dict[str, Any]:
    """删除指定页，至少保留一页。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    try:
        mod = _require_pymupdf()
        doc = _open_pdf(mod, src_path)
        try:
            total = int(doc.page_count)
            page_list = parse_pages(pages, total)
            delete_set = {p - 1 for p in page_list}
            if len(delete_set) >= total:
                raise PdfEditError("不能删除所有页面，至少要保留一页")
            out_path = _resolve_out(
                out, [src_path], src_path.parent, f"{src_path.stem}_删页.pdf"
            )
            new_doc = mod.open()
            try:
                for idx in range(total):
                    if idx in delete_set:
                        continue
                    new_doc.insert_pdf(doc, from_page=idx, to_page=idx)
                if int(getattr(new_doc, "page_count", 0) or 0) <= 0:
                    raise PdfEditError("删除后没有页面了")
                _save_pdf(new_doc, out_path)
            finally:
                try:
                    new_doc.close()
                except Exception:
                    pass
            return _ok([out_path], before)
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        return _fail(str(exc), before)
    except Exception as exc:
        return _fail(f"删除页失败：{_short_error(exc)}", before)


def pdf_rotate(
    src: str | os.PathLike,
    pages: Any,
    angle: int | str,
    out: Any = None,
) -> dict[str, Any]:
    """把指定页旋转 90 / 180 / 270 度（在原有角度上累加）。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    try:
        mod = _require_pymupdf()
        try:
            angle_n = int(str(angle).strip())
        except (TypeError, ValueError):
            raise PdfEditError("旋转角度只能是 90、180 或 270") from None
        if angle_n not in (90, 180, 270):
            raise PdfEditError("旋转角度只能是 90、180 或 270")
        doc = _open_pdf(mod, src_path)
        try:
            total = int(doc.page_count)
            if pages is None or (
                isinstance(pages, str)
                and pages.strip().lower() in ("", "all", "全部")
            ):
                targets = list(range(1, total + 1))
            else:
                targets = parse_pages(pages, total)
            for n in targets:
                page = doc.load_page(n - 1)
                try:
                    current = int(page.rotation or 0)
                except Exception:
                    current = 0
                page.set_rotation((current + angle_n) % 360)
            out_path = _resolve_out(
                out, [src_path], src_path.parent, f"{src_path.stem}_旋转.pdf"
            )
            _save_pdf(doc, out_path)
            return _ok([out_path], before)
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        return _fail(str(exc), before)
    except Exception as exc:
        return _fail(f"旋转 PDF 失败：{_short_error(exc)}", before)


def _normalize_quality(quality: Any) -> tuple[str, int]:
    """压缩质量：高 / 中 / 低 → (中文名, JPEG 质量)。"""
    text = str(quality if quality is not None else "中").strip().lower()
    table = {
        "高": ("高", 85),
        "中": ("中", 65),
        "低": ("低", 45),
        "high": ("高", 85),
        "medium": ("中", 65),
        "low": ("低", 45),
        "h": ("高", 85),
        "m": ("中", 65),
        "l": ("低", 45),
    }
    numbers = {"85": ("高", 85), "65": ("中", 65), "45": ("低", 45)}
    if text in table:
        return table[text]
    if text in numbers:
        return numbers[text]
    try:
        q = int(text)
    except ValueError:
        raise PdfEditError("压缩质量只能是 高、中、低") from None
    q = max(1, min(100, q))
    label = "高" if q >= 80 else ("低" if q <= 50 else "中")
    return label, q


def _human_size(n: int) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} 字节"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def pdf_compress(
    src: str | os.PathLike,
    quality: Any = "中",
    out: Any = None,
) -> dict[str, Any]:
    """压缩 PDF：garbage=4 + deflate，并重压图片；报告压缩前后大小。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    temps: list[Path] = []
    try:
        mod = _require_pymupdf()
        label, q = _normalize_quality(quality)
        # 先确认源文件能打开
        check = _open_pdf(mod, src_path)
        try:
            check.close()
        except Exception:
            pass
        out_path = _resolve_out(
            out, [src_path], src_path.parent, f"{src_path.stem}_压缩.pdf"
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)

        # 不同档位尝试几轮，取最小的结果
        attempts: list[tuple[int, int]] = [
            (q, 300),
        ]
        if label == "中":
            attempts.append((max(35, q - 15), 150))
        elif label == "低":
            attempts.append((max(25, q - 12), 110))
        best_tmp: Path | None = None
        best_size: int | None = None
        for attempt_q, dpi_target in attempts:
            tmp = _tmp_for(out_path)
            temps.append(tmp)
            doc = _open_pdf(mod, src_path)
            try:
                rewrite = getattr(doc, "rewrite_images", None)
                if callable(rewrite):
                    try:
                        rewrite(
                            quality=attempt_q,
                            lossy=True,
                            lossless=True,
                            bitonal=True,
                            color=True,
                            gray=True,
                        )
                    except Exception:
                        # 老版本/特殊 PDF 不支持重压图片时，至少做无损压缩
                        pass
                doc.save(str(tmp), garbage=4, deflate=True)
            finally:
                try:
                    doc.close()
                except Exception:
                    pass
            _check_nonempty(tmp)
            size = _file_size(tmp)
            if best_size is None or size < best_size:
                best_size = size
                best_tmp = tmp

        assert best_tmp is not None
        os.replace(best_tmp, out_path)
        for t in temps:
            if t != best_tmp:
                _cleanup_paths([t])
        after = _file_size(out_path)
        message = (
            f"压缩前 {_human_size(before)}（{before} 字节） → "
            f"压缩后 {_human_size(after)}（{after} 字节）"
        )
        if after >= before:
            message += "；这个文件本身已经很紧凑，没有变小"
        return _ok(
            [out_path],
            before,
            quality=label,
            message=message,
        )
    except PdfEditError as exc:
        _cleanup_paths(temps)
        return _fail(str(exc), before)
    except Exception as exc:
        _cleanup_paths(temps)
        return _fail(f"压缩 PDF 失败：{_short_error(exc)}", before)


def pdf_to_images(
    src: str | os.PathLike,
    dpi: int = 150,
    pages: Any = None,
    fmt: str = "png",
    out_dir: str | os.PathLike | None = None,
) -> dict[str, Any]:
    """把 PDF 每一页渲染成图片（png/jpg）。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    planned: list[tuple[Path, Path]] = []
    moved: list[Path] = []
    try:
        mod = _require_pymupdf()
        try:
            dpi_n = int(dpi)
        except (TypeError, ValueError):
            raise PdfEditError("DPI 必须是正整数") from None
        if dpi_n <= 0 or dpi_n > 2400:
            raise PdfEditError("DPI 必须是 1 到 2400 之间的整数")
        ext = conv.normalize_ext(fmt)
        if ext == "jpeg":
            ext = "jpg"
        if ext not in ("png", "jpg"):
            raise PdfEditError("图片格式只支持 png 或 jpg")
        doc = _open_pdf(mod, src_path)
        try:
            total = int(doc.page_count)
            if pages is None or (
                isinstance(pages, str)
                and pages.strip().lower() in ("", "all", "全部")
            ):
                page_list = list(range(1, total + 1))
            else:
                page_list = parse_pages(pages, total)
            base_dir = (
                Path(str(out_dir)).expanduser() if out_dir is not None else src_path.parent
            )
            if base_dir.exists() and not base_dir.is_dir():
                raise PdfEditError(f"输出目录不是文件夹：{base_dir}")
            reserved: set[str] = set()
            zoom = dpi_n / 72.0
            for page_no in page_list:
                final = _unique_path(
                    base_dir / f"{src_path.stem}_{page_no}.{ext}",
                    protected=[src_path],
                    reserved=reserved,
                )
                tmp = _tmp_for(final, suffix=final.suffix)
                page = doc.load_page(page_no - 1)
                try:
                    matrix = mod.Matrix(zoom, zoom)
                    pix = page.get_pixmap(matrix=matrix, alpha=False)
                    final.parent.mkdir(parents=True, exist_ok=True)
                    pix.save(str(tmp))
                except PdfEditError:
                    raise
                except Exception as exc:
                    raise PdfEditError(
                        f"第 {page_no} 页转图片失败：{_short_error(exc)}"
                    ) from None
                _check_nonempty(tmp)
                planned.append((tmp, final))
            for tmp, final in planned:
                os.replace(tmp, final)
                moved.append(final)
            return _ok(
                moved,
                before,
                dpi=dpi_n,
                pages=page_list,
                format=ext,
            )
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        _cleanup_paths([t for t, _ in planned] + moved)
        return _fail(str(exc), before)
    except Exception as exc:
        _cleanup_paths([t for t, _ in planned] + moved)
        return _fail(f"PDF 转图片失败：{_short_error(exc)}", before)


def images_to_pdf(
    files: Iterable[str | os.PathLike] | str | os.PathLike,
    out: Any = None,
) -> dict[str, Any]:
    """把一张或多张图片合成一个 PDF，每张图一页。"""
    before = 0
    tmp: Path | None = None
    try:
        mod = _require_pymupdf()
        if isinstance(files, (str, os.PathLike)):
            items: list[Any] = [files]
        else:
            items = list(files or [])
        if not items:
            raise PdfEditError("图片转 PDF 至少需要一张图片")
        srcs = [Path(str(p)).expanduser() for p in items]
        for p in srcs:
            if not p.exists():
                raise PdfEditError(f"源文件不存在：{p}")
            if not p.is_file():
                raise PdfEditError(f"源路径不是文件：{p}")
        before = sum(_file_size(p) for p in srcs)
        out_path = _resolve_out(
            out, srcs, srcs[0].parent, f"{srcs[0].stem}.pdf"
        )
        new_doc = mod.open()
        try:
            for img in srcs:
                try:
                    pix = mod.Pixmap(str(img))
                except Exception as exc:
                    raise PdfEditError(
                        f"打不开图片：{img.name}（{_short_error(exc)}）"
                    ) from None
                width = max(1.0, float(pix.width) * 72.0 / 96.0)
                height = max(1.0, float(pix.height) * 72.0 / 96.0)
                page = new_doc.new_page(width=width, height=height)
                try:
                    page.insert_image(page.rect, filename=str(img))
                except Exception as exc:
                    raise PdfEditError(
                        f"图片写入 PDF 失败：{img.name}（{_short_error(exc)}）"
                    ) from None
            if int(getattr(new_doc, "page_count", 0) or 0) <= 0:
                raise PdfEditError("没有生成任何页面")
            tmp = _tmp_for(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            new_doc.save(str(tmp), garbage=4, deflate=True)
        finally:
            try:
                new_doc.close()
            except Exception:
                pass
        _check_nonempty(tmp)
        os.replace(tmp, out_path)
        return _ok([out_path], before, page_count=len(srcs))
    except PdfEditError as exc:
        if tmp is not None:
            _cleanup_paths([tmp])
        return _fail(str(exc), before)
    except Exception as exc:
        if tmp is not None:
            _cleanup_paths([tmp])
        return _fail(f"图片转 PDF 失败：{_short_error(exc)}", before)


# ---------------------------------------------------------------------------
# 水印与加密
# ---------------------------------------------------------------------------


def find_cjk_font() -> str:
    """找一个系统里能显示中文的字体文件，找不到返回空字符串。"""
    if sys.platform.startswith("win"):
        keys = ["win32"]
    elif sys.platform == "darwin":
        keys = ["darwin"]
    else:
        keys = ["linux"]
    candidates: list[str] = []
    for key in keys:
        candidates.extend(CJK_FONT_CANDIDATES.get(key, []))
    # 额外候选路径：环境变量指定优先
    env_font = os.environ.get("AGENT_ROUTER_CJK_FONT", "").strip()
    if env_font:
        candidates.insert(0, env_font)
    for cand in candidates:
        try:
            if cand and Path(cand).is_file():
                return cand
        except OSError:
            continue
    return ""


def pdf_watermark(
    src: str | os.PathLike,
    text: str,
    out: Any = None,
    *,
    font_path: str | None = None,
    opacity: float = 0.22,
) -> dict[str, Any]:
    """给 PDF 每页加一段斜着的水印文字；中文用系统字体，找不到就跳过并提示。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    try:
        mod = _require_pymupdf()
        label = str(text or "").strip()
        if not label:
            raise PdfEditError("水印文字不能为空")
        doc = _open_pdf(mod, src_path)
        try:
            total = int(doc.page_count)
            out_path = _resolve_out(
                out, [src_path], src_path.parent, f"{src_path.stem}_水印.pdf"
            )
            needs_cjk = bool(CJK_RE.search(label))
            chosen_font = ""
            if font_path:
                try:
                    if Path(font_path).expanduser().is_file():
                        chosen_font = str(Path(font_path).expanduser())
                except OSError:
                    chosen_font = ""
            if needs_cjk and not chosen_font:
                chosen_font = find_cjk_font()
            warning = ""
            if needs_cjk and not chosen_font:
                warning = (
                    "没找到可用的中文字体，已跳过加水印："
                    f"{src_path.stem}（输出为原 PDF 副本）"
                )
                _save_pdf(doc, out_path)
                return _ok(
                    [out_path],
                    before,
                    message=warning,
                    warning=warning,
                    watermark=False,
                )
            try:
                opacity_f = max(0.05, min(1.0, float(opacity)))
            except (TypeError, ValueError):
                opacity_f = 0.22
            for idx in range(total):
                page = doc.load_page(idx)
                try:
                    rect = page.rect
                    w = float(rect.width)
                    h = float(rect.height)
                    fontsize = max(18.0, min(w, h) / 7.0)
                    point = mod.Point(rect.x0 + w * 0.10, rect.y0 + h * 0.60)
                    morph = (point, mod.Matrix(35))
                    kwargs: dict[str, Any] = {
                        "fontsize": fontsize,
                        "color": (0.45, 0.45, 0.45),
                        "fill_opacity": opacity_f,
                        "morph": morph,
                    }
                    if chosen_font:
                        page.insert_text(
                            point,
                            label,
                            fontname="F0",
                            fontfile=chosen_font,
                            **kwargs,
                        )
                    else:
                        page.insert_text(point, label, fontname="helv", **kwargs)
                except Exception as exc:
                    raise PdfEditError(
                        f"第 {idx + 1} 页加水印失败：{_short_error(exc)}"
                    ) from None
            # 只嵌入用到的字形，避免把整套中文字体塞进 PDF
            subset = getattr(doc, "subset_fonts", None)
            if callable(subset):
                try:
                    subset()
                except Exception:
                    pass
            _save_pdf(doc, out_path)
            return _ok(
                [out_path],
                before,
                message=f"已加上水印：{label}",
                font=chosen_font,
                watermark=True,
            )
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        return _fail(str(exc), before)
    except Exception as exc:
        return _fail(f"加水印失败：{_short_error(exc)}", before)


# 别名：两种叫法都支持
pdf_add_watermark = pdf_watermark


def pdf_encrypt(
    src: str | os.PathLike,
    password: str,
    out: Any = None,
) -> dict[str, Any]:
    """给 PDF 加密（打开时需要密码）。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    try:
        mod = _require_pymupdf()
        pwd = str(password or "")
        if not pwd:
            raise PdfEditError("加密密码不能为空")
        doc = _open_pdf(mod, src_path)
        try:
            out_path = _resolve_out(
                out, [src_path], src_path.parent, f"{src_path.stem}_加密.pdf"
            )
            encryption = getattr(mod, "PDF_ENCRYPT_AES_256", None)
            save_kwargs: dict[str, Any] = {
                "user_pw": pwd,
                "owner_pw": pwd,
            }
            if encryption is not None:
                save_kwargs["encryption"] = encryption
            _save_pdf(doc, out_path, **save_kwargs)
            return _ok([out_path], before, message="已加密 PDF，打开时需要密码")
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        return _fail(str(exc), before)
    except Exception as exc:
        return _fail(f"PDF 加密失败：{_short_error(exc)}", before)


def pdf_decrypt(
    src: str | os.PathLike,
    password: str = "",
    out: Any = None,
) -> dict[str, Any]:
    """去掉 PDF 密码保护。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    try:
        mod = _require_pymupdf()
        if not src_path.exists():
            raise PdfEditError(f"源文件不存在：{src_path}")
        if not src_path.is_file():
            raise PdfEditError(f"源路径不是文件：{src_path}")
        try:
            doc = mod.open(str(src_path))
        except Exception as exc:
            raise PdfEditError(
                f"打不开 PDF：{src_path.name}（{_short_error(exc)}）"
            ) from None
        try:
            if doc.needs_pass:
                ok = False
                try:
                    ok = bool(doc.authenticate(str(password or "")))
                except Exception:
                    ok = False
                if not ok:
                    raise PdfEditError("PDF 密码不对，去不掉密码")
            out_path = _resolve_out(
                out, [src_path], src_path.parent, f"{src_path.stem}_去密码.pdf"
            )
            encryption = getattr(mod, "PDF_ENCRYPT_NONE", None)
            save_kwargs: dict[str, Any] = {}
            if encryption is not None:
                save_kwargs["encryption"] = encryption
            _save_pdf(doc, out_path, **save_kwargs)
            return _ok([out_path], before, message="已去掉 PDF 密码")
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except PdfEditError as exc:
        return _fail(str(exc), before)
    except Exception as exc:
        return _fail(f"PDF 去密码失败：{_short_error(exc)}", before)


# 别名：去密码也常用 remove_password 这个叫法
pdf_remove_password = pdf_decrypt


# ---------------------------------------------------------------------------
# PDF → Word（pdf2docx 优先，缺了退化文本）
# ---------------------------------------------------------------------------


def _import_pdf2docx():
    try:
        from pdf2docx import Converter  # type: ignore

        return Converter
    except Exception:
        return None


def pdf_to_docx(src: str | os.PathLike, out: Any = None) -> dict[str, Any]:
    """PDF 转 Word；没装 pdf2docx 时退化成 txt 并在结果里说明安装方法。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    tmp: Path | None = None
    try:
        mod = _require_pymupdf()
        # 先用 PyMuPDF 确认 PDF 能打开
        check = _open_pdf(mod, src_path)
        try:
            total = int(check.page_count)
        finally:
            try:
                check.close()
            except Exception:
                pass
        converter_cls = _import_pdf2docx()
        if converter_cls is not None:
            out_path = _resolve_out(
                out, [src_path], src_path.parent, f"{src_path.stem}.docx",
                force_suffix=".docx",
            )
            tmp = _tmp_for(out_path, suffix=".tmp.docx")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                cv = converter_cls(str(src_path))
                try:
                    cv.convert(str(tmp))
                finally:
                    try:
                        cv.close()
                    except Exception:
                        pass
            except Exception as exc:
                raise PdfEditError(
                    f"PDF 转 Word 失败：{_short_error(exc)}"
                ) from None
            _check_nonempty(tmp, "Word 文件")
            try:
                head = tmp.read_bytes()[:2]
            except OSError as exc:
                raise PdfEditError(f"读 Word 文件失败：{_short_error(exc)}") from None
            if head != b"PK":
                raise PdfEditError("PDF 转 Word 失败：生成的不是有效的 docx 文件")
            os.replace(tmp, out_path)
            return _ok(
                [out_path],
                before,
                format="docx",
                note=None,
                message="已转成 Word 文档",
            )

        # 没装 pdf2docx：退化成 txt
        note = "没装 pdf2docx，先给文本版，装法：pip install pdf2docx"
        out_path = _resolve_out(
            out, [src_path], src_path.parent, f"{src_path.stem}.txt",
            force_suffix=".txt",
        )
        doc = _open_pdf(mod, src_path)
        try:
            chunks: list[str] = []
            for idx in range(total):
                try:
                    page_text = doc.load_page(idx).get_text("text") or ""
                except Exception as exc:
                    raise PdfEditError(
                        f"读取第 {idx + 1} 页文字失败：{_short_error(exc)}"
                    ) from None
                chunks.append(page_text.rstrip())
        finally:
            try:
                doc.close()
            except Exception:
                pass
        text = "\n\n".join(c for c in chunks if c).strip()
        if not text:
            text = f"（这份 PDF 共 {total} 页，没有提取到文字，可能是扫描件）"
        tmp = _tmp_for(out_path, suffix=".tmp.txt")
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            raise PdfEditError(f"写文本文件失败：{_short_error(exc)}") from None
        _check_nonempty(tmp, "文本文件")
        os.replace(tmp, out_path)
        return _ok(
            [out_path],
            before,
            format="txt",
            fallback=True,
            note=note,
            message=note,
        )
    except PdfEditError as exc:
        if tmp is not None:
            _cleanup_paths([tmp])
        return _fail(str(exc), before)
    except Exception as exc:
        if tmp is not None:
            _cleanup_paths([tmp])
        return _fail(f"PDF 转 Word 失败：{_short_error(exc)}", before)


# ---------------------------------------------------------------------------
# 文档 → PDF：复用 T27 引擎
# ---------------------------------------------------------------------------


def doc_to_pdf(
    src: str | os.PathLike,
    out: Any = None,
    out_dir: str | os.PathLike | None = None,
    runner=None,
) -> dict[str, Any]:
    """docx/md/html/表格/幻灯片 → PDF，直接复用 convert.convert_file（T27 引擎）。"""
    src_path = Path(str(src)).expanduser()
    before = _file_size(src_path)
    try:
        if not src_path.exists():
            raise PdfEditError(f"源文件不存在：{src_path}")
        if not src_path.is_file():
            raise PdfEditError(f"源路径不是文件：{src_path}")
        explicit_file: Path | None = None
        planned_final: Path | None = None
        if out is not None and str(out).strip():
            out_raw = Path(str(out)).expanduser()
            if out_raw.exists() and out_raw.is_dir():
                target_dir = out_raw
            elif not out_raw.suffix:
                target_dir = out_raw
            else:
                explicit_file = out_raw
                target_dir = out_raw.parent
        elif out_dir is not None and str(out_dir).strip():
            target_dir = Path(str(out_dir)).expanduser()
        else:
            target_dir = src_path.parent
        if explicit_file is not None:
            planned_final = _resolve_out(
                explicit_file, [src_path], target_dir, f"{src_path.stem}.pdf"
            )

        res = conv.convert_file(
            src_path,
            "pdf",
            out_dir=target_dir,
            runner=runner,
        )
        if not res.get("ok"):
            raise PdfEditError(res.get("error") or "文档转 PDF 失败")
        produced = Path(str(res.get("out_path") or ""))
        _check_nonempty(produced)
        if explicit_file is not None and planned_final is not None:
            final = planned_final
            if not _same_path(produced, final):
                try:
                    final.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(produced), str(final))
                except OSError as exc:
                    raise PdfEditError(
                        f"写输出文件失败：{final}（{_short_error(exc)}）"
                    ) from None
            produced = final
        _check_nonempty(produced)
        return _ok(
            [produced],
            before,
            message="已转成 PDF",
            route=res.get("route"),
        )
    except PdfEditError as exc:
        return _fail(str(exc), before)
    except Exception as exc:
        return _fail(f"文档转 PDF 失败：{_short_error(exc)}", before)
