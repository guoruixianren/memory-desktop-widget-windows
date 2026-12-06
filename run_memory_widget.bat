@echo off
setlocal
set "SCRIPT=%~dp0memory_desktop_widget.py"

rem Prefer an existing Python launcher or environment.
where py >nul 2>nul
if not errorlevel 1 (
  py -3 "%SCRIPT%"
  if not errorlevel 1 exit /b 0
)

where python >nul 2>nul
if not errorlevel 1 (
  python "%SCRIPT%"
  if not errorlevel 1 exit /b 0
)

rem Fallback for per-user Python installations.
for %%D in (Python314 Python313 Python312 Python311 Python310) do (
  if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" (
    "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" "%SCRIPT%"
    exit /b %errorlevel%
  )
)

echo Python 3 was not found. Install Python 3.12 or newer from python.org, then retry.
exit /b 1
