"""起停与守护：单实例锁、自动找端口、运行时状态、信号清理。

设计要点：
- 单实例：数据目录 runtime/agent-router.lock 上加操作系统级文件锁
  （POSIX 用 fcntl.flock，Windows 用 msvcrt.locking），进程崩溃时系统自动释放，
  不会留下「假锁」；重复启动只会提示已在运行，不会炸。
- 端口：配置的端口被占用就从它开始往后找可用端口，结果写日志和
  runtime/state.json。
- 退出清理：登记的所有子进程（procs.py）统一用 runner.terminate 终止；
  正常退出、SIGTERM、SIGINT 都走同一套 cleanup。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import __version__
from . import config as cfgmod
from . import logs, procs

if os.name == "nt":  # pragma: no cover - Windows 分支在 macOS 上跑不到
    import msvcrt
else:
    import fcntl


class LifecycleError(Exception):
    """起停相关的错误，消息是给用户看的中文。"""


class AlreadyRunningError(LifecycleError):
    """已经有实例在运行。"""


class PortError(LifecycleError):
    """找不到可用端口。"""


# ---------------------------------------------------------------------------
# 单实例锁
# ---------------------------------------------------------------------------

# Windows 的 msvcrt.locking 会锁住文件里的具体字节，别的进程读被锁字节会失败。
# 锁文件开头要留给持有者信息（PID 等）给其他进程读，所以把锁放到文件末尾之外的
# 一个高位偏移上（允许锁定超出文件末尾的区域），避免挡住读取。
_WIN_LOCK_OFFSET = 1 << 20


class SingleInstanceLock:
    """基于操作系统文件锁的单实例锁（跨平台，纯标准库）。

    锁文件里会写当前持有者的 PID 等信息；进程退出（包括崩溃）时锁由系统释放。
    """

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else runtime_dir() / "agent-router.lock"
        self._fp = None
        self.owner_info: dict = {}

    def acquire(self) -> bool:
        """尝试拿锁；拿到返回 True，已有别的实例持有返回 False。"""
        if self._fp is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fp = open(self.path, "a+b")
        except OSError as exc:
            raise LifecycleError(f"单实例锁文件打不开：{self.path}（{exc}）") from exc
        try:
            if os.name == "nt":  # pragma: no cover - Windows 分支
                if self._lock_windows(fp) is False:
                    fp.seek(0)
                    raw = fp.read().decode("utf-8", "replace")
                    fp.close()
                    self.owner_info = _parse_owner(raw)
                    return False
            else:
                if self._lock_posix(fp) is False:
                    fp.seek(0)
                    raw = fp.read().decode("utf-8", "replace")
                    fp.close()
                    self.owner_info = _parse_owner(raw)
                    return False
        except OSError:
            try:
                fp.close()
            except OSError:
                pass
            return False

        # 拿到锁了，把持有者信息写进去
        info = {
            "pid": os.getpid(),
            "started_at": int(time.time()),
            "version": __version__,
        }
        try:
            fp.seek(0)
            fp.truncate(0)
            fp.write(json.dumps(info, ensure_ascii=False).encode("utf-8"))
            fp.flush()
        except OSError:
            # 写不进持有者信息不影响单实例本身
            pass
        self._fp = fp
        self.owner_info = info
        return True

    def _lock_posix(self, fp) -> bool:
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _lock_windows(self, fp) -> bool:  # pragma: no cover - Windows 分支
        # 锁在高位偏移，别锁住文件开头，否则其他进程读不到持有者信息
        fp.seek(_WIN_LOCK_OFFSET)
        try:
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def release(self) -> None:
        """释放锁并关闭文件；没拿过锁时什么也不做。"""
        fp = self._fp
        if fp is None:
            return
        self._fp = None
        try:
            if os.name == "nt":  # pragma: no cover - Windows 分支
                try:
                    fp.seek(_WIN_LOCK_OFFSET)
                    msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                fp.close()
            except OSError:
                pass

    def read_owner(self) -> dict:
        """读锁文件里记录的持有者信息（读不到返回空字典）。"""
        if self.owner_info:
            return dict(self.owner_info)
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return {}
        return _parse_owner(raw)

    def __enter__(self) -> "SingleInstanceLock":
        if not self.acquire():
            raise AlreadyRunningError("agent router 已经在运行，不重复启动。")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def _parse_owner(raw: str) -> dict:
    """解析锁文件内容；格式不对就尽量从纯数字里认个 pid 出来。"""
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    if raw.isdigit():
        return {"pid": int(raw)}
    return {}


# ---------------------------------------------------------------------------
# 运行时状态
# ---------------------------------------------------------------------------

def runtime_dir() -> Path:
    """运行时文件目录：数据目录/runtime。"""
    return cfgmod.app_dir() / "runtime"


def state_path() -> Path:
    return runtime_dir() / "state.json"


def write_state(state: dict, path: Path | str | None = None) -> Path:
    """原子写运行时状态 JSON（先写临时文件再替换）。"""
    p = Path(path) if path else state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def read_state(path: Path | str | None = None) -> dict | None:
    """读运行时状态；文件不存在或内容坏了返回 None。"""
    p = Path(path) if path else state_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def clear_state(path: Path | str | None = None) -> bool:
    """删除运行时状态文件；删掉了返回 True。"""
    p = Path(path) if path else state_path()
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 端口
# ---------------------------------------------------------------------------

def _port_is_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def find_available_port(host: str, preferred: int, max_tries: int = 100) -> int:
    """从 preferred 开始往后找第一个能绑定的端口。"""
    start = int(preferred)
    if not (1 <= start <= 65535):
        raise PortError(f"配置的端口不对：{preferred}（应该在 1~65535 之间）")
    for offset in range(max(1, int(max_tries))):
        port = start + offset
        if port > 65535:
            break
        if _port_is_free(host, port):
            return port
    raise PortError(f"从 {start} 开始连续试了 {max_tries} 个端口都被占用了，请改 server.port 配置")


# ---------------------------------------------------------------------------
# 进程存活检测 / 停止
# ---------------------------------------------------------------------------

def process_alive(pid: int) -> bool:
    """判断某个 PID 的进程是否还在。"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - Windows 分支
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def stop_running(timeout: float = 10.0) -> dict:
    """按运行时状态里记的 PID 优雅停止正在运行的实例。

    返回 {"stopped": bool, "reason": ..., "pid": ...}。
    """
    state = read_state()
    if not state:
        return {"stopped": False, "reason": "not_running"}
    pid = state.get("pid")
    if not isinstance(pid, int) or not process_alive(pid):
        clear_state()
        return {"stopped": False, "reason": "stale", "pid": pid}

    if os.name == "nt":  # pragma: no cover - Windows 分支
        # Windows 上先整树发关闭，等不到再强杀
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            clear_state()
            return {"stopped": False, "reason": "stale", "pid": pid}
        except PermissionError as exc:
            raise LifecycleError(f"没有权限停止进程 {pid}：{exc}") from exc

    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        if not process_alive(pid):
            return {"stopped": True, "reason": "ok", "pid": pid}
        time.sleep(0.05)

    if os.name == "nt":  # pragma: no cover - Windows 分支
        subprocess.run(
            ["taskkill", "/F", "/PID", str(pid), "/T"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    return {"stopped": False, "reason": "timeout", "pid": pid}


# ---------------------------------------------------------------------------
# 守护运行时
# ---------------------------------------------------------------------------

class DaemonRuntime:
    """一次运行的生命周期管理：加锁 → 选端口 → 写状态 → 等退出 → 清理。"""

    def __init__(
        self,
        cfg: dict | None = None,
        *,
        lock: SingleInstanceLock | None = None,
        install_signals: bool = True,
    ):
        self.cfg = cfg if cfg is not None else cfgmod.load_config()
        self.lock = lock if lock is not None else SingleInstanceLock()
        self.install_signals = install_signals
        self.host = str(self.cfg.get("server", {}).get("host", "127.0.0.1"))
        self.configured_port = int(self.cfg.get("server", {}).get("port", 8790))
        self.port: int | None = None
        self.state: dict | None = None
        self.log_file: Path | None = None
        self.logger = logging.getLogger(logs.LOGGER_NAME)
        self._stop_event = threading.Event()
        self._stop_signal: int | None = None
        self._signal_saved: list[tuple[int, object]] = []
        self._atexit_registered = False
        self._started = False
        self._cleaned = False

    def start(self) -> int:
        """启动守护运行时，返回实际监听端口；重复实例抛 AlreadyRunningError。"""
        if self._started:
            assert self.port is not None
            return self.port

        log_cfg = self.cfg.get("log", {}) or {}
        self.log_file = logs.configure_logging(
            logs.default_log_dir(),
            max_bytes=int(log_cfg.get("max_bytes", logs.DEFAULT_MAX_BYTES)),
            backup_count=int(log_cfg.get("backup_count", logs.DEFAULT_BACKUP_COUNT)),
            level=log_cfg.get("level", "INFO"),
            force=True,
        )
        self.logger = logging.getLogger(logs.LOGGER_NAME)
        self.logger.info("agent router 正在启动（PID %s，版本 %s）", os.getpid(), __version__)

        if not self.lock.acquire():
            owner = self.lock.read_owner()
            owner_pid = owner.get("pid")
            if owner_pid:
                msg = f"agent router 已经在运行（PID {owner_pid}），不重复启动。"
            else:
                msg = "agent router 已经在运行，不重复启动。"
            self.logger.warning("%s", msg)
            raise AlreadyRunningError(msg)

        self.logger.info("单实例锁已取得：%s", self.lock.path)
        try:
            self.port = find_available_port(self.host, self.configured_port)
        except Exception:
            # 选端口失败也要把锁放掉
            self.lock.release()
            raise

        if self.port != self.configured_port:
            self.logger.warning(
                "配置的端口 %s 已被占用，自动改用可用端口 %s，并写入运行时状态",
                self.configured_port,
                self.port,
            )
        else:
            self.logger.info("使用配置的端口 %s", self.port)

        self.state = {
            "pid": os.getpid(),
            "host": self.host,
            "port": self.port,
            "configured_port": self.configured_port,
            "started_at": int(time.time()),
            "log_dir": str(self.log_file.parent),
            "log_file": str(self.log_file),
            "version": __version__,
        }
        sp = write_state(self.state)
        self.logger.info("运行时状态已写入：%s（端口 %s）", sp, self.port)

        if self.install_signals:
            self._install_signal_handlers()
        atexit.register(self.cleanup)
        self._atexit_registered = True
        self._started = True
        self.logger.info("启动完成，等待停止信号")
        return self.port

    def _install_signal_handlers(self) -> None:
        # 信号处理器只能在主线程安装
        if threading.current_thread() is not threading.main_thread():
            return
        for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                old = signal.getsignal(sig)
                signal.signal(sig, self._handle_signal)
            except (ValueError, OSError):
                continue
            self._signal_saved.append((sig, old))

    def _handle_signal(self, signum, frame) -> None:
        # 信号处理器里只做最少的事：记下信号、叫醒等待循环，日志在 cleanup 里写
        self._stop_signal = signum
        self._stop_event.set()

    def request_stop(self) -> None:
        """请求停止（测试或嵌入调用用）。"""
        self._stop_event.set()

    def wait(self, timeout: float | None = None) -> bool:
        """等停止信号；收到返回 True，超时返回 False。"""
        return self._stop_event.wait(timeout)

    def run(self) -> None:
        """启动并阻塞直到收到 SIGTERM/SIGINT（或 request_stop），然后清理退出。"""
        self.start()
        try:
            while not self._stop_event.wait(0.5):
                pass
        finally:
            self.cleanup()

    def cleanup(self) -> None:
        """清理：终止登记的子进程、删运行时状态、释放锁、恢复信号处理器。"""
        if self._cleaned or not self._started:
            return
        self._cleaned = True
        try:
            if self._stop_signal is not None:
                try:
                    sig_name = signal.Signals(self._stop_signal).name
                except Exception:
                    sig_name = str(self._stop_signal)
                self.logger.info("收到退出信号 %s，开始清理", sig_name)
            else:
                self.logger.info("开始退出清理")

            stopped = procs.terminate_all(timeout=5.0)
            if stopped:
                self.logger.info("已终止 %d 个子进程", stopped)
            else:
                self.logger.info("没有需要清理的子进程")

            if clear_state():
                self.logger.info("运行时状态已清理：%s", state_path())
            self.lock.release()
            self.logger.info("单实例锁已释放，agent router 已退出")
        finally:
            self._restore_signal_handlers()
            if self._atexit_registered:
                try:
                    atexit.unregister(self.cleanup)
                except Exception:
                    pass
                self._atexit_registered = False
            for h in list(self.logger.handlers):
                try:
                    h.flush()
                except Exception:
                    pass

    def _restore_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            self._signal_saved.clear()
            return
        for sig, old in self._signal_saved:
            try:
                signal.signal(sig, old)
            except (ValueError, OSError):
                pass
        self._signal_saved.clear()
