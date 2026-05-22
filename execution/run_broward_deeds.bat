@echo off
REM ============================================================
REM  run_broward_deeds.bat
REM  Scrapes recent Broward deed records and appends output to
REM  .tmp\broward_deed_scrape.log with a timestamp header.
REM
REM  Designed to run unattended via Windows Task Scheduler.
REM  Register with schtasks (see project README for full command).
REM ============================================================

REM Change to project root (adjust path if moved)
cd /d "c:\Users\Cipru\OneDrive - Picksur LLC\Documents\AIPROJECTS\Business Ideas\Business Ideas"

REM Ensure the .tmp directory exists
if not exist ".tmp" mkdir ".tmp"

REM Append timestamp header then run the scraper, capturing all output
echo ============================================================ >> .tmp\broward_deed_scrape.log
echo Run started: %date% %time% >> .tmp\broward_deed_scrape.log
echo ============================================================ >> .tmp\broward_deed_scrape.log

python execution\scrape_deed_records.py --county 16 >> .tmp\broward_deed_scrape.log 2>&1

echo Run finished: %date% %time% >> .tmp\broward_deed_scrape.log
echo. >> .tmp\broward_deed_scrape.log
