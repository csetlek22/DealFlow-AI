#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
exec powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File ./Start-DealFlow.ps1 -ClassifyInbox -OpenBrowser
