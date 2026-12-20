@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] 未找到 .venv 虚拟环境，请先运行 install.cmd 安装依赖。
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -c "import PyInstaller" 2>nul
if errorlevel 1 (
    echo [INFO] 正在安装 PyInstaller...
    ".venv\Scripts\python.exe" -m pip install pyinstaller
    if errorlevel 1 (
        echo [ERROR] PyInstaller 安装失败，请检查网络连接。
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" "scripts\package_release.py"
if errorlevel 1 (
    echo [ERROR] 打包流程失败，请检查上方报错信息。
    pause
    exit /b 1
)

echo.
echo [SUCCESS] 便携绿色版已生成：dist\TDE_Win64_Portable.zip
echo           可直接上传至 GitHub Releases 或解压运行 dist\TDE\TDE.exe
pause
