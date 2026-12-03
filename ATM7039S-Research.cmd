@echo off
setlocal
pushd "%~dp0" || exit /b 2
echo ATM7039S Research Toolkit 1>&2
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys; assert sys.version_info >= (3, 11)" >nul 2>&1
    if not errorlevel 1 goto pylauncher
)
where python >nul 2>&1
if errorlevel 1 goto nopython
python -c "import sys; assert sys.version_info >= (3, 11)" >nul 2>&1
if errorlevel 1 goto nopython
python -X utf8 -m adb_research menu
goto finish
:pylauncher
py -3 -X utf8 -m adb_research menu
goto finish
:nopython
echo Python 3.11 or newer is required. Install Python or make it available on PATH. 1>&2
popd
exit /b 2
:finish
set "research_exit=%errorlevel%"
popd
exit /b %research_exit%
