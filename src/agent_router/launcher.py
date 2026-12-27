"""T20 桌面启动器：给双击 exe / 双击 py 用。

流程：
  1. 找空闲端口（默认 8765，被占就往上找，写进配置）
  2. 单实例：数据目录里放 launcher.lock（带 pid），已有实例在跑就直接打开那个地址
  3. 后台线程起网页服务（复用 web.create_server）
  4. 打开界面：有 pywebview 就开窗口（标题 agent router，1200×800，可关到托盘）；
     没有 pywebview 就用系统浏览器打开；pystray/pillow 有就用，没有就跳过
  5. 命令行参数：--port / --no-window / --data-dir；Ctrl+C 或窗口关闭时关服务

pywebview / pystray / pillow 都只在运行时尝试导入，缺了自动退化成系统浏览器，
绝不因为没装依赖而报错。纯标准库。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

# 双击直接运行这个 .py 时没有包上下文，把 src 加进 sys.path
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_router import __version__, config as cfgmod, web  # noqa: E402

DEFAULT_PORT = 8765
DEFAULT_HOST = "127.0.0.1"
LOCK_FILE_NAME = "launcher.lock"
WINDOW_TITLE = "agent router"
WINDOW_WIDTH = 1200
WINDOW_HEIGHT = 800
# 端口往上找时最多试多少个
MAX_PORT_TRIES = 200

# 现有命令行子命令：交给 __main__.main 处理，保持原有行为不变
_CLI_SUBCOMMANDS = (
    "config",
    "start",
    "stop",
    "status",
    "install",
    "uninstall",
    "cli",
    "provider",
    "ui",
    "convert",
    "watch",
    "formats",
)


class LauncherError(Exception):
    """启动器错误，消息是中文。"""


# ---------------------------------------------------------------------------
# 端口
# ---------------------------------------------------------------------------


def find_free_port(
    start_port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
    max_tries: int = MAX_PORT_TRIES,
) -> int:
    """从 start_port 开始找一个能绑定的端口；被占就往上找。"""
    try:
        start = int(start_port)
    except (TypeError, ValueError) as exc:
        raise LauncherError(f"端口不对：{start_port}") from exc
    if start < 0 or start > 65535:
        raise LauncherError(f"端口不对：{start_port}（应该在 0~65535 之间）")
    if start == 0:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((host, 0))
            return int(sock.getsockname()[1])
        except OSError as exc:
            raise LauncherError(f"找不到可用端口：{exc}") from exc
        finally:
            sock.close()

    last_port = min(65535, start + max(1, int(max_tries)) - 1)
    for candidate in range(start, last_port + 1):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((host, candidate))
            return candidate
        except OSError:
            continue
        finally:
            sock.close()
    raise LauncherError(
        f"从端口 {start} 往上找了 {max_tries} 个都被占用，找不到空闲端口，请用 --port 指定别的端口"
    )


def is_port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    """探测端口有没有服务在监听。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# 单实例锁
# ---------------------------------------------------------------------------


def launcher_lock_path(data_dir: Path | str | None = None) -> Path:
    base = Path(data_dir) if data_dir else cfgmod.app_dir()
    return base / LOCK_FILE_NAME


def process_alive(pid) -> bool:
    """判断 PID 还在不在跑（标准库，不杀进程）。"""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_int)
            if not handle:
                # 5 = 拒绝访问，说明进程存在但不是当前用户能查的
                err = getattr(ctypes, "get_last_error", lambda: 0)()
                if not err:
                    err = kernel32.GetLastError()
                return err == 5
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid_int, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def read_launcher_lock(data_dir: Path | str | None = None) -> dict | None:
    """读锁文件；不存在或内容坏了返回 None。"""
    path = launcher_lock_path(data_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def _clear_lock_if_stale(data_dir: Path | str | None = None) -> None:
    try:
        launcher_lock_path(data_dir).unlink()
    except OSError:
        pass


def check_existing_instance(
    data_dir: Path | str | None = None,
    *,
    alive_fn=None,
    probe=None,
) -> dict | None:
    """看这个数据目录是不是已经有实例在跑；有就返回 {pid, host, port, url}。

    alive_fn / probe 可注入（测试用，不碰真进程和真端口）：
      - 默认只看锁文件里的 pid 还活着
      - 传了 probe 就再调用 probe(url) 确认端口能连上
    """
    base = Path(data_dir) if data_dir else cfgmod.app_dir()
    info = read_launcher_lock(base)
    if not info:
        return None
    pid = info.get("pid")
    checker = alive_fn if alive_fn is not None else process_alive
    try:
        alive = bool(checker(pid))
    except Exception:
        alive = False
    if not alive:
        _clear_lock_if_stale(base)
        return None
    host = str(info.get("host") or DEFAULT_HOST)
    port = info.get("port")
    url = str(info.get("url") or "")
    if not url:
        if port is None:
            _clear_lock_if_stale(base)
            return None
        url = f"http://{host}:{int(port)}/"
    if probe is not None:
        try:
            ok = bool(probe(url))
        except Exception:
            ok = False
        if not ok:
            _clear_lock_if_stale(base)
            return None
    return {
        "pid": pid,
        "host": host,
        "port": port,
        "url": url,
        "started_at": info.get("started_at", 0),
    }


def acquire_launcher_lock(
    data_dir: Path | str | None = None,
    host: str = DEFAULT_HOST,
    port: int = 0,
    *,
    alive_fn=None,
    probe=None,
    pid: int | None = None,
) -> tuple[bool, dict]:
    """尝试拿锁。返回 (是否拿到, 锁信息或已有实例信息)。"""
    base = Path(data_dir) if data_dir else cfgmod.app_dir()
    existing = check_existing_instance(base, alive_fn=alive_fn, probe=probe)
    if existing:
        return False, existing
    own_pid = int(pid if pid is not None else os.getpid())
    url = f"http://{host}:{int(port)}/"
    info = {
        "pid": own_pid,
        "host": host,
        "port": int(port),
        "url": url,
        "started_at": time.time(),
    }
    path = launcher_lock_path(base)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(info, ensure_ascii=False, indent=2) + "\n"
        try:
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(text)
        except FileExistsError:
            # 刚好别人先写了：再检查一次，还是过期锁就覆盖
            existing = check_existing_instance(base, alive_fn=alive_fn, probe=probe)
            if existing:
                return False, existing
            tmp = path.with_name(f"{path.name}.{own_pid}.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
    except OSError as exc:
        raise LauncherError(f"写单实例锁文件失败：{path}（{exc}）") from exc
    return True, info


def release_launcher_lock(data_dir: Path | str | None = None, pid: int | None = None) -> bool:
    """释放锁；传了 pid 就只删自己那把锁。"""
    base = Path(data_dir) if data_dir else cfgmod.app_dir()
    info = read_launcher_lock(base)
    if pid is not None and info and info.get("pid") not in (None, pid):
        return False
    path = launcher_lock_path(base)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 打开界面（pywebview → 系统浏览器兜底）
# ---------------------------------------------------------------------------


def try_import_module(name: str):
    """可选依赖安全导入：没装或导入出错都返回 None，绝不抛异常。

    用内置 __import__（而不是 importlib）方便测试里用假 import 屏蔽。
    """
    try:
        module = __import__(name)
        for part in name.split(".")[1:]:
            module = getattr(module, part)
        return module
    except Exception:
        return None


def _make_tray_image(pil_image, pil_draw):
    """画一个简单的托盘图标（纯代码画，不用外部图片文件）。"""
    img = pil_image.new("RGB", (64, 64), (15, 20, 18))
    draw = pil_draw.Draw(img)
    green = (127, 240, 171)
    draw.rectangle((14, 18, 50, 23), fill=green)
    draw.rectangle((14, 30, 40, 35), fill=green)
    draw.rectangle((14, 42, 50, 47), fill=green)
    return img


def start_tray(window, url: str, importer=None):
    """尝试起系统托盘；pystray / pillow 缺失或启动失败都返回 None，不报错。"""
    # macOS 上 pystray 的菜单栏图标必须在主线程起自己的事件循环，会和 pywebview 抢主线程，
    # 表现是窗口一闪就整个退出。所以 macOS 不开托盘：关窗口就当退出（Windows 照旧）。
    if sys.platform == "darwin":
        return None
    import_fn = importer if importer is not None else try_import_module
    pystray = import_fn("pystray")
    if pystray is None:
        return None
    pil_image = import_fn("PIL.Image")
    pil_draw = import_fn("PIL.ImageDraw")
    if pil_image is None or pil_draw is None:
        return None
    try:
        image = _make_tray_image(pil_image, pil_draw)
        state = {"quitting": False}

        def _show(icon=None, item=None):
            try:
                window.show()
            except Exception:
                pass

        def _quit(icon=None, item=None):
            state["quitting"] = True
            try:
                if icon is not None:
                    icon.stop()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                pass

        menu = pystray.Menu(
            pystray.MenuItem("打开主界面", _show, default=True),
            pystray.MenuItem("退出", _quit),
        )
        icon = pystray.Icon("agent-router", image, f"agent router - {url}", menu)
        state["icon"] = icon

        def _run():
            try:
                icon.run()
            except Exception:
                pass

        thread = threading.Thread(target=_run, daemon=True, name="agent-router-tray")
        thread.start()
        return state
    except Exception:
        return None


def open_ui(
    url: str,
    *,
    no_window: bool = False,
    title: str = WINDOW_TITLE,
    width: int = WINDOW_WIDTH,
    height: int = WINDOW_HEIGHT,
    importer=None,
    opener=None,
) -> str:
    """打开界面，返回 "window" 或 "browser"。

    - 有 pywebview 且没传 no_window：开 1200×800 桌面窗口；有 pystray 就关窗口到托盘
    - 否则用系统浏览器打开；没有浏览器模块也只会打印地址，不报错
    """
    import_fn = importer if importer is not None else try_import_module
    if not no_window:
        webview = import_fn("webview")
        if webview is not None:
            try:
                window = webview.create_window(
                    title,
                    url,
                    width=width,
                    height=height,
                )
                tray_state = start_tray(window, url, importer=import_fn)
                if tray_state is not None:
                    # 点窗口关闭按钮时藏到托盘，托盘菜单里点「退出」才真退出
                    def _on_closing():
                        try:
                            window.hide()
                            return False
                        except Exception:
                            return True

                    try:
                        window.events.closing += _on_closing
                    except Exception:
                        pass
                print(f"正在打开桌面窗口：{title}（{width}×{height}）", flush=True)
                webview.start()
                if tray_state is not None:
                    try:
                        tray_state["icon"].stop()
                    except Exception:
                        pass
                return "window"
            except Exception as exc:
                print(f"打开桌面窗口失败（{exc}），改用系统浏览器打开。", flush=True)

    browser_opener = opener
    if browser_opener is None:
        try:
            import webbrowser as _webbrowser

            browser_opener = _webbrowser.open
        except Exception:
            browser_opener = None
    if browser_opener is None:
        print(f"没找到可用的浏览器，请手动在浏览器里打开：{url}", flush=True)
        return "browser"
    try:
        browser_opener(url)
        print(f"已用系统浏览器打开界面：{url}", flush=True)
    except Exception as exc:
        print(f"打开系统浏览器失败（{exc}），请手动在浏览器里打开：{url}", flush=True)
    return "browser"


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-router",
        description="agent router 桌面启动器（双击启动；也支持 config/start/stop 等原有子命令）",
    )
    parser.add_argument("--version", action="version", version=f"agent router {__version__}")
    parser.add_argument("--port", type=int, default=None, help="起始端口，默认 8765，被占会往上找")
    parser.add_argument("--no-window", action="store_true", help="不开桌面窗口，直接用系统浏览器打开")
    parser.add_argument("--data-dir", default=None, help="指定数据目录（默认用系统用户目录）")
    return parser


def _print_existing(existing: dict) -> None:
    print(
        f"agent router 已经在运行（PID {existing.get('pid')}）：{existing.get('url')}，"
        "直接打开这个地址，不再重复启动。",
        flush=True,
    )


def main(
    argv: list[str] | None = None,
    *,
    wait: bool = True,
    open_ui_fn=None,
    server_factory=None,
) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    # 保留原有子命令：agent-router config / start / stop / cli / provider / ui ...
    if args_list and not args_list[0].startswith("-") and args_list[0] in _CLI_SUBCOMMANDS:
        from agent_router.__main__ import main as cli_main

        return cli_main(args_list)

    parser = _build_parser()
    try:
        args = parser.parse_args(args_list)
    except SystemExit as exc:
        return int(exc.code or 0)

    data_dir = None
    if args.data_dir:
        data_dir = Path(args.data_dir).expanduser()
        os.environ["AGENT_ROUTER_HOME"] = str(data_dir)

    try:
        cfg = cfgmod.load_config()
    except cfgmod.ConfigError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1

    ui_opener = open_ui_fn if open_ui_fn is not None else open_ui

    def _open(url: str) -> str:
        try:
            return ui_opener(url, no_window=bool(args.no_window))
        except TypeError:
            return ui_opener(url)

    # 先看是不是已经有实例在跑
    try:
        existing = check_existing_instance(data_dir)
    except Exception:
        existing = None
    if existing:
        _print_existing(existing)
        _open(existing["url"])
        return 0

    start_port = int(args.port) if args.port is not None else DEFAULT_PORT
    if start_port < 0 or start_port > 65535:
        print(f"出错：端口不对：{start_port}（应该在 0~65535 之间）", file=sys.stderr)
        return 2
    server_cfg = cfg.get("server") if isinstance(cfg.get("server"), dict) else {}
    host = str(server_cfg.get("host") or DEFAULT_HOST)
    if host != DEFAULT_HOST:
        # 界面服务只允许监听本机回环地址
        host = DEFAULT_HOST
    try:
        port = find_free_port(start_port, host)
    except LauncherError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1

    try:
        acquired, info = acquire_launcher_lock(data_dir, host, port)
    except LauncherError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    if not acquired:
        _print_existing(info)
        _open(info["url"])
        return 0

    # 把选好的端口写回配置
    server_cfg = cfg.setdefault("server", {})
    server_cfg["host"] = host
    server_cfg["port"] = port
    try:
        cfgmod.save_config(cfg)
    except OSError as exc:
        release_launcher_lock(data_dir)
        print(f"出错：保存配置失败：{exc}", file=sys.stderr)
        return 1

    factory = server_factory if server_factory is not None else web.create_server
    try:
        server = factory(host=host, port=port)
    except Exception as exc:
        release_launcher_lock(data_dir)
        print(f"出错：界面服务启动失败（{host}:{port}）：{exc}。可以用 --port 换一个端口。", file=sys.stderr)
        return 1

    actual_port = int(server.server_address[1])
    url = f"http://{host}:{actual_port}/"
    # 如果端口是 0 由系统分配，把实际端口补回配置和锁文件
    if actual_port != port:
        cfg["server"]["port"] = actual_port
        try:
            cfgmod.save_config(cfg)
        except OSError:
            pass
        try:
            release_launcher_lock(data_dir)
            acquire_launcher_lock(data_dir, host, actual_port)
        except LauncherError:
            pass

    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.2},
        daemon=True,
        name="agent-router-ui",
    )
    thread.start()
    print(f"agent router 已启动：{url}", flush=True)
    print("关闭窗口或按 Ctrl+C 退出。", flush=True)

    try:
        mode = _open(url)
        if mode == "browser" and wait:
            try:
                while True:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                print("\n收到退出信号，正在关闭服务…", flush=True)
    except KeyboardInterrupt:
        print("\n收到退出信号，正在关闭服务…", flush=True)
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
        thread.join(timeout=3)
        release_launcher_lock(data_dir)
        print("界面服务已停止", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
