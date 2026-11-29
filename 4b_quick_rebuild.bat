@echo off
rem Quick rebuild for runtime-only changes: applies any new patches and rebuilds ps2EntryRunner.exe,
rem skipping the 64,000-file sync and the CMake reconfigure that 4_build_runtime.bat does.
rem Use the full scripts (2, 3, 3b, 4) after a patch that changes the RECOMPILER.
rem Compiles in parallel (patch 0039 adds /MP16 to the MSVC projects).
title Onimusha 3 - quick rebuild
setlocal
rem Use the 64-bit compiler: the default 32-bit one is limited to ~4 GB per file and runs out of
rem heap on the big recompiled overlay files, however much RAM the PC has.
set "PreferredToolArchitecture=x64"
cd /d "%~dp0"
set "CMAKE_POLICY_VERSION_MINIMUM=3.5"
set "PATH=C:\Program Files\CMake\bin;%PATH%"
if not exist build\runtime (echo Run 4_build_runtime.bat once first. & pause & exit /b 1)
rem Close compilers left running by an earlier build that was stopped (they hold RAM and lock .obj files).
taskkill /f /im cl.exe >nul 2>&1
taskkill /f /im mspdbsrv.exe >nul 2>&1
taskkill /f /im VBCSCompiler.exe >nul 2>&1
taskkill /f /im MSBuild.exe /fi "PID ne 0" >nul 2>&1
rem Delete empty .obj files left by a stopped build (the linker fails on them with LNK1136); they recompile.
for /r build\runtime %%F in (*.obj) do if %%~zF==0 del "%%F"
powershell -NoProfile -ExecutionPolicy Bypass -File apply_patches.ps1
if errorlevel 1 (echo PATCHING FAILED & pause & exit /b 1)
powershell -NoProfile -Command "& { cmake --build build\runtime --config Release --parallel --target ps2EntryRunner 2>&1 | Tee-Object -FilePath 'build\4_build_runtime_output.txt'; exit $LASTEXITCODE }"
if errorlevel 1 (echo. & echo BUILD FAILED - search build\4_build_runtime_output.txt for "error". & pause & exit /b 1)
echo.
echo Built. Run with: 5_run.bat
pause
