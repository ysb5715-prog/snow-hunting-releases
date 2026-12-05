@echo off
setlocal
cd /d "%~dp0" || goto failed
if not exist "dataset\snow.yaml" goto failed
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -c "import ultralytics" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install ultralytics || goto failed
)
".venv\Scripts\yolo.exe" detect train model=yolo26n.pt "data=%~dp0dataset\snow.yaml" epochs=30 imgsz=960 batch=2 workers=0 "project=%~dp0runs" name=pilot
if errorlevel 1 goto failed
echo Training complete. See the output folder printed above.
pause
exit /b 0

:failed
echo Setup or training failed. Please check the message above.
pause
exit /b 1
