"""T17 验收：代码地图（扫描建图、证据等级、增量、离线网页、报告、查询、接口、CLI）。

全部不联网、不依赖 tree-sitter：没装时走内置正则解析器；装了则同时验证 EXTRACTED。
"""

from __future__ import annotations

import gc
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")

from agent_router import codemap, web  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SMALL_HINT = "项目不大，不必开图，直接看代码更快"

APP_PY = """from utils import helper

class Greeter:
    def greet(self, name):
        return helper(name)

def main():
    g = Greeter()
    g.greet("world")
    return helper("main")
"""

UTILS_PY = """def helper(value):
    return value.strip()
"""

UI_JS = """import { helper } from "./utils.js";

class Widget {
  render(text) {
    return helper(text);
  }
}

function boot() {
  const w = new Widget();
  w.render("hi");
  return helper("boot");
}
"""

UTILS_JS = """export function helper(value) {
  return String(value).trim();
}
"""

CYC_A_PY = """from cyc_b import b_func

def a_func():
    return b_func()
"""

CYC_B_PY = """from cyc_a import a_func

def b_func():
    return a_func()
"""


def write_sample_project(root: Path, with_cycle: bool = True) -> None:
    (root / "web").mkdir(parents=True, exist_ok=True)
    (root / "app.py").write_text(APP_PY, encoding="utf-8")
    (root / "utils.py").write_text(UTILS_PY, encoding="utf-8")
    (root / "web" / "ui.js").write_text(UI_JS, encoding="utf-8")
    (root / "web" / "utils.js").write_text(UTILS_JS, encoding="utf-8")
    if with_cycle:
        (root / "cyc_a.py").write_text(CYC_A_PY, encoding="utf-8")
        (root / "cyc_b.py").write_text(CYC_B_PY, encoding="utf-8")


def has_chinese(text: str) -> bool:
    return bool(re.search(r"[一-鿿]", text or ""))


class CodemapEnvMixin:
    """每个用例用独立的临时数据目录，互不污染。"""

    def _setup_home(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_root = Path(self._tmp.name)
        self.home = self.tmp_root / "home"
        self.home.mkdir()
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        self.project = self.tmp_root / "sample"
        self.project.mkdir()
        write_sample_project(self.project)

    def _teardown_home(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self._tmp.cleanup()

    def _force_regex(self):
        """临时强制走内置正则解析器。"""
        old = os.environ.get("AGENT_ROUTER_CODEMAP_PARSER")
        os.environ["AGENT_ROUTER_CODEMAP_PARSER"] = "regex"

        def restore():
            if old is None:
                os.environ.pop("AGENT_ROUTER_CODEMAP_PARSER", None)
            else:
                os.environ["AGENT_ROUTER_CODEMAP_PARSER"] = old

        return restore


class CodemapBuildTest(unittest.TestCase, CodemapEnvMixin):
    def setUp(self):
        self._setup_home()

    def tearDown(self):
        self._teardown_home()

    def _build(self, **kwargs):
        return codemap.build_map(self.project, **kwargs)

    def _graph(self, result):
        return json.loads(Path(result["graph_json"]).read_text(encoding="utf-8"))

    def _find_node(self, graph, name, kind=None, file=None):
        for n in graph["nodes"]:
            if n.get("name") != name:
                continue
            if kind and n.get("kind") != kind:
                continue
            if file and n.get("file") != file:
                continue
            return n
        return None

    # ① 定义与行号准确
    def test_definitions_and_line_numbers(self):
        result = self._build()
        graph = self._graph(result)
        greeter = self._find_node(graph, "Greeter", "class", "app.py")
        self.assertIsNotNone(greeter)
        self.assertEqual((greeter["start_line"], greeter["end_line"]), (3, 5))
        self.assertEqual(greeter["lang"], "python")

        greet = self._find_node(graph, "greet", "function", "app.py")
        self.assertIsNotNone(greet)
        self.assertEqual((greet["start_line"], greet["end_line"]), (4, 5))
        self.assertEqual(greet.get("qualname"), "Greeter.greet")

        main = self._find_node(graph, "main", "function", "app.py")
        self.assertIsNotNone(main)
        self.assertEqual((main["start_line"], main["end_line"]), (7, 10))

        helper_py = self._find_node(graph, "helper", "function", "utils.py")
        self.assertIsNotNone(helper_py)
        self.assertEqual((helper_py["start_line"], helper_py["end_line"]), (1, 2))

        widget = self._find_node(graph, "Widget", "class", "web/ui.js")
        self.assertIsNotNone(widget)
        self.assertEqual((widget["start_line"], widget["end_line"]), (3, 7))

        render = self._find_node(graph, "render", "function", "web/ui.js")
        self.assertIsNotNone(render)
        self.assertEqual((render["start_line"], render["end_line"]), (4, 6))
        self.assertEqual(render.get("qualname"), "Widget.render")

        boot = self._find_node(graph, "boot", "function", "web/ui.js")
        self.assertIsNotNone(boot)
        self.assertEqual((boot["start_line"], boot["end_line"]), (9, 13))

        helper_js = self._find_node(graph, "helper", "function", "web/utils.js")
        self.assertIsNotNone(helper_js)
        self.assertEqual((helper_js["start_line"], helper_js["end_line"]), (1, 3))

        # 每个节点都必须带齐规定的字段
        for n in graph["nodes"]:
            for key in ("id", "kind", "name", "file", "start_line", "end_line", "lang"):
                self.assertIn(key, n)
            self.assertIn(n["kind"], ("function", "class", "file", "module"))

    # ② 调用边、import 边
    def test_call_and_import_edges(self):
        result = self._build()
        graph = self._graph(result)
        ids = {n["id"]: n for n in graph["nodes"]}
        main = self._find_node(graph, "main", "function", "app.py")
        helper_py = self._find_node(graph, "helper", "function", "utils.py")
        greet = self._find_node(graph, "greet", "function", "app.py")
        boot = self._find_node(graph, "boot", "function", "web/ui.js")
        helper_js = self._find_node(graph, "helper", "function", "web/utils.js")
        render = self._find_node(graph, "render", "function", "web/ui.js")

        call_edges = [e for e in graph["edges"] if e["kind"] == "calls"]
        import_edges = [e for e in graph["edges"] if e["kind"] == "imports"]
        define_edges = [e for e in graph["edges"] if e["kind"] == "defines"]
        self.assertTrue(call_edges)
        self.assertTrue(import_edges)
        self.assertTrue(define_edges)

        def has_call(src_node, dst_node, line):
            return any(
                e["from"] == src_node["id"]
                and e["to"] == dst_node["id"]
                and e["line"] == line
                for e in call_edges
            )

        self.assertTrue(has_call(main, helper_py, 10))
        self.assertTrue(has_call(greet, helper_py, 5))
        self.assertTrue(has_call(boot, helper_js, 12))
        self.assertTrue(has_call(boot, render, 11))
        self.assertTrue(has_call(boot, self._find_node(graph, "Widget", "class", "web/ui.js"), 10))

        # import 边：app.py -> utils.py，web/ui.js -> web/utils.js
        imp_pairs = {(e["from"], e["to"]) for e in import_edges}
        self.assertIn(("file:app.py", "file:utils.py"), imp_pairs)
        self.assertIn(("file:web/ui.js", "file:web/utils.js"), imp_pairs)
        imp_edge = next(e for e in import_edges if e["file"] == "app.py")
        self.assertEqual(imp_edge["line"], 1)
        self.assertIn("file:app.py", ids)
        self.assertIn("file:web/ui.js", ids)

        # 每条边字段齐全
        for e in graph["edges"]:
            for key in ("from", "to", "kind", "file", "line", "label"):
                self.assertIn(key, e)
            self.assertIn(e["kind"], ("calls", "imports", "defines", "extends"))
            self.assertIn(e["label"], ("EXTRACTED", "INFERRED", "AMBIGUOUS"))

    # ③ 证据等级标注
    def test_evidence_labels(self):
        result = self._build()
        graph = self._graph(result)
        labels = {e["label"] for e in graph["edges"]}
        if codemap.treesitter_available():
            self.assertIn("EXTRACTED", labels)
        else:
            self.assertTrue(labels <= {"INFERRED", "AMBIGUOUS"})
            self.assertIn("INFERRED", labels)
            self.assertNotIn("EXTRACTED", labels)

        # 强制走正则时一定全是 INFERRED / AMBIGUOUS
        restore = self._force_regex()
        try:
            res2 = codemap.build_map(self.project, force=True)
            graph2 = self._graph(res2)
            labels2 = {e["label"] for e in graph2["edges"]}
            self.assertIn("INFERRED", labels2)
            self.assertNotIn("EXTRACTED", labels2)
        finally:
            restore()

    def test_ambiguous_call_is_marked(self):
        restore = self._force_regex()
        try:
            amb = self.tmp_root / "amb"
            amb.mkdir()
            (amb / "p1.py").write_text("def dup():\n    return 1\n", encoding="utf-8")
            (amb / "p2.py").write_text("def dup():\n    return 2\n", encoding="utf-8")
            (amb / "p3.py").write_text("def caller():\n    return dup()\n", encoding="utf-8")
            result = codemap.build_map(amb, force=True)
            graph = self._graph(result)
            amb_edges = [
                e
                for e in graph["edges"]
                if e["kind"] == "calls" and e["label"] == "AMBIGUOUS"
            ]
            self.assertTrue(amb_edges, "同名多处应该标 AMBIGUOUS")
            caller = self._find_node(graph, "caller", "function", "p3.py")
            self.assertTrue(any(e["from"] == caller["id"] for e in amb_edges))
        finally:
            restore()

    # ④ 增量更新
    def test_incremental_reparse_and_delete(self):
        first = self._build()
        self.assertEqual(first["parsed"], 6)
        self.assertEqual(first["reused"], 0)
        self.assertIn("重解析 6 个、复用 0 个", first["message"])

        second = self._build()
        self.assertEqual(second["parsed"], 0)
        self.assertEqual(second["reused"], 6)
        self.assertIn("重解析 0 个、复用 6 个", second["message"])

        # 缓存记录 mtime + size + sha1
        cache = json.loads((Path(first["output_dir"]) / "cache.json").read_text(encoding="utf-8"))
        entry = cache["files"]["app.py"]
        for key in ("mtime_ns", "size", "sha1"):
            self.assertIn(key, entry)
        self.assertEqual(len(entry["sha1"]), 40)

        # 改一个文件：只重解析 1 个
        app = self.project / "app.py"
        app.write_text(APP_PY + "\n# 加一行注释，触发增量重解析\n", encoding="utf-8")
        third = self._build()
        self.assertEqual(third["parsed"], 1)
        self.assertEqual(third["reused"], 5)
        self.assertIn("重解析 1 个、复用 5 个", third["message"])

        # 删一个文件：图里对应节点和边都消失
        (self.project / "web" / "utils.js").unlink()
        fourth = self._build()
        self.assertEqual(fourth["reused"], 5)
        graph = self._graph(fourth)
        files = {n["file"] for n in graph["nodes"] if n["kind"] == "file"}
        self.assertNotIn("web/utils.js", files)
        self.assertFalse(any(n.get("file") == "web/utils.js" for n in graph["nodes"]))
        self.assertFalse(any(e.get("file") == "web/utils.js" for e in graph["edges"]))

    # ⑤ graph.json 结构 + graph.html
    def test_graph_files_and_offline_html(self):
        result = self._build()
        data_dir = Path(result["output_dir"])
        for name in ("graph.json", "graph.html", "report.md"):
            self.assertTrue((data_dir / name).is_file(), f"缺少产物 {name}")
        graph = self._graph(result)
        self.assertEqual(graph["project_dir"], str(self.project.resolve()))
        self.assertEqual(graph["parser"], "tree-sitter" if codemap.treesitter_available() else "regex")
        self.assertIn("summary", graph)
        self.assertEqual(graph["summary"]["nodes"], len(graph["nodes"]))
        self.assertEqual(graph["summary"]["edges"], len(graph["edges"]))
        self.assertEqual(graph["small_project"], True)

        html_text = (data_dir / "graph.html").read_text(encoding="utf-8")
        self.assertIn("<canvas", html_text)
        self.assertIn("Greeter", html_text)
        self.assertIn("main", html_text)
        self.assertIn("boot", html_text)
        # 纯离线单文件：不允许任何外链/CDN
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)
        self.assertNotIn("//cdn", html_text.lower())
        self.assertNotRegex(html_text, r"<script[^>]+src=")
        self.assertNotRegex(html_text, r"<link[^>]+href=")

    # ⑥ report.md 统计
    def test_report_markdown_statistics(self):
        result = self._build()
        report = (Path(result["output_dir"]) / "report.md").read_text(encoding="utf-8")
        for keyword in (
            "文件数：6",
            "函数数",
            "最大的 10 个文件",
            "被调用最多的 10 个函数",
            "循环依赖",
            "web/ui.js",
            "app.py",
            "helper",
        ):
            self.assertIn(keyword, report)
        # 循环依赖里应该出现 cyc_a.py / cyc_b.py
        cycle_section = report.split("## 循环依赖", 1)[1]
        self.assertIn("cyc_a.py", cycle_section)
        self.assertIn("cyc_b.py", cycle_section)

    # ⑦ query / path / explain
    def test_query_path_explain(self):
        self._build()
        q = codemap.query("main", project_dir=self.project)
        self.assertTrue(q["found"])
        self.assertTrue(has_chinese(q["message"]))
        main_match = q["matches"][0]
        self.assertEqual(main_match["location"], "app.py:7")
        self.assertEqual(main_match["kind"], "函数")
        self.assertEqual(main_match["kind_raw"], "function")

        ex = codemap.explain("main", project_dir=self.project)
        self.assertTrue(ex["found"])
        self.assertIn("app.py:7", ex["text"])
        self.assertIn("函数", ex["text"])
        self.assertIn("被谁调用", ex["text"])
        self.assertIn("调用了谁", ex["text"])
        self.assertIn("helper", ex["text"])
        self.assertTrue(("EXTRACTED" in ex["text"]) or ("INFERRED" in ex["text"]))

        p = codemap.path("main", "helper", project_dir=self.project)
        self.assertTrue(p["found"])
        self.assertEqual(len(p["steps"]), 1)
        self.assertGreaterEqual(len(p["path"]), 2)
        self.assertIn("app.py:7", p["text"])
        self.assertIn("utils.py:1", p["text"])
        self.assertIn("调用", p["text"])

        # 不存在的符号要说人话
        miss = codemap.query("no_such_symbol_xyz", project_dir=self.project)
        self.assertFalse(miss["found"])
        self.assertTrue(has_chinese(miss["message"]))
        self.assertIn("没找到", miss["message"])
        miss_explain = codemap.explain("no_such_symbol_xyz", project_dir=self.project)
        self.assertFalse(miss_explain["found"])
        self.assertTrue(has_chinese(miss_explain["text"]))
        miss_path = codemap.path("main", "no_such_symbol_xyz", project_dir=self.project)
        self.assertFalse(miss_path["found"])
        self.assertTrue(has_chinese(miss_path["message"]))

    # ⑧ 小项目提示
    def test_small_project_hint(self):
        result = self._build()
        self.assertTrue(result["small_project"])
        self.assertEqual(result["hint"], SMALL_HINT)
        self.assertIn(SMALL_HINT, result["message_full"])
        graph = self._graph(result)
        self.assertEqual(graph["hint"], SMALL_HINT)
        self.assertIn(SMALL_HINT, (Path(result["output_dir"]) / "report.md").read_text(encoding="utf-8"))
        html_text = (Path(result["output_dir"]) / "graph.html").read_text(encoding="utf-8")
        self.assertIn(SMALL_HINT, html_text)

    # ⑩（不装 tree-sitter 不报错）
    def test_no_treesitter_forced_regex_does_not_crash(self):
        restore = self._force_regex()
        try:
            self.assertFalse(codemap.treesitter_available())
            result = codemap.build_map(self.project, force=True)
            self.assertTrue(result["ok"])
            self.assertEqual(result["parser"], "regex")
            self.assertFalse(result["treesitter"])
            graph = self._graph(result)
            self.assertTrue(graph["nodes"])
            self.assertNotIn("EXTRACTED", {e["label"] for e in graph["edges"]})
        finally:
            restore()


class CodemapWebApiTest(unittest.TestCase, CodemapEnvMixin):
    """⑨ 接口：build → 轮询 → list → search → query 全中文。"""

    def setUp(self):
        self._setup_home()
        self.db_path = self.home / "test.db"
        self.server = web.create_server("127.0.0.1", 0, db_path=self.db_path)
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        gc.collect()
        self._teardown_home()

    def _request(self, path: str, method: str = "GET", body: dict | None = None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            headers = {}
            payload = None
            if body is not None:
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def _json(self, path: str, method: str = "GET", body: dict | None = None):
        status, _headers, raw = self._request(path, method, body)
        data = json.loads(raw.decode("utf-8"))
        return status, data

    def test_build_poll_list_search_query_all_chinese(self):
        status, data = self._json("/api/map/build", "POST", {"dir": str(self.project)})
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        self.assertTrue(has_chinese(data.get("message", "")))
        build_id = data.get("build_id") or data.get("id")
        self.assertTrue(build_id)

        # 轮询进度
        done = None
        deadline = time.time() + 15
        while time.time() < deadline:
            status, poll = self._json(f"/api/map?id={build_id}")
            self.assertEqual(status, 200)
            self.assertTrue(has_chinese(poll.get("message", "")))
            self.assertIsInstance(poll.get("progress"), int)
            if poll.get("status") == "done":
                done = poll
                break
            if poll.get("status") == "failed":
                self.fail(f"后台构建失败：{poll.get('message')}")
            time.sleep(0.05)
        self.assertIsNotNone(done, "构建超时")
        self.assertEqual(done["progress"], 100)
        self.assertTrue(has_chinese(done["message"]))
        map_id = done.get("map_id") or (done.get("result") or {}).get("map_id")
        self.assertTrue(map_id)
        result = done.get("result") or {}
        self.assertIn("重解析", result.get("message", ""))
        self.assertTrue(result.get("hint") == SMALL_HINT)

        # list
        status, listing = self._json("/api/map/list")
        self.assertEqual(status, 200)
        self.assertTrue(has_chinese(listing.get("message", "")))
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["maps"][0]["id"], map_id)
        self.assertEqual(listing["maps"][0]["project_dir"], str(self.project.resolve()))

        # get 整张地图
        status, graph = self._json(f"/api/map?id={map_id}")
        self.assertEqual(status, 200)
        self.assertTrue(has_chinese(graph.get("message", "")))
        self.assertTrue(graph.get("nodes"))
        self.assertTrue(graph.get("edges"))
        self.assertTrue(graph.get("graph", {}).get("nodes"))

        # search
        status, searched = self._json(f"/api/map/search?q=main&id={map_id}")
        self.assertEqual(status, 200)
        self.assertTrue(has_chinese(searched.get("message", "")))
        self.assertTrue(searched.get("found"))
        self.assertTrue(any(m["name"] == "main" for m in searched["matches"]))
        self.assertEqual(searched["matches"][0]["location"], "app.py:7")

        # query symbol
        status, q = self._json(
            "/api/map/query", "POST", {"symbol": "helper", "id": map_id}
        )
        self.assertEqual(status, 200)
        self.assertTrue(has_chinese(q.get("message", "")))
        self.assertTrue(q.get("found"))
        self.assertEqual(q["matches"][0]["kind"], "函数")
        self.assertTrue(any("utils.py:1" in m["location"] for m in q["matches"]))

        # query path
        status, p = self._json(
            "/api/map/query", "POST", {"path": ["boot", "helper"], "id": map_id}
        )
        self.assertEqual(status, 200)
        self.assertTrue(p.get("found"))
        self.assertTrue(has_chinese(p.get("text", "")))
        self.assertIn("web/ui.js:9", p["text"])

        # query explain
        status, ex = self._json(
            "/api/map/query", "POST", {"explain": "main", "id": map_id}
        )
        self.assertEqual(status, 200)
        self.assertTrue(ex.get("found"))
        self.assertTrue(has_chinese(ex.get("text", "")))
        self.assertIn("app.py:7", ex["text"])

        # 默认不带 id 时退回最近一张地图
        status, q2 = self._json("/api/map/query", "POST", {"symbol": "main"})
        self.assertEqual(status, 200)
        self.assertTrue(q2.get("found"))

        # 报告接口是中文 markdown
        status, headers, raw = self._request(f"/api/map/report?id={map_id}")
        self.assertEqual(status, 200)
        report = raw.decode("utf-8")
        self.assertIn("文件数", report)
        self.assertIn("循环依赖", report)

        # 参数/目录错误也给中文
        status, err = self._json("/api/map/build", "POST", {"dir": str(self.tmp_root / "nope")})
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(err.get("error", "")))
        status, err = self._json("/api/map/query", "POST", {"id": map_id})
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(err.get("error", "")))
        status, err = self._json("/api/map?id=not-a-real-map-id")
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(err.get("error", "")))


class CodemapCliTest(unittest.TestCase, CodemapEnvMixin):
    """命令行入口 query / path / explain（中文 + 文件:行号）。"""

    def setUp(self):
        self._setup_home()

    def tearDown(self):
        self._teardown_home()

    def _run_cli(self, *args: str):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
        env["AGENT_ROUTER_HOME"] = str(self.home)
        env["AGENT_ROUTER_CODEMAP_PARSER"] = "regex"
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        return subprocess.run(
            [sys.executable, "-m", "agent_router.codemap", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env=env,
        )

    def test_cli_build_query_explain_path(self):
        build = self._run_cli("build", "--dir", str(self.project))
        self.assertEqual(build.returncode, 0, build.stderr + build.stdout)
        self.assertIn("重解析", build.stdout)
        self.assertIn("节点", build.stdout)
        self.assertIn(SMALL_HINT, build.stdout)

        query = self._run_cli("query", "main", "--dir", str(self.project))
        self.assertEqual(query.returncode, 0, query.stderr + query.stdout)
        self.assertIn("app.py:7", query.stdout)
        self.assertTrue(has_chinese(query.stdout))

        explain = self._run_cli("explain", "main", "--dir", str(self.project))
        self.assertEqual(explain.returncode, 0, explain.stderr + explain.stdout)
        self.assertIn("app.py:7", explain.stdout)
        self.assertIn("被谁调用", explain.stdout)
        self.assertIn("调用了谁", explain.stdout)

        path = self._run_cli("path", "main", "helper", "--dir", str(self.project))
        self.assertEqual(path.returncode, 0, path.stderr + path.stdout)
        self.assertIn("utils.py:1", path.stdout)
        self.assertIn("调用", path.stdout)

        missing = self._run_cli("query", "no_such_symbol_xyz", "--dir", str(self.project))
        self.assertEqual(missing.returncode, 1)
        self.assertIn("没找到", missing.stdout)


if __name__ == "__main__":
    unittest.main()
