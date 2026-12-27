"""T11 验收：Git 三家平台适配、令牌单独存放、issue 转任务、PR 草稿/创建、CI 失败续跑、迁移。

绝不联网：所有网络调用都走注入的假 transport；CLI 用 tests/fake_cli.py 的副本。
"""

from __future__ import annotations

import http.client
import gc
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod  # noqa: E402
from agent_router import db, executor, git_hosts, logs, web  # noqa: E402

FAKE_SOURCE = Path(__file__).with_name("fake_cli.py")
CJK_RE = re.compile(r"[一-鿿]")


def wait_task(db_path: Path, task_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        conn = db.connect(db_path)
        try:
            task = db.get_task(conn, task_id)
        finally:
            conn.close()
        if task:
            last = task
            if task["status"] not in ("queued", "running"):
                return task
        time.sleep(0.05)
    raise AssertionError(f"任务没有在 {timeout} 秒内结束：{last}")


class FakeTransport:
    """可注入的假 transport：记录每次请求，由 responder 决定返回。"""

    def __init__(self, responder=None):
        self.requests: list[dict] = []
        self.responder = responder

    def __call__(self, method, url, headers=None, data=None, timeout=10.0):
        parsed = urlsplit(url)
        parsed_body = None
        if data:
            raw = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
            try:
                parsed_body = json.loads(raw)
            except ValueError:
                parsed_body = raw
        req = {
            "method": method,
            "url": url,
            "path": parsed.path,
            "query": parse_qs(parsed.query),
            "headers": {str(k).lower(): str(v) for k, v in (headers or {}).items()},
            "body": parsed_body,
        }
        self.requests.append(req)
        if self.responder is None:
            return git_hosts.HttpResponse(200, b"{}")
        result = self.responder(req)
        if isinstance(result, git_hosts.HttpResponse):
            return result
        if isinstance(result, tuple) and len(result) >= 2:
            status, payload = result[0], result[1]
            if isinstance(payload, (dict, list)):
                payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            elif isinstance(payload, str):
                payload = payload.encode("utf-8")
            return git_hosts.HttpResponse(int(status), payload or b"")
        if isinstance(result, (dict, list)):
            return git_hosts.HttpResponse(
                200, json.dumps(result, ensure_ascii=False).encode("utf-8")
            )
        return result

    def calls(self, method: str | None = None, contains: str | None = None) -> list[dict]:
        out = []
        for req in self.requests:
            if method is not None and req["method"] != method:
                continue
            if contains is not None and contains not in req["path"]:
                continue
            out.append(req)
        return out


class FakeGitService:
    """三家平台通用的假后端，按路径后缀路由。"""

    def __init__(self):
        self.requests: list[dict] = []
        self.issues = {
            "github": [
                {
                    "number": 1,
                    "title": "修复登录页报错",
                    "body": "登录页点登录时报 500\n第二行补充说明",
                    "labels": [{"name": "bug"}, {"name": "高优先级"}],
                    "html_url": "https://github.com/acme/demo/issues/1",
                    "user": {"login": "alice"},
                    "updated_at": "2026-12-01T10:00:00Z",
                },
                {
                    "number": 2,
                    "title": "补充文档",
                    "body": "README 缺安装说明",
                    "labels": [{"name": "docs"}],
                    "html_url": "https://github.com/acme/demo/issues/2",
                    "user": {"login": "bob"},
                    "updated_at": "2026-12-02T10:00:00Z",
                },
            ],
            "gitee": [
                {
                    "number": 3,
                    "title": "Gitee 问题",
                    "body": "Gitee 正文",
                    "labels": [{"name": "待办"}],
                    "html_url": "https://gitee.com/acme/demo/issues/3",
                    "user": {"login": "carol"},
                    "updated_at": "2026-12-03T10:00:00Z",
                }
            ],
            "gitlab": [
                {
                    "iid": 4,
                    "title": "GitLab 问题",
                    "description": "GitLab 描述",
                    "labels": ["后端"],
                    "web_url": "https://gitlab.com/acme/demo/-/issues/4",
                    "author": {"name": "大卫", "username": "dave"},
                    "updated_at": "2026-12-04T10:00:00Z",
                }
            ],
        }
        self.ci_mode = "failure"
        self.pr_url = "https://github.com/acme/demo/pull/42"
        self.auth_error_body = None

    def __call__(self, method_or_req, url=None, headers=None, data=None, timeout=10.0):
        if isinstance(method_or_req, dict) and url is None:
            req = method_or_req
            method = req["method"]
            path = req["path"]
            query = req["query"]
            body = req["body"]
        else:
            method = method_or_req
            parsed = urlsplit(url)
            path = parsed.path
            query = parse_qs(parsed.query)
            body = None
            if data:
                raw = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = raw
            req = {
                "method": method,
                "url": url,
                "path": path,
                "query": query,
                "headers": {str(k).lower(): str(v) for k, v in (headers or {}).items()},
                "body": body,
            }
        self.requests.append(req)

        def j(status, payload):
            return git_hosts.HttpResponse(
                status, json.dumps(payload, ensure_ascii=False).encode("utf-8")
            )

        if self.auth_error_body is not None:
            return j(401, self.auth_error_body)

        # 仓库可访问检查
        if method == "GET" and (
            path.endswith("/repos/acme/demo")
            or path.endswith("/projects/acme%2Fdemo")
            or path.endswith("/projects/acme/demo")
        ):
            return j(200, {"name": "demo", "path_with_namespace": "acme/demo"})

        # issue 列表 / 详情
        m = re.search(r"/issues/(\d+)$", path)
        if method == "GET" and m:
            num = int(m.group(1))
            if "/projects/" in path:
                pool = self.issues["gitlab"]
            elif "/api/v5/" in path:
                pool = self.issues["gitee"]
            else:
                pool = self.issues["github"]
            for item in pool:
                if int(item.get("number") or item.get("iid") or 0) == num:
                    return j(200, item)
            return j(404, {"message": "Not Found"})
        if method == "GET" and path.endswith("/issues"):
            if "/projects/" in path:
                pool = self.issues["gitlab"]
            elif "/api/v5/" in path:
                pool = self.issues["gitee"]
            else:
                pool = self.issues["github"]
            return j(200, pool)

        # GitHub 分支
        if method == "GET" and "/git/ref/heads/" in path:
            return j(200, {"object": {"sha": "abc123"}})
        if method == "POST" and path.endswith("/git/refs"):
            return j(201, {"ref": (body or {}).get("ref"), "object": {"sha": "abc123"}})
        # Gitee 分支
        if method == "POST" and path.endswith("/branches") and "/repository/" not in path:
            return j(
                201,
                {
                    "name": (body or {}).get("branch_name"),
                    "ref": (body or {}).get("branch_name"),
                },
            )
        # GitLab 分支
        if method == "POST" and path.endswith("/repository/branches"):
            return j(
                201,
                {
                    "name": (body or {}).get("branch"),
                    "ref": (body or {}).get("branch"),
                },
            )

        # PR / MR
        if method == "POST" and path.endswith("/pulls"):
            title = (body or {}).get("title") or ""
            return j(201, {"html_url": self.pr_url, "number": 42, "title": title})
        if method == "POST" and path.endswith("/merge_requests"):
            return j(
                201,
                {
                    "web_url": "https://gitlab.com/acme/demo/-/merge_requests/9",
                    "iid": 9,
                    "title": (body or {}).get("title") or "",
                },
            )

        # GitHub check-runs
        if method == "GET" and path.endswith("/check-runs"):
            if self.ci_mode == "failure":
                runs = [
                    {
                        "name": "测试",
                        "status": "completed",
                        "conclusion": "failure",
                        "output": {
                            "title": "测试失败",
                            "text": "pytest 失败：AssertionError: 期望 1 实际 2",
                        },
                    },
                    {"name": "构建", "status": "completed", "conclusion": "success"},
                ]
            elif self.ci_mode == "pending":
                runs = [{"name": "测试", "status": "in_progress", "conclusion": None}]
            else:
                runs = [
                    {"name": "测试", "status": "completed", "conclusion": "success"},
                    {"name": "构建", "status": "completed", "conclusion": "success"},
                ]
            return j(200, {"total_count": len(runs), "check_runs": runs})

        # GitLab pipelines / jobs / trace
        if method == "GET" and path.endswith("/pipelines"):
            if self.ci_mode == "failure":
                return j(200, [{"id": 77, "status": "failed", "ref": "main"}])
            if self.ci_mode == "pending":
                return j(200, [{"id": 78, "status": "running", "ref": "main"}])
            return j(200, [{"id": 79, "status": "success", "ref": "main"}])
        if method == "GET" and re.search(r"/pipelines/\d+/jobs$", path):
            return j(200, [{"id": 9, "name": "测试", "status": "failed"}])
        if method == "GET" and re.search(r"/jobs/\d+/trace$", path):
            return git_hosts.HttpResponse(
                200, "运行测试\nAssertionError: 期望 1 实际 2\n".encode("utf-8")
            )

        return j(404, {"message": f"假后端没配这个接口：{method} {path}"})


class GitHostAdapterTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {
            "AGENT_ROUTER_HOME": os.environ.get("AGENT_ROUTER_HOME"),
            "HOME": os.environ.get("HOME"),
        }
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ["HOME"] = str(self.home)

    def tearDown(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()

    def github_issue(self, number: int) -> dict:
        return {
            "number": number,
            "title": f"问题 {number}",
            "body": f"正文 {number}",
            "labels": [{"name": "bug"}],
            "html_url": f"https://github.com/acme/demo/issues/{number}",
            "user": {"login": "alice"},
            "updated_at": "2026-12-01T10:00:00Z",
        }

    # ① 三家平台 issue 列表字段齐全

    def test_01_github_list_issues_fields_headers_and_limit_50(self):
        token = "ghp_abcdefghijklmnop1234"
        items = [self.github_issue(i) for i in range(1, 61)]
        items.append(
            {
                "number": 99,
                "title": "这是个 PR 不是 issue",
                "pull_request": {"url": "x"},
                "html_url": "x",
                "user": {"login": "x"},
                "updated_at": "",
            }
        )
        transport = FakeTransport(lambda req: (200, items))
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token=token, transport=transport
        )
        issues = host.list_issues(state="open")
        self.assertEqual(len(issues), 50)
        first = issues[0]
        for key in ("number", "title", "labels", "url", "author", "updated"):
            self.assertIn(key, first)
        self.assertEqual(first["number"], 1)
        self.assertEqual(first["title"], "问题 1")
        self.assertEqual(first["labels"], ["bug"])
        self.assertEqual(first["url"], "https://github.com/acme/demo/issues/1")
        self.assertEqual(first["author"], "alice")
        self.assertTrue(first["updated"])
        self.assertNotIn(99, [x["number"] for x in issues])
        req = transport.requests[0]
        self.assertEqual(req["path"], "/repos/acme/demo/issues")
        self.assertEqual(req["query"]["state"], ["open"])
        self.assertEqual(req["query"]["per_page"], ["50"])
        self.assertEqual(req["headers"]["authorization"], f"Bearer {token}")
        self.assertIn("x-github-api-version", req["headers"])

    def test_01b_github_list_issues_pagination(self):
        page1 = [self.github_issue(i) for i in range(1, 31)]
        page2 = [self.github_issue(i) for i in range(31, 46)]

        def responder(req):
            page = int(req["query"].get("page", ["1"])[0])
            return 200, (page1 if page == 1 else page2 if page == 2 else [])

        transport = FakeTransport(responder)
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token="tok-12345678",
            transport=transport,
        )
        issues = host.list_issues(state="open")
        self.assertEqual(len(issues), 45)
        self.assertEqual([x["number"] for x in issues[:2]], [1, 2])
        self.assertIn(45, [x["number"] for x in issues])
        pages = [int(r["query"].get("page", ["1"])[0]) for r in transport.requests]
        self.assertIn(2, pages)

    def test_01c_gitee_list_issues_and_get_issue(self):
        token = "gitee_secret_token_5678"
        service = FakeGitService()
        transport = FakeTransport(service)
        host = git_hosts.create_host(
            "gitee", owner="acme", repo="demo", token=token, transport=transport
        )
        self.assertEqual(host.base_url, "https://gitee.com/api/v5")
        issues = host.list_issues()
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        for key in ("number", "title", "labels", "url", "author", "updated"):
            self.assertIn(key, issue)
        self.assertEqual(issue["number"], 3)
        self.assertEqual(issue["labels"], ["待办"])
        self.assertEqual(issue["author"], "carol")
        detail = host.get_issue(3)
        self.assertEqual(detail["body"], "Gitee 正文")
        req = transport.requests[0]
        self.assertEqual(req["path"], "/api/v5/repos/acme/demo/issues")
        self.assertEqual(req["headers"]["authorization"], f"Bearer {token}")

    def test_01d_gitlab_list_issues_and_get_issue(self):
        token = "glpat-secret-token-9999"
        service = FakeGitService()
        transport = FakeTransport(service)
        host = git_hosts.create_host(
            "gitlab", owner="acme", repo="demo", token=token, transport=transport
        )
        self.assertEqual(host.base_url, "https://gitlab.com/api/v4")
        issues = host.list_issues()
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        for key in ("number", "title", "labels", "url", "author", "updated"):
            self.assertIn(key, issue)
        self.assertEqual(issue["number"], 4)
        self.assertEqual(issue["title"], "GitLab 问题")
        self.assertEqual(issue["labels"], ["后端"])
        self.assertEqual(issue["url"], "https://gitlab.com/acme/demo/-/issues/4")
        self.assertEqual(issue["author"], "大卫")
        detail = host.get_issue(4)
        self.assertEqual(detail["body"], "GitLab 描述")
        req = transport.requests[0]
        self.assertEqual(req["path"], "/api/v4/projects/acme%2Fdemo/issues")
        self.assertEqual(req["query"]["state"], ["opened"])
        self.assertEqual(req["headers"]["private-token"], token)

    def test_01e_default_base_urls_and_self_hosted_gitlab(self):
        self.assertEqual(
            git_hosts.default_base_url("github"), "https://api.github.com"
        )
        self.assertEqual(
            git_hosts.default_base_url("gitee"), "https://gitee.com/api/v5"
        )
        self.assertEqual(
            git_hosts.default_base_url("gitlab"), "https://gitlab.com/api/v4"
        )
        transport = FakeTransport(lambda req: (200, []))
        host = git_hosts.create_host(
            "gitlab",
            base_url="https://git.corp.example/api/v4/",
            owner="team",
            repo="proj",
            token="selfhosted-token-1234",
            transport=transport,
        )
        host.list_issues()
        self.assertTrue(
            transport.requests[0]["url"].startswith("https://git.corp.example/api/v4/")
        )

    # 建分支 / 建 PR

    def test_02_github_create_branch_and_pr(self):
        transport = FakeTransport(FakeGitService())
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token="tok-github-1234",
            transport=transport, default_branch="main",
        )
        branch = host.create_branch("ar-t1", base="main")
        self.assertEqual(branch["name"], "ar-t1")
        self.assertEqual(branch["sha"], "abc123")
        ref_call = transport.calls("POST", "/git/refs")[0]
        self.assertEqual(ref_call["body"]["ref"], "refs/heads/ar-t1")
        self.assertEqual(ref_call["body"]["sha"], "abc123")

        pr = host.create_pr("标题", "正文", head="ar-t1", base="main")
        self.assertEqual(pr["url"], "https://github.com/acme/demo/pull/42")
        self.assertEqual(pr["number"], 42)
        pr_call = transport.calls("POST", "/pulls")[0]
        self.assertEqual(pr_call["body"]["head"], "ar-t1")
        self.assertEqual(pr_call["body"]["base"], "main")
        self.assertEqual(pr_call["body"]["title"], "标题")

    def test_02b_gitee_create_branch_and_pr(self):
        transport = FakeTransport(FakeGitService())
        host = git_hosts.create_host(
            "gitee", owner="acme", repo="demo", token="tok-gitee-1234",
            transport=transport, default_branch="master",
        )
        branch = host.create_branch("ar-t2", base="master")
        self.assertEqual(branch["name"], "ar-t2")
        call = transport.calls("POST", "/branches")[0]
        self.assertEqual(call["body"]["branch_name"], "ar-t2")
        self.assertEqual(call["body"]["refs"], "master")
        pr = host.create_pr("标题", "正文", head="ar-t2", base="master")
        self.assertIn("pull/42", pr["url"])
        pr_call = transport.calls("POST", "/pulls")[0]
        self.assertEqual(pr_call["body"]["head"], "ar-t2")

    def test_02c_gitlab_create_branch_and_pr(self):
        transport = FakeTransport(FakeGitService())
        host = git_hosts.create_host(
            "gitlab", owner="acme", repo="demo", token="tok-gitlab-1234",
            transport=transport, default_branch="main",
        )
        branch = host.create_branch("ar-t3", base="main")
        self.assertEqual(branch["name"], "ar-t3")
        call = transport.calls("POST", "/repository/branches")[0]
        self.assertEqual(call["body"]["branch"], "ar-t3")
        self.assertEqual(call["body"]["ref"], "main")
        pr = host.create_pr("标题", "正文", head="ar-t3", base="main")
        self.assertEqual(pr["url"], "https://gitlab.com/acme/demo/-/merge_requests/9")
        self.assertEqual(pr["number"], 9)
        pr_call = transport.calls("POST", "/merge_requests")[0]
        self.assertEqual(pr_call["body"]["source_branch"], "ar-t3")
        self.assertEqual(pr_call["body"]["target_branch"], "main")
        self.assertEqual(pr_call["body"]["description"], "正文")

    def test_02d_missing_token_is_chinese_error_and_no_transport(self):
        transport = FakeTransport(FakeGitService())
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token="", transport=transport
        )
        with self.assertRaises(git_hosts.GitHostError) as ctx:
            host.list_issues()
        self.assertRegex(str(ctx.exception), CJK_RE)
        self.assertIn("令牌", str(ctx.exception))
        self.assertEqual(transport.requests, [])

    # ③ CI 状态

    def test_03_github_ci_check_runs_failure_and_success(self):
        service = FakeGitService()
        transport = FakeTransport(service)
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token="tok-github-1234",
            transport=transport, default_branch="main",
        )
        ci = host.get_ci_status("ar-t1")
        self.assertEqual(ci["state"], "failure")
        self.assertTrue(ci["failed_jobs"])
        self.assertEqual(ci["failed_jobs"][0]["name"], "测试")
        self.assertIn("期望 1 实际 2", ci["failed_jobs"][0]["tail"])
        self.assertRegex(ci["summary"], CJK_RE)
        check_call = transport.calls("GET", "/check-runs")[0]
        self.assertIn("/commits/abc123/check-runs", check_call["path"])

        service.ci_mode = "success"
        ci2 = host.get_ci_status("ar-t1")
        self.assertEqual(ci2["state"], "success")
        self.assertEqual(ci2["failed_jobs"], [])
        self.assertRegex(ci2["summary"], CJK_RE)

        service.ci_mode = "pending"
        ci3 = host.get_ci_status("ar-t1")
        self.assertEqual(ci3["state"], "pending")

    def test_03b_github_ci_falls_back_to_actions_runs(self):
        def responder(req):
            path = req["path"]
            if "/git/ref/heads/" in path:
                return 200, {"object": {"sha": "sha999"}}
            if path.endswith("/check-runs"):
                return 404, {"message": "Not Found"}
            if path.endswith("/actions/runs"):
                return 200, {
                    "workflow_runs": [
                        {
                            "id": 555,
                            "name": "CI 流水线",
                            "status": "completed",
                            "conclusion": "failure",
                            "run_number": 3,
                        }
                    ]
                }
            if path.endswith("/actions/runs/555/jobs"):
                return 200, {
                    "jobs": [
                        {
                            "name": "单元测试",
                            "status": "completed",
                            "conclusion": "failure",
                            "steps": [
                                {"name": "跑 pytest", "conclusion": "failure"},
                                {"name": "装依赖", "conclusion": "success"},
                            ],
                        }
                    ]
                }
            return 404, {"message": "nope"}

        transport = FakeTransport(responder)
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token="tok-github-1234",
            transport=transport,
        )
        ci = host.get_ci_status("ar-t9")
        self.assertEqual(ci["state"], "failure")
        self.assertEqual(ci["failed_jobs"][0]["name"], "单元测试")
        self.assertIn("pytest", ci["failed_jobs"][0]["tail"])
        self.assertRegex(ci["summary"], CJK_RE)

    def test_03c_gitlab_ci_failed_jobs_with_trace(self):
        service = FakeGitService()
        transport = FakeTransport(service)
        host = git_hosts.create_host(
            "gitlab", owner="acme", repo="demo", token="glpat-1234",
            transport=transport, default_branch="main",
        )
        ci = host.get_ci_status("ar-t1")
        self.assertEqual(ci["state"], "failure")
        self.assertEqual(ci["failed_jobs"][0]["name"], "测试")
        self.assertIn("期望 1 实际 2", ci["failed_jobs"][0]["tail"])
        self.assertRegex(ci["summary"], CJK_RE)
        pipeline_call = transport.calls("GET", "/pipelines")[0]
        self.assertEqual(pipeline_call["query"]["ref"], ["ar-t1"])
        self.assertTrue(transport.calls("GET", "/trace"))

        service.ci_mode = "success"
        ci2 = host.get_ci_status("ar-t1")
        self.assertEqual(ci2["state"], "success")
        self.assertTrue(ci2["supported"])

    def test_03d_gitee_ci_unsupported_without_network_call(self):
        transport = FakeTransport(FakeGitService())
        host = git_hosts.create_host(
            "gitee", owner="acme", repo="demo", token="tok-gitee-1234",
            transport=transport,
        )
        ci = host.get_ci_status("ar-t1")
        self.assertFalse(ci["supported"])
        self.assertEqual(ci["state"], "unsupported")
        self.assertIn("该平台不支持查 CI", ci["summary"])
        self.assertEqual(ci["failed_jobs"], [])
        self.assertEqual(transport.requests, [])

    # ② 密钥与打码

    def test_04_token_storage_separate_file_600_and_mask_last4(self):
        token = "ghp_超级机密令牌abcdef1234"
        ref = git_hosts.token_ref_for("r_abc")
        masked = git_hosts.save_git_token(ref, token)
        self.assertEqual(masked, "****1234")
        self.assertEqual(git_hosts.mask_token(token), "****1234")
        self.assertEqual(git_hosts.mask_token(""), "（未设置）")
        self.assertEqual(git_hosts.mask_token("abc"), "****")
        self.assertEqual(git_hosts.mask_token("abcd"), "****")
        self.assertEqual(git_hosts.get_git_token(ref), token)

        path = git_hosts.git_tokens_path()
        self.assertEqual(path.name, "git_tokens.json")
        self.assertEqual(path.parent, self.home)
        self.assertTrue(path.exists())
        self.assertIn(token, path.read_text(encoding="utf-8"))
        cfg_path = cfgmod.config_path()
        if cfg_path.exists():
            self.assertNotIn(token, cfg_path.read_text(encoding="utf-8"))
        if os.name != "nt":
            mode = stat.S_IMODE(git_hosts.git_tokens_path().stat().st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(mode & 0o077, 0)
        self.assertTrue(git_hosts.delete_git_token(ref))
        self.assertEqual(git_hosts.get_git_token(ref), "")
        self.assertNotIn(token, git_hosts.git_tokens_path().read_text(encoding="utf-8"))

    def test_04b_http_error_masks_token_and_uses_chinese(self):
        token = "ghp_supersecrettoken9876"
        transport = FakeTransport(
            lambda req: (401, {"message": f"Bad credentials for token {token}"})
        )
        host = git_hosts.create_host(
            "github", owner="acme", repo="demo", token=token, transport=transport
        )
        with self.assertRaises(git_hosts.GitHostError) as ctx:
            host.list_issues()
        msg = str(ctx.exception)
        self.assertNotIn(token, msg)
        self.assertIn("****9876", msg)
        self.assertRegex(msg, CJK_RE)
        self.assertIn("401", msg)

    # PR 草稿与任务书

    def test_05_issue_prompt_contains_title_body_url_and_verify_phrase(self):
        issue = {
            "number": 12,
            "title": "修复登录按钮",
            "body": "点击后没有反应",
            "url": "https://github.com/acme/demo/issues/12",
        }
        prompt = git_hosts.build_issue_prompt(issue)
        self.assertIn("修复登录按钮", prompt)
        self.assertIn("点击后没有反应", prompt)
        self.assertIn("https://github.com/acme/demo/issues/12", prompt)
        self.assertIn("完成后说明怎么验", prompt)

    def test_05b_pr_draft_local_and_model_polish(self):
        task = {"id": "t_1", "title": "修复登录页", "prompt": "修复登录页报错"}
        diff_info = {
            "files": [
                {"path": "app.py", "added": 5, "deleted": 2, "is_new": False},
                {"path": "新文件.txt", "added": 3, "deleted": 0, "is_new": True},
            ],
            "diff": "+ print('hi')\n",
        }
        title, body, source = git_hosts.build_pr_draft(task, diff_info)
        self.assertEqual(source, "local")
        self.assertRegex(title, CJK_RE)
        self.assertRegex(body, CJK_RE)
        self.assertIn("app.py", body)
        self.assertIn("新文件.txt", body)
        self.assertIn("+5", body)
        self.assertIn("提交信息草稿", body)
        self.assertIn("验证方式", body)
        # 没有链接也能用
        self.assertNotIn("http", body)

        calls = []

        def fake_model(prompt):
            calls.append(prompt)
            return "润色后的标题\n\n润色后的正文，保留了 app.py"

        title2, body2, source2 = git_hosts.build_pr_draft(
            task, diff_info, model_fn=fake_model
        )
        self.assertEqual(source2, "model")
        self.assertEqual(title2, "润色后的标题")
        self.assertIn("润色后的正文", body2)
        self.assertTrue(calls)

        def bad_model(prompt):
            raise RuntimeError("模型挂了")

        title3, body3, source3 = git_hosts.build_pr_draft(
            task, diff_info, model_fn=bad_model
        )
        self.assertEqual(source3, "local")
        self.assertEqual(title3, title)
        self.assertEqual(body3, body)

    def test_05c_format_ci_failure_contains_summary_and_tail(self):
        text = git_hosts.format_ci_failure(
            {
                "state": "failure",
                "summary": "CI 失败：1 个检查未通过（测试）",
                "failed_jobs": [{"name": "测试", "tail": "AssertionError: 期望 1 实际 2"}],
            }
        )
        self.assertIn("CI 失败", text)
        self.assertIn("测试", text)
        self.assertIn("期望 1 实际 2", text)


class GitWebApiTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {
            "AGENT_ROUTER_HOME": os.environ.get("AGENT_ROUTER_HOME"),
            "HOME": os.environ.get("HOME"),
            "AGENT_ROUTER_MAX_WORKERS": os.environ.get("AGENT_ROUTER_MAX_WORKERS"),
            "DEEPSEEK_API_KEY": os.environ.get("DEEPSEEK_API_KEY"),
            "FAKE_CLI_LOG": os.environ.get("FAKE_CLI_LOG"),
        }
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        os.environ["HOME"] = str(self.home)
        os.environ.pop("AGENT_ROUTER_MAX_WORKERS", None)
        os.environ.pop("DEEPSEEK_API_KEY", None)
        self.db_path = self.home / "test.db"
        self.claude_py = self.home / "claude.py"
        shutil.copy(FAKE_SOURCE, self.claude_py)
        self.log_path = self.home / "fake_cli.log"
        os.environ["FAKE_CLI_LOG"] = str(self.log_path)
        self.git_log = logs.configure_logging(self.home / "logs", force=True)

        self.service = FakeGitService()
        self.transport = FakeTransport(self.service)
        self.server = web.create_server(
            "127.0.0.1",
            0,
            db_path=self.db_path,
            attachments_dir=self.home / "attachments",
        )
        self.server.git_transport = self.transport
        self.server.git_cli = str(self.claude_py)
        self.server.git_mode = "full"
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        for tid in executor.queued_task_ids() + executor.active_task_ids():
            try:
                executor.stop_task(tid, db_path=self.db_path, wait=2)
            except Exception:
                pass
        deadline = time.monotonic() + 3
        while (
            executor.active_task_ids() or executor.queued_task_ids()
        ) and time.monotonic() < deadline:
            time.sleep(0.05)
        try:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        except Exception:
            pass
        logs.shutdown_logging()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        gc.collect()
        self.tmp.cleanup()

    # ---------- 测试工具 ----------

    def request(self, path: str, method: str = "GET", payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            body = None
            headers = {}
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = {}
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    data = {"raw": raw.decode("utf-8", "replace")}
            return resp.status, data
        finally:
            conn.close()

    def create_remote(self, **overrides) -> dict:
        payload = {
            "platform": "github",
            "owner": "acme",
            "repo": "demo",
            "token": "ghp_secret_token_1234",
            "default_branch": "main",
        }
        payload.update(overrides)
        status, data = self.request("/api/git/remotes", "POST", payload)
        self.assertIn(status, (200, 201), data)
        return data["remote"]

    def make_git_repo(self, name: str = "repo") -> Path:
        git = shutil.which("git")
        if not git:
            self.skipTest("没有找到 git，跳过 git 仓库相关测试")
        repo = self.home / name
        repo.mkdir(parents=True, exist_ok=True)

        def run(args):
            subprocess.run(
                [git, "-C", str(repo)] + args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=True,
            )

        run(["init"])
        run(["config", "user.name", "测试用户"])
        run(["config", "user.email", "test@example.com"])
        (repo / "README.md").write_text("初始提交\n", encoding="utf-8")
        run(["add", "."])
        run(["commit", "-m", "初始"])
        return repo

    def run_cli_task(self, prompt: str, repo: Path, *, session_id: str | None = None) -> dict:
        tid = executor.start_task(
            self.db_path,
            prompt,
            session_id=session_id,
            cli=str(self.claude_py),
            mode="full",
            title=prompt[:40],
            workdir=str(repo),
            base_dir=str(repo),
        )
        return wait_task(self.db_path, tid)

    def read_cli_log(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # ---------- 远程仓库 CRUD / 令牌 ----------

    def test_10_remotes_crud_and_token_secret(self):
        token = "ghp_secret_token_ABCD1234"
        status, created = self.request(
            "/api/git/remotes",
            "POST",
            {
                "platform": "github",
                "owner": "acme",
                "repo": "demo",
                "token": token,
                "default_branch": "main",
            },
        )
        self.assertEqual(status, 201, created)
        remote = created["remote"]
        rid = remote["id"]
        self.assertTrue(remote["token_configured"])
        self.assertEqual(remote["token_status"], "已配置")
        self.assertNotIn("token", remote)
        raw_created = json.dumps(created, ensure_ascii=False)
        self.assertNotIn(token, raw_created)
        self.assertNotIn("ABCD", raw_created)
        self.assertEqual(remote["base_url"], "https://api.github.com")

        # 列表只回已配置/未配置
        status, listed = self.request("/api/git/remotes")
        self.assertEqual(status, 200, listed)
        self.assertEqual(len(listed["remotes"]), 1)
        self.assertNotIn(token, json.dumps(listed, ensure_ascii=False))
        self.assertTrue(listed["remotes"][0]["token_configured"])

        # 令牌单独放机密文件，不进 config.json
        token_file = git_hosts.git_tokens_path()
        self.assertEqual(token_file.name, "git_tokens.json")
        self.assertIn(token, token_file.read_text(encoding="utf-8"))
        cfg_path = cfgmod.config_path()
        if cfg_path.exists():
            self.assertNotIn(token, cfg_path.read_text(encoding="utf-8"))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)

        # 修改仓库（不传 token 保留原令牌）
        status, updated = self.request(
            "/api/git/remotes",
            "POST",
            {"id": rid, "owner": "acme2", "repo": "demo2", "default_branch": "develop"},
        )
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["remote"]["owner"], "acme2")
        self.assertTrue(updated["remote"]["token_configured"])
        self.assertEqual(git_hosts.get_git_token(remote_token_ref(updated["remote"]["id"])), token)

        # 清除令牌
        status, cleared = self.request(
            "/api/git/remotes", "POST", {"id": rid, "clear_token": True}
        )
        self.assertEqual(status, 200, cleared)
        self.assertFalse(cleared["remote"]["token_configured"])
        self.assertEqual(cleared["remote"]["token_status"], "未配置")

        # 删除仓库也删令牌
        status, deleted = self.request("/api/git/remotes?id=" + rid, "DELETE")
        self.assertEqual(status, 200, deleted)
        status, listed2 = self.request("/api/git/remotes")
        self.assertEqual(listed2["remotes"], [])
        self.assertEqual(git_hosts.get_git_token(remote_token_ref(rid)), "")

    def test_11_test_connection_and_custom_base_url(self):
        remote = self.create_remote(
            platform="gitlab",
            base_url="https://git.corp.example/api/v4",
            token="glpat-corp-token-5678",
        )
        self.assertEqual(remote["base_url"], "https://git.corp.example/api/v4")
        status, data = self.request("/api/git/test", "POST", {"id": remote["id"]})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertRegex(data["message"], CJK_RE)
        self.assertIn("连接成功", data["message"])
        self.assertTrue(
            self.transport.requests[-1]["url"].startswith(
                "https://git.corp.example/api/v4/"
            )
        )

        # 令牌错误：返回中文、不泄露令牌
        self.service.auth_error_body = {"message": "bad token glpat-corp-token-5678"}
        status, failed = self.request("/api/git/test", "POST", {"id": remote["id"]})
        self.assertEqual(status, 200, failed)
        self.assertFalse(failed["ok"])
        self.assertRegex(failed["message"], CJK_RE)
        self.assertNotIn("glpat-corp-token-5678", failed["message"])
        self.assertIn("****5678", failed["message"])

    def test_12_issues_endpoint_fields_and_state(self):
        remote = self.create_remote()
        status, data = self.request(
            "/api/git/issues?remote_id=" + remote["id"] + "&state=open"
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data["issues"]), 2)
        issue = data["issues"][0]
        for key in ("number", "title", "labels", "url", "author", "updated"):
            self.assertIn(key, issue)
        self.assertEqual(issue["number"], 1)
        self.assertEqual(issue["title"], "修复登录页报错")
        issue_call = self.transport.calls("GET", "/issues")[0]
        self.assertEqual(issue_call["query"]["state"], ["open"])
        self.assertNotIn("ghp_secret_token_1234", issue_call["url"])
        self.assertEqual(
            issue_call["headers"]["authorization"], "Bearer ghp_secret_token_1234"
        )

    # ---------- issue 转任务 ----------

    def test_13_issue_to_task_with_branch_prompt_and_meta(self):
        repo = self.make_git_repo()
        remote = self.create_remote()
        if self.log_path.exists():
            self.log_path.unlink()
        status, data = self.request(
            "/api/git/issue-to-task",
            "POST",
            {
                "remote_id": remote["id"],
                "number": 1,
                "dir": str(repo),
                "branch": True,
            },
        )
        self.assertEqual(status, 201, data)
        tid = data["task"]["id"]
        self.assertEqual(data["branch"], f"ar-{tid}")
        self.assertEqual(data["issue"]["number"], 1)
        self.assertEqual(data["issue"]["url"], "https://github.com/acme/demo/issues/1")

        # 建远程分支的调用确实发生了
        branch_calls = self.transport.calls("POST", "/git/refs")
        self.assertEqual(len(branch_calls), 1)
        self.assertEqual(branch_calls[0]["body"]["ref"], f"refs/heads/ar-{tid}")

        task = wait_task(self.db_path, tid)
        self.assertEqual(task["status"], "done", task)
        self.assertEqual(task["branch"], f"ar-{tid}")
        prompt = task["prompt"]
        self.assertIn("修复登录页报错", prompt)
        self.assertIn("登录页点登录时报 500", prompt)
        self.assertIn("https://github.com/acme/demo/issues/1", prompt)
        self.assertIn("完成后说明怎么验", prompt)
        self.assertTrue(task["session_id"])
        meta_issue = (task.get("meta") or {}).get("issue") or {}
        self.assertEqual(meta_issue.get("remote_id"), remote["id"])
        self.assertEqual(meta_issue.get("number"), 1)
        self.assertEqual(meta_issue.get("title"), "修复登录页报错")
        self.assertEqual(meta_issue.get("url"), "https://github.com/acme/demo/issues/1")

        entries = self.read_cli_log()
        self.assertTrue(entries)
        self.assertIn("修复登录页报错", entries[-1]["prompt"])
        self.assertIn("完成后说明怎么验", entries[-1]["prompt"])
        # 会话里也落了任务消息
        conn = db.connect(self.db_path)
        try:
            msgs = db.list_messages(conn, task["session_id"])
        finally:
            conn.close()
        self.assertTrue(any("修复登录页报错" in m["content"] for m in msgs))

    def test_13b_issue_to_task_without_branch_skips_branch_api(self):
        repo = self.make_git_repo()
        remote = self.create_remote()
        status, data = self.request(
            "/api/git/issue-to-task",
            "POST",
            {"remote_id": remote["id"], "number": 2, "dir": str(repo)},
        )
        self.assertEqual(status, 201, data)
        self.assertEqual(data["branch"], "")
        self.assertEqual(self.transport.calls("POST", "/git/refs"), [])
        task = wait_task(self.db_path, data["task"]["id"])
        self.assertEqual(task["status"], "done", task)
        self.assertIn("补充文档", task["prompt"])
        self.assertIn("README 缺安装说明", task["prompt"])

    # ---------- PR 草稿与创建 ----------

    def test_14_pr_draft_editable_and_create_requires_confirm(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        self.assertEqual(task["status"], "done", task)
        remote = self.create_remote()
        self.transport.requests.clear()

        status, draft = self.request(
            "/api/git/pr-draft", "POST", {"task_id": task["id"]}
        )
        self.assertEqual(status, 200, draft)
        self.assertRegex(draft["title"], CJK_RE)
        self.assertRegex(draft["body"], CJK_RE)
        self.assertIn("README.md", draft["body"])
        self.assertIn("改动", draft["body"])
        self.assertIn("验证方式", draft["body"])
        self.assertEqual(draft["source"], "local")
        # 草稿不触发网络
        self.assertEqual(self.transport.requests, [])

        # 注入假模型润色
        self.server.git_model_fn = lambda prompt: "润色后的标题\n\n润色后的正文（README.md）"
        try:
            status, polished = self.request(
                "/api/git/pr-draft", "POST", {"task_id": task["id"]}
            )
        finally:
            self.server.git_model_fn = None
        self.assertEqual(status, 200, polished)
        self.assertEqual(polished["source"], "model")
        self.assertEqual(polished["title"], "润色后的标题")

        # 缺 confirm 被拒，且不调 transport
        status, denied = self.request(
            "/api/git/pr",
            "POST",
            {"task_id": task["id"], "title": "标题", "body": "正文"},
        )
        self.assertEqual(status, 400, denied)
        self.assertIn("需要确认", denied["error"])
        self.assertRegex(denied["error"], CJK_RE)
        self.assertEqual(self.transport.calls("POST", "/pulls"), [])

        status, denied2 = self.request(
            "/api/git/pr",
            "POST",
            {"task_id": task["id"], "title": "标题", "body": "正文", "confirm": False},
        )
        self.assertEqual(status, 400, denied2)
        self.assertIn("需要确认", denied2["error"])
        self.assertEqual(self.transport.calls("POST", "/pulls"), [])

        # 带 confirm=true 才真的创建 PR
        status, created = self.request(
            "/api/git/pr",
            "POST",
            {
                "task_id": task["id"],
                "title": polished["title"],
                "body": polished["body"],
                "confirm": True,
            },
        )
        self.assertEqual(status, 201, created)
        self.assertEqual(created["url"], self.service.pr_url)
        self.assertEqual(created["branch"], task["branch"])
        pulls = self.transport.calls("POST", "/pulls")
        self.assertEqual(len(pulls), 1)
        self.assertEqual(pulls[0]["body"]["head"], task["branch"])
        self.assertEqual(pulls[0]["body"]["base"], "main")
        self.assertEqual(pulls[0]["body"]["title"], "润色后的标题")
        self.assertNotIn("ghp_secret_token_1234", json.dumps(created, ensure_ascii=False))

    def test_14b_branch_endpoint_creates_task_branch(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        self.create_remote()
        self.transport.requests.clear()
        status, data = self.request(
            "/api/git/branch", "POST", {"task_id": task["id"]}
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["branch"], task["branch"])
        calls = self.transport.calls("POST", "/git/refs")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["body"]["ref"], f"refs/heads/{task['branch']}")

    # ---------- CI 查询与失败续跑 ----------

    def test_15_ci_failure_summary_and_send_resumes_same_cli_session(self):
        repo = self.make_git_repo()
        conn = db.connect(self.db_path)
        try:
            sid = db.create_session(conn, "CI 会话")
        finally:
            conn.close()
        task = self.run_cli_task("写文件 README.md", repo, session_id=sid)
        self.create_remote()
        self.transport.requests.clear()

        status, ci = self.request("/api/git/ci?task_id=" + task["id"])
        self.assertEqual(status, 200, ci)
        self.assertEqual(ci["state"], "failure")
        self.assertTrue(ci["failed_jobs"])
        self.assertEqual(ci["failed_jobs"][0]["name"], "测试")
        self.assertIn("期望 1 实际 2", ci["failed_jobs"][0]["tail"])
        self.assertRegex(ci["summary"], CJK_RE)
        self.assertEqual(ci["branch"], task["branch"])

        if self.log_path.exists():
            self.log_path.unlink()
        status, sent = self.request(
            "/api/git/ci/send", "POST", {"task_id": task["id"]}
        )
        self.assertEqual(status, 201, sent)
        self.assertTrue(sent["resumed"])
        self.assertIn("期望 1 实际 2", sent["summary"])
        new_tid = sent["task_id"]
        self.assertNotEqual(new_tid, task["id"])

        followup = wait_task(self.db_path, new_tid)
        # fake_cli 见到「失败」关键字会按失败场景退出，这里只要求任务真的被派起来并结束
        self.assertIn(followup["status"], ("done", "failed"), followup)
        self.assertEqual(followup["kind"], "review")
        self.assertEqual(followup["parent_id"], task["id"])
        self.assertEqual(
            str(Path(followup["workdir"]).resolve()),
            str(Path(task["workdir"]).resolve()),
        )

        entries = self.read_cli_log()
        self.assertTrue(entries)
        last = entries[-1]
        self.assertIn("--continue", last["argv"])
        self.assertIn("CI 失败了", last["prompt"])
        self.assertIn("期望 1 实际 2", last["prompt"])

        # 失败摘要也写进了原会话消息
        conn = db.connect(self.db_path)
        try:
            msgs = db.list_messages(conn, sid)
        finally:
            conn.close()
        self.assertTrue(any("CI 失败了" in m["content"] for m in msgs))
        self.assertTrue(any("期望 1 实际 2" in m["content"] for m in msgs))

    def test_15b_ci_success_cannot_send_back_and_gitee_unsupported(self):
        repo = self.make_git_repo()
        task = self.run_cli_task("写文件 README.md", repo)
        self.create_remote()
        self.service.ci_mode = "success"
        status, ci = self.request("/api/git/ci?task_id=" + task["id"])
        self.assertEqual(status, 200, ci)
        self.assertEqual(ci["state"], "success")
        status, denied = self.request(
            "/api/git/ci/send", "POST", {"task_id": task["id"]}
        )
        self.assertEqual(status, 400, denied)
        self.assertIn("没有失败", denied["error"])

        # Gitee 不支持查 CI：接口返回中文说明，不报错
        conn = db.connect(self.db_path)
        try:
            for r in db.list_git_remotes(conn):
                db.delete_git_remote(conn, r["id"])
        finally:
            conn.close()
        gitee = self.create_remote(platform="gitee", token="gitee_token_1234")
        status, gci = self.request("/api/git/ci?task_id=" + task["id"])
        self.assertEqual(status, 200, gci)
        self.assertEqual(gci["state"], "unsupported")
        self.assertIn("该平台不支持查 CI", gci["summary"])
        status, gsend = self.request(
            "/api/git/ci/send", "POST", {"task_id": task["id"]}
        )
        self.assertEqual(status, 400, gsend)
        self.assertIn("不支持", gsend["error"])

    # ---------- 令牌不泄露到接口与日志 ----------

    def test_16_token_never_in_api_response_or_logs(self):
        token = "ghp_very_secret_token_2468"
        remote = self.create_remote(token=token)
        # 触发一次带令牌的错误响应（假的远端把令牌原样回显）
        self.service.auth_error_body = {"message": f"Bad token {token}"}
        status, err = self.request("/api/git/issues?remote_id=" + remote["id"])
        self.assertGreaterEqual(status, 400)
        self.assertRegex(err.get("error", ""), CJK_RE)
        self.assertNotIn(token, err["error"])
        self.assertIn("****2468", err["error"])

        status, test_res = self.request("/api/git/test", "POST", {"id": remote["id"]})
        self.assertEqual(status, 200, test_res)
        self.assertFalse(test_res["ok"])
        self.assertNotIn(token, test_res["message"])

        status, listed = self.request("/api/git/remotes")
        self.assertNotIn(token, json.dumps(listed, ensure_ascii=False))

        logs.shutdown_logging()
        log_text = self.git_log.read_text(encoding="utf-8") if self.git_log.exists() else ""
        self.assertNotIn(token, log_text)
        # 日志里最多出现打码后的最后 4 位
        self.assertIn("****2468", log_text)

    # ---------- 参数错误中文报错 ----------

    def test_17_bad_params_return_chinese_errors(self):
        remote = self.create_remote()
        cases = [
            ("POST", "/api/git/remotes", {}, 400),
            ("POST", "/api/git/remotes", {"platform": "svn", "owner": "a", "repo": "b"}, 400),
            ("POST", "/api/git/remotes", {"platform": "github", "owner": "", "repo": "b"}, 400),
            ("POST", "/api/git/remotes", {"platform": "github", "owner": "a/b", "repo": "b"}, 400),
            ("POST", "/api/git/remotes", {
                "platform": "github", "owner": "a", "repo": "b", "token": 123
            }, 400),
            ("POST", "/api/git/remotes", {
                "platform": "github", "owner": "a", "repo": "b", "base_url": "ftp://x"
            }, 400),
            ("POST", "/api/git/remotes", {"id": "r_nope", "owner": "a"}, 404),
            ("DELETE", "/api/git/remotes", None, 400),
            ("DELETE", "/api/git/remotes?id=r_nope", None, 404),
            ("POST", "/api/git/test", {}, 400),
            ("POST", "/api/git/test", {"id": "r_nope"}, 404),
            ("GET", "/api/git/issues", None, 400),
            ("GET", "/api/git/issues?remote_id=" + remote["id"] + "&state=%E7%9E%8E%E5%86%99", None, 400),
            ("GET", "/api/git/issues?remote_id=r_nope", None, 404),
            ("POST", "/api/git/issue-to-task", {}, 400),
            ("POST", "/api/git/issue-to-task", {
                "remote_id": remote["id"], "number": "abc"
            }, 400),
            ("POST", "/api/git/issue-to-task", {
                "remote_id": remote["id"], "number": 0
            }, 400),
            ("POST", "/api/git/issue-to-task", {"remote_id": "r_nope", "number": 1}, 404),
            ("POST", "/api/git/branch", {}, 400),
            ("POST", "/api/git/pr-draft", {}, 400),
            ("POST", "/api/git/pr-draft", {"task_id": "t_nope"}, 404),
            ("POST", "/api/git/pr", {}, 400),
            ("POST", "/api/git/pr", {"task_id": "t_nope", "title": "x", "confirm": True}, 404),
            ("GET", "/api/git/ci", None, 400),
            ("GET", "/api/git/ci?task_id=t_nope", None, 404),
            ("POST", "/api/git/ci/send", {}, 400),
            ("POST", "/api/git/ci/send", {"task_id": "t_nope"}, 404),
        ]
        for method, path, payload, expected in cases:
            with self.subTest(method=method, path=path, payload=payload):
                status, data = self.request(path, method, payload)
                self.assertEqual(status, expected, data)
                self.assertRegex(data.get("error", ""), CJK_RE)

    # ---------- 迁移 7 不丢数据 ----------

    def test_18_migrate_old_db_to_v7_keeps_data(self):
        old_path = self.home / "old.db"
        conn = sqlite3.connect(str(old_path))
        conn.row_factory = sqlite3.Row
        try:
            for ver, sql in db.MIGRATIONS:
                if ver > 6:
                    break
                conn.executescript(sql)
                conn.execute(f"PRAGMA user_version = {ver}")
            conn.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?)",
                ("s_old", "老会话", 1000, 1000),
            )
            conn.execute(
                "INSERT INTO messages(id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                ("m_old", "s_old", "user", "老消息", 1001),
            )
            conn.execute(
                "INSERT INTO tasks(id, session_id, title, prompt, status, created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("t_old", "s_old", "老任务", "老任务内容", "done", 1002),
            )
            conn.execute(
                "INSERT INTO review_notes(id, task_id, file, line, side, text, created)"
                " VALUES(?,?,?,?,?,?,?)",
                ("n_old", "t_old", "a.py", 2, "new", "老批注", 1003),
            )
            conn.commit()
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 6)
        finally:
            conn.close()

        upgraded = db.connect(old_path)
        try:
            self.assertEqual(db.schema_version(upgraded), db.MIGRATIONS[-1][0])
            self.assertEqual(db.get_task(upgraded, "t_old")["title"], "老任务")
            self.assertEqual(db.get_session(upgraded, "s_old")["title"], "老会话")
            self.assertEqual(db.list_messages(upgraded, "s_old")[0]["content"], "老消息")
            self.assertEqual(db.list_review_notes(upgraded, "t_old")[0]["text"], "老批注")
            tables = {
                r["name"]
                for r in upgraded.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("git_remotes", tables)
            rid = db.create_git_remote(
                upgraded,
                "github",
                "https://api.github.com",
                "acme",
                "demo",
                token_ref="git:r_test",
                default_branch="main",
            )
            remote = db.get_git_remote(upgraded, rid)
            self.assertEqual(remote["owner"], "acme")
            self.assertEqual(remote["token_ref"], "git:r_test")
            self.assertTrue(db.update_git_remote(upgraded, rid, repo="demo2"))
            self.assertEqual(db.get_git_remote(upgraded, rid)["repo"], "demo2")
            self.assertEqual(len(db.list_git_remotes(upgraded)), 1)
            self.assertTrue(db.delete_git_remote(upgraded, rid))
            self.assertIsNone(db.get_git_remote(upgraded, rid))
        finally:
            upgraded.close()


def remote_token_ref(remote_id: str) -> str:
    return git_hosts.token_ref_for(remote_id)


if __name__ == "__main__":
    unittest.main()
