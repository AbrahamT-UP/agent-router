@echo off
setlocal EnableExtensions
chcp 65001 >nul
rem ============================================================
rem T20 Windows 打包脚本：建临时 venv - 装依赖 - PyInstaller - dist\agent-router.exe
rem 每一步出错都会停下并打印中文提示。
rem 用法：在 Windows 上双击或运行 packaging\build_win.bat
rem ============================================================
set "ROOT=%~dp0.."
pushd "%ROOT%"
if errorlevel 1 (
  echo 出错：进不去仓库根目录 "%ROOT%"
  exit /b 1
)

set "VENV=%TEMP%\agent-router-build-venv"

echo [1/4] 创建临时虚拟环境：%VENV%
if exist "%VENV%" rmdir /s /q "%VENV%"
python -m venv "%VENV%"
if errorlevel 1 (
  echo 出错：创建虚拟环境失败，请先安装 Python 3.11 及以上版本并加入 PATH。
  popd
  exit /b 1
)
call "%VENV%\Scripts\activate.bat"
if errorlevel 1 (
  echo 出错：激活虚拟环境失败。
  popd
  exit /b 1
)

echo [2/4] 安装打包依赖（packaging\requirements-pack.txt）...
rem 国内默认走清华镜像，装得快；连不上可以删掉这行换官方源
if not defined PIP_INDEX_URL set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
python -m pip install --upgrade pip
if errorlevel 1 (
  echo 出错：升级 pip 失败，请检查网络。
  popd
  exit /b 1
)
python -m pip install -r packaging\requirements-pack.txt
if errorlevel 1 (
  echo 出错：安装打包依赖失败，请检查网络或 requirements-pack.txt。
  popd
  exit /b 1
)
echo [2/4] 顺带装 PDF 能力（pymupdf、pdf2docx；装不上也能打包，只是 PDF 编辑会提示缺引擎）
python -m pip install pymupdf pdf2docx

echo [3/4] 运行 PyInstaller（packaging\ar.spec）...
python -m PyInstaller packaging\ar.spec --noconfirm --clean --distpath dist --workpath build\pyinstaller
if errorlevel 1 (
  echo 出错：PyInstaller 打包失败，请看上面的报错。
  popd
  exit /b 1
)

echo [4/4] 检查产物并拷到 dist\agent-router.exe ...
if not exist "dist\agent-router.exe" (
  if exist "packaging\dist\agent-router.exe" copy /y "packaging\dist\agent-router.exe" "dist\agent-router.exe" >nul
)
if not exist "dist\agent-router.exe" (
  echo 出错：没有找到 dist\agent-router.exe，打包没有成功。
  popd
  exit /b 1
)
echo 打包完成：%ROOT%\dist\agent-router.exe
call deactivate >nul 2>nul
popd
endlocal
exit /b 0
