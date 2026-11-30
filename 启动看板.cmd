@echo off
setlocal
pushd "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" run.py --check-market-python >nul 2>nul
  if not errorlevel 1 goto existing
)
py -3 run.py --check-market-python >nul 2>nul
if not errorlevel 1 goto pylauncher
python run.py --check-market-python >nul 2>nul
if not errorlevel 1 goto python
where uv >nul 2>nul
if not errorlevel 1 goto uv
echo Preparing a private Python runtime for this checkout. First start requires internet.
set "QA_UV=.runtime\uv-0.11.26\uv.exe"
if exist "%QA_UV%" goto privateuv
rem Let Windows PowerShell load its own modules when launched from PowerShell 7.
set "PSModulePath="
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $arch=if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64') {'aarch64'} else {'x86_64'}; $hash=@{aarch64='98246149741f558e25e45ecf2b0b20f34de0634269f2bf0dcb4012d4b6ba289a';x86_64='4e1278ede866be6c0bf32d2f466cc6de7a9fb399ecf20c9ce2d186e52424be47'}[$arch]; $dir=New-Item -Force -Type Directory '.runtime/uv-0.11.26'; $zip=Join-Path $dir 'release.zip'; Invoke-WebRequest -UseBasicParsing -TimeoutSec 180 -Uri ('https://github.com/astral-sh/uv/releases/download/0.11.26/uv-'+$arch+'-pc-windows-msvc.zip') -OutFile $zip; if ((Get-FileHash -Algorithm SHA256 $zip).Hash -ne $hash) {throw 'uv download checksum mismatch'}; Expand-Archive -Force -LiteralPath $zip -DestinationPath $dir; Remove-Item -LiteralPath $zip"
if errorlevel 1 goto failed
:privateuv
"%QA_UV%" run --locked --extra market --python 3.12 python run.py dashboard --open
goto done
:uv
uv run --locked --extra market --python 3.12 python run.py dashboard --open
goto done
:existing
".venv\Scripts\python.exe" run.py dashboard --open
goto done
:pylauncher
py -3 run.py dashboard --open
goto done
:python
python run.py dashboard --open
:done
if not errorlevel 1 exit /b 0
:failed
echo Could not start the dashboard. Check the message above and your network connection.
pause
exit /b 1
