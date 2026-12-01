@echo off
rem ATM7039S bare-metal display test: prepare, check or restore the SPARE Koriki card.
rem Double-click and choose from the menu, or run: ATM7039S-BareMetal.cmd prepare, restore or check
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
%PYEXE% "baremetal\card.py" %*
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%
