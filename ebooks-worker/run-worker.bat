@echo off
rem Runs the e-books worker once. Windows Task Scheduler calls this every hour (SETUP.md).
rem Settings are read from ebooks-worker\.env. The last run's output is in ebooks-worker\worker.log.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" ebooks-worker\worker.py > ebooks-worker\worker.log 2>&1
