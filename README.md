# Custom Task Manager

A Windows-style task manager built with Python (Flask + psutil) and an HTML dashboard.

## Features
- Processes: live list with CPU, Memory, Disk, Connections, GPU, Power usage; sort, search, End task
- Performance: CPU, Memory, Disk, Network, GPU, Power graphs
- Services: list, Start/Stop (Windows)
- Startup: programs that run at sign-in (Windows, read-only)
- Users: per-user totals and signed-in sessions

## Run
1. Install Python 3.9+
2. pip install -r requirements.txt
3. python app.py
4. Open http://127.0.0.1:5000

Run the terminal as administrator to end system processes or start/stop services.

## Files
- app.py: backend and API
- templates/index.html: the page (colors are the variables at the top of its style block)
