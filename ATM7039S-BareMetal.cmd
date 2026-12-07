@echo off
rem ATM7039S bare-metal tests: prepare, check or restore the SPARE Koriki card, and package the results.
rem Double-click and choose from the menu, or run: ATM7039S-BareMetal.cmd prepare, restore, check, collect, suite or plans
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "PYEXE="
for %%v in (3.13 3.12 3.11) do (
  if not defined PYEXE (
    py -%%v -c "import sys" >nul 2>nul && set "PYEXE=py -%%v"
  )
)
if not defined PYEXE (
  where python >nul 2>nul && set "PYEXE=python"
)
if not defined PYEXE (
  echo Python was not found. Install Python 3.12 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH". Then double-click this file again.
  pause
  exit /b 2
)
set "CMD=%~1"
if "%CMD%"=="" (
  %PYEXE% "baremetal\card.py" --menu-only > "%TEMP%\atm7039s-choice.txt"
  set /p CMD=<"%TEMP%\atm7039s-choice.txt"
  del "%TEMP%\atm7039s-choice.txt" >nul 2>nul
)
if "%CMD%"=="" (
  echo Nothing chosen.
  pause
  exit /b 2
)
set "DECODER=0"
if /i "%CMD%"=="collect" set "DECODER=1"
rem The development profiles collect logs and media only.
if /i "%CMD%"=="collect" if /i "%~2"=="--profile" if /i "%~3"=="L0-DEV" set "DECODER=0"
if /i "%CMD%"=="collect" if /i "%~2"=="--profile" if /i "%~3"=="L0-INPUT" set "DECODER=0"
if "%DECODER%"=="1" (
  rem The decoder needs OpenCV and zxing-cpp: install them once into a private folder (no administrator rights).
  if not exist ".venv-baremetal\Scripts\python.exe" (
    echo Creating the private decoder environment...
    %PYEXE% -m venv .venv-baremetal || goto :venvfail
  )
  rem An existing interpreter does not prove installation succeeded. Retry missing imports.
  ".venv-baremetal\Scripts\python.exe" -c "import numpy, cv2, zxingcpp" >nul 2>nul
  if errorlevel 1 (
    echo Installing or repairing decoder packages ^(about 100 MB on a fresh setup^)...
    ".venv-baremetal\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-baremetal-host.txt || goto :venvfail
    ".venv-baremetal\Scripts\python.exe" -c "import numpy, cv2, zxingcpp" || goto :venvfail
  )
  ".venv-baremetal\Scripts\python.exe" "baremetal\card.py" %CMD% %2 %3 %4 %5 %6 %7 %8
) else (
  %PYEXE% "baremetal\card.py" %CMD% %2 %3 %4 %5 %6 %7 %8
)
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%

:venvfail
echo Could not install the decoder packages. Check the internet connection and try again.
pause
exit /b 2
