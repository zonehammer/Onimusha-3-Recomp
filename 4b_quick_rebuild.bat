@echo off
rem Quick rebuild for runtime-only changes: applies any new patches and rebuilds ps2EntryRunner.exe,
rem skipping the 64,000-file sync and the CMake reconfigure that 4_build_runtime.bat does.
rem Use the full scripts (2, 3, 3b, 4) after a patch that changes the RECOMPILER.
rem Compiles in parallel (patch 0039 adds /MP16 to the MSVC projects).
title Onimusha 3 - quick rebuild
setlocal
cd /d "%~dp0"
set "CMAKE_POLICY_VERSION_MINIMUM=3.5"
set "PATH=C:\Program Files\CMake\bin;%PATH%"
if not exist build\runtime (echo Run 4_build_runtime.bat once first. & pause & exit /b 1)
powershell -NoProfile -ExecutionPolicy Bypass -File apply_patches.ps1
if errorlevel 1 (echo PATCHING FAILED & pause & exit /b 1)
powershell -NoProfile -Command "& { cmake --build build\runtime --config Release --parallel --target ps2EntryRunner 2>&1 | Tee-Object -FilePath 'build\4_build_runtime_output.txt'; exit $LASTEXITCODE }"
if errorlevel 1 (echo. & echo BUILD FAILED - search build\4_build_runtime_output.txt for "error". & pause & exit /b 1)
echo.
echo Built. Run with: 5_run.bat
pause
