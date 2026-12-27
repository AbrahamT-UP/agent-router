#!/usr/bin/env python3
"""检查前端 JS 语法：外部 app.js 和 HTML 里的内联 <script> 都用 node --check 过一遍。

通过时打印 JS_OK，退出码 0；有语法错误时打印错误并以 1 退出。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "src" / "agent_router" / "web"

_SCRIPT_RE = re.compile(
    r"<script\b([^>]*)>(.*?)</script\s*>",
    re.IGNORECASE | re.DOTALL,
)


def _node() -> str | None:
    return shutil.which("node")


def _check_file(node: str, path: Path) -> tuple[bool, str]:
    proc = subprocess.run(
        [node, "--check", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if proc.returncode == 0:
        return True, ""
    return False, (proc.stderr or proc.stdout or "语法检查失败").strip()


def check_inline_js() -> int:
    node = _node()
    if not node:
        print("没找到 Node.js，没法检查前端 JS 语法")
        return 1
    errors: list[str] = []
    checked = 0

    js_files = sorted(WEB_DIR.glob("*.js"))
    if not js_files:
        print(f"没找到前端脚本：{WEB_DIR}")
        return 1
    for js_file in js_files:
        checked += 1
        ok, detail = _check_file(node, js_file)
        if not ok:
            errors.append(f"{js_file.name}：{detail}")

    html_files = sorted(WEB_DIR.glob("*.html"))
    with tempfile.TemporaryDirectory(prefix="agent_router_js_") as tmpdir:
        tmp_root = Path(tmpdir)
        for html_file in html_files:
            text = html_file.read_text(encoding="utf-8")
            for idx, match in enumerate(_SCRIPT_RE.finditer(text), 1):
                attrs = match.group(1) or ""
                body = match.group(2) or ""
                if re.search(r"\bsrc\s*=", attrs, re.IGNORECASE):
                    continue
                if re.search(r"\btype\s*=\s*[\"'](?!text/javascript)", attrs, re.IGNORECASE):
                    # 非 JS 类型（例如 JSON 模板）跳过
                    if "javascript" not in attrs.lower():
                        continue
                if not body.strip():
                    continue
                target = tmp_root / f"{html_file.stem}_inline_{idx}.js"
                target.write_text(body, encoding="utf-8")
                checked += 1
                ok, detail = _check_file(node, target)
                if not ok:
                    errors.append(f"{html_file.name} 第 {idx} 段内联脚本：{detail}")

    if errors:
        for item in errors:
            print(item)
        print("JS 语法检查失败")
        return 1
    print(f"已检查 {checked} 个脚本")
    print("JS_OK")
    return 0


if __name__ == "__main__":
    sys.exit(check_inline_js())
