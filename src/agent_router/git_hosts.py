"""T11 Git 集成：GitHub / Gitee / GitLab 统一接口、令牌单独存放、issue 任务与 PR/CI。

约定：
- 三家平台统一走 GitHost 接口：list_issues / get_issue / create_branch / create_pr /
  get_ci_status / test_connection。
- 所有 HTTP 请求都经过可注入的 transport 函数（测试注入假的，绝不联网）；
  默认实现只用标准库 urllib，超时 10 秒。
- 访问令牌不进 config.json、不进日志/接口返回/报错原文，单独存数据目录下的
  git_tokens.json（POSIX 权限收成 0600）；报错打码只露最后 4 位。
- CI 状态统一返回 {state, state_label, failed_jobs:[{name, tail}], summary, supported}。
- 只用标准库，中文提示。
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from . import __version__
from . import config as cfgmod
from . import coordinator, db, executor, logs, review

# 支持的平台及默认接口地址
PLATFORMS = ("github", "gitee", "gitlab")
PLATFORM_LABELS = {"github": "GitHub", "gitee": "Gitee", "gitlab": "GitLab"}
DEFAULT_BASE_URLS = {
    "github": "https://api.github.com",
    "gitee": "https://gitee.com/api/v5",
    "gitlab": "https://gitlab.com/api/v4",
}
DEFAULT_BRANCHES = {"github": "main", "gitee": "master", "gitlab": "main"}

# 令牌单独存放的机密文件（放在数据目录下）
GIT_TOKENS_FILE_NAME = "git_tokens.json"
TOKEN_FILE_MODE = 0o600

DEFAULT_TIMEOUT = 10.0
MAX_ISSUES = 50
MAX_ERROR_DETAIL = 200
CI_TAIL_LIMIT = 1500

# 统一的 CI 状态与中文名
CI_STATE_LABELS = {
    "success": "通过",
    "failure": "失败",
    "pending": "进行中",
    "running": "运行中",
    "none": "没有记录",
    "unsupported": "不支持",
    "unknown": "未知",
}

# GitHub check-run / workflow run 的失败结论
_GH_FAILED_CONCLUSIONS = {
    "failure",
    "timed_out",
    "cancelled",
    "action_required",
    "startup_failure",
    "stale",
}

logger = logging.getLogger(logs.LOGGER_NAME)


class GitHostError(Exception):
    """Git 集成相关错误，消息是给用户看的中文（绝不带明文令牌）。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# 令牌单独存放 + 打码
# ---------------------------------------------------------------------------


def git_tokens_path():
    """Git 访问令牌文件路径：数据目录下的 git_tokens.json。"""
    return cfgmod.app_dir() / GIT_TOKENS_FILE_NAME


def token_ref_for(remote_id: str) -> str:
    """远程仓库在机密文件里的令牌引用名（数据库只存这个引用）。"""
    return f"git:{remote_id}"


def mask_token(token: str) -> str:
    """只露最后 4 位，其余打码；太短的整串遮住。"""
    text = (token or "").strip()
    if not text:
        return "（未设置）"
    if len(text) <= 4:
        return "****"
    return "****" + text[-4:]


def redact_token(text: str, token: str) -> str:
    """把文本里可能出现的明文令牌替换成打码后的形式。"""
    raw = (token or "").strip()
    if not raw or not text:
        return str(text or "")
    return str(text).replace(raw, mask_token(raw))


def _load_stored_tokens() -> dict[str, str]:
    path = git_tokens_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GitHostError(f"Git 令牌文件读不了：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise GitHostError(f"Git 令牌文件格式不对（应该是 JSON 对象）：{path}")
    tokens = raw.get("tokens", raw)
    if not isinstance(tokens, dict):
        raise GitHostError(f"Git 令牌文件格式不对（tokens 应该是对象）：{path}")
    return {str(k): str(v) for k, v in tokens.items() if isinstance(v, str)}


def _save_stored_tokens(tokens: dict[str, str]) -> None:
    """原子写入令牌文件，并尽量收紧到只有当前用户能读写（0600）。"""
    path = git_tokens_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    payload = json.dumps(
        {"version": 1, "tokens": tokens},
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(tmp), flags, TOKEN_FILE_MODE)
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
        os.chmod(path, TOKEN_FILE_MODE)
    except OSError:
        pass


def load_git_tokens() -> dict[str, str]:
    """读全部 Git 令牌（内部用，不要返回给界面）。"""
    return _load_stored_tokens()


def save_git_token(token_ref: str, token: str) -> str:
    """保存某个远程仓库的访问令牌，返回打码后的显示文本。"""
    cleaned = (token or "").strip()
    if not cleaned:
        raise GitHostError("访问令牌不能为空，请重新输入")
    if len(cleaned) > 1000:
        raise GitHostError("访问令牌太长，请检查是否粘贴错了")
    ref = (token_ref or "").strip()
    if not ref:
        raise GitHostError("令牌引用不能为空")
    stored = _load_stored_tokens()
    stored[ref] = cleaned
    _save_stored_tokens(stored)
    masked = mask_token(cleaned)
    logger.info("已保存 Git 访问令牌 %s：%s", ref, masked)
    return masked


def get_git_token(token_ref: str) -> str:
    """按引用取令牌；没有就返回空串。"""
    ref = (token_ref or "").strip()
    if not ref:
        return ""
    try:
        return _load_stored_tokens().get(ref, "")
    except GitHostError:
        return ""


def delete_git_token(token_ref: str) -> bool:
    """删除某个引用对应的令牌；不存在也返回 False，不报错。"""
    ref = (token_ref or "").strip()
    if not ref:
        return False
    stored = _load_stored_tokens()
    if ref not in stored:
        return False
    stored.pop(ref, None)
    _save_stored_tokens(stored)
    return True


# ---------------------------------------------------------------------------
# HTTP transport（可注入假实现）
# ---------------------------------------------------------------------------


@dataclass
class HttpResponse:
    """transport 统一返回结构。"""

    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    def text(self) -> str:
        if isinstance(self.body, str):
            return self.body
        return (self.body or b"").decode("utf-8", "replace")


Transport = Callable[..., Any]


def _network_error_message(exc: BaseException) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
        return "连接超时，请检查网络或稍后再试"
    if isinstance(reason, ssl.SSLError):
        return "安全连接失败（SSL 证书或代理有问题）"
    if isinstance(reason, urllib.error.URLError):
        host = ""
        try:
            host = urllib.parse.urlsplit(str(getattr(reason, "filename", "") or "")).netloc
        except ValueError:
            host = ""
        return f"网络不通：连不上 {host}，请检查网络、代理或地址" if host else (
            "网络不通：连不上目标服务器，请检查网络、代理或地址"
        )
    return f"网络请求失败（{type(exc).__name__}）"


def default_transport(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> HttpResponse:
    """默认网络实现：标准库 urllib；HTTP 错误也按状态码返回，网络错误抛中文异常。"""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2_000_000)
            status = getattr(resp, "status", None) or resp.getcode() or 200
            resp_headers = {}
            try:
                resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
            except Exception:
                resp_headers = {}
            return HttpResponse(int(status), body, resp_headers)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(1_000_000)
        except Exception:
            body = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        resp_headers = {}
        try:
            resp_headers = {str(k): str(v) for k, v in (exc.headers or {}).items()}
        except Exception:
            resp_headers = {}
        return HttpResponse(int(exc.code), body, resp_headers)
    except (urllib.error.URLError, TimeoutError, socket.timeout, ssl.SSLError, OSError) as exc:
        raise GitHostError(_network_error_message(exc)) from exc
    except ValueError as exc:
        raise GitHostError("接口地址格式不对，请检查 base_url") from exc


def _normalize_response(raw: Any) -> HttpResponse:
    """兼容假 transport 返回 HttpResponse / (status, body) / dict / str。"""
    if isinstance(raw, HttpResponse):
        return raw
    if isinstance(raw, tuple) and len(raw) >= 2:
        status = int(raw[0])
        body = raw[1]
        headers = raw[2] if len(raw) >= 3 and isinstance(raw[2], dict) else {}
        if isinstance(body, str):
            body = body.encode("utf-8")
        return HttpResponse(status, body or b"", dict(headers))
    if isinstance(raw, dict):
        status = int(raw.get("status", 200))
        body = raw.get("body", raw.get("data", b""))
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        return HttpResponse(status, body or b"", {})
    if isinstance(raw, str):
        return HttpResponse(200, raw.encode("utf-8"), {})
    status = getattr(raw, "status", None)
    if status is None:
        status = getattr(raw, "status_code", 200)
    body = getattr(raw, "body", getattr(raw, "data", b""))
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False).encode("utf-8")
    elif isinstance(body, str):
        body = body.encode("utf-8")
    headers = getattr(raw, "headers", {}) or {}
    return HttpResponse(int(status), body or b"", dict(headers) if isinstance(headers, dict) else {})


def _tail_text(text: Any, limit: int = CI_TAIL_LIMIT) -> str:
    raw = str(text or "").strip()
    if not raw:
        return "（没有返回日志内容）"
    if len(raw) > limit:
        return raw[-limit:]
    return raw


def _ci_result(
    state: str,
    failed_jobs: list[dict] | None = None,
    summary: str = "",
    *,
    supported: bool = True,
) -> dict:
    return {
        "state": state,
        "state_label": CI_STATE_LABELS.get(state, state),
        "failed_jobs": failed_jobs or [],
        "summary": summary or CI_STATE_LABELS.get(state, state),
        "supported": supported,
    }


# ---------------------------------------------------------------------------
# 三家平台统一基类
# ---------------------------------------------------------------------------


class GitHost:
    """三家平台共用的接口与请求/解析逻辑；子类只需实现平台差异。"""

    platform = ""
    platform_label = ""
    remote_label = "api"

    def __init__(
        self,
        *,
        base_url: str = "",
        owner: str,
        repo: str,
        token: str = "",
        transport: Transport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        default_branch: str = "",
    ) -> None:
        self.owner = (owner or "").strip()
        self.repo = (repo or "").strip()
        self.token = (token or "").strip()
        self.base_url = (base_url or DEFAULT_BASE_URLS.get(self.platform, "")).strip().rstrip("/")
        if not self.base_url:
            raise GitHostError("远程仓库地址不能为空")
        parsed = urllib.parse.urlsplit(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise GitHostError("仓库地址要以 http:// 或 https:// 开头并包含主机名")
        if not self.owner or not self.repo:
            raise GitHostError("仓库 owner 和 repo 都不能为空")
        self.transport: Transport = transport or default_transport
        try:
            self.timeout = max(0.1, float(timeout))
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        self.default_branch = (
            (default_branch or "").strip()
            or DEFAULT_BRANCHES.get(self.platform, "main")
        )

    # ---- 请求 ----

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _require_token(self) -> None:
        if not self.token:
            raise GitHostError(
                f"{self.platform_label} 远程仓库还没有配置访问令牌，请先在 Git 页签填写令牌"
            )

    def _redact(self, text: str) -> str:
        return redact_token(text, self.token)

    def _url(self, path: str, query: dict | None = None) -> str:
        url = self.base_url + path
        if query:
            pairs = []
            for key, value in query.items():
                if value is None:
                    continue
                pairs.append((str(key), str(value)))
            if pairs:
                url += "?" + urllib.parse.urlencode(pairs)
        return url

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: dict | None = None,
        json_body: dict | None = None,
    ) -> HttpResponse:
        url = self._url(path, query)
        headers = self._headers()
        data: bytes | None = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            raw = self.transport(
                method,
                url,
                headers=headers,
                data=data,
                timeout=self.timeout,
            )
        except GitHostError as exc:
            raise GitHostError(self._redact(str(exc)), exc.status) from exc
        except Exception as exc:
            message = _network_error_message(exc)
            raise GitHostError(self._redact(f"{self.platform_label} 请求失败：{message}")) from exc
        return _normalize_response(raw)

    def _detail_from_body(self, body: bytes | str) -> str:
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body or "")
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            data = None
        detail = ""
        if isinstance(data, dict):
            for key in ("message", "error", "error_description"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    detail = val.strip()
                    break
                if isinstance(val, dict):
                    inner = val.get("message") or val.get("detail")
                    if isinstance(inner, str) and inner.strip():
                        detail = inner.strip()
                        break
                if isinstance(val, list) and val:
                    detail = "；".join(str(x) for x in val[:3])
                    break
        elif not text:
            detail = ""
        else:
            detail = re.sub(r"\s+", " ", text).strip()
        detail = self._redact(detail)
        if len(detail) > MAX_ERROR_DETAIL:
            detail = detail[:MAX_ERROR_DETAIL] + "…"
        return detail

    def _http_error(self, status: int, resp: HttpResponse) -> GitHostError:
        detail = self._detail_from_body(resp.body)
        suffix = f"（{detail}）" if detail else ""
        label = self.platform_label
        if status == 401:
            token_part = f"（令牌 {mask_token(self.token)}）" if self.token else ""
            msg = f"{label} 访问令牌{token_part}不对或已过期（HTTP 401），请检查令牌是否填错或过期"
        elif status == 403:
            msg = f"{label} 没有权限访问该仓库或接口（HTTP 403）{suffix}"
        elif status == 404:
            msg = f"{label} 仓库或接口不存在（HTTP 404），请检查 owner/repo 和仓库地址{suffix}"
        elif status == 422:
            msg = f"{label} 请求被拒绝（HTTP 422）{suffix}"
        elif status == 429:
            msg = f"{label} 请求太频繁或触发限流（HTTP 429），请稍后再试"
        elif 500 <= status < 600:
            msg = f"{label} 服务器出错了（HTTP {status}），请稍后再试"
        else:
            msg = f"{label} 请求失败（HTTP {status}）{suffix}"
        return GitHostError(self._redact(msg), status=status)

    def _json(self, resp: HttpResponse) -> Any:
        if resp.status < 200 or resp.status >= 300:
            raise self._http_error(resp.status, resp)
        text = resp.text().strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except (TypeError, ValueError) as exc:
            raise GitHostError(f"{self.platform_label} 返回的不是合法 JSON") from exc

    def _get_json(self, path: str, query: dict | None = None) -> Any:
        return self._json(self._request("GET", path, query=query))

    # ---- 统一接口 ----

    def list_issues(self, state: str = "open", limit: int = MAX_ISSUES) -> list[dict]:
        self._require_token()
        state_norm = (state or "open").strip().lower()
        if state_norm not in ("open", "closed", "all"):
            raise GitHostError("issue 状态不对（只支持 open、closed 或 all）")
        try:
            limit_n = int(limit)
        except (TypeError, ValueError):
            limit_n = MAX_ISSUES
        limit_n = max(1, min(MAX_ISSUES, limit_n))
        out: list[dict] = []
        seen: set = set()
        page = 1
        while len(out) < limit_n and page <= 10:
            batch = self._fetch_issue_page(state_norm, page)
            if not isinstance(batch, list) or not batch:
                break
            added = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                if self._is_pull_request_item(item):
                    continue
                issue = self._normalize_issue(item)
                if not issue:
                    continue
                key = issue.get("number")
                if key in seen:
                    continue
                seen.add(key)
                out.append(issue)
                added += 1
                if len(out) >= limit_n:
                    break
            # 没有任何新条目就认为到头了（兼容忽略 page 参数的假接口）
            if added == 0:
                break
            page += 1
        return out[:limit_n]

    def get_issue(self, number: int) -> dict:
        self._require_token()
        data = self._get_json(self._issue_detail_path(number))
        if not isinstance(data, dict):
            raise GitHostError(f"{self.platform_label} 返回的 issue 格式不对")
        issue = self._normalize_issue(data) or {}
        issue["body"] = str(data.get("body") if data.get("body") is not None else (data.get("description") or ""))
        issue["state"] = str(data.get("state") or "")
        return issue

    def create_branch(self, branch: str, base: str = "") -> dict:
        raise NotImplementedError

    def create_pr(self, title: str, body: str, head: str, base: str = "") -> dict:
        raise NotImplementedError

    def get_ci_status(self, branch: str) -> dict:
        raise NotImplementedError

    def test_connection(self) -> dict:
        try:
            self._require_token()
            resp = self._request("GET", self._repo_check_path())
            if resp.status < 200 or resp.status >= 300:
                err = self._http_error(resp.status, resp)
                logger.warning(
                    "Git 远程仓库连接测试失败：%s %s/%s（HTTP %s）",
                    self.platform, self.owner, self.repo, resp.status,
                )
                return {"ok": False, "message": str(err)}
            logger.info(
                "Git 远程仓库连接测试成功：%s %s/%s", self.platform, self.owner, self.repo
            )
            return {
                "ok": True,
                "message": f"连接成功：{self.platform_label} 仓库 {self.owner}/{self.repo} 可访问（HTTP {resp.status}）",
            }
        except GitHostError as exc:
            logger.warning(
                "Git 远程仓库连接测试失败：%s %s/%s", self.platform, self.owner, self.repo
            )
            return {"ok": False, "message": str(exc)}

    # ---- 子类覆盖点 ----

    def _fetch_issue_page(self, state: str, page: int) -> list:
        raise NotImplementedError

    def _issue_detail_path(self, number: int) -> str:
        raise NotImplementedError

    def _repo_check_path(self) -> str:
        raise NotImplementedError

    def _is_pull_request_item(self, item: dict) -> bool:
        return False

    def _normalize_issue(self, item: dict) -> dict | None:
        raise NotImplementedError


def _labels_from(raw: Any) -> list[str]:
    out: list[str] = []
    if not isinstance(raw, list):
        return out
    for label in raw:
        if isinstance(label, dict):
            text = label.get("name") or label.get("title") or ""
        else:
            text = label
        text = str(text or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _author_from(raw: Any) -> str:
    if isinstance(raw, dict):
        for key in ("login", "username", "name", "email"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""
    return str(raw or "").strip()


def _number_from(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------


class GitHubHost(GitHost):
    platform = "github"
    platform_label = "GitHub"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"agent-router/{__version__}",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _repo_path(self) -> str:
        owner = urllib.parse.quote(self.owner, safe="")
        repo = urllib.parse.quote(self.repo, safe="")
        return f"/repos/{owner}/{repo}"

    def _repo_check_path(self) -> str:
        return self._repo_path()

    def _fetch_issue_page(self, state: str, page: int) -> list:
        data = self._get_json(
            self._repo_path() + "/issues",
            {"state": state, "per_page": MAX_ISSUES, "page": page},
        )
        return data if isinstance(data, list) else []

    def _issue_detail_path(self, number: int) -> str:
        return f"{self._repo_path()}/issues/{int(number)}"

    def _is_pull_request_item(self, item: dict) -> bool:
        return item.get("pull_request") is not None

    def _normalize_issue(self, item: dict) -> dict | None:
        number = _number_from(item.get("number"))
        if number is None:
            return None
        return {
            "number": number,
            "title": str(item.get("title") or "").strip(),
            "labels": _labels_from(item.get("labels")),
            "url": str(item.get("html_url") or item.get("url") or ""),
            "author": _author_from(item.get("user") or item.get("author")),
            "updated": str(item.get("updated_at") or item.get("updated") or ""),
        }

    def create_branch(self, branch: str, base: str = "") -> dict:
        self._require_token()
        name = (branch or "").strip()
        if not name:
            raise GitHostError("分支名不能为空")
        base_name = (base or self.default_branch or "main").strip()
        ref_path = f"{self._repo_path()}/git/ref/heads/{urllib.parse.quote(base_name, safe='/')}"
        ref_data = self._get_json(ref_path)
        if isinstance(ref_data, list) and ref_data:
            ref_data = ref_data[0]
        sha = ""
        if isinstance(ref_data, dict):
            obj = ref_data.get("object")
            if isinstance(obj, dict):
                sha = str(obj.get("sha") or "")
            if not sha:
                sha = str(ref_data.get("sha") or ref_data.get("commit") or "")
        if not sha:
            raise GitHostError(f"GitHub 拿不到分支 {base_name} 的最新提交，无法创建分支")
        resp = self._request(
            "POST",
            self._repo_path() + "/git/refs",
            json_body={"ref": f"refs/heads/{name}", "sha": sha},
        )
        data = self._json(resp)
        logger.info("GitHub 已创建分支 %s（基于 %s）", name, base_name)
        return {
            "name": name,
            "ref": f"refs/heads/{name}",
            "sha": sha,
            "platform": self.platform,
            "raw": data if isinstance(data, dict) else {},
        }

    def create_pr(self, title: str, body: str, head: str, base: str = "") -> dict:
        self._require_token()
        head_name = (head or "").strip()
        if not head_name:
            raise GitHostError("缺少 PR 源分支名")
        base_name = (base or self.default_branch or "main").strip()
        resp = self._request(
            "POST",
            self._repo_path() + "/pulls",
            json_body={
                "title": title,
                "body": body,
                "head": head_name,
                "base": base_name,
            },
        )
        data = self._json(resp)
        if not isinstance(data, dict):
            data = {}
        url = str(data.get("html_url") or data.get("url") or "")
        number = _number_from(data.get("number"))
        logger.info("GitHub 已创建 PR：%s", head_name)
        return {
            "url": url,
            "number": number,
            "title": str(data.get("title") or title),
            "head": head_name,
            "base": base_name,
            "platform": self.platform,
        }

    def _gh_commit_ref(self, branch: str) -> str:
        """尽量把分支解析成 commit SHA；解析失败就退回分支名直接查 check-runs。"""
        ref = urllib.parse.quote(branch, safe="/")
        try:
            data = self._get_json(f"{self._repo_path()}/git/ref/heads/{ref}")
            if isinstance(data, list) and data:
                data = data[0]
            if isinstance(data, dict):
                obj = data.get("object")
                if isinstance(obj, dict) and obj.get("sha"):
                    return str(obj["sha"])
                if data.get("sha"):
                    return str(data["sha"])
        except GitHostError as exc:
            if exc.status not in (403, 404, 422):
                raise
        return branch

    def _gh_parse_check_runs(self, runs: list[dict]) -> dict:
        failed_runs = [
            r for r in runs
            if str(r.get("conclusion") or "").lower() in _GH_FAILED_CONCLUSIONS
        ]
        if failed_runs:
            failed_jobs: list[dict] = []
            for run in failed_runs[:10]:
                output = run.get("output") if isinstance(run.get("output"), dict) else {}
                tail = (
                    output.get("text")
                    or output.get("summary")
                    or output.get("title")
                    or run.get("details_url")
                    or ""
                )
                failed_jobs.append(
                    {
                        "name": str(run.get("name") or "检查项"),
                        "tail": _tail_text(tail),
                    }
                )
            names = "、".join(job["name"] for job in failed_jobs[:3])
            return _ci_result(
                "failure",
                failed_jobs,
                f"CI 失败：{len(failed_jobs)} 个检查未通过（{names}）",
            )
        pending = [
            r for r in runs
            if str(r.get("status") or "").lower() != "completed"
        ]
        if pending:
            names = "、".join(str(r.get("name") or "检查项") for r in pending[:3])
            return _ci_result(
                "pending",
                [],
                f"CI 正在运行：{len(pending)} 个检查还没结束（{names}）",
            )
        return _ci_result("success", [], f"CI 全部通过（共 {len(runs)} 个检查）")

    def get_ci_status(self, branch: str) -> dict:
        self._require_token()
        branch_name = (branch or "").strip()
        if not branch_name:
            raise GitHostError("缺少分支名，无法查询 CI 状态")
        ref = self._gh_commit_ref(branch_name)
        # 优先 check-runs
        try:
            resp = self._request(
                "GET",
                f"{self._repo_path()}/commits/{urllib.parse.quote(ref, safe='')}/check-runs",
                query={"per_page": 50, "filter": "latest"},
            )
            if 200 <= resp.status < 300:
                data = self._json(resp)
                runs = data.get("check_runs") if isinstance(data, dict) else None
                if isinstance(runs, list) and runs:
                    return self._gh_parse_check_runs(runs)
            elif resp.status in (401, 429) or resp.status >= 500:
                raise self._http_error(resp.status, resp)
        except GitHostError as exc:
            if exc.status is None or exc.status in (401, 429) or (exc.status or 0) >= 500:
                raise

        # 没有 check-runs 或接口不可用：退到 Actions runs
        try:
            resp = self._request(
                "GET",
                self._repo_path() + "/actions/runs",
                query={"branch": branch_name, "per_page": 5},
            )
            if not (200 <= resp.status < 300):
                if resp.status in (403, 404):
                    return _ci_result("none", [], "这个分支还没有 CI 运行记录")
                raise self._http_error(resp.status, resp)
            data = self._json(resp)
        except GitHostError as exc:
            if exc.status is None or exc.status in (401, 429) or (exc.status or 0) >= 500:
                raise
            return _ci_result("none", [], "这个分支还没有 CI 运行记录")

        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        if not isinstance(runs, list) or not runs:
            return _ci_result("none", [], "这个分支还没有 CI 运行记录")
        run = runs[0] if isinstance(runs[0], dict) else {}
        conclusion = str(run.get("conclusion") or "").lower()
        status = str(run.get("status") or "").lower()
        run_name = str(run.get("name") or f"工作流运行 #{run.get('run_number') or run.get('id') or ''}")
        if conclusion in _GH_FAILED_CONCLUSIONS:
            failed_jobs: list[dict] = []
            run_id = run.get("id")
            if run_id is not None:
                try:
                    jobs_resp = self._request(
                        "GET",
                        f"{self._repo_path()}/actions/runs/{run_id}/jobs",
                        query={"filter": "failed", "per_page": 50},
                    )
                    if 200 <= jobs_resp.status < 300:
                        jobs_data = self._json(jobs_resp)
                        jobs = jobs_data.get("jobs") if isinstance(jobs_data, dict) else None
                        if isinstance(jobs, list):
                            for job in jobs:
                                if not isinstance(job, dict):
                                    continue
                                job_conclusion = str(job.get("conclusion") or "").lower()
                                if job_conclusion not in _GH_FAILED_CONCLUSIONS and str(job.get("status") or "").lower() != "failure":
                                    continue
                                steps = job.get("steps") if isinstance(job.get("steps"), list) else []
                                failed_steps = [
                                    str(s.get("name") or "")
                                    for s in steps
                                    if isinstance(s, dict)
                                    and str(s.get("conclusion") or "").lower() in _GH_FAILED_CONCLUSIONS
                                ]
                                tail = "；".join(x for x in failed_steps if x)
                                if not tail:
                                    tail = f"作业失败（{job_conclusion or 'failure'}）"
                                failed_jobs.append(
                                    {
                                        "name": str(job.get("name") or run_name),
                                        "tail": _tail_text(tail),
                                    }
                                )
                except GitHostError:
                    failed_jobs = []
            if not failed_jobs:
                failed_jobs = [
                    {
                        "name": run_name,
                        "tail": _tail_text(f"工作流运行失败（{conclusion or status}）"),
                    }
                ]
            names = "、".join(job["name"] for job in failed_jobs[:3])
            return _ci_result(
                "failure",
                failed_jobs,
                f"CI 失败：{len(failed_jobs)} 个作业失败（{names}）",
            )
        if status and status != "completed":
            state = "running" if status == "in_progress" else "pending"
            return _ci_result(state, [], f"CI 正在运行：{run_name}")
        return _ci_result("success", [], f"CI 通过：{run_name}")


# ---------------------------------------------------------------------------
# Gitee
# ---------------------------------------------------------------------------


class GiteeHost(GitHost):
    platform = "gitee"
    platform_label = "Gitee"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": f"agent-router/{__version__}",
        }
        if self.token:
            # 用 Bearer 头传令牌，避免出现在 URL / 日志里
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _repo_path(self) -> str:
        owner = urllib.parse.quote(self.owner, safe="")
        repo = urllib.parse.quote(self.repo, safe="")
        return f"/repos/{owner}/{repo}"

    def _repo_check_path(self) -> str:
        return self._repo_path()

    def _fetch_issue_page(self, state: str, page: int) -> list:
        data = self._get_json(
            self._repo_path() + "/issues",
            {"state": state, "per_page": MAX_ISSUES, "page": page},
        )
        return data if isinstance(data, list) else []

    def _issue_detail_path(self, number: int) -> str:
        return f"{self._repo_path()}/issues/{int(number)}"

    def _normalize_issue(self, item: dict) -> dict | None:
        number = _number_from(item.get("number") if item.get("number") is not None else item.get("id"))
        if number is None:
            return None
        return {
            "number": number,
            "title": str(item.get("title") or "").strip(),
            "labels": _labels_from(item.get("labels")),
            "url": str(item.get("html_url") or item.get("url") or ""),
            "author": _author_from(item.get("user") or item.get("author")),
            "updated": str(item.get("updated_at") or item.get("updated") or ""),
        }

    def create_branch(self, branch: str, base: str = "") -> dict:
        self._require_token()
        name = (branch or "").strip()
        if not name:
            raise GitHostError("分支名不能为空")
        base_name = (base or self.default_branch or "master").strip()
        resp = self._request(
            "POST",
            self._repo_path() + "/branches",
            json_body={"branch_name": name, "refs": base_name},
        )
        data = self._json(resp)
        logger.info("Gitee 已创建分支 %s（基于 %s）", name, base_name)
        return {
            "name": name,
            "ref": str((data or {}).get("ref") if isinstance(data, dict) else "") or name,
            "base": base_name,
            "platform": self.platform,
            "raw": data if isinstance(data, dict) else {},
        }

    def create_pr(self, title: str, body: str, head: str, base: str = "") -> dict:
        self._require_token()
        head_name = (head or "").strip()
        if not head_name:
            raise GitHostError("缺少 PR 源分支名")
        base_name = (base or self.default_branch or "master").strip()
        resp = self._request(
            "POST",
            self._repo_path() + "/pulls",
            json_body={
                "title": title,
                "body": body,
                "head": head_name,
                "base": base_name,
            },
        )
        data = self._json(resp)
        if not isinstance(data, dict):
            data = {}
        url = str(data.get("html_url") or data.get("url") or "")
        number = _number_from(data.get("number") if data.get("number") is not None else data.get("id"))
        logger.info("Gitee 已创建 PR：%s", head_name)
        return {
            "url": url,
            "number": number,
            "title": str(data.get("title") or title),
            "head": head_name,
            "base": base_name,
            "platform": self.platform,
        }

    def get_ci_status(self, branch: str) -> dict:
        # Gitee v5 没有稳定公开的 CI 状态接口：按需求返回中文说明，不报错也不发请求
        return _ci_result(
            "unsupported",
            [],
            "该平台不支持查 CI",
            supported=False,
        )


# ---------------------------------------------------------------------------
# GitLab
# ---------------------------------------------------------------------------


class GitLabHost(GitHost):
    platform = "gitlab"
    platform_label = "GitLab"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": f"agent-router/{__version__}",
        }
        if self.token:
            headers["PRIVATE-TOKEN"] = self.token
        return headers

    def _project(self) -> str:
        return urllib.parse.quote(f"{self.owner}/{self.repo}", safe="")

    def _project_path(self) -> str:
        return f"/projects/{self._project()}"

    def _repo_check_path(self) -> str:
        return self._project_path()

    def _fetch_issue_page(self, state: str, page: int) -> list:
        state_map = {"open": "opened", "closed": "closed", "all": "all"}
        data = self._get_json(
            self._project_path() + "/issues",
            {
                "state": state_map.get(state, "opened"),
                "per_page": MAX_ISSUES,
                "page": page,
            },
        )
        return data if isinstance(data, list) else []

    def _issue_detail_path(self, number: int) -> str:
        return f"{self._project_path()}/issues/{int(number)}"

    def _normalize_issue(self, item: dict) -> dict | None:
        number = _number_from(item.get("iid") if item.get("iid") is not None else item.get("number"))
        if number is None:
            return None
        author = item.get("author")
        if isinstance(author, dict):
            author_text = str(author.get("name") or author.get("username") or "").strip()
        else:
            author_text = _author_from(author)
        return {
            "number": number,
            "title": str(item.get("title") or "").strip(),
            "labels": _labels_from(item.get("labels")),
            "url": str(item.get("web_url") or item.get("url") or ""),
            "author": author_text,
            "updated": str(item.get("updated_at") or item.get("updated") or ""),
        }

    def create_branch(self, branch: str, base: str = "") -> dict:
        self._require_token()
        name = (branch or "").strip()
        if not name:
            raise GitHostError("分支名不能为空")
        base_name = (base or self.default_branch or "main").strip()
        resp = self._request(
            "POST",
            self._project_path() + "/repository/branches",
            json_body={"branch": name, "ref": base_name},
        )
        data = self._json(resp)
        logger.info("GitLab 已创建分支 %s（基于 %s）", name, base_name)
        return {
            "name": name,
            "ref": str((data or {}).get("name") if isinstance(data, dict) else "") or name,
            "base": base_name,
            "platform": self.platform,
            "raw": data if isinstance(data, dict) else {},
        }

    def create_pr(self, title: str, body: str, head: str, base: str = "") -> dict:
        self._require_token()
        head_name = (head or "").strip()
        if not head_name:
            raise GitHostError("缺少合并请求源分支名")
        base_name = (base or self.default_branch or "main").strip()
        resp = self._request(
            "POST",
            self._project_path() + "/merge_requests",
            json_body={
                "source_branch": head_name,
                "target_branch": base_name,
                "title": title,
                "description": body,
            },
        )
        data = self._json(resp)
        if not isinstance(data, dict):
            data = {}
        url = str(data.get("web_url") or data.get("url") or "")
        number = _number_from(data.get("iid") or data.get("number"))
        logger.info("GitLab 已创建合并请求：%s", head_name)
        return {
            "url": url,
            "number": number,
            "title": str(data.get("title") or title),
            "head": head_name,
            "base": base_name,
            "platform": self.platform,
        }

    def _gitlab_trace(self, job_id: Any) -> str:
        if job_id is None:
            return ""
        try:
            resp = self._request(
                "GET",
                f"{self._project_path()}/jobs/{urllib.parse.quote(str(job_id), safe='')}/trace",
            )
        except GitHostError as exc:
            if exc.status is None:
                raise
            return ""
        if not (200 <= resp.status < 300):
            return ""
        return resp.text()

    def get_ci_status(self, branch: str) -> dict:
        self._require_token()
        branch_name = (branch or "").strip()
        if not branch_name:
            raise GitHostError("缺少分支名，无法查询 CI 状态")
        try:
            data = self._get_json(
                self._project_path() + "/pipelines",
                {"ref": branch_name, "per_page": 5},
            )
        except GitHostError as exc:
            if exc.status == 404:
                return _ci_result("none", [], "这个分支还没有 CI 运行记录")
            raise
        pipelines = data if isinstance(data, list) else []
        if not pipelines:
            return _ci_result("none", [], "这个分支还没有 CI 运行记录")
        latest = pipelines[0]
        for item in pipelines:
            if not isinstance(item, dict):
                continue
            try:
                if int(item.get("id") or 0) > int(latest.get("id") or 0):
                    latest = item
            except (TypeError, ValueError):
                continue
        if not isinstance(latest, dict):
            return _ci_result("none", [], "这个分支还没有 CI 运行记录")
        pipeline_id = latest.get("id")
        status = str(latest.get("status") or "").lower()
        if status == "success":
            return _ci_result("success", [], f"CI 通过：流水线 #{pipeline_id}")
        if status in ("failed", "canceled"):
            failed_jobs: list[dict] = []
            try:
                jobs_data = self._get_json(
                    f"{self._project_path()}/pipelines/{pipeline_id}/jobs",
                    {"per_page": 100},
                )
            except GitHostError as exc:
                if exc.status is None:
                    raise
                jobs_data = []
            jobs = jobs_data if isinstance(jobs_data, list) else []
            for job in jobs:
                if not isinstance(job, dict):
                    continue
                if str(job.get("status") or "").lower() != "failed":
                    continue
                name = str(job.get("name") or f"作业 #{job.get('id') or ''}")
                tail = self._gitlab_trace(job.get("id"))
                if not tail.strip():
                    tail = str(job.get("failure_reason") or f"作业失败（{status}）")
                failed_jobs.append({"name": name, "tail": _tail_text(tail)})
                if len(failed_jobs) >= 10:
                    break
            if not failed_jobs:
                failed_jobs = [
                    {
                        "name": f"流水线 #{pipeline_id}",
                        "tail": _tail_text(f"流水线状态：{status}"),
                    }
                ]
            names = "、".join(job["name"] for job in failed_jobs[:3])
            return _ci_result(
                "failure",
                failed_jobs,
                f"CI 失败：{len(failed_jobs)} 个作业失败（{names}）",
            )
        if status in ("running",):
            return _ci_result("running", [], f"CI 正在运行：流水线 #{pipeline_id}")
        if status in ("pending", "created", "waiting_for_resource", "preparing", "scheduled", "manual"):
            return _ci_result("pending", [], f"CI 排队中：流水线 #{pipeline_id}")
        return _ci_result("unknown", [], f"CI 状态未知：{status or '未知'}（流水线 #{pipeline_id}）")


# ---------------------------------------------------------------------------
# 工厂与默认配置
# ---------------------------------------------------------------------------


def normalize_platform(value: Any) -> str:
    """把平台名整理成 github / gitee / gitlab，不认识就抛中文错误。"""
    key = str(value or "").strip().lower()
    aliases = {
        "github": "github",
        "gh": "github",
        "gitee": "gitee",
        "码云": "gitee",
        "gitlab": "gitlab",
        "gl": "gitlab",
    }
    if key not in aliases:
        raise GitHostError("平台不支持：只支持 github、gitee 或 gitlab")
    return aliases[key]


def default_base_url(platform: str, cfg: dict | None = None) -> str:
    """返回某平台的默认接口地址（优先读配置里的 git.base_urls）。"""
    p = normalize_platform(platform)
    if cfg is None:
        try:
            cfg = cfgmod.load_config()
        except Exception:
            cfg = {}
    configured = ((cfg.get("git") or {}).get("base_urls") or {}).get(p)
    if isinstance(configured, str) and configured.strip():
        return configured.strip().rstrip("/")
    return DEFAULT_BASE_URLS[p]


def default_branch_for(platform: str) -> str:
    return DEFAULT_BRANCHES.get(normalize_platform(platform), "main")


_HOST_CLASSES = {
    "github": GitHubHost,
    "gitee": GiteeHost,
    "gitlab": GitLabHost,
}


def create_host(
    platform: str,
    *,
    base_url: str = "",
    owner: str,
    repo: str,
    token: str = "",
    transport: Transport | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    default_branch: str = "",
) -> GitHost:
    """按平台造一个统一接口的 GitHost。"""
    p = normalize_platform(platform)
    cls = _HOST_CLASSES[p]
    return cls(
        base_url=base_url or default_base_url(p),
        owner=owner,
        repo=repo,
        token=token,
        transport=transport,
        timeout=timeout,
        default_branch=default_branch or DEFAULT_BRANCHES[p],
    )


def host_for_remote(
    remote: dict,
    *,
    transport: Transport | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    cfg: dict | None = None,
) -> GitHost:
    """从数据库里的 git_remotes 记录造 GitHost（令牌从机密文件按 token_ref 取）。"""
    remote_id = str(remote.get("id") or "")
    ref = str(remote.get("token_ref") or "").strip() or token_ref_for(remote_id)
    token = get_git_token(ref)
    platform = str(remote.get("platform") or "")
    base_url = str(remote.get("base_url") or "").strip() or default_base_url(platform, cfg)
    return create_host(
        platform,
        base_url=base_url,
        owner=str(remote.get("owner") or ""),
        repo=str(remote.get("repo") or ""),
        token=token,
        transport=transport,
        timeout=timeout,
        default_branch=str(remote.get("default_branch") or ""),
    )


# ---------------------------------------------------------------------------
# issue 转任务书、PR 草稿、CI 失败发回
# ---------------------------------------------------------------------------


def build_issue_prompt(issue: dict) -> str:
    """任务书 = issue 标题 + 正文 + 链接 +「完成后说明怎么验」。"""
    number = issue.get("number")
    title = str(issue.get("title") or "").strip() or "未命名 issue"
    body = str(issue.get("body") or "").strip()
    url = str(issue.get("url") or "").strip()
    parts = [f"Issue #{number}：{title}"]
    if body:
        parts.append(body)
    if url:
        parts.append(f"链接：{url}")
    parts.append("完成后说明怎么验。")
    return "\n\n".join(parts)


def local_pr_draft(task: dict, diff_info: dict) -> tuple[str, str]:
    """本地拼 PR 草稿（标题 + 正文），保证中文、包含 T10 改动摘要和提交信息草稿。"""
    diff_info = diff_info if isinstance(diff_info, dict) else {}
    commit_draft = review.local_commit_draft(task, diff_info)
    draft_lines = [ln.strip() for ln in commit_draft.splitlines() if ln.strip()]
    raw_title = draft_lines[0] if draft_lines else ""
    title = re.sub(r"^[A-Za-z]+(?:\([^)]*\))?!?:\s*", "", raw_title).strip()
    if not title:
        title = str(task.get("title") or task.get("prompt") or "更新代码").strip()
    title = " ".join(title.split())[:80] or "更新代码"
    if not re.search(r"[一-鿿]", title):
        title = "更新：" + title

    files = diff_info.get("files") or []
    if not isinstance(files, list):
        files = []
    total_added = 0
    total_deleted = 0
    file_lines: list[str] = []
    for item in files[:20]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        added = int(item.get("added") or 0)
        deleted = int(item.get("deleted") or 0)
        total_added += added
        total_deleted += deleted
        action = "新增" if item.get("is_new") else ("删除" if item.get("is_deleted") else "修改")
        file_lines.append(f"- {action} {path}（+{added} -{deleted}）")
    if len(files) > 20:
        file_lines.append(f"- 另有 {len(files) - 20} 个文件未逐个列出")

    body_lines = ["## 改动说明"]
    task_title = str(task.get("title") or task.get("prompt") or "").strip()
    if task_title:
        body_lines.append(f"对应任务：{task_title}")
    if files:
        body_lines.append(
            f"共改动 {len(files)} 个文件（+{total_added} -{total_deleted}）："
        )
        body_lines.extend(file_lines)
    else:
        body_lines.append("本次没有检测到文件改动。")
    body_lines.extend(["", "## 提交信息草稿", commit_draft, "", "## 验证方式"])
    body_lines.append("- 按任务说明逐项验证；完成后说明怎么验。")
    body_lines.append("- 运行相关测试，确认没有引入回归。")
    return title, "\n".join(body_lines).strip()


def build_pr_draft(task: dict, diff_info: dict, *, model_fn=None) -> tuple[str, str, str]:
    """返回（标题, 正文, 来源 "model" / "local"）；模型不可用就本地拼。"""
    local_title, local_body = local_pr_draft(task, diff_info)
    if model_fn is None:
        return local_title, local_body, "local"
    prompt = (
        "请把下面的 PR 草稿润色成中文（标题和正文）。"
        "只回复标题一行、空一行、然后正文；不要代码块，不要额外解释。"
        "正文要保留改动文件和验证方式，不要依赖 issue 链接。\n\n"
        f"标题：{local_title}\n\n正文：\n{local_body}"
    )
    try:
        reply = coordinator._ask_model(prompt, model_fn)
    except Exception:
        return local_title, local_body, "local"
    text = str(reply or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    lines = [ln.strip() for ln in text.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    if not lines:
        return local_title, local_body, "local"
    title = lines[0]
    title = re.sub(r"^#+\s*", "", title).strip()[:100]
    body = "\n".join(lines[1:]).strip()
    if not title or not body:
        return local_title, local_body, "local"
    if not re.search(r"[一-鿿]", title):
        title = "更新：" + title
    if not re.search(r"[一-鿿]", body):
        return local_title, local_body, "local"
    return title, body, "model"


def format_ci_failure(ci: dict) -> str:
    """把 CI 失败结果整理成一段中文修改说明（给任务消息/续跑用）。"""
    summary = str((ci or {}).get("summary") or "CI 失败了").strip()
    lines = ["CI 失败了，请根据下面的失败摘要继续修改：", summary]
    jobs = (ci or {}).get("failed_jobs") or []
    for index, job in enumerate(jobs, start=1):
        if not isinstance(job, dict):
            continue
        name = str(job.get("name") or "未命名作业")
        tail = str(job.get("tail") or "").strip()
        lines.append(f"{index}. {name}")
        if tail:
            lines.append(tail)
    return "\n".join(lines).strip()


def send_ci_failure(
    db_path,
    task_id: str,
    ci: dict,
    *,
    cli: str | None = None,
    mode: str | None = None,
    timeout=None,
    on_finish=None,
) -> dict:
    """把 CI 失败摘要写进任务消息，并复用 T10 的「发回同一 CLI 会话」续跑。"""
    db_path = db_path if db_path is not None else db.default_db_path()
    summary = format_ci_failure(ci)
    conn = db.connect(db_path)
    try:
        old = db.get_task(conn, task_id)
        if not old:
            raise GitHostError("任务不存在")
        session_id = (old.get("session_id") or "").strip()
        resumed = bool(session_id)
        notice = ""
        if resumed:
            prompt = summary
            try:
                db.add_message(
                    conn,
                    session_id,
                    "user",
                    summary,
                    meta={"ci_failure": True, "task_id": task_id, "task_ids": [task_id]},
                )
            except Exception:
                # 会话记录写不进也不影响续跑
                pass
        else:
            old_prompt = (old.get("prompt") or "").strip()
            prompt = "原任务说明：\n" + old_prompt + "\n\n" + summary
            notice = review.NEW_SESSION_NOTICE

        old_meta = dict(old.get("meta") or {})
        old_workdir = (old.get("workdir") or old.get("base_dir") or "").strip()
        meta = {
            "ci_of": task_id,
            "review_of": task_id,
            "continue_session": resumed,
            "reuse_workdir": True,
            "workspace_kind": old_meta.get("workspace_kind") or "",
            "base_commit": old_meta.get("base_commit") or "",
            "diff_base_dir": old_meta.get("diff_base_dir") or old.get("base_dir") or old_workdir,
            "ci_summary": summary,
        }
        if notice:
            meta["review_notice"] = notice
        fix_cli = (cli or old.get("cli") or "claude").strip() or "claude"
        fix_mode = executor.normalize_mode(mode if mode is not None else executor.MODE_FULL)
        base_title = (old.get("title") or old.get("prompt") or "任务").strip()
        title = ("CI 失败修复：" + re.sub(r"\s+", " ", base_title))[:40]
        new_id = db.create_task(
            conn,
            prompt,
            title=title,
            session_id=old.get("session_id"),
            workdir=old_workdir,
            base_dir=old_workdir,
            cli=fix_cli,
            model=old.get("model") or "",
            meta=meta,
            mode=fix_mode,
            kind="review",
            parent_id=task_id,
        )
        new_task = db.get_task(conn, new_id)
    finally:
        conn.close()

    executor.launch_task(db_path, new_id, timeout=timeout, on_finish=on_finish)
    return {
        "task_id": new_id,
        "task": new_task,
        "resumed": resumed,
        "notice": notice,
        "prompt": prompt,
        "summary": summary,
    }
