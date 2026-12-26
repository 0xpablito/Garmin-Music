@echo off
title Arret GarminYTM Sync
echo Arret du serveur GarminYTM Sync et de Tailscale...
if exist "C:\Program Files\Tailscale\tailscale.exe" (
    "C:\Program Files\Tailscale\tailscale.exe" funnel reset >nul 2>&1
    "C:\Program Files\Tailscale\tailscale.exe" down >nul 2>&1
)
taskkill /F /IM tailscale-ipn.exe >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -in 'python.exe','pythonw.exe' -and $_.CommandLine -like '*GarminYTMSync*') -or ($_.Name -eq 'cloudflared.exe') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo GarminYTM Sync et Tailscale sont arretes.
timeout /t 2 >nul
