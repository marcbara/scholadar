@echo off
set "SCHOLADAR_WORKSPACE=%~dp0"
"__PYTHON_EXECUTABLE__" -m research_intel.cli serve
if errorlevel 1 pause
