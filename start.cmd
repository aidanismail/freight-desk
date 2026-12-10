@echo off
setlocal
pushd "%~dp0" || exit /b 1

where /q node.exe || goto :missing_node
where /q npm.cmd || goto :missing_node

set "venvPython=.venv\Scripts\python.exe"
if not exist "%venvPython%" (
    call :create_venv
    if errorlevel 1 goto :failed
)

"%venvPython%" -m pip install --disable-pip-version-check -r requirements.txt || goto :failed
call npm.cmd --prefix frontend ci || goto :failed
"%venvPython%" scripts\dev.py
set "status=%errorlevel%"
popd
exit /b %status%

:create_venv
py -3.12 -c "pass" >nul 2>&1
if not errorlevel 1 (
    py -3.12 -m venv .venv
    exit /b
)
python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>&1
if errorlevel 1 (
    echo Install Python 3.12 dan aktifkan Python launcher atau tambahkan Python 3.12 ke PATH. >&2
    exit /b 1
)
python -m venv .venv
exit /b

:missing_node
echo Install Node.js 22 dengan npm, lalu buka ulang terminal. >&2
:failed
popd
exit /b 1
