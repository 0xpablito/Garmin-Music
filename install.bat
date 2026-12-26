@echo off
title Installation GarminYTM Sync
cd /d "%~dp0"

echo [1/3] Creation de l'environnement Python...
python -m venv .venv
if errorlevel 1 (
    echo Erreur : Python 3.10+ est requis. Installe-le depuis https://python.org
    pause
    exit /b 1
)

echo [2/3] Installation des dependances...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\pip.exe" install -r requirements.txt

echo [3/3] Creation du raccourci Bureau GarminYTM Sync...
powershell -NoProfile -Command "$wsh = New-Object -ComObject WScript.Shell; $desk = [Environment]::GetFolderPath('Desktop'); $sc = $wsh.CreateShortcut((Join-Path $desk 'GarminYTM Sync.lnk')); $sc.TargetPath = (Join-Path '%~dp0' '.venv\Scripts\pythonw.exe'); $sc.Arguments = '\"' + (Join-Path '%~dp0' 'desktop_app.py') + '\"'; $sc.WorkingDirectory = '%~dp0'; $sc.IconLocation = (Join-Path '%~dp0' 'assets\app.ico'); $sc.Save()"

echo.
echo Installation terminee ! Double-clique sur "GarminYTM Sync" sur ton Bureau.
pause
