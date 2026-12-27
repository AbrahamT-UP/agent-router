"""子进程登记表：所有启动的子进程都记在这里，退出时统一终止。

配合 runner.py 的独立进程组方式使用：登记的是 Popen 对象，
终止时调用 runner.terminate（macOS/Linux 整组 kill，Windows 用 taskkill /T）。
这样正常退出、SIGTERM、SIGINT 时都不会留下孤儿进程。
"""

from __future__ import annotations

import subprocess
import threading

# 保护登记表的锁；所有读写都必须持锁
_lock = threading.RLock()
# pid -> Popen
_procs: dict[int, subprocess.Popen] = {}


def register(proc: subprocess.Popen) -> subprocess.Popen:
    """登记一个刚启动的子进程。"""
    with _lock:
        _procs[proc.pid] = proc
    return proc


def unregister(proc: subprocess.Popen) -> None:
    """子进程结束或已被终止后取消登记。"""
    with _lock:
        _procs.pop(proc.pid, None)


def count() -> int:
    """当前还在登记的进程数量（包括可能已经自行退出的）。"""
    with _lock:
        return len(_procs)


def list_pids() -> list[int]:
    """当前登记的进程号列表（测试和状态展示用）。"""
    with _lock:
        return list(_procs.keys())


def terminate_all(timeout: float = 5.0) -> int:
    """终止所有登记的子进程，返回处理了多少个。

    复用 runner.terminate 的进程组终止逻辑。某个进程停不掉也不影响其他进程，
    全部试完后再清空登记表。
    """
    # 延迟导入，避免 runner 和 procs 循环导入
    from . import runner

    with _lock:
        procs = list(_procs.values())
        _procs.clear()
    stopped = 0
    for proc in procs:
        try:
            runner.terminate(proc, timeout=timeout)
            stopped += 1
        except Exception:
            # 清理阶段不能因为单个进程出错就中断，后面还有别的要清
            pass
    return stopped
