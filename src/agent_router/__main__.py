"""命令行入口：python -m agent_router ..."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from . import autostart, lifecycle
from .config import ConfigError, config_path, get_value, load_config, save_config, set_value
from .lifecycle import AlreadyRunningError, DaemonRuntime, LifecycleError


def _cmd_config(args) -> int:
    cfg = load_config()
    if args.action == "path":
        print(config_path())
        return 0
    if args.action == "get":
        if not args.key:
            print(json.dumps(cfg, ensure_ascii=False, indent=2))
        else:
            val = get_value(cfg, args.key)
            print(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
        return 0
    if args.action == "set":
        if not args.key or args.value is None:
            print("用法：agent-router config set <配置项> <值>", file=sys.stderr)
            return 2
        set_value(cfg, args.key, args.value)
        save_config(cfg)
        print(f"{args.key} = {get_value(cfg, args.key)}")
        return 0
    print("用法：agent-router config path | get [配置项] | set <配置项> <值>", file=sys.stderr)
    return 2


def _cmd_start(args) -> int:
    cfg = load_config()
    runtime = DaemonRuntime(cfg)
    try:
        runtime.run()
    except AlreadyRunningError as exc:
        print(str(exc))
        return 0
    return 0


def _cmd_stop(args) -> int:
    res = lifecycle.stop_running()
    if res.get("stopped"):
        print(f"已停止 agent router（PID {res.get('pid')}）")
        return 0
    reason = res.get("reason")
    if reason == "not_running":
        print("没有在运行")
        return 0
    if reason == "stale":
        print("没有在运行（已清理过期状态文件）")
        return 0
    print(f"停止超时（PID {res.get('pid')}），已强制结束", file=sys.stderr)
    return 1


def _cmd_status(args) -> int:
    state = lifecycle.read_state()
    if not state:
        print("没有在运行")
        return 1
    pid = state.get("pid")
    if isinstance(pid, int) and lifecycle.process_alive(pid):
        print(
            f"正在运行：PID {pid}，端口 {state.get('port')}，"
            f"配置端口 {state.get('configured_port')}"
        )
        return 0
    print(f"没有在运行（已清理过期状态文件，原 PID {pid}）")
    lifecycle.clear_state()
    return 1


def _cmd_install(args) -> int:
    path = autostart.install(dry_run=args.dry_run)
    if args.dry_run:
        print(f"将安装开机自启：{path}")
    else:
        print(f"已安装开机自启：{path}")
    return 0


def _cmd_uninstall(args) -> int:
    path = autostart.target_path()
    changed = autostart.uninstall(dry_run=args.dry_run)
    if args.dry_run:
        print(f"{'将删除' if changed else '本来就没有'}开机自启：{path}")
    elif changed:
        print(f"已删除开机自启：{path}")
    else:
        print(f"本来就没有开机自启：{path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-router", description="agent router 工作台")
    parser.add_argument("--version", action="version", version=f"agent router {__version__}")
    sub = parser.add_subparsers(dest="command")

    cfg_p = sub.add_parser("config", help="看或改配置")
    cfg_p.add_argument("action", choices=["path", "get", "set"], nargs="?", default="get")
    cfg_p.add_argument("key", nargs="?")
    cfg_p.add_argument("value", nargs="?")

    sub.add_parser("start", help="前台启动（单实例，收到 SIGTERM/SIGINT 清理退出）")
    sub.add_parser("stop", help="停止正在运行的实例")
    sub.add_parser("status", help="查看是否在运行和实际端口")

    inst_p = sub.add_parser("install", help="安装开机自启（macOS LaunchAgent / Windows 启动项）")
    inst_p.add_argument("--dry-run", action="store_true", help="只显示将写入的位置，不实际写入")
    uninst_p = sub.add_parser("uninstall", help="卸载开机自启")
    uninst_p.add_argument("--dry-run", action="store_true", help="只显示将删除的位置，不实际删除")

    args = parser.parse_args(argv)
    try:
        if args.command == "config":
            return _cmd_config(args)
        if args.command == "start":
            return _cmd_start(args)
        if args.command == "stop":
            return _cmd_stop(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "install":
            return _cmd_install(args)
        if args.command == "uninstall":
            return _cmd_uninstall(args)
    except (ConfigError, LifecycleError, autostart.AutostartError) as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
