@echo off
REM Launcher for smoke.ps1.
REM Windows blocks unsigned .ps1 files under the default policy, so this wrapper
REM starts a temporary PowerShell process with -ExecutionPolicy Bypass instead of
REM asking you to change the machine-wide setting.
REM
REM Usage:
REM   smoke.cmd
REM   smoke.cmd -Base http://127.0.0.1:8011
REM   smoke.cmd -Base http://127.0.0.1:8012 -Token your-token
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0smoke.ps1" %*
exit /b %ERRORLEVEL%
