"""T8 工作隔离：每个任务在独立工作副本里跑，并算出改动过的文件。

- git 仓库：用 `git worktree add -b ar-<task_id>` 建到 ~/.agent-router/workspaces/<task_id>/
- 非 git 目录：复制一份过去，跳过依赖/缓存/构建目录和超过 50MB 的单文件
- 任务结束比对改动文件：git 看 diff/status，副本递归比对同名文件的大小与哈希
- 所有子进程参数都走列表，不经过 shell；git 用 shutil.which 找绝对路径
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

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


class WorkspaceError(Exception):
    """工作副本相关错误，消息是给用户看的中文。"""


def workspace_root() -> Path:
    """所有任务工作副本的存放根目录：~/.agent-router/workspaces。"""
    return Path.home() / ".agent-router" / "workspaces"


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
