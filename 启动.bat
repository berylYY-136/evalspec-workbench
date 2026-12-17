@echo off
chcp 65001 >nul
title EvalSpec 评测工作台
cd /d "%~dp0"
echo.
echo   EvalSpec 评测工作台
echo   --------------------------------------------
echo   启动后浏览器会自动打开 http://127.0.0.1:8765
echo   用完关掉这个窗口，服务就停了。
echo.
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto run
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
:run
if not defined PY goto nopy
%PY% app.py
if errorlevel 1 goto failed
goto end
:nopy
echo.
echo   没有找到 Python。
echo   请先安装 Python 3.10 以上版本，安装第一步要勾选 Add Python to PATH。
echo   下载地址：https://www.python.org/downloads/
goto end
:failed
echo.
echo   服务异常退出，把上面的报错信息发给我。
:end
echo.
pause
