@echo off
rem LCSAY 便携版一键安装：复制到 %LOCALAPPDATA%\Programs\LCSAY、建快捷方式、可选下载模型。
rem 直接双击即可；不想安装就用绿色模式直接运行同目录的 LCSAY.exe。
setlocal
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 (
  echo.
  echo 安装未完成，请把上面的信息发给开发者。
  pause
)
endlocal
