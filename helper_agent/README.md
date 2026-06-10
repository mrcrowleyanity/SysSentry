# SysSentry AI — Windows Helper Agent

This tiny Python script reads your Windows Event Logs and posts them to your SysSentry AI dashboard so the AI can translate them into plain English and recommend fixes.

## What it does
- Reads **System**, **Application** (and optionally **Security**) Event Logs via the official `win32evtlog` Windows API.
- Posts new Warning / Error / Critical events to the dashboard.
- Sends a snapshot of CPU, memory, disks, GPU, startup items, and top processes.
- Heartbeats every 30s so the dashboard knows your PC is online.

## Requirements
- Windows 10 or 11
- Python 3.10+ (https://www.python.org/downloads/)

## Install
Open PowerShell on your Windows PC and run:

```powershell
pip install pywin32 psutil wmi requests
```

## Run
```powershell
$env:SYSSENTRY_URL = "https://<your-syssentry-app>.preview.emergentagent.com"
python syssentry_agent.py
```

Once you see `posted N new events`, refresh the dashboard. The **Helper Agent** status pill will turn green.

## Configuration (env vars)
| Variable | Default | Meaning |
| --- | --- | --- |
| `SYSSENTRY_URL` | `http://localhost:8001` | Backend URL of your SysSentry app |
| `SYSSENTRY_LOGS` | `System,Application` | Comma-separated logs to read |
| `SYSSENTRY_MIN_LEVEL` | `3` | Minimum severity to send (1=Critical, 2=Error, 3=Warning, 4=Info) |
| `SYSSENTRY_HEARTBEAT_SEC` | `30` | Heartbeat interval |
| `SYSSENTRY_POLL_SEC` | `30` | Event log poll interval |
| `SYSSENTRY_METRICS_SEC` | `120` | Metrics snapshot interval |

## Privacy
Only event metadata (log name, source, event id, level, message text) and system metrics are sent. No files are uploaded.

## Build a single .exe (optional)
On the same Windows PC:
```powershell
pip install pyinstaller
pyinstaller --onefile --name SysSentryAgent syssentry_agent.py
```
You'll get `dist\SysSentryAgent.exe`.
