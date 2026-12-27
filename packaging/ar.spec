# -*- mode: python ; coding: utf-8 -*-
# T20 PyInstaller 打包配置：单文件 exe，入口是 launcher，名字 agent-router。
# 用法（在仓库根目录）：python -m PyInstaller packaging/ar.spec --noconfirm --clean

import importlib.util
import sys
from pathlib import Path

# SPECPATH 是 packaging/ 目录；上一级就是仓库根目录
ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PyInstaller.utils.hooks import collect_submodules

# 把网页静态文件打进包里；运行时 web.WEB_DIR 会指向解包后的 agent_router/web
datas = [
    (str(SRC / "agent_router" / "web"), "agent_router/web"),
]

# 项目自己的模块全部带上（web 接口/向导/更新/启动器在运行时按名字导入）
hiddenimports = collect_submodules("agent_router")

# 可选依赖：装了就一起打进去，没装跳过，不影响打包
for _mod in (
    "webview", "pystray", "PIL", "PIL.Image", "PIL.ImageDraw",
    # T28：PDF 用 PyMuPDF，PDF→Word 用 pdf2docx（都装了才打进去，没装照样能打包）
    "pymupdf", "fitz", "pdf2docx", "docx", "cv2", "numpy", "fontTools", "fontTools.ttLib",
):
    try:
        if importlib.util.find_spec(_mod) is not None:
            hiddenimports.append(_mod)
    except Exception:
        pass

a = Analysis(
    [str(SRC / "agent_router" / "launcher.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="agent-router",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
