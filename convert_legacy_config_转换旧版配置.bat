@echo off
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
set "NO_PAUSE=0"

:ScanArgs
if "%~1"=="" goto RunConvert
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"
shift
goto ScanArgs

:RunConvert
set "PYTHON_EXE=%ROOT%python\python.exe"
if exist "%PYTHON_EXE%" goto UseEmbeddedPython
python -X utf8 "%ROOT%tools\convert_legacy_config.py" %*
goto AfterConvert

:UseEmbeddedPython
"%PYTHON_EXE%" -X utf8 "%ROOT%tools\convert_legacy_config.py" %*

:AfterConvert
set "CONVERT_EXIT=%ERRORLEVEL%"
if "%NO_PAUSE%"=="0" pause
exit /b %CONVERT_EXIT%
