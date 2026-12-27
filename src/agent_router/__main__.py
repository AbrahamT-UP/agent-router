"""命令行入口：python -m agent_router ..."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import unicodedata

from . import __version__
from . import autostart, clis, convert, lifecycle, providers, web
from . import cli as format_cli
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


def _display_width(text: str) -> int:
    """终端里中文占两格，算宽度方便表格对齐。"""
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad_cell(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [
        max([_display_width(headers[i])] + [_display_width(r[i]) for r in rows])
        for i in range(len(headers))
    ]
    print("  ".join(_pad_cell(h, widths[i]) for i, h in enumerate(headers)).rstrip())
    print("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        print("  ".join(_pad_cell(cell, widths[i]) for i, cell in enumerate(row)).rstrip())


def _cmd_cli(args) -> int:
    action = args.action or "list"
    try:
        registry = clis.load_registry()
    except clis.CliError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1

    if action == "list":
        rows = []
        for spec in clis.list_clis(registry):
            status = clis.detect_cli(spec.id, registry)
            installed = "有" if status.found else "没有"
            if status.found:
                version = status.version or "未知"
            else:
                version = "-"
            rows.append(
                [
                    f"{spec.name}（{spec.id}）",
                    installed,
                    version,
                    clis.install_method_text(spec),
                ]
            )
        _print_table(["名字", "有没有", "版本", "装法"], rows)
        node = clis.detect_node()
        if node.found:
            print(f"\nNode.js：有，版本 {node.version or '未知'}")
        else:
            print(f"\nNode.js：没有。{node.message}")
        return 0

    if action == "check":
        report = clis.detect_all(registry)
        if report.node.found:
            ver = report.node.version or "未知"
            print(f"Node.js：有，版本 {ver}（{report.node.path}）")
        else:
            print("Node.js：没有")
        for status in report.clis:
            if status.found:
                ver = status.version or "未知"
                line = f"{status.name}（{status.id}）：有，版本 {ver}（{status.path}）"
                if not status.supported:
                    line += f"；提示：{status.error}"
                elif status.error:
                    line += f"；版本查询异常：{status.error}"
            else:
                line = f"{status.name}（{status.id}）：没有"
                if not status.supported:
                    line += f"（{status.error}）"
            print(line)
        if report.hints:
            print("\n提示：")
            for hint in report.hints:
                print(f"- {hint}")
        print("\n以上只做检测，不会自动安装；要安装请运行 `agent-router cli install <id|node>`。")
        return 0

    if action == "install":
        target = (args.target or "").strip()
        if not target:
            print(
                "用法：agent-router cli install <id|node>"
                f"（可用：node、{'、'.join(s.id for s in clis.list_clis(registry))}）",
                file=sys.stderr,
            )
            return 2
        try:
            result = clis.install_target(target, registry)
        except clis.CliError as exc:
            print(f"出错：{exc}", file=sys.stderr)
            return 2
        if result.command:
            print(f"执行：{clis.format_command(result.command)}")
        if result.output:
            print(result.output)
        print(result.message)
        if result.log_path:
            print(f"日志：{result.log_path}")
        return 0 if result.ok else 1

    print("用法：agent-router cli list | check | install <id|node>", file=sys.stderr)
    return 2


def _cmd_provider(args) -> int:
    action = args.action or "list"

    if action == "list":
        cfg = load_config()
        rows = providers.provider_rows(cfg)
        table_rows = []
        for row in rows:
            if row["is_default"]:
                status = "默认"
            elif row["configured"]:
                status = "已添加"
            else:
                status = "未添加"
            table_rows.append(
                [
                    row["id"],
                    row["name"],
                    row["protocol_text"],
                    status,
                    row["key_masked"],
                    row["model"],
                    row["console_url"],
                ]
            )
        _print_table(
            ["编号", "名字", "协议", "状态", "Key", "默认模型", "控制台"],
            table_rows,
        )
        if rows:
            print(
                "\n添加：agent-router provider add <编号>；"
                "填 Key：agent-router provider set-key <编号>；"
                "测连接：agent-router provider test <编号>"
            )
        return 0

    target = (args.target or "").strip()
    if not target:
        print(
            "用法：agent-router provider add|set-key|use|test <供应商编号>",
            file=sys.stderr,
        )
        return 2

    if action == "add":
        cfg, preset, created = providers.add_provider(target)
        if created:
            print(
                f"已添加供应商：{preset.name}（{preset.id}），"
                f"协议：{providers.protocol_text(preset.protocol)}，"
                f"默认模型：{preset.default_model}"
            )
            print(f"接口地址：{preset.base_url}")
            print(f"控制台：{preset.console_url}")
            print(f"下一步：agent-router provider set-key {preset.id}")
        else:
            entry = cfg["provider"]["providers"][preset.id]
            print(
                f"供应商已存在：{preset.name}（{preset.id}），"
                f"默认模型：{entry.get('model') or preset.default_model}（未改动配置）"
            )
        return 0

    if action == "set-key":
        cfg = load_config()
        # 先确认供应商已添加，再提示输入，免得白输一遍 Key
        pid, _entry = providers.require_configured(cfg, target)
        name = providers.provider_display_name(pid, cfg)
        try:
            key = getpass.getpass(
                f"请输入 {name}（{pid}）的 API Key（输入不回显，直接回车取消）："
            )
        except (KeyboardInterrupt, EOFError):
            print("\n已取消", file=sys.stderr)
            return 1
        masked = providers.set_provider_key(pid, key, cfg)
        print(f"已保存 {name}（{pid}）的 API Key：{masked}")
        return 0

    if action == "use":
        cfg, entry = providers.use_provider(target, model=args.extra)
        pid = providers.canonical_provider_id(target)
        name = providers.provider_display_name(pid, cfg)
        print(
            f"默认供应商已切换为：{name}（{pid}），"
            f"默认模型：{entry.get('model')}"
        )
        return 0

    if action == "test":
        result = providers.test_provider(target)
        print(result.message)
        return 0 if result.ok else 1

    print(
        "用法：agent-router provider list | add <id> | set-key <id> | "
        "use <id> [模型] | test <id>",
        file=sys.stderr,
    )
    return 2


def _cmd_ui(args) -> int:
    cfg = load_config()
    server_cfg = cfg.get("server", {}) or {}
    host = str(server_cfg.get("host", "127.0.0.1"))
    port = args.port if args.port is not None else int(server_cfg.get("port", 8790))
    if not (0 <= port <= 65535):
        print(f"出错：端口不对：{port}（应该在 0~65535 之间）", file=sys.stderr)
        return 2

    try:
        server = web.create_server(host=host, port=port)
    except ValueError as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(
            f"出错：界面服务启动失败（{host}:{port}）：{exc}。可以用 --port 换一个端口。",
            file=sys.stderr,
        )
        return 1

    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    print(f"agent router 界面已启动：http://{display_host}:{actual_port}/", flush=True)
    print("按 Ctrl+C 停止。", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\n界面服务已停止", flush=True)
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = format_cli.ChineseArgumentParser(
        prog="agent-router", description="agent router 工作台"
    )
    parser.add_argument("--version", action="version", version=f"agent router {__version__}")
    sub = parser.add_subparsers(dest="command", title="子命令")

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

    cli_p = sub.add_parser("cli", help="检测/安装 Node 和各个 CLI（只在你手动执行时安装）")
    cli_p.add_argument(
        "action",
        choices=["list", "check", "install"],
        nargs="?",
        default="list",
        help="list 列表 / check 检测 / install 安装",
    )
    cli_p.add_argument("target", nargs="?", help="install 的目标：node 或 CLI id（claude/qwen/opencode/codex）")

    prov_p = sub.add_parser("provider", help="供应商管理：预设、Key、默认供应商、测连接")
    prov_p.add_argument(
        "action",
        choices=["list", "add", "set-key", "use", "test"],
        nargs="?",
        default="list",
        help="list 列表 / add 添加预设 / set-key 填 Key / use 切默认 / test 测连接",
    )
    prov_p.add_argument("target", nargs="?", help="供应商编号（如 deepseek/kimi/qwen）")
    prov_p.add_argument("extra", nargs="?", help="可选：use <id> <模型> 时同时改默认模型")

    ui_p = sub.add_parser("ui", help="前台启动网页界面（默认用配置里的 server.host/server.port）")
    ui_p.add_argument("--port", type=int, default=None, help="临时指定端口（方便测试）")

    format_cli.add_subparsers(sub)

    try:
        args = parser.parse_args(argv)
    except format_cli.CliUsageError as exc:
        return exc.code
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        if args.command == "convert":
            return format_cli.cmd_convert(args)
        if args.command == "watch":
            return format_cli.cmd_watch(args)
        if args.command == "formats":
            return format_cli.cmd_formats(args)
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
        if args.command == "cli":
            return _cmd_cli(args)
        if args.command == "provider":
            return _cmd_provider(args)
        if args.command == "ui":
            return _cmd_ui(args)
    except format_cli.CliUsageError as exc:
        return exc.code
    except (
        ConfigError,
        LifecycleError,
        autostart.AutostartError,
        clis.CliError,
        providers.ProviderError,
        convert.ConvertError,
    ) as exc:
        print(f"出错：{exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
