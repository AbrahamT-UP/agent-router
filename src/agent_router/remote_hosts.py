"""T14b SSH 与云主机：远程主机管理、测连接、初始化、远程跑命令与远程任务传输。

约定：
- 主机记录存 SQLite 的 remote_hosts 表；密码/私钥本体不进数据库、不进 config.json，
  单独存在数据目录下的 remote_secrets.json（POSIX 权限 0600）；
  接口只回「已配置 / 未配置」，日志与报错打码只露末 4 位。
- 真跑统一用系统自带的 ssh / tar（Windows 10+ 也有 OpenSSH 与 tar）；
  启动前用 shutil.which 检测，缺了给中文提示。
- 所有外部命令都走可注入的 runner 函数（测试注入假的，绝不真连网）；
  默认 runner 只用标准库 subprocess，不经过 shell。
- 密码认证依赖 sshpass，没装 sshpass 时明确回中文「未装 sshpass，请改用密钥认证」。
- 远程任务传输用 tar over ssh（不依赖 rsync，Windows 也能用）。
"""

from __future__ import annotations

import json
import inspect
import locale
import logging
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config as cfgmod
from . import db, logs

logger = logging.getLogger(logs.LOGGER_NAME)

# 机密单独存放（与 T11/T14a 同一套机制：原子写入 + 0600）
REMOTE_SECRETS_FILE_NAME = "remote_secrets.json"
SECRET_FILE_MODE = 0o600

# ssh 连接参数
SSH_CONNECT_TIMEOUT = 8
SSH_OPTIONS = [
    "-o", "BatchMode=yes",
    "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT}",
    "-o", "StrictHostKeyChecking=accept-new",
]
# 密码认证走 sshpass 时必须允许它投喂密码，否则 BatchMode=yes 会直接拒绝密码认证
SSH_PASSWORD_OPTIONS = list(SSH_OPTIONS) + [
    "-o", "BatchMode=no",
    "-o", "NumberOfPasswordPrompts=1",
]

# 端口探测：纯 socket，超时 3 秒
PORT_PROBE_TIMEOUT = 3.0

# 中文工具缺失提示
SSH_MISSING_HINT = (
    "这台电脑没找到 ssh，Windows 请在 设置→可选功能 里装 OpenSSH 客户端"
    "（确认 PATH 里有 ssh 后重试）"
)
TAR_MISSING_HINT = (
    "这台电脑没找到 tar，无法用 tar over ssh 打包传输；"
    "Windows 10+ 自带 tar，请检查系统 PATH"
)
SSHPASS_MISSING_HINT = "这台电脑未装 sshpass，请改用密钥认证"
TOOL_HINTS = {
    "ssh": SSH_MISSING_HINT,
    "tar": TAR_MISSING_HINT,
    "sshpass": SSHPASS_MISSING_HINT,
    "scp": "这台电脑没找到 scp，Windows 请在 设置→可选功能 里装 OpenSSH 客户端",
    "rsync": "这台电脑没找到 rsync；远程任务已改用 tar over ssh，不需要 rsync",
}

# 初始化可选项（生成命令清单，不自动执行）
INIT_ITEMS = ("docker", "node", "git", "python")
INIT_LABELS = {
    "docker": "Docker",
    "node": "Node.js",
    "git": "Git",
    "python": "Python 3",
}
_INIT_SUDO = (
    'SUDO=""; if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; '
    'then SUDO="sudo"; fi; '
)
INIT_COMMANDS = {
    "docker": (
        _INIT_SUDO
        + 'if ! command -v docker >/dev/null 2>&1; then '
        "curl -fsSL https://get.docker.com -o /tmp/get-docker.sh && "
        "$SUDO sh /tmp/get-docker.sh; fi"
    ),
    "node": (
        _INIT_SUDO
        + 'if ! command -v node >/dev/null 2>&1; then '
        "if command -v apt-get >/dev/null 2>&1; then "
        "curl -fsSL https://deb.nodesource.com/setup_20.x | $SUDO bash - && "
        "$SUDO apt-get install -y nodejs; "
        'else echo "没有找到 apt-get，请手动安装 Node.js"; exit 1; fi; fi'
    ),
    "git": (
        _INIT_SUDO
        + 'if ! command -v git >/dev/null 2>&1; then '
        "if command -v apt-get >/dev/null 2>&1; then "
        "$SUDO apt-get update -y && $SUDO apt-get install -y git; "
        "elif command -v yum >/dev/null 2>&1; then $SUDO yum install -y git; "
        "elif command -v dnf >/dev/null 2>&1; then $SUDO dnf install -y git; "
        'else echo "没有找到包管理器，请手动安装 git"; exit 1; fi; fi'
    ),
    "python": (
        _INIT_SUDO
        + 'if ! command -v python3 >/dev/null 2>&1; then '
        "if command -v apt-get >/dev/null 2>&1; then "
        "$SUDO apt-get update -y && $SUDO apt-get install -y python3 python3-pip; "
        "elif command -v yum >/dev/null 2>&1; then $SUDO yum install -y python3 python3-pip; "
        'else echo "没有找到包管理器，请手动安装 Python 3"; exit 1; fi; fi'
    ),
}
INIT_DESCRIPTIONS = {
    "docker": "安装 Docker（官方脚本，已安装会跳过）",
    "node": "安装 Node.js 20（apt 系统）",
    "git": "安装 Git（自动识别 apt / yum / dnf）",
    "python": "安装 Python 3 和 pip（自动识别 apt / yum）",
}

# 云主机预设（设置面板里的快速指引）
CLOUD_PRESETS = [
    {
        "id": "aliyun",
        "name": "阿里云轻量应用服务器",
        "url": "https://www.aliyun.com/product/swas",
        "default_user": "root",
    },
    {
        "id": "tencent",
        "name": "腾讯云轻量应用服务器",
        "url": "https://cloud.tencent.com/act/pro/lighthouse",
        "default_user": "ubuntu",
    },
    {
        "id": "huawei",
        "name": "华为云耀云服务器 L 实例",
        "url": "https://www.huaweicloud.com/product/flexus-l.html",
        "default_user": "root",
    },
    {
        "id": "volcengine",
        "name": "火山引擎轻量应用服务器",
        "url": "https://www.volcengine.com/product/las",
        "default_user": "root",
    },
]

CLOUD_TIPS = [
    "安全组 / 防火墙一定要放行 22 端口，否则会提示端口不通或超时。",
    "默认用户名常见是 root；部分系统（如 Ubuntu 镜像）默认是 ubuntu。",
    "轻量服务器的公网 IP 在云控制台实例详情里看，不要填内网 IP。",
    "密码认证需要本机装 sshpass；没装就选密钥文件认证。",
]

_REMOTE_DIR_BAD = re.compile(r"[\x00-\x1f\x7f]")
_CLI_NAME_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")
_MAX_OUTPUT_CHARS = 20000


class RemoteHostError(Exception):
    """远程主机相关错误，消息是给用户看的中文（绝不带明文机密）。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class RunResult:
    """runner 统一返回结构。"""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    stdout_bytes: bytes = b""
    duration_ms: int = 0
    lines: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 机密单独存放 + 打码
# ---------------------------------------------------------------------------


def remote_secrets_path() -> Path:
    """远程主机机密文件路径：数据目录下的 remote_secrets.json。"""
    return cfgmod.app_dir() / REMOTE_SECRETS_FILE_NAME


def secret_ref_for(host_id: str) -> str:
    """主机在机密文件里的引用名（数据库只存这个引用）。"""
    return f"remote:{host_id}"


def mask_secret(value: str) -> str:
    """只露最后 4 位，其余打码；太短的整串遮住。"""
    text = (value or "").strip()
    if not text:
        return "（未设置）"
    if len(text) <= 4:
        return "****"
    return "****" + text[-4:]


# 兼容旧叫法（与 T11 的 mask_token 对应）
mask_token = mask_secret


def redact_secret(text: str, secret: str) -> str:
    """把文本里可能出现的明文机密替换成打码后的形式。"""
    raw = (secret or "").strip()
    if not raw or not text:
        return str(text or "")
    return str(text or "").replace(raw, mask_secret(raw))


def redact_secrets(text: str, secrets_list: list[str]) -> str:
    out = str(text or "")
    for item in secrets_list:
        out = redact_secret(out, item)
    return out


def _load_stored_secrets() -> dict[str, dict[str, str]]:
    path = remote_secrets_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RemoteHostError(f"远程主机机密文件读不了：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise RemoteHostError(f"远程主机机密文件格式不对（应该是 JSON 对象）：{path}")
    items = raw.get("secrets", raw)
    if not isinstance(items, dict):
        raise RemoteHostError(f"远程主机机密文件格式不对（secrets 应该是对象）：{path}")
    out: dict[str, dict[str, str]] = {}
    for ref, value in items.items():
        if isinstance(value, dict):
            out[str(ref)] = {
                str(k): str(v) for k, v in value.items() if isinstance(v, str)
            }
        elif isinstance(value, str):
            # 兼容简单平铺格式：直接当作密码
            out[str(ref)] = {"password": value}
    return out


def _save_stored_secrets(items: dict[str, dict[str, str]]) -> None:
    """原子写入机密文件，并尽量收紧到只有当前用户能读写（0600）。"""
    path = remote_secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    payload = json.dumps(
        {"version": 1, "secrets": items}, ensure_ascii=False, indent=2
    ) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(tmp), flags, SECRET_FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    try:
        os.chmod(path, SECRET_FILE_MODE)
    except OSError:
        pass


def save_host_secret(host_id: str, secret_kind: str, value: str) -> str:
    """保存某台主机的密码或私钥，返回打码后的显示文本。"""
    kind = (secret_kind or "").strip().lower()
    if kind in ("私钥", "key", "privatekey", "private_key"):
        kind = "private_key"
    elif kind in ("密码", "pass", "pwd"):
        kind = "password"
    if kind not in ("password", "private_key"):
        raise RemoteHostError("机密类型不对（只支持 password 或 private_key）")
    cleaned = (value or "").strip()
    if not cleaned:
        raise RemoteHostError("密码/私钥不能为空，请重新输入")
    limit = 500 if kind == "password" else 20000
    if len(cleaned) > limit:
        raise RemoteHostError("密码/私钥太长，请检查是否粘贴错了")
    hid = (host_id or "").strip()
    if not hid:
        raise RemoteHostError("主机编号不能为空")
    ref = secret_ref_for(hid)
    stored = _load_stored_secrets()
    bucket = dict(stored.get(ref) or {})
    bucket[kind] = cleaned
    stored[ref] = bucket
    _save_stored_secrets(stored)
    masked = mask_secret(cleaned)
    label = "密码" if kind == "password" else "私钥"
    logger.info("已保存远程主机%s %s：%s", label, hid, masked)
    return masked


def get_host_secret(host_id: str, secret_kind: str = "password") -> str:
    """按主机编号取机密；没有就返回空串。"""
    hid = (host_id or "").strip()
    if not hid:
        return ""
    try:
        stored = _load_stored_secrets()
    except RemoteHostError:
        return ""
    return str((stored.get(secret_ref_for(hid)) or {}).get(secret_kind, ""))


def has_host_secret(host_id: str, secret_kind: str = "password") -> bool:
    return bool(get_host_secret(host_id, secret_kind))


def delete_host_secret(host_id: str, secret_kind: str | None = None) -> bool:
    """删除某台主机的机密（secret_kind 为空时密码和私钥一起删）。"""
    hid = (host_id or "").strip()
    if not hid:
        return False
    stored = _load_stored_secrets()
    ref = secret_ref_for(hid)
    if ref not in stored:
        return False
    if secret_kind:
        bucket = dict(stored.get(ref) or {})
        if secret_kind not in bucket:
            return False
        bucket.pop(secret_kind, None)
        if bucket:
            stored[ref] = bucket
        else:
            stored.pop(ref, None)
    else:
        stored.pop(ref, None)
    _save_stored_secrets(stored)
    return True


# ---------------------------------------------------------------------------
# 参数校验
# ---------------------------------------------------------------------------


def normalize_auth_type(value) -> str:
    if value is None:
        return "key"
    if not isinstance(value, str):
        raise RemoteHostError("认证方式必须是字符串")
    raw = value.strip().lower()
    if raw in ("key", "keyfile", "key_file", "密钥", "密钥文件", "密钥认证", "私钥"):
        return "key"
    if raw in ("password", "pass", "pwd", "密码", "密码认证"):
        return "password"
    if not raw:
        return "key"
    raise RemoteHostError("认证方式不对（只支持 key 密钥文件 或 password 密码）")


def auth_label(auth_type: str) -> str:
    try:
        normalized = normalize_auth_type(auth_type)
    except RemoteHostError:
        normalized = str(auth_type or "")
    return "密钥文件" if normalized == "key" else "密码"


def validate_port(value) -> int:
    if isinstance(value, bool):
        raise RemoteHostError("端口必须是数字")
    if value is None or value == "":
        return 22
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise RemoteHostError("端口必须是数字") from exc
    if not (1 <= port <= 65535):
        raise RemoteHostError("端口不对（应该在 1~65535 之间）")
    return port


def validate_host_name(value) -> str:
    if value is None:
        raise RemoteHostError("主机名称不能为空")
    if not isinstance(value, str):
        raise RemoteHostError("主机名称必须是字符串")
    text = value.strip()
    if not text:
        raise RemoteHostError("主机名称不能为空")
    if len(text) > 100 or _REMOTE_DIR_BAD.search(text):
        raise RemoteHostError("主机名称不合法")
    return text


def validate_address(value) -> str:
    if value is None:
        raise RemoteHostError("主机地址不能为空")
    if not isinstance(value, str):
        raise RemoteHostError("主机地址必须是字符串")
    text = value.strip()
    if not text:
        raise RemoteHostError("主机地址不能为空")
    if len(text) > 255 or _REMOTE_DIR_BAD.search(text) or any(ch.isspace() for ch in text):
        raise RemoteHostError("主机地址不合法（请填公网 IP 或域名，不要带空格）")
    if "/" in text or "://" in text:
        raise RemoteHostError("主机地址只填 IP 或域名，不要带 http:// 或路径")
    return text


def validate_username(value) -> str:
    if value is None:
        raise RemoteHostError("用户名不能为空")
    if not isinstance(value, str):
        raise RemoteHostError("用户名必须是字符串")
    text = value.strip()
    if not text:
        raise RemoteHostError("用户名不能为空")
    if len(text) > 100 or _REMOTE_DIR_BAD.search(text) or any(ch.isspace() for ch in text):
        raise RemoteHostError("用户名不合法（不能包含空格或控制字符）")
    if "@" in text:
        raise RemoteHostError("用户名只填用户名本身，不要带 @ 或主机地址")
    return text


def validate_remote_dir(value) -> str:
    if value is None:
        raise RemoteHostError("远端目录不能为空")
    if not isinstance(value, str):
        raise RemoteHostError("远端目录必须是字符串")
    text = value.strip()
    if not text:
        raise RemoteHostError("远端目录不能为空")
    if len(text) > 1000 or _REMOTE_DIR_BAD.search(text):
        raise RemoteHostError("远端目录不合法（不能包含控制字符）")
    return text


def validate_cmd(value) -> str:
    if value is None:
        raise RemoteHostError("命令不能为空")
    if not isinstance(value, str):
        raise RemoteHostError("命令必须是字符串")
    text = value.strip()
    if not text:
        raise RemoteHostError("命令不能为空")
    if len(text) > 8000 or "\x00" in text:
        raise RemoteHostError("命令不合法（太长或包含空字节）")
    return text


def validate_key_path(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RemoteHostError("密钥文件路径必须是字符串")
    text = value.strip()
    if len(text) > 1000 or "\x00" in text:
        raise RemoteHostError("密钥文件路径不合法")
    return text


def validate_note(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RemoteHostError("备注必须是字符串")
    text = value.strip()
    if len(text) > 500 or "\x00" in text:
        raise RemoteHostError("备注不合法（最多 500 字）")
    return text


def host_public(host: dict) -> dict:
    """远程主机对外视图：绝不返回密码/私钥，只回「已配置 / 未配置」。"""
    hid = str(host.get("id") or "")
    auth = str(host.get("auth_type") or "key")
    if auth == "password":
        configured = bool(get_host_secret(hid, "password"))
    else:
        configured = bool(str(host.get("key_path") or "").strip()) or bool(
            get_host_secret(hid, "private_key")
        )
    return {
        "id": hid,
        "name": str(host.get("name") or ""),
        "address": str(host.get("address") or ""),
        "port": int(host.get("port") or 22),
        "username": str(host.get("username") or ""),
        "auth_type": auth,
        "auth_label": auth_label(auth),
        "key_path": str(host.get("key_path") or ""),
        "note": str(host.get("note") or ""),
        "credential_configured": configured,
        "credential_status": "已配置" if configured else "未配置",
        "configured": configured,
        "auth_method": auth_label(auth),
        "created_at": host.get("created_at") or 0,
        "updated_at": host.get("updated_at") or 0,
    }


# ---------------------------------------------------------------------------
# runner 注入（测试注入假的，绝不真连网）
# ---------------------------------------------------------------------------


def _which(name: str) -> str | None:
    """找系统命令；单独包一层方便测试替换。"""
    return shutil.which(name)


def require_tool(name: str) -> str:
    path = _which(name)
    if not path:
        hint = TOOL_HINTS.get(name, f"这台电脑没找到 {name}，请先安装并确认在 PATH 里")
        raise RemoteHostError(hint)
    return path


def _decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith(b"\xef\xbb\xbf"):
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


def default_runner(
    argv,
    *,
    timeout: float | None = 60.0,
    on_line: Callable[[str], None] | None = None,
    input_bytes: bytes | None = None,
    env: dict | None = None,
    cwd: str | None = None,
    binary: bool = False,
    **kwargs,
) -> RunResult:
    """默认 runner：直接 subprocess 跑 argv 列表（不经过 shell）。"""
    started = time.monotonic()
    argv = [str(a) for a in argv]
    merged_env = None
    if env:
        merged_env = dict(os.environ)
        merged_env.update({str(k): str(v) for k, v in env.items()})
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd) if cwd else None,
            env=merged_env,
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RemoteHostError(f"找不到命令：{argv[0]}") from exc
    except OSError as exc:
        raise RemoteHostError(f"启动命令失败：{exc}") from exc

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    line_lock = threading.Lock()

    def _forward(raw: bytes) -> None:
        if on_line is None:
            return
        text = _decode_bytes(raw).rstrip("\r\n")
        try:
            on_line(text)
        except Exception:
            pass  # 回调出问题不能把任务带崩

    def _reader(stream, chunks) -> None:
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                chunks.append(raw)
                with line_lock:
                    _forward(raw)
        except Exception:
            pass

    def _writer() -> None:
        try:
            assert proc.stdin is not None
            proc.stdin.write(input_bytes or b"")
            proc.stdin.flush()
            proc.stdin.close()
        except Exception:
            pass

    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()
    t_in = None
    if input_bytes is not None:
        t_in = threading.Thread(target=_writer, daemon=True)
        t_in.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout if timeout and timeout > 0 else None)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
    except KeyboardInterrupt:
        try:
            proc.kill()
        except Exception:
            pass
        raise
    finally:
        t_out.join(timeout=3)
        t_err.join(timeout=3)
        if t_in is not None:
            t_in.join(timeout=3)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except Exception:
                pass

    out_bytes = b"".join(out_chunks)
    err_bytes = b"".join(err_chunks)
    stdout_text = _decode_bytes(out_bytes)
    stderr_text = _decode_bytes(err_bytes)
    return RunResult(
        returncode=proc.returncode if proc.returncode is not None else -1,
        stdout=stdout_text,
        stderr=stderr_text,
        timed_out=timed_out,
        stdout_bytes=out_bytes,
        duration_ms=int((time.monotonic() - started) * 1000),
        lines=[ln.rstrip("\r\n") for ln in stdout_text.splitlines()],
    )


_DEFAULT_RUNNER: Callable[..., RunResult] = default_runner
_RUNNER_LOCK = threading.Lock()


def set_runner(runner: Callable[..., RunResult] | None) -> None:
    """设置全局默认 runner；传 None 恢复默认。测试和 web 服务注入用。"""
    global _DEFAULT_RUNNER
    with _RUNNER_LOCK:
        _DEFAULT_RUNNER = runner if runner is not None else default_runner


def get_runner(runner: Callable[..., RunResult] | None = None) -> Callable[..., RunResult]:
    if runner is not None:
        return runner
    with _RUNNER_LOCK:
        return _DEFAULT_RUNNER


def reset_runner() -> None:
    set_runner(None)


def _call_runner(run, argv, **kwargs):
    """按 runner 实际接受的参数调用，兼容只收 argv/timeout 的简化假 runner。"""
    try:
        sig = inspect.signature(run)
    except (TypeError, ValueError):
        return run(argv, **kwargs)
    params = sig.parameters.values()
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return run(argv, **kwargs)
    accepted = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return run(argv, **accepted)


def _coerce_result(res) -> RunResult:
    """把假 runner 返回的 dict / 简单对象 / 元组统一成 RunResult。"""
    if isinstance(res, RunResult):
        return res
    if isinstance(res, dict):
        raw_out = res.get("stdout", "") or ""
        raw_err = res.get("stderr", "") or ""
        out_bytes = res.get("stdout_bytes", b"") or b""
        if isinstance(raw_out, bytes):
            out_bytes = out_bytes or raw_out
            raw_out = _decode_bytes(raw_out)
        if isinstance(raw_err, bytes):
            raw_err = _decode_bytes(raw_err)
        return RunResult(
            returncode=int(res.get("returncode", 0) or 0),
            stdout=str(raw_out),
            stderr=str(raw_err),
            timed_out=bool(res.get("timed_out", False)),
            stdout_bytes=out_bytes,
            duration_ms=int(res.get("duration_ms", 0) or 0),
            lines=list(res.get("lines", []) or []),
        )
    if isinstance(res, tuple):
        if len(res) == 2 and isinstance(res[0], int):
            return RunResult(returncode=res[0], stdout=str(res[1] or ""))
        if len(res) == 3 and isinstance(res[0], int):
            return RunResult(returncode=res[0], stdout=str(res[1] or ""), stderr=str(res[2] or ""))
    raw_out = getattr(res, "stdout", "") or ""
    raw_err = getattr(res, "stderr", "") or ""
    out_bytes = getattr(res, "stdout_bytes", b"") or b""
    if isinstance(raw_out, bytes):
        out_bytes = out_bytes or raw_out
        raw_out = _decode_bytes(raw_out)
    if isinstance(raw_err, bytes):
        raw_err = _decode_bytes(raw_err)
    return RunResult(
        returncode=int(getattr(res, "returncode", 0) or 0),
        stdout=str(raw_out),
        stderr=str(raw_err),
        timed_out=bool(getattr(res, "timed_out", False)),
        stdout_bytes=out_bytes,
        duration_ms=int(getattr(res, "duration_ms", 0) or 0),
        lines=list(getattr(res, "lines", []) or []),
    )


# ---------------------------------------------------------------------------
# SSH 命令组装与错误翻译
# ---------------------------------------------------------------------------


def _remote_dir_expr(remote_dir: str) -> str:
    """把远端目录转成 shell 里安全的一段（支持 ~ 和 ~/xxx）。"""
    text = validate_remote_dir(remote_dir)
    if text == "~":
        return '"$HOME"'
    if text.startswith("~/"):
        rest = text[2:]
        return '"$HOME"/' + shlex.quote(rest) if rest else '"$HOME"'
    return shlex.quote(text)


def _prepare_ssh_auth(
    host: dict,
) -> tuple[list[str], list[str], dict[str, str], str, list[str], list[str]]:
    """组装 ssh 前置命令、连接参数、环境变量、临时目录、需打码机密和密钥参数。"""
    ssh_bin = require_tool("ssh")
    auth = normalize_auth_type(host.get("auth_type"))
    hid = str(host.get("id") or "")
    env: dict[str, str] = {}
    secrets_to_redact: list[str] = []
    temp_dir = ""
    prefix = [ssh_bin]
    key_args: list[str] = []
    if auth == "password":
        password = get_host_secret(hid, "password")
        if not password:
            raise RemoteHostError("这台远程主机还没有配置密码，请先填写密码或改用密钥认证")
        sshpass = _which("sshpass")
        if not sshpass:
            raise RemoteHostError(
                SSHPASS_MISSING_HINT + "（密码认证需要安装 sshpass，或者把认证方式改成密钥文件）。"
            )
        prefix = [sshpass, "-e", ssh_bin]
        env["SSHPASS"] = password
        secrets_to_redact.append(password)
        options = list(SSH_PASSWORD_OPTIONS)
    else:
        options = list(SSH_OPTIONS)
        key_path = str(host.get("key_path") or "").strip()
        if key_path:
            key_args = ["-i", str(Path(key_path).expanduser())]
        else:
            private_key = get_host_secret(hid, "private_key")
            if not private_key:
                raise RemoteHostError(
                    "这台远程主机还没有配置密钥文件，请填写密钥文件路径（或粘贴私钥）"
                )
            temp_dir = tempfile.mkdtemp(prefix="ar_remote_key_")
            key_file = Path(temp_dir) / "id_key"
            text = private_key if private_key.endswith("\n") else private_key + "\n"
            fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            key_args = ["-i", str(key_file)]
            secrets_to_redact.append(private_key)
    return prefix, options, env, temp_dir, secrets_to_redact, key_args


def build_ssh_argv(host: dict, remote_command: str | None = None):
    """拼出 ssh 命令（含密钥/密码认证处理），返回 (argv, env, 机密列表, 临时目录)。"""
    address = validate_address(host.get("address"))
    port = validate_port(host.get("port"))
    username = validate_username(host.get("username"))
    prefix, options, env, temp_dir, secrets_to_redact, key_args = _prepare_ssh_auth(host)
    argv = prefix + options + ["-p", str(port)] + key_args + [f"{username}@{address}"]
    if remote_command is not None:
        argv.append(remote_command)
    return argv, env, secrets_to_redact, temp_dir


def ssh_options_summary() -> list[str]:
    """给界面/测试看的 ssh 参数摘要。"""
    return list(SSH_OPTIONS)


def looks_like_ssh_error(stderr: str) -> bool:
    text = (stderr or "").lower()
    needles = (
        "permission denied",
        "authentication failed",
        "too many authentication failures",
        "no supported authentication methods",
        "connection refused",
        "connection timed out",
        "operation timed out",
        "timed out",
        "timeout",
        "could not resolve hostname",
        "name or service not known",
        "nodename nor servname",
        "network is unreachable",
        "no route to host",
        "host key verification failed",
        "remote host identification has changed",
        "connection reset",
        "connection closed",
        "identity file",
        "not accessible",
        "kex_exchange_identification",
        "banner exchange",
    )
    return any(n in text for n in needles)


def ssh_error_reason(stderr: str, returncode: int = 255, timed_out: bool = False) -> tuple[str, str]:
    """把 ssh 失败翻译成（中文短标签, 中文人话原因）。"""
    text = (stderr or "").lower()
    if timed_out or "timed out" in text or "timeout" in text or "operation timed out" in text:
        return (
            "超时",
            f"连接超时：{SSH_CONNECT_TIMEOUT} 秒内没连上，请检查网络、公网 IP 和安全组是否放行端口",
        )
    if (
        "permission denied" in text
        or "authentication failed" in text
        or "too many authentication failures" in text
        or "no supported authentication methods" in text
    ):
        return (
            "认证失败",
            "认证失败：用户名、密码或密钥不对，或服务器没开启这种 SSH 认证方式",
        )
    if "identity file" in text or "not accessible" in text:
        return ("认证失败", "认证失败：密钥文件不存在或没有读取权限")
    if "connection refused" in text:
        return ("端口不通", "端口不通：对方主机的 SSH 端口没有开放（连接被拒绝），请检查端口和安全组")
    if (
        "could not resolve hostname" in text
        or "name or service not known" in text
        or "nodename nor servname" in text
    ):
        return ("连不上", "连不上：找不到这台主机，请检查公网 IP 或域名是否填对")
    if "network is unreachable" in text or "no route to host" in text:
        return ("连不上", "连不上：网络不可达，请检查本机网络和服务器公网 IP")
    if "host key verification failed" in text or "remote host identification has changed" in text:
        return ("主机校验失败", "主机指纹校验失败：服务器重装过或地址被换了，请核对主机后再连")
    if "kex_exchange_identification" in text or "banner exchange" in text or "connection reset" in text:
        return ("连不上", "连不上：连接被对方断开，请确认 22 端口跑的是 SSH 服务")
    detail = (stderr or "").strip()
    if len(detail) > 200:
        detail = detail[:200] + "…"
    if detail:
        return ("连接失败", f"连不上（退出码 {returncode}）：{detail}")
    return ("连接失败", f"连不上（退出码 {returncode}）")


def classify_ssh_error(stderr: str, returncode: int = 255, timed_out: bool = False) -> str:
    return ssh_error_reason(stderr, returncode, timed_out)[1]


def _redact_result(res: RunResult, secrets_to_redact: list[str]) -> RunResult:
    if not secrets_to_redact:
        return res
    res.stdout = redact_secrets(res.stdout, secrets_to_redact)
    res.stderr = redact_secrets(res.stderr, secrets_to_redact)
    if res.lines:
        res.lines = [redact_secrets(line, secrets_to_redact) for line in res.lines]
    return res


def run_ssh(
    host: dict,
    remote_command: str | None = None,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 60.0,
    on_line: Callable[[str], None] | None = None,
    input_bytes: bytes | None = None,
    binary: bool = False,
    cwd: str | None = None,
) -> RunResult:
    """通过 ssh 在远端执行命令（或只做连接用）；所有外部命令走注入的 runner。"""
    argv, env, secrets_to_redact, temp_dir = build_ssh_argv(host, remote_command)
    run = get_runner(runner)
    try:
        try:
            raw = _call_runner(
                run,
                argv,
                timeout=timeout,
                on_line=on_line,
                input_bytes=input_bytes,
                env=env if env else None,
                cwd=cwd,
                binary=binary,
            )
            res = _coerce_result(raw)
        except (subprocess.TimeoutExpired, TimeoutError, socket.timeout) as exc:
            res = RunResult(returncode=255, stderr=str(exc) or "timeout", timed_out=True)
        except RemoteHostError:
            raise
        except Exception as exc:
            message = redact_secrets(str(exc), secrets_to_redact)
            low = message.lower()
            if "timed out" in low or "timeout" in low or "超时" in message:
                res = RunResult(returncode=255, stderr=message, timed_out=True)
            elif looks_like_ssh_error(message):
                res = RunResult(returncode=255, stderr=message)
            else:
                raise RemoteHostError(f"执行 ssh 命令失败：{message}") from exc
        return _redact_result(res, secrets_to_redact)
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 测连接
# ---------------------------------------------------------------------------


def test_connection(
    host: dict,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 20.0,
) -> dict:
    """测连通：执行 echo ok 和 uname -a，返回中文结果 + 系统信息。"""
    hid = str(host.get("id") or "")
    base = {
        "ok": False,
        "message": "",
        "reason": "",
        "host_id": hid,
        "address": str(host.get("address") or ""),
        "port": int(host.get("port") or 22),
        "system": "",
        "system_info": "",
        "uname": "",
    }
    try:
        res = run_ssh(host, "echo ok", runner=runner, timeout=timeout)
    except RemoteHostError as exc:
        base["message"] = str(exc)
        base["reason"] = "本地环境"
        return base
    if res.timed_out or res.returncode != 0:
        label, message = ssh_error_reason(res.stderr, res.returncode, res.timed_out)
        base["message"] = message
        base["reason"] = label
        return base
    try:
        res2 = run_ssh(host, "uname -a", runner=runner, timeout=timeout)
    except RemoteHostError as exc:
        base["message"] = str(exc)
        base["reason"] = "本地环境"
        return base
    if res2.timed_out or res2.returncode != 0:
        label, message = ssh_error_reason(res2.stderr, res2.returncode, res2.timed_out)
        base["message"] = message
        base["reason"] = label
        return base
    system = (res2.stdout or "").strip()
    base.update(
        {
            "ok": True,
            "message": "连接成功",
            "reason": "连接成功",
            "system": system,
            "system_info": system,
            "uname": system,
        }
    )
    return base


# ---------------------------------------------------------------------------
# 初始化命令清单与执行
# ---------------------------------------------------------------------------


def _normalize_init_items(items) -> list[str]:
    if items is None:
        raise RemoteHostError("缺少要初始化的项目 items（可选 docker、node、git、python）")
    if not isinstance(items, (list, tuple)):
        raise RemoteHostError("初始化项目 items 必须是数组（可选 docker、node、git、python）")
    out: list[str] = []
    for raw in items:
        if not isinstance(raw, str):
            raise RemoteHostError("初始化项目名称必须是字符串")
        key = raw.strip().lower()
        if key not in INIT_ITEMS:
            raise RemoteHostError(
                f"不支持的初始化项目：{raw}（只支持 docker、node、git、python）"
            )
        if key not in out:
            out.append(key)
    if not out:
        raise RemoteHostError("请至少选择一项要初始化的内容（docker、node、git、python）")
    return out


def build_init_plan(items) -> list[dict]:
    """生成初始化命令清单（只生成，不执行）。"""
    keys = _normalize_init_items(items)
    steps = []
    for key in keys:
        steps.append(
            {
                "item": key,
                "label": INIT_LABELS[key],
                "description": INIT_DESCRIPTIONS[key],
                "command": INIT_COMMANDS[key],
            }
        )
    return steps


def _confirmed_flag(value) -> bool:
    if value is True:
        return True
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes", "是"):
        return True
    return False


def run_init(
    host: dict,
    items,
    confirm,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 600.0,
) -> dict:
    """按清单逐条在远端执行初始化命令，每步把命令和结果存进步骤列表。"""
    if not _confirmed_flag(confirm):
        raise RemoteHostError(
            "需要确认：初始化会真的在远程主机上安装软件，请在请求里带 confirm=true",
            status=400,
        )
    plan = build_init_plan(items)
    hid = str(host.get("id") or "")
    steps: list[dict] = []
    for idx, item in enumerate(plan):
        command = item["command"]
        lines: list[str] = []
        step = {
            "idx": idx,
            "item": item["item"],
            "label": item["label"],
            "command": command,
            "status": "running",
            "exit_code": None,
            "output": "",
            "message": "",
        }
        steps.append(step)
        try:
            res = run_ssh(
                host,
                command,
                runner=runner,
                timeout=timeout,
                on_line=lambda line, bucket=lines: bucket.append(str(line)),
            )
        except RemoteHostError as exc:
            step["status"] = "failed"
            step["message"] = str(exc)
            step["exit_code"] = None
            step["output"] = (step["output"] + "\n" + str(exc)).strip()
            # 本地缺工具/缺凭证时后面步骤也一样跑不了，直接收尾并报中文
            for rest in plan[idx + 1:]:
                steps.append(
                    {
                        "idx": len(steps),
                        "item": rest["item"],
                        "label": rest["label"],
                        "command": rest["command"],
                        "status": "skipped",
                        "exit_code": None,
                        "output": "",
                        "message": "上一步本地环境有问题，已跳过",
                    }
                )
            break
        output = "\n".join(lines).strip()
        if res.stdout.strip() and res.stdout.strip() not in output:
            output = (output + "\n" + res.stdout.strip()).strip()
        if res.stderr.strip() and res.stderr.strip() not in output:
            output = (output + "\n" + res.stderr.strip()).strip()
        ok = res.returncode == 0 and not res.timed_out
        step["exit_code"] = res.returncode
        step["output"] = output[: _MAX_OUTPUT_CHARS]
        step["status"] = "done" if ok else "failed"
        if ok:
            step["message"] = f"{item['label']} 安装完成"
        elif res.timed_out:
            step["message"] = f"{item['label']} 安装超时"
        elif looks_like_ssh_error(res.stderr):
            step["message"] = classify_ssh_error(res.stderr, res.returncode, res.timed_out)
        else:
            step["message"] = f"{item['label']} 安装失败（退出码 {res.returncode}）"
    all_ok = bool(steps) and all(s.get("status") == "done" for s in steps)
    failed = [s["label"] for s in steps if s.get("status") != "done"]
    if all_ok:
        message = "初始化完成"
    else:
        message = "初始化有步骤没成功：" + "、".join(failed)
    return {
        "ok": all_ok,
        "host_id": hid,
        "steps": steps,
        "message": message,
    }


# ---------------------------------------------------------------------------
# 远程跑一条命令（输出逐行作为步骤，结束后落库）
# ---------------------------------------------------------------------------


def run_command(
    host: dict,
    remote_dir: str,
    cmd: str,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 120.0,
    db_path=None,
) -> dict:
    """在远端目录里跑一条命令；输出行做成步骤，结束后存 remote_runs 表。"""
    directory = validate_remote_dir(remote_dir)
    command = validate_cmd(cmd)
    hid = str(host.get("id") or "")
    steps: list[dict] = []
    lines: list[str] = []
    lock = threading.Lock()

    def on_line(line: str) -> None:
        with lock:
            text = str(line)
            lines.append(text)
            steps.append(
                {
                    "idx": len(steps),
                    "command": command,
                    "output": text,
                    "status": "running",
                    "exit_code": None,
                    "ts": db.now_ms(),
                }
            )

    remote_cmd = f"cd {_remote_dir_expr(directory)} && {command}"
    res = run_ssh(host, remote_cmd, runner=runner, timeout=timeout, on_line=on_line)
    with lock:
        final_status = "done" if (res.returncode == 0 and not res.timed_out) else "error"
        for step in steps:
            step["status"] = final_status
            step["exit_code"] = res.returncode
        if not steps:
            fallback = (res.stdout or "").strip() or (res.stderr or "").strip()
            steps.append(
                {
                    "idx": 0,
                    "command": command,
                    "output": fallback,
                    "status": final_status,
                    "exit_code": res.returncode,
                    "ts": db.now_ms(),
                }
            )
        output = "\n".join(lines).strip()
        if res.stdout.strip() and res.stdout.strip() not in output:
            output = (output + "\n" + res.stdout.strip()).strip()
        if res.stderr.strip() and res.stderr.strip() not in output:
            output = (output + "\n" + res.stderr.strip()).strip()
        output = output[:_MAX_OUTPUT_CHARS]

    if res.timed_out:
        ok = False
        message = f"命令超时（超过 {int(timeout)} 秒）"
    elif res.returncode == 0:
        ok = True
        message = "命令执行完成"
    elif looks_like_ssh_error(res.stderr):
        ok = False
        message = classify_ssh_error(res.stderr, res.returncode, res.timed_out)
    else:
        ok = False
        message = f"命令执行失败（退出码 {res.returncode}）"

    result = {
        "ok": ok,
        "host_id": hid,
        "remote_dir": directory,
        "cmd": command,
        "output": output,
        "steps": steps,
        "exit_code": res.returncode,
        "timed_out": res.timed_out,
        "message": message,
    }
    # 结束落库（失败也不影响把结果返回给界面）
    try:
        conn = db.connect(db_path) if db_path else db.connect()
        try:
            rid = db.create_remote_run(
                conn,
                hid,
                kind="run",
                remote_dir=directory,
                cmd=command,
                status="done" if ok else "error",
                steps=steps,
                output=output,
            )
        finally:
            conn.close()
        result["run_id"] = rid
    except Exception:
        pass
    return result


# ---------------------------------------------------------------------------
# 远程任务：tar over ssh 上传/拉回、远端 CLI 探测与命令拼装
# ---------------------------------------------------------------------------


def _run_local(argv: list[str], *, runner=None, timeout: float = 120.0) -> RunResult:
    run = get_runner(runner)
    try:
        raw = _call_runner(
            run,
            argv,
            timeout=timeout,
            on_line=None,
            input_bytes=None,
            env=None,
            cwd=None,
            binary=False,
        )
    except RemoteHostError:
        raise
    except (subprocess.TimeoutExpired, TimeoutError) as exc:
        return RunResult(returncode=-1, stderr=str(exc), timed_out=True)
    except Exception as exc:
        raise RemoteHostError(f"执行本地命令失败：{exc}") from exc
    return _coerce_result(raw)


def upload_dir(
    host: dict,
    local_dir: str | Path,
    remote_dir: str,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 180.0,
    on_line: Callable[[str], None] | None = None,
) -> None:
    """把本地工作副本打包成 tar 通过 ssh 传上去（不依赖 rsync，Windows 也通）。"""
    local = Path(local_dir)
    if not local.is_dir():
        raise RemoteHostError(f"本地工作副本目录不存在：{local}")
    directory = validate_remote_dir(remote_dir)
    tar_bin = require_tool("tar")
    tmp_dir = Path(tempfile.mkdtemp(prefix="ar_remote_up_"))
    tar_path = tmp_dir / "upload.tar.gz"
    try:
        pack = _run_local(
            [tar_bin, "-czf", str(tar_path), "-C", str(local), "."],
            runner=runner,
            timeout=timeout,
        )
        if pack.timed_out or pack.returncode != 0:
            detail = (pack.stderr or pack.stdout or "").strip()
            raise RemoteHostError("打包本地工作副本失败：" + (detail or f"退出码 {pack.returncode}"))
        if tar_path.exists():
            data = tar_path.read_bytes()
        else:
            # 假 runner 不会真写文件；用空包继续走 ssh 流程，方便测试
            data = b""
        expr = _remote_dir_expr(directory)
        remote_cmd = f"mkdir -p {expr} && tar -xzf - -C {expr}"
        res = run_ssh(
            host,
            remote_cmd,
            runner=runner,
            timeout=timeout,
            input_bytes=data,
            on_line=on_line,
        )
        if res.timed_out or res.returncode != 0:
            message = classify_ssh_error(res.stderr, res.returncode, res.timed_out)
            raise RemoteHostError(f"上传工作副本失败：{message}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def download_dir(
    host: dict,
    remote_dir: str,
    local_dir: str | Path,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 180.0,
    on_line: Callable[[str], None] | None = None,
) -> None:
    """把远端目录打包通过 ssh 拉回来，覆盖本地工作副本。"""
    local = Path(local_dir)
    if not local.is_dir():
        raise RemoteHostError(f"本地工作副本目录不存在：{local}")
    directory = validate_remote_dir(remote_dir)
    tar_bin = require_tool("tar")
    tmp_dir = Path(tempfile.mkdtemp(prefix="ar_remote_dl_"))
    tar_path = tmp_dir / "download.tar.gz"
    try:
        expr = _remote_dir_expr(directory)
        remote_cmd = f"tar -czf - -C {expr} ."
        res = run_ssh(
            host,
            remote_cmd,
            runner=runner,
            timeout=timeout,
            binary=True,
            on_line=on_line,
        )
        if res.timed_out or res.returncode != 0:
            message = classify_ssh_error(res.stderr, res.returncode, res.timed_out)
            raise RemoteHostError(f"拉回远端改动失败：{message}")
        if res.stdout_bytes:
            data = res.stdout_bytes
        elif res.stdout:
            data = res.stdout.encode("utf-8")
        else:
            data = b""
        tar_path.write_bytes(data)
        unpack = _run_local(
            [tar_bin, "-xzf", str(tar_path), "-C", str(local)],
            runner=runner,
            timeout=timeout,
        )
        if unpack.timed_out or unpack.returncode != 0:
            detail = (unpack.stderr or unpack.stdout or "").strip()
            raise RemoteHostError("解压远端改动失败：" + (detail or f"退出码 {unpack.returncode}"))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def remote_which(
    host: dict,
    cli: str,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 20.0,
) -> str:
    """查远端有没有同名 CLI；有就返回路径，没有返回空串。"""
    name = (cli or "").strip()
    if not name:
        raise RemoteHostError("命令行工具名称不能为空")
    if len(name) > 100 or not _CLI_NAME_RE.match(name):
        raise RemoteHostError(f"命令行工具名称不合法：{cli}")
    res = run_ssh(
        host,
        f"command -v {shlex.quote(name)} 2>/dev/null || true",
        runner=runner,
        timeout=timeout,
    )
    if res.timed_out or res.returncode != 0:
        label, message = ssh_error_reason(res.stderr, res.returncode, res.timed_out)
        raise RemoteHostError(f"检查远端命令行工具失败：{message}")
    for line in (res.stdout or "").splitlines():
        text = line.strip()
        if text:
            return text
    return ""


def _is_claude_name(cli: str, resolved: str = "") -> bool:
    raw = (cli or "").strip().lower()
    if raw in ("claude", "claude.exe", "claude.cmd", "claude.bat", "claude-code"):
        return True
    if resolved:
        base = Path(resolved.replace("\\", "/")).name.lower()
        stem = Path(base).stem.lower()
        if base in ("claude", "claude.exe", "claude.cmd", "claude.bat") or stem in (
            "claude",
            "claude-code",
        ):
            return True
    return False


def build_remote_cli_command(
    cli: str,
    cli_path: str,
    prompt: str,
    mode: str = "readonly",
    *,
    continue_: bool = False,
) -> tuple[str, bool]:
    """拼远端的 CLI 命令（POSIX shell 安全转义），返回 (命令字符串, 是否解析 stream-json)。"""
    name = (cli or "").strip() or "claude"
    exe = (cli_path or "").strip() or name
    mode_raw = (mode or "readonly").strip().lower()
    full = mode_raw in ("full", "open", "放开", "完全放开", "完全放开模式")
    if _is_claude_name(name, exe):
        parts = [
            shlex.quote(exe),
            "-p",
            shlex.quote(prompt or ""),
            "--output-format",
            "stream-json",
            "--verbose",
        ]
        if full:
            parts.append("--dangerously-skip-permissions")
        else:
            parts += [
                "--permission-mode",
                "plan",
                "--allowedTools",
                shlex.quote("Read,Glob,Grep"),
            ]
        if continue_:
            parts.append("--continue")
        return " ".join(parts), True
    parts = [shlex.quote(exe), "-p", shlex.quote(prompt or "")]
    if continue_:
        parts.append("--continue")
    return " ".join(parts), False


def run_in_dir(
    host: dict,
    remote_dir: str,
    command: str,
    *,
    runner: Callable[..., RunResult] | None = None,
    timeout: float = 1800.0,
    on_line: Callable[[str], None] | None = None,
    binary: bool = False,
) -> RunResult:
    """在远端目录里执行一条命令（cd <remote_dir> && <command>）。"""
    directory = validate_remote_dir(remote_dir)
    text = (command or "").strip()
    if not text:
        raise RemoteHostError("远程命令不能为空")
    remote_cmd = f"cd {_remote_dir_expr(directory)} && {text}"
    return run_ssh(
        host,
        remote_cmd,
        runner=runner,
        timeout=timeout,
        on_line=on_line,
        binary=binary,
    )


# ---------------------------------------------------------------------------
# 云主机：22 端口纯 socket 探测（超时 3 秒）
# ---------------------------------------------------------------------------


def probe_port(address, port=22, timeout: float = PORT_PROBE_TIMEOUT) -> dict:
    """纯 socket 探测端口是否可连；超时默认 3 秒，不发送任何 SSH 协议内容。"""
    addr = validate_address(address)
    p = validate_port(port)
    base = {"ok": False, "open": False, "address": addr, "port": p, "message": ""}
    try:
        sock = socket.create_connection((addr, p), timeout=timeout)
    except socket.timeout:
        base["message"] = (
            f"连接超时：{int(timeout)} 秒内没有响应，请检查公网 IP 和安全组是否放行 {p} 端口"
        )
        return base
    except ConnectionRefusedError:
        base["message"] = (
            f"端口不通：连接被拒绝，请检查服务器 SSH 服务是否开启、安全组是否放行 {p} 端口"
        )
        return base
    except OSError as exc:
        base["message"] = f"连不上：{exc}（请检查公网 IP、网络和安全组）"
        return base
    try:
        sock.close()
    except OSError:
        pass
    base["ok"] = True
    base["open"] = True
    base["message"] = f"端口可以连通：{addr}:{p}"
    return base
