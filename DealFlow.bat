@echo off
setlocal
title DealFlow AI
echo DealFlow baslatiliyor. DeepSeek konu onerileri acik.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-DealFlow.ps1" -ClassifyInbox -OpenBrowser
if errorlevel 1 (
    echo DealFlow baslatilamadi. Yukaridaki hatayi kontrol edin.
    pause
    exit /b 1
)
