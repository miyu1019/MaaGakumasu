@echo off
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion
set "HIF_RECOVERY_ROOT=%~dp0"
set "NO_PAUSE=0"
set "HIF_RECOVER_NO_RESTART=0"
:parse_args
if "%~1"=="" goto run_recover
if /i "%~1"=="--no-pause" (
    set "NO_PAUSE=1"
    shift
    goto parse_args
)
if /i "%~1"=="--no-restart" (
    set "HIF_RECOVER_NO_RESTART=1"
    shift
    goto parse_args
)
echo Usage: recover_update [--no-pause] [--no-restart]
exit /b 2
:run_recover
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $r=$env:HIF_RECOVERY_ROOT; $prefix=[System.IO.Path]::GetFullPath((Join-Path $r 'temp/hif-updates'))+'\'; $op=$null; foreach ($rel in @('backup/hif-update-last.json','temp/hif-update-pending.json')) { $pf=Join-Path $r $rel; if (-not [System.IO.File]::Exists($pf)) { continue }; try { $p=Get-Content -LiteralPath $pf -Raw -Encoding UTF8 | ConvertFrom-Json } catch { continue }; if (-not $p -or -not $p.operation) { continue }; $cand=[System.IO.Path]::GetFullPath([string]$p.operation); if (-not $cand.StartsWith($prefix,[System.StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid recovery path' }; if ([System.IO.File]::Exists($cand)) { $op=$cand; break } }; if (-not $op) { throw 'No valid update recovery record found.' }; $params=@{ OperationPath=$op; Recover=$true }; if ($env:HIF_RECOVER_NO_RESTART -eq '1') { $params['NoRestart']=$true }; & (Join-Path (Split-Path -Parent $op) 'hif_update_runner.ps1') @params"
set "RECOVER_EXIT=%ERRORLEVEL%"
if "%NO_PAUSE%"=="0" pause
exit /b %RECOVER_EXIT%
