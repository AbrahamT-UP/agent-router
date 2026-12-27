#!/usr/bin/env bash
# ============================================================
# T20 macOS 打包脚本：建临时 venv - 装依赖 - PyInstaller - dist/agent-router
# 每一步出错都会停下并打印中文提示。
# 用法：bash packaging/build_mac.sh
# ============================================================
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agent-router-build.XXXXXX")"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

echo "[1/4] 创建临时虚拟环境：$TMP_DIR/venv"
if ! "$PYTHON_BIN" -m venv "$TMP_DIR/venv"; then
  echo "出错：创建虚拟环境失败，请先安装 Python 3.11 及以上版本。"
  exit 1
fi
# shellcheck disable=SC1091
source "$TMP_DIR/venv/bin/activate"

echo "[2/4] 安装打包依赖（packaging/requirements-pack.txt）..."
if ! python -m pip install --upgrade pip; then
  echo "出错：升级 pip 失败，请检查网络。"
  exit 1
fi
if ! python -m pip install -r packaging/requirements-pack.txt; then
  echo "出错：安装打包依赖失败，请检查网络或 requirements-pack.txt。"
  exit 1
fi

echo "[3/4] 运行 PyInstaller（packaging/ar.spec）..."
if ! python -m PyInstaller packaging/ar.spec --noconfirm --clean --distpath dist --workpath build/pyinstaller; then
  echo "出错：PyInstaller 打包失败，请看上面的报错。"
  exit 1
fi

echo "[4/4] 检查产物并拷到 dist/agent-router ..."
if [ ! -f dist/agent-router ] && [ -f packaging/dist/agent-router ]; then
  cp packaging/dist/agent-router dist/agent-router
fi
if [ ! -f dist/agent-router ]; then
  echo "出错：没有找到 dist/agent-router，打包没有成功。"
  exit 1
fi
chmod +x dist/agent-router
echo "打包完成：$ROOT/dist/agent-router"
