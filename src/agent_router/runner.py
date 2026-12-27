"""跨平台起子进程（代替 cc.sh 那套 shell 脚本）。

要点：
- 不经过 shell：argv 列表直接交给 subprocess，Windows 和 Mac 都能跑
- 起的时候建独立进程组，停的时候整组带走（不留孤儿进程）
- 环境变量按供应商配置组装（Anthropic 兼容 / OpenAI 兼容两套）
"""

from __future__ import annotations

import locale
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import procs

# 只读模式默认放行的工具（照抄 cc.sh 的老经验）
DEFAULT_ALLOWED_TOOLS = (
    "Bash(bash:*),Bash(sh:*),Bash(python3:*),Bash(ls:*),Bash(cat:*),"
    "Bash(chmod:*),Bash(mkdir:*),Read,Write,Edit,Glob,Grep"
)


class RunnerError(Exception):
    """起进程相关的错误，消息是给用户看的中文。"""


@dataclass
class RunResult:
    returncode: int
    output: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    lines: list[str] = field(default_factory=list)
    # T30 自定义智能体：单独收集的 stderr（默认空）
    stderr: str = ""


def resolve_cli(name: str) -> str | None:
    """找一个命令行工具的位置；带路径就照路径找，不然按 PATH 找。"""
    if not name:
        return None
    if os.sep in name or (os.altsep and os.altsep in name):
        p = Path(name).expanduser()
        return str(p) if p.is_file() else None
    return shutil.which(name)


def build_env(provider: dict | None, base_env: dict | None = None) -> dict:
    """按供应商配置拼环境变量。

    provider 为空时直接用当前环境（比如 Claude 官方订阅登录态）。
    """
    env = dict(os.environ if base_env is None else base_env)
    if not provider:
        return env
    kind = (provider.get("kind") or "anthropic").lower()
    url = (provider.get("base_url") or "").strip()
    key = (provider.get("api_key") or "").strip()
    model = (provider.get("model") or "").strip()
    if kind == "anthropic":
        if url:
            env["ANTHROPIC_BASE_URL"] = url
        if key:
            env["ANTHROPIC_AUTH_TOKEN"] = key
            env.pop("ANTHROPIC_API_KEY", None)  # 两者同时有会打架
        if model:
            env["ANTHROPIC_MODEL"] = model
            env["ANTHROPIC_SMALL_FAST_MODEL"] = model
    elif kind == "openai":
        if url:
            env["OPENAI_BASE_URL"] = url
        if key:
            env["OPENAI_API_KEY"] = key
        if model:
            env["OPENAI_MODEL"] = model
    else:
        raise RunnerError(f"不认识的接口类型：{kind}（只支持 anthropic / openai）")
    return env


def build_claude_args(
    prompt: str,
    *,
    unrestricted: bool = False,
    continue_: bool = False,
    stream: bool = True,
    extra: list[str] | None = None,
) -> list[str]:
    """拼 `claude -p` 的参数（原来是 cc.sh 里的几行变量）。"""
    args = ["-p", prompt]
    if unrestricted:
        args.append("--dangerously-skip-permissions")
    else:
        args += ["--permission-mode", "acceptEdits", "--allowedTools", DEFAULT_ALLOWED_TOOLS]
    if continue_:
        args.append("--continue")
    if stream:
        args += ["--output-format", "stream-json", "--verbose"]
    if extra:
        args += list(extra)
    return args


def build_command(cli: str, prompt: str, **kwargs) -> list[str]:
    """按 CLI 名字拼出完整命令。目前只做了 claude，别的 T12 再补。"""
    path = resolve_cli(cli)
    if not path:
        raise RunnerError(
            f"没找到命令行工具「{cli}」。请先装好它（首次向导里有安装按钮），或者检查 PATH。"
        )
    if Path(cli).name.lower() in ("claude", "claude.exe", "claude.cmd") or cli == "claude":
        return [path] + build_claude_args(prompt, **kwargs)
    raise RunnerError(f"这个 CLI 还没接入：{cli}")


def _popen_group_kwargs() -> dict:
    """让子进程自成一个组，方便整组杀掉。"""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def spawn_process(
    argv: list[str],
    *,
    cwd: str | None = None,
    env: dict | None = None,
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    **kwargs,
) -> subprocess.Popen:
    """按独立进程组起一个子进程，并登记到全局登记表里。

    退出清理时 lifecycle 会统一调用 terminate，确保不留孤儿进程。
    """
    popen_kwargs = _popen_group_kwargs()
    popen_kwargs.update(kwargs)
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            **popen_kwargs,
        )
    except FileNotFoundError as exc:
        raise RunnerError(f"启动失败，找不到命令：{argv[0]}") from exc
    except OSError as exc:
        raise RunnerError(f"启动失败：{exc}") from exc
    procs.register(proc)
    return proc


def terminate(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """停掉进程（含它下面的子子孙孙）。"""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False,
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _decode_output_line(raw: bytes) -> str:
    """把子进程输出的一行字节解码成字符串。

    大多数 CLI 输出 UTF-8；但 Windows 上系统自带的工具或默认编码的 Python
    可能输出 GBK（cp936），所以 UTF-8 解不开时回退到系统首选编码和 GBK。
    """
    if raw.startswith(b"\xef\xbb\xbf"):  # 去掉 UTF-8 BOM
        raw = raw[3:]
    candidates = ["utf-8", locale.getpreferredencoding(False) or "utf-8"]
    if os.name == "nt":
        candidates.append("gbk")
    for enc in dict.fromkeys(candidates):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def run_process(
    argv: list[str],
    *,
    cwd: str | None = None,
    env: dict | None = None,
    timeout: float | None = None,
    on_line=None,
    on_proc=None,
    stdin_text: str | None = None,
    capture_stderr: bool = False,
) -> RunResult:
    """跑一条命令，收全文；可选逐行回调、拿到进程对象、超时。

    on_proc(proc) 在进程刚启动后调用，调用方可以借此保存 Popen，
    之后从别的线程用 runner.terminate(proc) 整组停止。

    T30：stdin_text 不为空时把文字写进子进程 stdin（自定义智能体用）；
    capture_stderr=True 时把 stderr 单独收集到 RunResult.stderr，不和 stdout 混在一起。
    """
    started = time.monotonic()
    proc = spawn_process(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if capture_stderr else subprocess.STDOUT,
    )
    if stdin_text is not None and proc.stdin is not None:
        try:
            proc.stdin.write(stdin_text.encode("utf-8"))
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    if on_proc is not None:
        try:
            on_proc(proc)
        except Exception:
            pass  # 回调出问题不能把任务带崩

    lines: list[str] = []
    stderr_lines: list[str] = []
    timed_out = False

    def _reader(stream, target: list[str], emit: bool) -> None:
        if stream is None:
            return
        try:
            for raw in stream:
                # 输出按字节读，逐行决定编码，兼容 Windows 的 GBK 输出
                line = _decode_output_line(raw).rstrip("\r\n")
                target.append(line)
                if emit and on_line:
                    try:
                        on_line(line)
                    except Exception:
                        pass  # 回调出问题不能把任务带崩
        except Exception:
            pass

    reader = threading.Thread(
        target=_reader, args=(proc.stdout, lines, True), daemon=True
    )
    reader.start()
    err_reader = None
    if capture_stderr:
        err_reader = threading.Thread(
            target=_reader, args=(proc.stderr, stderr_lines, False), daemon=True
        )
        err_reader.start()
    try:
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            terminate(proc)
    except KeyboardInterrupt:
        terminate(proc)
        reader.join(timeout=2)
        if err_reader is not None:
            err_reader.join(timeout=2)
        raise
    finally:
        if proc.poll() is None:
            terminate(proc)
        procs.unregister(proc)
    reader.join(timeout=5)
    if err_reader is not None:
        err_reader.join(timeout=5)
    for stream in (proc.stdout, proc.stderr if capture_stderr else None):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except OSError:
            pass
    return RunResult(
        returncode=proc.returncode if proc.returncode is not None else -1,
        output="\n".join(lines),
        duration_ms=int((time.monotonic() - started) * 1000),
        timed_out=timed_out,
        lines=lines,
        stderr="\n".join(stderr_lines),
    )


if __name__ == "__main__":  # 小工具：python -m agent_router.runner -- <命令> [参数...]
    argv = sys.argv[1:]
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("用法：python -m agent_router.runner -- <命令> [参数...]")
        raise SystemExit(2)
    r = run_process(argv)
    print(r.output)
    raise SystemExit(r.returncode)
