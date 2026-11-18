@echo off
rem Runs the scraper again and again until every district is done (exit code 0).
rem Usage (cmd, from the repo folder):   scraper\run_until_done.bat
rem Extra options are passed on, e.g.:   scraper\run_until_done.bat --workers 2 --shard 1/2
rem Ctrl+C stops it.
chcp 65001 >nul
:loop
.venv\Scripts\python.exe scraper\scrape_gmaps.py --workers 3 --resume-latest %*
if %errorlevel%==0 goto done
if %errorlevel%==130 goto stopped
echo.
echo Not finished yet - starting again in 60 seconds (Ctrl+C to stop)...
timeout /t 60 /nobreak >nul
goto loop
:done
echo All districts done. Next: .venv\Scripts\python.exe scripts\build.py
goto :eof
:stopped
echo Stopped by you. Run scraper\run_until_done.bat again to continue.
