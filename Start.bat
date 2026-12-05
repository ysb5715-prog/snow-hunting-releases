@echo off
setlocal
cd /d "%~dp0"
set "BETA_PYTHON=.venv\Scripts\python.exe"
if exist "%BETA_PYTHON%" goto setup
where py >nul 2>&1
if errorlevel 1 goto no_python
py -3.13 -B -c "import struct, tkinter; assert struct.calcsize('P') == 8"
if errorlevel 1 goto no_python
py -3.13 -m venv .venv
if errorlevel 1 goto failed

:setup
if exist .venv\snow-hunting-ready-v1 goto run
echo First run setup. Internet access is required.
echo [1] CPU, or [2] NVIDIA CUDA 11.8 ^(larger download^)
choice /c 12 /n /m "Select 1 or 2: "
if errorlevel 3 goto failed
if errorlevel 2 goto gpu
"%BETA_PYTHON%" -m pip install --index-url https://download.pytorch.org/whl/cpu torch==2.7.1 torchvision==0.22.1
if errorlevel 1 goto failed
goto install_common

:gpu
"%BETA_PYTHON%" -m pip install --index-url https://download.pytorch.org/whl/cu118 torch==2.7.1+cu118 torchvision==0.22.1+cu118
if errorlevel 1 goto failed

:install_common
"%BETA_PYTHON%" -m pip install -r requirements-detect.txt
if errorlevel 1 goto failed
type nul > .venv\snow-hunting-ready-v1
if errorlevel 1 goto failed

:run
if /i "%~1"=="--check" (
    "%BETA_PYTHON%" -B -c "import detect_live, tkinter; print('BETA_IMPORT_OK')"
    exit /b
)
"%BETA_PYTHON%" -B launch_beta.py %*
if errorlevel 1 goto failed
exit /b 0

:no_python
echo Install Windows x64 Python 3.13 with the Python launcher and Tcl/Tk enabled.
pause
exit /b 1

:failed
echo Setup or launch failed. See details above or %%LOCALAPPDATA%%\SnowHunting\beta.log.
pause
exit /b 1
