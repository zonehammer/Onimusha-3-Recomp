@echo off
cd /d "%~dp0"
set PS2X_GS_THREADS=2
for /r build\runtime %%F in (ps2EntryRunner.exe) do if exist "%%F" set "EXE=%%F"
"%EXE%" "%CD%\game\SLUS_206.94" > log_A.txt 2>&1
