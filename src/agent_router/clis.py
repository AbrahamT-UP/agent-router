"""T12 CLI 管理：检测 Node.js 和各 CLI，按用户显式要求安装。

约定：
- 内置一份 CLI 注册表（claude / qwen / opencode / codex），字段都存在与
  数据目录的 clis.json 里可以改，改过的字段会盖在内置值上。
- 检测只读：查 PATH、跑一下 `--version`，**绝不自动安装任何东西**。
- 安装只能由用户显式调用（命令行 `agent-router cli install ...` 或界面按钮），
  统一走 runner.run_process（不走 shell），输出逐行写进中文日志。
- 纯标准库。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import config as cfgmod
from . import logs, runner

# Node.js 官方下载页（没有包管理器或 winget/brew 缺失时给用户的中文指引）
NODE_DOWNLOAD_URL = "https://nodejs.org/zh-cn/download"
# Windows 上用 winget 安装 Node.js LTS 的包 id
WINGET_NODE_ID = "OpenJS.NodeJS.LTS"
# 建议的最低 Node 大版本（四个 CLI 基本都要求 18+）
MIN_NODE_MAJOR = 18
# 查询版本号的默认超时（秒）
DEFAULT_VERSION_TIMEOUT = 10.0
# 安装的默认超时（秒），npm 全局安装有时比较慢
DEFAULT_INSTALL_TIMEOUT = 600.0

SUPPORTED_PLATFORMS = ("windows", "macos", "linux")
INSTALL_TYPES = ("npm", "winget", "script", "manual")
EDITABLE_FIELDS = (
    "name",
    "executable",
    "version_args",
    "install_type",
    "install_source",
    "platforms",
    "description",
    "verified",
    "notes",
)

# 没检测到 Node 时的中文提示（检测结果和命令行都会用到）
NODE_MISSING_HINT = (
    "没有检测到 Node.js。请先安装 Node.js 18 及以上版本："
    "Windows 可运行 `agent-router cli install node`（走 winget），"
    f"macOS 有 Homebrew 可运行同一条命令，或到 {NODE_DOWNLOAD_URL} 下载官方安装包。"
)


class CliError(Exception):
    """CLI 管理相关的错误，消息是给用户看的中文。"""


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------


@dataclass
class CliSpec:
    """一个 CLI 的登记信息；所有字段都可以在 clis.json 里覆盖。"""

    id: str
    name: str                 # 中文名（界面上显示的名字）
    executable: str           # PATH 里的可执行文件名
    version_args: list[str] = field(default_factory=lambda: ["--version"])
    install_type: str = "npm"  # npm / winget / script / manual
    install_source: str = ""   # npm 包名 / winget id / 官网脚本地址 / 手动说明
    platforms: list[str] = field(default_factory=lambda: list(SUPPORTED_PLATFORMS))
    description: str = ""
    verified: bool = False     # 装法是否核实过（比如 npm 上确实有这个包）
    notes: str = ""            # 核实说明或提醒
    # T30：PATH 里找不到时再试的固定路径（支持 ~ 展开），比如 Hermes 装在自己的目录里
    fallback_paths: list[str] = field(default_factory=list)
    # T30：给用户看的固定安装提示（留空则按装法类型自动拼）
    install_hint_text: str = ""

    def supported_on(self, platform_name: str) -> bool:
        return platform_name in [p.lower() for p in self.platforms]

    def install_hint(self, platform_name: str | None = None) -> str:
        """给用户看的一句安装说明。"""
        platform_name = platform_name or current_platform()
        if self.install_hint_text:
            return self.install_hint_text
        if not self.supported_on(platform_name):
            return f"{self.name} 不支持当前平台（{platform_name}）。"
        mark = "" if self.verified else "（装法未核实，请以官网为准）"
        if self.install_type == "npm":
            return f"npm install -g {self.install_source}{mark}"
        if self.install_type == "winget":
            return f"winget install --id {self.install_source} -e{mark}"
        if self.install_type == "script":
            return f"官网脚本：{self.install_source}{mark}"
        return f"手动安装：{self.install_source or '请参考官网说明'}{mark}"


# 内置注册表。四个 CLI 的 npm 包名都已用 `npm view <包名> version` 核实（2026-12-27）。
_BUILTIN_CLIS: tuple[CliSpec, ...] = (
    CliSpec(
        id="claude",
        name="Claude Code",
        executable="claude",
        version_args=["--version"],
        install_type="npm",
        install_source="@anthropic-ai/claude-code",
        platforms=["windows", "macos", "linux"],
        description="Anthropic 官方命令行编程助手，支持订阅登录，也可接 Anthropic 兼容接口。",
        verified=True,
        notes="已核实：npm 上存在 @anthropic-ai/claude-code（2026-12-27 查到 2.1.358），可执行名 claude。",
    ),
    CliSpec(
        id="qwen",
        name="Qwen Code",
        executable="qwen",
        version_args=["--version"],
        install_type="npm",
        install_source="@qwen-code/qwen-code",
        platforms=["windows", "macos", "linux"],
        description="通义千问开源的命令行编程助手，默认接通义 ModelScope / DashScope。",
        verified=True,
        notes="已核实：npm 上存在 @qwen-code/qwen-code（2026-12-27 查到 0.32.0），可执行名 qwen。",
    ),
    CliSpec(
        id="opencode",
        name="OpenCode",
        executable="opencode",
        version_args=["--version"],
        install_type="npm",
        install_source="opencode-ai",
        platforms=["windows", "macos", "linux"],
        description="开源的终端 AI 编程助手，可接多家模型供应商。",
        verified=True,
        notes="已核实：npm 上存在 opencode-ai（2026-12-27 查到 1.19.6），可执行名 opencode。",
    ),
    CliSpec(
        id="codex",
        name="Codex CLI",
        executable="codex",
        version_args=["--version"],
        install_type="npm",
        install_source="@openai/codex",
        platforms=["windows", "macos", "linux"],
        description="OpenAI 官方命令行编程助手，可用 ChatGPT 账号或 OpenAI 兼容接口。",
        verified=True,
        notes="已核实：npm 上存在 @openai/codex（2026-12-27 查到 0.180.0），可执行名 codex。",
    ),
    CliSpec(
        # T30：Hermes Agent，一般装在自己的目录里，不在 PATH 时要再查默认位置
        id="hermes",
        name="Hermes",
        executable="hermes",
        version_args=["--version"],
        install_type="manual",
        install_source="本机没装 Hermes Agent",
        platforms=["windows", "macos", "linux"],
        description="Hermes Agent 命令行智能体，支持一次性执行提示词并打印回复。",
        verified=False,
        notes="本机没装 Hermes Agent 时，可查 PATH 或 ~/.hermes/hermes-agent/.hermes/bin/hermes。",
        fallback_paths=["~/.hermes/hermes-agent/.hermes/bin/hermes"],
        install_hint_text="本机没装 Hermes Agent",
    ),
)


def _copy_spec(spec: CliSpec) -> CliSpec:
    """复制一份，避免调用方改到内置模板。"""
    return replace(
        spec,
        version_args=list(spec.version_args),
        platforms=list(spec.platforms),
        fallback_paths=list(spec.fallback_paths),
    )


def default_registry() -> dict[str, CliSpec]:
    """返回全新的内置注册表副本。"""
    return {spec.id: _copy_spec(spec) for spec in _BUILTIN_CLIS}


# 进程内默认可改的注册表；测试或调用方也可以自己传 registry 参数。
CLI_REGISTRY: dict[str, CliSpec] = default_registry()


def overrides_path() -> Path:
    """用户自定义字段的文件：数据目录下 clis.json（可选，没有就用内置值）。"""
    return cfgmod.app_dir() / "clis.json"


def get_cli(cli_id: str, registry: dict[str, CliSpec] | None = None) -> CliSpec:
    reg = CLI_REGISTRY if registry is None else registry
    key = (cli_id or "").strip().lower()
    if key not in reg:
        known = "、".join(reg.keys())
        raise CliError(f"没有这个 CLI：{cli_id}（内置的有：{known}）")
    return reg[key]


def list_clis(registry: dict[str, CliSpec] | None = None) -> list[CliSpec]:
    reg = CLI_REGISTRY if registry is None else registry
    return list(reg.values())


def update_cli(
    cli_id: str,
    *,
    registry: dict[str, CliSpec] | None = None,
    **fields,
) -> CliSpec:
    """改某个 CLI 的字段（name / executable / install_source ...），返回改后的对象。

    不认识的字段直接报错，免得手滑改了没用的键还以为生效了。
    """
    reg = CLI_REGISTRY if registry is None else registry
    spec = get_cli(cli_id, reg)
    for key in fields:
        if key not in EDITABLE_FIELDS:
            raise CliError(
                f"不能改这个字段：{key}（可改的有：{'、'.join(EDITABLE_FIELDS)}）"
            )
    for key, val in fields.items():
        if key in ("version_args", "platforms"):
            if isinstance(val, str):
                val = [val]
            if not isinstance(val, (list, tuple)) or not all(isinstance(x, str) for x in val):
                raise CliError(f"字段 {key} 应该是字符串列表")
            setattr(spec, key, list(val))
        elif key == "install_type":
            if val not in INSTALL_TYPES:
                raise CliError(
                    f"装法类型不对：{val}（只支持 {' / '.join(INSTALL_TYPES)}）"
                )
            spec.install_type = val
        elif key == "verified":
            spec.verified = bool(val)
        else:
            setattr(spec, key, "" if val is None else str(val))
    return spec


def load_registry(path: Path | str | None = None) -> dict[str, CliSpec]:
    """内置注册表 + 数据目录 clis.json 里的覆盖（用户可手动改字段）。"""
    reg = default_registry()
    p = Path(path) if path else overrides_path()
    if not p.exists():
        return reg
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CliError(f"CLI 覆盖文件读不了：{p}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise CliError(f"CLI 覆盖文件格式不对（应该是 JSON 对象）：{p}")
    for cid, changes in raw.items():
        if cid not in reg:
            # 多出来的 id 当新增一个 CLI 也行，但必须有基础字段
            if not isinstance(changes, dict) or not changes.get("name") or not changes.get("executable"):
                raise CliError(f"CLI 覆盖文件里的 {cid} 不是已知 CLI，且缺少 name / executable")
            base = CliSpec(id=str(cid), name=str(changes["name"]), executable=str(changes["executable"]))
            reg[cid] = base
        if not isinstance(changes, dict):
            raise CliError(f"CLI 覆盖文件里 {cid} 的值应该是 JSON 对象")
        # id 本身不许在覆盖里改
        fields = {k: v for k, v in changes.items() if k != "id"}
        update_cli(cid, registry=reg, **fields)
    return reg


def save_overrides(changes: dict[str, dict], path: Path | str | None = None) -> Path:
    """把要覆盖的字段写进 clis.json（只写用户指定的部分）。"""
    p = Path(path) if path else overrides_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(changes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, p)
    return p


def spec_to_dict(spec: CliSpec) -> dict:
    return asdict(spec)


def install_method_text(spec: CliSpec, platform_name: str | None = None) -> str:
    """列表里「装法」一列显示的文字。"""
    mark = "" if spec.verified else "（未核实）"
    if spec.install_type == "npm":
        return f"npm install -g {spec.install_source}{mark}"
    if spec.install_type == "winget":
        return f"winget install --id {spec.install_source} -e{mark}"
    if spec.install_type == "script":
        return f"官网脚本 {spec.install_source}{mark}"
    return f"手动安装：{spec.install_source or '见官网'}{mark}"


# ---------------------------------------------------------------------------
# 平台和版本解析
# ---------------------------------------------------------------------------


def current_platform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _normalize_platform(name: str | None) -> str:
    if not name:
        return current_platform()
    n = str(name).strip().lower()
    if n in ("win", "win32", "windows", "nt"):
        return "windows"
    if n in ("mac", "macos", "darwin", "osx"):
        return "macos"
    return "linux"


_VERSION_RE = re.compile(r"(?<![0-9.])v?(\d+(?:\.\d+){1,3})(?![0-9.])")


def parse_version(text: str) -> str | None:
    """从命令输出里抠出版本号（去掉前面的 v）。"""
    if not text:
        return None
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def _which(name: str, env: dict | None = None) -> str | None:
    """按 PATH 找可执行文件；Windows 上 shutil.which 会遵循 PATHEXT 找到 .cmd。"""
    if env is None:
        return shutil.which(name)
    return shutil.which(name, path=env.get("PATH", ""))


def find_npm(env: dict | None = None) -> str | None:
    """找 npm 的完整路径；Windows 上 npm 实际是 npm.cmd。"""
    candidates = ["npm.cmd", "npm"] if os.name == "nt" else ["npm"]
    for name in candidates:
        path = _which(name, env)
        if path:
            return path
    return None


def find_executable(spec: CliSpec, env: dict | None = None) -> str | None:
    """按 PATH 找 CLI 可执行文件；PATH 里没有再看 spec 里登记的固定路径。"""
    path = _which(spec.executable, env)
    if path:
        return path
    for raw in spec.fallback_paths or ():
        candidate = Path(str(raw)).expanduser()
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _probe_version(
    path: str,
    version_args: list[str],
    timeout: float,
    env: dict | None = None,
) -> tuple[str | None, str, str]:
    """跑 `--version` 并解析版本；返回 (版本, 原始输出, 错误说明)。"""
    try:
        res = runner.run_process([path, *version_args], timeout=timeout, env=env)
    except runner.RunnerError as exc:
        return None, "", str(exc)
    if res.timed_out:
        return None, res.output, "查版本超时"
    version = parse_version(res.output)
    if version is None and res.returncode != 0:
        snippet = res.output.strip().replace("\n", " ")[:200]
        detail = f"：{snippet}" if snippet else ""
        return None, res.output, f"退出码 {res.returncode}{detail}"
    return version, res.output, ""


# ---------------------------------------------------------------------------
# 检测
# ---------------------------------------------------------------------------


@dataclass
class NodeStatus:
    found: bool
    path: str | None = None
    version: str | None = None
    message: str = ""


@dataclass
class CliStatus:
    id: str
    name: str
    found: bool
    path: str | None = None
    version: str | None = None
    supported: bool = True
    error: str = ""
    install_hint: str = ""


@dataclass
class DetectionReport:
    node: NodeStatus
    clis: list[CliStatus] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)

    def all_ready(self) -> bool:
        return self.node.found and any(c.found for c in self.clis)


def detect_node(
    *,
    timeout: float = DEFAULT_VERSION_TIMEOUT,
    env: dict | None = None,
) -> NodeStatus:
    """检测 PATH 里的 Node.js 和版本号。"""
    path = _which("node", env)
    if not path:
        return NodeStatus(found=False, message=NODE_MISSING_HINT)
    version, _output, error = _probe_version(path, ["--version"], timeout, env)
    if version:
        message = f"Node.js {version}（{path}）"
    elif error:
        message = f"找到 Node.js（{path}），但查版本出错：{error}"
    else:
        message = f"找到 Node.js（{path}），但没能解析出版本号"
    return NodeStatus(found=True, path=path, version=version, message=message)


def detect_cli(
    cli_id: str,
    registry: dict[str, CliSpec] | None = None,
    *,
    timeout: float = DEFAULT_VERSION_TIMEOUT,
    env: dict | None = None,
    platform_name: str | None = None,
) -> CliStatus:
    """检测某个 CLI 在不在 PATH 里、版本多少。只读，不安装。"""
    reg = CLI_REGISTRY if registry is None else registry
    spec = get_cli(cli_id, reg)
    platform = _normalize_platform(platform_name)
    supported = spec.supported_on(platform)
    hint = spec.install_hint(platform)
    path = find_executable(spec, env)
    if not path:
        return CliStatus(
            id=spec.id,
            name=spec.name,
            found=False,
            path=None,
            version=None,
            supported=supported,
            error="" if supported else f"不支持当前平台（{platform}）",
            install_hint=hint,
        )
    version, _output, error = _probe_version(path, spec.version_args, timeout, env)
    return CliStatus(
        id=spec.id,
        name=spec.name,
        found=True,
        path=path,
        version=version,
        supported=supported,
        error=error,
        install_hint=hint,
    )


def detect_all(
    registry: dict[str, CliSpec] | None = None,
    *,
    timeout: float = DEFAULT_VERSION_TIMEOUT,
    env: dict | None = None,
    platform_name: str | None = None,
) -> DetectionReport:
    """检测 Node + 注册表里全部 CLI，并给出中文提示。"""
    reg = CLI_REGISTRY if registry is None else registry
    node = detect_node(timeout=timeout, env=env)
    clis = [
        detect_cli(
            spec.id,
            reg,
            timeout=timeout,
            env=env,
            platform_name=platform_name,
        )
        for spec in list_clis(reg)
    ]
    hints: list[str] = []
    if not node.found:
        hints.append(node.message or NODE_MISSING_HINT)
    elif node.version:
        try:
            major = int(node.version.split(".")[0])
        except (ValueError, IndexError):
            major = MIN_NODE_MAJOR
        if major < MIN_NODE_MAJOR:
            hints.append(
                f"Node.js 版本偏低（{node.version}），建议升级到 {MIN_NODE_MAJOR} 及以上。"
            )
    else:
        hints.append("检测到 Node.js，但没解析出版本号，请确认 `node --version` 能正常运行。")
    if node.found and not any(c.found for c in clis):
        hints.append(
            "还没有检测到任何 CLI，可以运行 `agent-router cli install claude` 安装一个"
            "（只有你显式执行时才会安装）。"
        )
    return DetectionReport(node=node, clis=clis, hints=hints)


# ---------------------------------------------------------------------------
# 安装（只在用户显式调用时执行）
# ---------------------------------------------------------------------------


@dataclass
class InstallResult:
    ok: bool
    command: list[str] = field(default_factory=list)
    returncode: int | None = None
    output: str = ""
    message: str = ""
    log_path: str | None = None


def format_command(argv: list[str]) -> str:
    """只用于显示/写日志的命令拼法，不用于执行（执行始终传 argv 列表）。"""
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def _ensure_logger() -> logging.Logger:
    logger = logging.getLogger(logs.LOGGER_NAME)
    if not logger.handlers:
        try:
            logs.configure_logging()
        except OSError as exc:
            raise CliError(f"日志文件写不了：{exc}") from exc
    return logger


def _log_path_of(logger: logging.Logger) -> str | None:
    for h in logger.handlers:
        name = getattr(h, "baseFilename", None)
        if name:
            return str(name)
    return None


def _run_install(
    command: list[str],
    title: str,
    *,
    timeout: float = DEFAULT_INSTALL_TIMEOUT,
) -> InstallResult:
    """跑安装命令，输出逐行写日志；不经过 shell。"""
    logger = _ensure_logger()
    log_path = _log_path_of(logger)
    logger.info("开始安装 %s：%s", title, format_command(command))
    try:
        res = runner.run_process(
            command,
            timeout=timeout,
            on_line=lambda line: logger.info("  [%s] %s", title, line),
        )
    except runner.RunnerError as exc:
        logger.error("安装 %s 失败：%s", title, exc)
        return InstallResult(
            ok=False,
            command=list(command),
            returncode=None,
            output="",
            message=f"安装 {title} 失败：{exc}",
            log_path=log_path,
        )
    if res.timed_out:
        message = f"安装 {title} 超时（超过 {timeout:g} 秒），已终止。"
        logger.error("%s命令：%s", message, format_command(command))
        return InstallResult(
            ok=False,
            command=list(command),
            returncode=res.returncode,
            output=res.output,
            message=message,
            log_path=log_path,
        )
    if res.returncode != 0:
        message = f"安装 {title} 失败（退出码 {res.returncode}），详细日志见：{log_path or '日志文件'}"
        logger.error("%s命令：%s", message, format_command(command))
        return InstallResult(
            ok=False,
            command=list(command),
            returncode=res.returncode,
            output=res.output,
            message=message,
            log_path=log_path,
        )
    logger.info("安装 %s 完成。", title)
    return InstallResult(
        ok=True,
        command=list(command),
        returncode=0,
        output=res.output,
        message=f"{title} 安装完成。请重新打开终端后运行 `agent-router cli check` 确认。",
        log_path=log_path,
    )


def install_node(
    *,
    platform_name: str | None = None,
    timeout: float = DEFAULT_INSTALL_TIMEOUT,
) -> InstallResult:
    """安装 Node.js LTS：Windows 走 winget，macOS 有 brew 走 brew，其余给提示。"""
    platform = _normalize_platform(platform_name)
    if platform == "windows":
        winget = _which("winget") or _which("winget.exe")
        if not winget:
            return InstallResult(
                ok=False,
                message=(
                    "没找到 winget，无法自动安装 Node.js。请到 "
                    f"{NODE_DOWNLOAD_URL} 下载 LTS 安装包（或在 Microsoft Store 更新“应用安装程序”）。"
                ),
            )
        command = [
            winget,
            "install",
            "--id",
            WINGET_NODE_ID,
            "-e",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ]
        return _run_install(command, "Node.js", timeout=timeout)

    if platform == "macos":
        brew = _which("brew")
        if not brew:
            return InstallResult(
                ok=False,
                message=(
                    "没找到 Homebrew，无法自动安装 Node.js。请先安装 Homebrew（https://brew.sh/zh-cn/），"
                    f"或到 {NODE_DOWNLOAD_URL} 下载官方安装包。"
                ),
            )
        return _run_install([brew, "install", "node"], "Node.js", timeout=timeout)

    return InstallResult(
        ok=False,
        message=(
            "Linux 上请用系统包管理器安装 Node.js（例如 sudo apt install nodejs npm 或 "
            f"sudo dnf install nodejs npm），或到 {NODE_DOWNLOAD_URL} 下载。"
        ),
    )


def install_cli(
    cli_id: str,
    registry: dict[str, CliSpec] | None = None,
    *,
    platform_name: str | None = None,
    timeout: float = DEFAULT_INSTALL_TIMEOUT,
) -> InstallResult:
    """显式安装一个 CLI。npm 装法走 `npm install -g <包名>`（npm 用完整路径，不走 shell）。"""
    reg = CLI_REGISTRY if registry is None else registry
    spec = get_cli(cli_id, reg)
    platform = _normalize_platform(platform_name)
    if not spec.supported_on(platform):
        return InstallResult(
            ok=False,
            message=f"{spec.name} 不支持当前平台（{platform}）。",
        )

    if spec.install_type == "npm":
        package = (spec.install_source or "").strip()
        if not package:
            return InstallResult(
                ok=False,
                message=f"{spec.name} 没有配置 npm 包名，请检查注册表或 clis.json。",
            )
        npm = find_npm()
        if not npm:
            return InstallResult(
                ok=False,
                message=(
                    f"没找到 npm，无法安装 {spec.name}。请先安装 Node.js："
                    f"运行 `agent-router cli install node`，或到 {NODE_DOWNLOAD_URL} 下载安装包。"
                ),
            )
        if not spec.verified:
            logger = _ensure_logger()
            logger.warning("%s 的装法还没核实，按注册表里的包名 %s 尝试安装。", spec.name, package)
        command = [npm, "install", "-g", package]
        return _run_install(command, spec.name, timeout=timeout)

    if spec.install_type == "winget":
        winget = _which("winget") or _which("winget.exe")
        if not winget:
            return InstallResult(
                ok=False,
                message=f"没找到 winget，无法安装 {spec.name}。{spec.install_hint(platform)}",
            )
        command = [
            winget,
            "install",
            "--id",
            spec.install_source,
            "-e",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ]
        return _run_install(command, spec.name, timeout=timeout)

    if spec.install_type == "script":
        return InstallResult(
            ok=False,
            message=(
                f"{spec.name} 要用官网脚本安装，安全起见不自动执行远程脚本。"
                f"请手动参考：{spec.install_source}"
            ),
        )

    return InstallResult(
        ok=False,
        message=f"{spec.name} 需要手动安装：{spec.install_source or '请参考官网说明'}",
    )


def install_target(
    target: str,
    registry: dict[str, CliSpec] | None = None,
    *,
    platform_name: str | None = None,
    timeout: float = DEFAULT_INSTALL_TIMEOUT,
) -> InstallResult:
    """命令行 `cli install <id|node>` 的统一入口。"""
    name = (target or "").strip()
    if not name:
        raise CliError("要装什么？用法：agent-router cli install <id|node>")
    if name.lower() in ("node", "nodejs", "node.js"):
        return install_node(platform_name=platform_name, timeout=timeout)
    reg = CLI_REGISTRY if registry is None else registry
    match = None
    for spec in list_clis(reg):
        if name.lower() in (spec.id.lower(), spec.name.lower()):
            match = spec.id
            break
    if match is None:
        known = "、".join(s.id for s in list_clis(reg))
        raise CliError(f"不认识要安装的目标：{target}。可用：node、{known}")
    return install_cli(match, reg, platform_name=platform_name, timeout=timeout)
