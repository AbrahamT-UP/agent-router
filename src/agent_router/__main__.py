"""命令行入口：python -m agent_router ..."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .config import ConfigError, config_path, get_value, load_config, save_config, set_value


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-router", description="agent router 工作台")
    parser.add_argument("--version", action="version", version=f"agent router {__version__}")
    sub = parser.add_subparsers(dest="command")

    cfg_p = sub.add_parser("config", help="看或改配置")
    cfg_p.add_argument("action", choices=["path", "get", "set"], nargs="?", default="get")
    cfg_p.add_argument("key", nargs="?")
    cfg_p.add_argument("value", nargs="?")

    args = parser.parse_args(argv)
    try:
        if args.command == "config":
            return _cmd_config(args)
    except ConfigError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
