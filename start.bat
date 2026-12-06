@echo off
rem FIELD CRM PROTOTYPE - local only (127.0.0.1). Ctrl+C to stop.
rem Uses the Python on PATH; set PYTHON to use another interpreter. Port: FIELD_CRM_PORT (default 8765).
setlocal
cd /d "%~dp0"
if "%PYTHON%"=="" set PYTHON=python
if "%FIELD_CRM_PORT%"=="" set FIELD_CRM_PORT=8765
if not exist crm.db "%PYTHON%" -X utf8 sample_data.py || exit /b 1
echo Open http://127.0.0.1:%FIELD_CRM_PORT%/ in a browser on this machine.
"%PYTHON%" -X utf8 server.py --port %FIELD_CRM_PORT%
