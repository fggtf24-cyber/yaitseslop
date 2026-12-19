@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>&1 || (echo Нужен Python 3.10+: https://www.python.org/downloads/ & pause & exit /b 1)
where ffprobe >nul 2>&1 || (echo Ставлю ffmpeg... & winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements || (echo Не вышло поставить ffmpeg & pause & exit /b 1) & echo Перезапусти Яйцеслоп, чтобы подхватился ffmpeg & pause & exit /b 0)
py -c "import webview; from PIL import features; assert features.check('avif')" 2>nul || (echo Ставлю библиотеки... & py -m pip install --user -r requirements.txt || (pause & exit /b 1))
start "" pyw app.py
