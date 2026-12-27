"""T8 工作隔离：每个任务在独立工作副本里跑，并算出改动过的文件。

- git 仓库：用 `git worktree add -b ar-<task_id>` 建到 <数据目录>/workspaces/<task_id>/
- 非 git 目录：复制一份过去，跳过依赖/缓存/构建目录和超过 50MB 的单文件
- 任务结束比对改动文件：git 看 diff/status，副本递归比对同名文件的大小与哈希
- 所有子进程参数都走列表，不经过 shell；git 用 shutil.which 找绝对路径
"""

from __future__ import annotations

import difflib
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

from . import config

# 复制与比对都要跳过的目录名
IGNORED_NAMES = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
}
# 单个文件超过 50MB 不复制
MAX_COPY_FILE_BYTES = 50 * 1024 * 1024
# T10：diff 总大小上限（约 200KB，超了截断并标明）
MAX_DIFF_BYTES = 200 * 1024
# 原文件全文最多保留多少字符
MAX_ORIGINAL_CHARS = 20000
# 无法生成 diff 时的中文标注
NON_GIT_NO_DIFF_NOTE = "非 git 目录，无 diff"
NON_GIT_SNAPSHOT_NOTE = "非 git 目录，已对比开工前快照生成 diff"


class WorkspaceError(Exception):
    """工作副本相关错误，消息是给用户看的中文。"""


def workspace_root() -> Path:
    """所有任务工作副本的存放根目录：<数据目录>/workspaces。"""
    return config.app_dir() / "workspaces"


def _git_path() -> str | None:
    return shutil.which("git")


def _run_git(argv: list[str], cwd: str | Path | None = None, timeout: float = 30.0):
    """跑一条 git 命令（列表参数、不走 shell），返回 CompletedProcess。"""
    return subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
    )


def _git_toplevel(base: Path) -> str | None:
    """目录在 git 仓库里就返回仓库根目录，否则返回 None。"""
    git = _git_path()
    if not git:
        if (base / ".git").exists():
            raise WorkspaceError("没找到 git 命令，无法为 git 仓库创建工作副本")
        return None
    try:
        res = _run_git([git, "-C", str(base), "rev-parse", "--show-toplevel"])
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    top = (res.stdout or "").strip()
    return top or None


def _ignore_for_copy(src: str, names: list[str]) -> set[str]:
    """shutil.copytree 的 ignore 回调：跳过指定目录和超大单文件。"""
    ignored: set[str] = set()
    for name in names:
        if name in IGNORED_NAMES:
            ignored.add(name)
            continue
        full = Path(src) / name
        try:
            if full.is_file() and full.stat().st_size > MAX_COPY_FILE_BYTES:
                ignored.add(name)
        except OSError:
            pass
    return ignored


def prepare_workspace(base_dir: str | Path, task_id: str) -> dict:
    """为任务建独立工作副本，返回 workdir / branch / kind / base_commit。"""
    base = Path(base_dir).expanduser()
    if not base.is_dir():
        raise WorkspaceError(f"原目录不存在或不是目录：{base}")

    root = workspace_root()
    root.mkdir(parents=True, exist_ok=True)
    dest = root / task_id
    if dest.exists():
        raise WorkspaceError(f"工作副本目录已存在：{dest}")

    top = _git_toplevel(base)
    if top:
        git = _git_path()
        if not git:
            raise WorkspaceError("没找到 git 命令，无法为 git 仓库创建工作副本")
        branch = f"ar-{task_id}"
        head_res = _run_git([git, "-C", top, "rev-parse", "HEAD"])
        if head_res.returncode != 0:
            detail = (head_res.stderr or head_res.stdout or "").strip()
            raise WorkspaceError(
                "创建 git 工作副本失败：仓库还没有提交"
                + (f"（{detail}）" if detail else "")
            )
        base_commit = (head_res.stdout or "").strip()
        try:
            res = _run_git(
                [git, "-C", top, "worktree", "add", "-b", branch, str(dest), base_commit]
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkspaceError(f"创建 git 工作副本失败：{exc}") from exc
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            raise WorkspaceError(f"创建 git 工作副本失败：{detail or '未知错误'}")
        return {
            "workdir": str(dest),
            "branch": branch,
            "kind": "git",
            "base_commit": base_commit,
            "repo_root": top,
        }

    try:
        shutil.copytree(base, dest, ignore=_ignore_for_copy)
    except Exception as exc:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise WorkspaceError(f"复制工作副本失败：{exc}") from exc
    return {
        "workdir": str(dest),
        "branch": "",
        "kind": "copy",
        "base_commit": "",
        "repo_root": "",
    }


# ---------------------------------------------------------------------------
# 改动了哪些文件
# ---------------------------------------------------------------------------


def _clean_rel(path: str) -> str:
    text = (path or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _git_changed_files(workdir: str | Path, base_commit: str) -> list[str]:
    """git 仓库：base 到现在的工作树 diff + status（含未跟踪文件）。"""
    git = _git_path()
    if not git:
        return []
    changed: set[str] = set()
    work = str(workdir)
    if base_commit:
        try:
            res = _run_git([git, "-C", work, "diff", "--name-only", "-z", base_commit])
            if res.returncode == 0:
                for item in (res.stdout or "").split("\0"):
                    rel = _clean_rel(item)
                    if rel and not rel.startswith("../"):
                        changed.add(rel)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        res = _run_git([git, "-C", work, "status", "--porcelain", "-z", "-uall"])
        if res.returncode == 0:
            parts = (res.stdout or "").split("\0")
            i = 0
            while i < len(parts):
                rec = parts[i]
                i += 1
                if len(rec) < 4:
                    continue
                xy = rec[:2]
                path = rec[3:]
                # 重命名/复制会紧跟一条原路径记录，跳过它
                if "R" in xy or "C" in xy:
                    if i < len(parts):
                        i += 1
                rel = _clean_rel(path)
                if rel and not rel.startswith("../"):
                    changed.add(rel)
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(changed)


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _snapshot(root: Path) -> dict[str, tuple[int, int, Path]]:
    """递归记下文件相对路径 -> (大小, mtime_ns, 绝对路径)，跳过忽略目录与超大文件。"""
    out: dict[str, tuple[int, int, Path]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_NAMES]
        base = Path(dirpath)
        for name in filenames:
            if name in IGNORED_NAMES:
                continue
            full = base / name
            try:
                st = full.stat()
            except OSError:
                continue
            if not full.is_file():
                continue
            if st.st_size > MAX_COPY_FILE_BYTES:
                continue
            rel = full.relative_to(root).as_posix()
            out[rel] = (st.st_size, st.st_mtime_ns, full)
    return out


def _copy_changed_files(workdir: str | Path, base_dir: str | Path) -> list[str]:
    """非 git 副本：递归比对同名文件，大小或内容哈希不同就算改过。"""
    work = Path(workdir)
    base = Path(base_dir)
    if not work.is_dir() or not base.is_dir():
        return []
    base_snap = _snapshot(base)
    work_snap = _snapshot(work)
    changed: list[str] = []
    for rel in sorted(set(base_snap) | set(work_snap)):
        b = base_snap.get(rel)
        w = work_snap.get(rel)
        if b is None or w is None:
            changed.append(rel)
            continue
        if b[0] != w[0]:
            changed.append(rel)
            continue
        try:
            if _file_digest(b[2]) != _file_digest(w[2]):
                changed.append(rel)
        except OSError:
            # 读不了就退回比 mtime
            if b[1] != w[1]:
                changed.append(rel)
    return changed


def changed_files(
    kind: str,
    workdir: str | Path,
    base_dir: str | Path,
    base_commit: str = "",
) -> list[str]:
    """按工作副本类型算出任务改动的相对路径列表。"""
    if kind == "git":
        return _git_changed_files(workdir, base_commit)
    if kind == "copy":
        return _copy_changed_files(workdir, base_dir)
    return []


# ---------------------------------------------------------------------------
# T10：结构化改动收集（文件、增删行数、新文件、原文、diff 段）
# ---------------------------------------------------------------------------


def _read_text_file(path: Path) -> tuple[str | None, bool]:
    """读文本文件，返回（内容, 是否二进制）；读不了返回 (None, False)。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return None, False
    if b"\x00" in raw[:8192]:
        return None, True
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        # 旧文件可能不是 UTF-8（例如 Windows 的 GBK），尽量兜底显示
        return raw.decode("utf-8", errors="replace"), False


def _cap_original(text: str | None) -> str:
    if not text:
        return ""
    if len(text) <= MAX_ORIGINAL_CHARS:
        return text
    return text[:MAX_ORIGINAL_CHARS] + "\n（原文件太长，已截断）"


def _text_diff(rel: str, old_text: str, new_text: str, *, is_new: bool = False, is_deleted: bool = False) -> str:
    """用 difflib 生成统一格式 diff（非 git 副本 / 未跟踪新文件用）。"""
    old_lines = [] if is_new else old_text.splitlines()
    new_lines = [] if is_deleted else new_text.splitlines()
    fromfile = "/dev/null" if is_new else "a/" + rel
    tofile = "/dev/null" if is_deleted else "b/" + rel
    lines = list(
        difflib.unified_diff(
            old_lines, new_lines, fromfile=fromfile, tofile=tofile, lineterm=""
        )
    )
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def _count_diff_lines(diff_text: str) -> tuple[int, int]:
    """从统一 diff 里数新增/删除行数（只数 hunk 里的内容行）。"""
    added = 0
    deleted = 0
    in_hunk = False
    for line in (diff_text or "").splitlines():
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            deleted += 1
    return added, deleted


def _git_status_map(work: str) -> dict[str, str]:
    """解析 git status --porcelain -z，返回 相对路径 -> XY 状态码。"""
    git = _git_path()
    if not git:
        return {}
    out: dict[str, str] = {}
    try:
        res = _run_git([git, "-C", work, "status", "--porcelain", "-z", "-uall"])
    except (OSError, subprocess.SubprocessError):
        return out
    if res.returncode != 0:
        return out
    parts = (res.stdout or "").split("\0")
    i = 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if len(rec) < 4:
            continue
        xy = rec[:2]
        path = rec[3:]
        if "R" in xy or "C" in xy:
            if i < len(parts):
                i += 1
        rel = _clean_rel(path)
        if rel and not rel.startswith("../"):
            out[rel] = xy
    return out


def _git_blob_at(work: str, ref: str, rel: str) -> str | None:
    """取 base ref 里某个文件的原文；不存在/二进制/失败返回 None。"""
    git = _git_path()
    if not git or not ref:
        return None
    try:
        res = _run_git([git, "-C", work, "show", f"{ref}:{rel}"], timeout=15.0)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    text = res.stdout or ""
    if "\x00" in text[:8192]:
        return None
    return text


def _git_file_diff(work: str, ref: str, rel: str, status_code: str) -> dict:
    """算 git 工作副本里单个文件的改动信息。"""
    git = _git_path()
    full = Path(work) / rel
    # 未跟踪的新文件：git diff 看不到，自己用 difflib 拼
    if status_code == "??" or (status_code and "A" in status_code and not ref):
        content, binary = _read_text_file(full)
        if binary:
            return {
                "path": rel,
                "added": 0,
                "deleted": 0,
                "is_new": True,
                "original": "",
                "diff": "（二进制文件，不显示 diff）\n",
            }
        if content is None:
            content = ""
        diff_text = _text_diff(rel, "", content, is_new=True)
        added, deleted = _count_diff_lines(diff_text)
        return {
            "path": rel,
            "added": added,
            "deleted": deleted,
            "is_new": True,
            "original": "",
            "diff": diff_text,
        }

    diff_text = ""
    added = 0
    deleted = 0
    numstat_ok = False
    if git and ref:
        try:
            ns = _run_git([git, "-C", work, "diff", "--numstat", ref, "--", rel])
        except (OSError, subprocess.SubprocessError):
            ns = None
        if ns is not None and ns.returncode == 0 and (ns.stdout or "").strip():
            row = (ns.stdout or "").strip().splitlines()[0].split("\t")
            if len(row) >= 2:
                try:
                    added = int(row[0])
                    deleted = int(row[1])
                    numstat_ok = True
                except ValueError:
                    # 二进制文件：git 用 "-" 表示
                    numstat_ok = True
        try:
            df = _run_git([git, "-C", work, "diff", ref, "--", rel])
            if df.returncode == 0:
                diff_text = df.stdout or ""
        except (OSError, subprocess.SubprocessError):
            diff_text = ""
    if not numstat_ok and diff_text:
        added, deleted = _count_diff_lines(diff_text)
    if not diff_text and not numstat_ok:
        # 读不到 git diff 时退回自己对比原文/现文件
        orig = _git_blob_at(work, ref, rel) or ""
        cur, binary = _read_text_file(full)
        if binary:
            diff_text = "（二进制文件，不显示 diff）\n"
        else:
            diff_text = _text_diff(rel, orig, cur or "", is_deleted=cur is None)
            added, deleted = _count_diff_lines(diff_text)

    original = _git_blob_at(work, ref, rel)
    is_new = not bool(original) and not bool(_git_path() and ref and _git_file_exists_in_ref(work, ref, rel))
    if original is None:
        # 新文件或二进制文件：原文留空；新文件标记 is_new
        is_new = not _git_file_exists_in_ref(work, ref, rel)
        original = ""
    return {
        "path": rel,
        "added": added,
        "deleted": deleted,
        "is_new": bool(is_new),
        "original": _cap_original(original),
        "diff": diff_text,
    }


def _git_file_exists_in_ref(work: str, ref: str, rel: str) -> bool:
    git = _git_path()
    if not git or not ref:
        return False
    try:
        res = _run_git([git, "-C", work, "cat-file", "-e", f"{ref}:{rel}"], timeout=10.0)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def _git_collect(workdir: str | Path, base_commit: str) -> list[dict]:
    work = str(workdir)
    ref = (base_commit or "").strip() or "HEAD"
    changed = _git_changed_files(work, ref)
    status_map = _git_status_map(work)
    files: list[dict] = []
    for rel in changed:
        info = _git_file_diff(work, ref, rel, status_map.get(rel, ""))
        files.append(info)
    return files


def _copy_collect(workdir: str | Path, base_dir: str | Path) -> list[dict] | None:
    work = Path(workdir)
    base = Path(base_dir)
    if not work.is_dir() or not base.is_dir():
        return None
    base_snap = _snapshot(base)
    work_snap = _snapshot(work)
    files: list[dict] = []
    for rel in sorted(set(base_snap) | set(work_snap)):
        b = base_snap.get(rel)
        w = work_snap.get(rel)
        if b is not None and w is not None:
            if b[0] == w[0]:
                try:
                    if _file_digest(b[2]) == _file_digest(w[2]):
                        continue
                except OSError:
                    if b[1] == w[1]:
                        continue
        is_new = b is None
        is_deleted = w is None
        old_text = ""
        new_text = ""
        if not is_new:
            text, binary = _read_text_file(b[2])
            if binary:
                files.append({
                    "path": rel,
                    "added": 0,
                    "deleted": 0,
                    "is_new": False,
                    "is_deleted": bool(is_deleted),
                    "original": "",
                    "diff": "（二进制文件，不显示 diff）\n",
                })
                continue
            old_text = text or ""
        if not is_deleted:
            text, binary = _read_text_file(w[2])
            if binary:
                files.append({
                    "path": rel,
                    "added": 0,
                    "deleted": 0,
                    "is_new": bool(is_new),
                    "is_deleted": False,
                    "original": _cap_original(old_text),
                    "diff": "（二进制文件，不显示 diff）\n",
                })
                continue
            new_text = text or ""
        diff_text = _text_diff(
            rel, old_text, new_text, is_new=is_new, is_deleted=is_deleted
        )
        added, deleted = _count_diff_lines(diff_text)
        files.append({
            "path": rel,
            "added": added,
            "deleted": deleted,
            "is_new": bool(is_new),
            "is_deleted": bool(is_deleted),
            "original": _cap_original(old_text),
            "diff": diff_text,
        })
    return files


def _apply_diff_limit(files: list[dict]) -> tuple[list[dict], bool]:
    """把总 diff 控制在 MAX_DIFF_BYTES 以内，超了截断并标明。"""
    budget = MAX_DIFF_BYTES
    truncated = False
    out: list[dict] = []
    for item in files:
        entry = dict(item)
        diff_text = entry.get("diff") or ""
        raw = diff_text.encode("utf-8")
        if budget <= 0:
            if raw:
                entry["diff"] = "（总 diff 超过 200KB，后续内容已截断）\n"
                truncated = True
            out.append(entry)
            continue
        if len(raw) > budget:
            cut = raw[:budget].decode("utf-8", errors="ignore")
            entry["diff"] = cut + "\n（diff 超过 200KB，已截断）\n"
            budget = 0
            truncated = True
        else:
            budget -= len(raw)
        out.append(entry)
    return out, truncated


def collect_changes(
    kind: str,
    workdir: str | Path,
    base_dir: str | Path,
    base_commit: str = "",
) -> dict:
    """收集任务的改动，返回结构化结果：

    {
      "kind": "git" | "copy" | "",
      "files": [{path, added, deleted, is_new, is_deleted?, original, diff}],
      "diff": "所有文件的 diff 拼在一起",
      "truncated": bool,
      "note": "非 git 目录时的中文说明（没有则为空）",
    }
    """
    files: list[dict] = []
    note = ""
    effective_kind = kind or ""
    if kind == "git":
        if _git_path():
            files = _git_collect(workdir, base_commit)
        else:
            # 没有 git 命令时退回对比开工前快照
            files = _copy_collect(workdir, base_dir) or []
            note = NON_GIT_SNAPSHOT_NOTE if files else NON_GIT_NO_DIFF_NOTE
    elif kind == "copy":
        collected = _copy_collect(workdir, base_dir)
        if collected is None:
            files = []
            note = NON_GIT_NO_DIFF_NOTE
        else:
            files = collected
            note = NON_GIT_SNAPSHOT_NOTE if files else NON_GIT_NO_DIFF_NOTE
    else:
        note = NON_GIT_NO_DIFF_NOTE

    files, truncated = _apply_diff_limit(files)
    combined = "".join(item.get("diff") or "" for item in files)
    if truncated and "已截断" not in combined[-200:]:
        combined += "\n（diff 超过 200KB，已截断）\n"
    if truncated and not note:
        note = "diff 超过 200KB，已截断"
    return {
        "kind": effective_kind,
        "files": files,
        "diff": combined,
        "truncated": bool(truncated),
        "note": note,
    }
