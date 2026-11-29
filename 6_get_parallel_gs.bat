@echo off
rem One-time download of paraLLEl-GS (the Vulkan GPU renderer for the PS2 GS, by Arntzen Software,
rem LGPL-3.0-or-later) and the two parts of Granite it needs, into
rem tools\PS2Recomp\ps2xRuntime\third_party\parallel-gs. Patch 0046 builds it in when it is there.
title Onimusha 3 - get paraLLEl-GS
setlocal
cd /d "%~dp0"
set "D=tools\PS2Recomp\ps2xRuntime\third_party\parallel-gs"
if exist "%D%\Granite\third_party\volk\volk.c" (echo paraLLEl-GS is already downloaded. & goto done)
if exist "%D%" (echo Removing an incomplete download... & rmdir /s /q "%D%")
git clone https://github.com/Arntzen-Software/parallel-gs "%D%"
if errorlevel 1 goto fail
pushd "%D%"
git checkout cc6184af7e0c03da603045ca371ffa5dae9b0655
if errorlevel 1 goto failpop
git submodule update --init Granite
if errorlevel 1 goto failpop
pushd Granite
git submodule update --init third_party/volk third_party/khronos/vulkan-headers
if errorlevel 1 (popd & goto failpop)
popd
popd
:done
echo.
echo paraLLEl-GS is ready. Now run 4b_quick_rebuild.bat
pause
exit /b 0
:failpop
popd
:fail
echo.
echo DOWNLOAD FAILED - check your internet connection and that git is installed, then run this again.
pause
exit /b 1
