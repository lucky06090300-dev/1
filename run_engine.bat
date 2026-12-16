@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
rem 本地计划任务是云端失败时的"迟到兜底"：05:58 启动但等到 06:15 再抢，
rem 避免和 GitHub 云端 06:00:00 同时登录同一账号（异地并发登录容易被风控顶掉）
set "START_AT=06:15"
set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
"%PYW%" main.py -m engine >> engine.log 2>&1
