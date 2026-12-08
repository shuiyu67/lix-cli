@echo off
chcp 65001 >nul 2>&1
title Lix CLI - 构建 EXE

echo.
echo   ╔══════════════════════════════════════╗
echo   ║   Lix CLI EXE 构建脚本         ║
echo   ╚══════════════════════════════════════╝
echo.

:: 检测 Python
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10+
    pause
    exit /b 1
)

:: 安装 PyInstaller
echo [1/3] 安装 PyInstaller...
pip install pyinstaller --quiet
if %errorlevel% neq 0 (
    echo [错误] PyInstaller 安装失败
    pause
    exit /b 1
)

:: 编译 EXE
echo [2/3] 正在编译 launcher.exe ...
:: --collect-all rich  : rich 按 unicode 版本动态加载 _unicode_data，不收集会缺模块
:: --exclude-module ... : 启动器不碰图像/科学计算栈，排除后 131MB -> 约 40MB
pyinstaller --onefile --name launcher --clean --noconfirm --collect-all rich ^
 --exclude-module pygame --exclude-module OpenGL --exclude-module cv2 --exclude-module numpy ^
 --exclude-module tkinter --exclude-module matplotlib --exclude-module pandas --exclude-module scipy ^
 --exclude-module PIL --exclude-module sounddevice --exclude-module imageio --exclude-module IPython ^
 launcher.py
if %errorlevel% neq 0 (
    echo [错误] 编译失败
    pause
    exit /b 1
)

:: 完成
echo [3/3] 编译完成！
echo.
echo   EXE 位置: dist\launcher.exe
echo.
pause
