@echo off
title Melee Stage Builder
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_stage_builder.ps1" %*
set "stage_builder_exit=%errorlevel%"
if not "%stage_builder_exit%"=="0" pause
exit /b %stage_builder_exit%
