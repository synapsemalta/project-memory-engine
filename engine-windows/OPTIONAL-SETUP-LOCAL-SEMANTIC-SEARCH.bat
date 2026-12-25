@echo off
cd /d "%~dp0"
py -3 -B VERIFY-PACKAGE.py --review --platform windows
echo Review only. No live installation was performed.
