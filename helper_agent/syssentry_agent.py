"""
SysSentry AI — Local Windows Helper Agent
=========================================

This script runs on the Windows machine you want to monitor. It:
  1. Sends a heartbeat every 30s to the SysSentry backend so the dashboard
     knows your machine is alive.
  2. Reads new entries from the Windows Event Log via the win32evtlog API
     (System, Application, Security) and posts critical/error/warning
     events to the backend.
  3. Posts a snapshot of system metrics (CPU, memory, disks, GPU, startup
     items, top processes) so the dashboard can compute a health score
     and the AI can give targeted recommendations.

USAGE
-----
On the Windows PC you want to monitor:

    pip install pywin32 psutil wmi requests
    set SYSSENTRY_URL=https://<your-syssentry-app>.preview.emergentagent.com
    python syssentry_agent.py

The dashboard will say "Helper Agent: CONNECTED" once the first heartbeat arrives.

PRIVACY
-------
Only event-log metadata (log name, source, event id, level, time, message text)
and system metrics are sent. No file contents are uploaded.
"""
from __future__ import annotations

import os
import platform
import re
import socket
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import requests

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None  # type: ignore

# Windows-only imports — guarded so the script can at least be imported elsewhere.
try:
    import win32evtlog  # type: ignore
    import win32evtlogutil  # type: ignore
    import winreg  # type: ignore
    IS_WINDOWS = True
except ImportError:
    win32evtlog = None  # type: ignore
    win32evtlogutil = None  # type: ignore
    winreg = None  # type: ignore
    IS_WINDOWS = False

try:
    import wmi  # type: ignore
except ImportError:
    wmi = None  # type: ignore

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BACKEND_URL = os.environ.get("SYSSENTRY_URL", "http://localhost:8001").rstrip("/")
API = f"{BACKEND_URL}/api"
HEARTBEAT_INTERVAL = int(os.environ.get("SYSSENTRY_HEARTBEAT_SEC", "30"))
EVENT_POLL_INTERVAL = int(os.environ.get("SYSSENTRY_POLL_SEC", "30"))
METRICS_INTERVAL = int(os.environ.get("SYSSENTRY_METRICS_SEC", "120"))
JOB_POLL_INTERVAL = int(os.environ.get("SYSSENTRY_JOB_POLL_SEC", "10"))
LOG_NAMES = os.environ.get("SYSSENTRY_LOGS", "System,Application").split(",")
MAX_EVENTS_PER_POLL = int(os.environ.get("SYSSENTRY_MAX_EVENTS", "50"))
# Severity filter: 1=Critical, 2=Error, 3=Warning, 4=Information, 5=Verbose
MIN_LEVEL = int(os.environ.get("SYSSENTRY_MIN_LEVEL", "3"))  # warnings+

HOSTNAME = socket.gethostname()
OS_VERSION = f"{platform.system()} {platform.release()} ({platform.version()})"

LEVEL_NAME = {
    0: "Information",
    1: "Critical",
    2: "Error",
    3: "Warning",
    4: "Information",
    5: "Verbose",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def post(path: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    url = f"{API}{path}"
    try:
        r = requests.post(url, json=payload, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f"[syssentry] POST {path} failed: {e}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def gather_startup_items() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if not IS_WINDOWS or winreg is None:
        return items
    run_keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run"),
    ]
    for root, path in run_keys:
        try:
            with winreg.OpenKey(root, path) as k:
                i = 0
                while True:
                    try:
                        name, value, _ = winreg.EnumValue(k, i)
                        items.append({
                            "name": name,
                            "command": value,
                            "enabled": True,
                            "impact": None,
                        })
                        i += 1
                    except OSError:
                        break
        except FileNotFoundError:
            continue
    return items


def gather_gpu() -> Optional[Dict[str, Any]]:
    if wmi is None:
        return None
    try:
        c = wmi.WMI()
        for g in c.Win32_VideoController():
            return {
                "name": g.Name,
                "vram_gb": round((int(g.AdapterRAM) if g.AdapterRAM else 0) / (1024 ** 3), 2),
            }
    except Exception:
        return None
    return None


def gather_metrics() -> Dict[str, Any]:
    metrics: Dict[str, Any] = {
        "hostname": HOSTNAME,
        "os_version": OS_VERSION,
        "cpu": {},
        "memory": {},
        "disks": [],
        "gpu": None,
        "uptime_seconds": None,
        "startup_items": [],
        "top_processes": [],
    }
    if psutil is None:
        return metrics

    metrics["uptime_seconds"] = time.time() - psutil.boot_time()
    metrics["boot_time"] = _iso(datetime.fromtimestamp(psutil.boot_time(), tz=timezone.utc))

    cpu_freq = psutil.cpu_freq()
    metrics["cpu"] = {
        "name": platform.processor() or None,
        "cores": psutil.cpu_count(logical=False),
        "threads": psutil.cpu_count(logical=True),
        "usage_percent": psutil.cpu_percent(interval=0.6),
        "frequency_mhz": cpu_freq.current if cpu_freq else None,
    }

    vm = psutil.virtual_memory()
    metrics["memory"] = {
        "total_gb": round(vm.total / (1024 ** 3), 2),
        "available_gb": round(vm.available / (1024 ** 3), 2),
        "used_percent": vm.percent,
    }

    for p in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(p.mountpoint)
            metrics["disks"].append({
                "mount": p.mountpoint,
                "total_gb": round(u.total / (1024 ** 3), 2),
                "used_gb": round(u.used / (1024 ** 3), 2),
                "free_gb": round(u.free / (1024 ** 3), 2),
                "used_percent": u.percent,
            })
        except Exception:
            continue

    metrics["gpu"] = gather_gpu()
    metrics["startup_items"] = gather_startup_items()

    # Top processes by CPU
    procs = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            p.cpu_percent(None)
        except Exception:
            pass
    time.sleep(0.5)
    for p in psutil.process_iter(["pid", "name"]):
        try:
            c = p.cpu_percent(None)
            mem = p.memory_info().rss / (1024 ** 2)
            procs.append({
                "pid": p.info["pid"],
                "name": p.info["name"] or "?",
                "cpu_percent": round(c, 1),
                "memory_mb": round(mem, 1),
            })
        except Exception:
            continue
    procs.sort(key=lambda x: (x["cpu_percent"], x["memory_mb"]), reverse=True)
    metrics["top_processes"] = procs[:10]
    return metrics


# ---------------------------------------------------------------------------
# Event log reader (win32evtlog)
# ---------------------------------------------------------------------------
_event_state: Dict[str, int] = {}  # log_name -> last RecordNumber seen


def read_new_events(log_name: str, max_events: int = 50) -> List[Dict[str, Any]]:
    if not IS_WINDOWS or win32evtlog is None:
        return []
    server = None  # local machine
    flags = win32evtlog.EVENTLOG_BACKWARDS_READ | win32evtlog.EVENTLOG_SEQUENTIAL_READ
    h = win32evtlog.OpenEventLog(server, log_name)
    found: List[Dict[str, Any]] = []
    last_seen = _event_state.get(log_name, 0)
    new_highest = last_seen
    try:
        while True:
            events = win32evtlog.ReadEventLog(h, flags, 0)
            if not events:
                break
            for ev in events:
                rec = ev.RecordNumber
                if last_seen and rec <= last_seen:
                    # Already processed
                    new_highest = max(new_highest, rec)
                    break_outer = True
                    break
                new_highest = max(new_highest, rec)
                level_num = ev.EventType
                # EventType: 1=Error, 2=Warning, 4=Information, 8=AuditSuccess, 16=AuditFailure
                level_str = {1: "Error", 2: "Warning", 4: "Information", 8: "Information", 16: "Warning"}.get(level_num, "Information")
                # MIN_LEVEL: 1 critical, 2 error, 3 warning, 4 info
                rank = {"Critical": 1, "Error": 2, "Warning": 3, "Information": 4, "Verbose": 5}[level_str]
                if rank > MIN_LEVEL:
                    continue
                try:
                    msg = win32evtlogutil.SafeFormatMessage(ev, log_name) or ""
                except Exception:
                    msg = ""
                if not msg:
                    msg = " ".join(ev.StringInserts or [])
                time_generated = ev.TimeGenerated
                if hasattr(time_generated, "Format"):
                    t_iso = time_generated.Format()  # type: ignore[attr-defined]
                    try:
                        t_iso = datetime.strptime(t_iso, "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc).isoformat()
                    except Exception:
                        t_iso = _iso(datetime.now(timezone.utc))
                else:
                    t_iso = _iso(datetime.now(timezone.utc))

                found.append({
                    "log_name": log_name,
                    "source": ev.SourceName,
                    "event_id": ev.EventID & 0xFFFF,  # mask qualifier bits
                    "level": level_str,
                    "time_created": t_iso,
                    "computer": ev.ComputerName,
                    "user": str(ev.Sid) if ev.Sid else None,
                    "message": msg.strip(),
                    "record_id": rec,
                })
                if len(found) >= max_events:
                    break_outer = True
                    break
            else:
                # inner for finished without break
                continue
            # broke out of inner
            break
    finally:
        win32evtlog.CloseEventLog(h)
    _event_state[log_name] = new_highest
    return found


# ---------------------------------------------------------------------------
# Investigation executor — READ-ONLY check allowlist
# ---------------------------------------------------------------------------
# Safety mirror of the backend catalog. The agent enforces its OWN allowlist on
# top of what the server validates — defence in depth. Every check here:
#   1) Validates each parameter locally.
#   2) Calls subprocess with shell=False and a fixed argv list — no string
#      interpolation into a shell.
#   3) Reads but NEVER modifies system state.
GUID_RE = re.compile(r"^\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?$")
SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9_\.\-]{1,64}$")
MODULE_NAME_RE = re.compile(r"^[A-Za-z0-9_\.\- ]{1,128}$")


def _check_guid(v: Any) -> str:
    if not isinstance(v, str) or not GUID_RE.match(v):
        raise ValueError(f"bad guid: {v!r}")
    g = v.strip("{}").upper()
    return "{" + g + "}"


def _check_service(v: Any) -> str:
    if not isinstance(v, str) or not SERVICE_NAME_RE.match(v):
        raise ValueError(f"bad service name: {v!r}")
    return v


def _check_module(v: Any) -> str:
    if not isinstance(v, str) or not MODULE_NAME_RE.match(v):
        raise ValueError(f"bad module name: {v!r}")
    return v


def _run(argv: List[str], timeout: int = 25) -> Dict[str, Any]:
    """Run a read-only command with no shell. Returns structured output."""
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            shell=False,
            timeout=timeout,
        )
        return {
            "argv": argv,
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "")[:8000],
            "stderr": (proc.stderr or "")[:2000],
        }
    except FileNotFoundError as e:
        return {"argv": argv, "exit_code": -1, "stdout": "", "stderr": f"executable not found: {e}"}
    except subprocess.TimeoutExpired:
        return {"argv": argv, "exit_code": -2, "stdout": "", "stderr": f"timeout after {timeout}s"}


def _check_resolve_clsid(params: Dict[str, Any]) -> Dict[str, Any]:
    guid = _check_guid(params["guid"])
    base = _run(["reg", "query", rf"HKCR\CLSID\{guid}"])
    local_srv = _run(["reg", "query", rf"HKCR\CLSID\{guid}\LocalServer32"])
    inproc = _run(["reg", "query", rf"HKCR\CLSID\{guid}\InprocServer32"])
    return {
        "guid": guid,
        "base": base,
        "local_server_32": local_srv,
        "inproc_server_32": inproc,
    }


def _check_resolve_appid(params: Dict[str, Any]) -> Dict[str, Any]:
    guid = _check_guid(params["guid"])
    base = _run(["reg", "query", rf"HKCR\AppID\{guid}"])
    return {"guid": guid, "base": base}


def _check_service_status(params: Dict[str, Any]) -> Dict[str, Any]:
    name = _check_service(params["service_name"])
    state = _run(["sc", "query", name])
    config = _run(["sc", "qc", name])
    return {"service_name": name, "state": state, "config": config}


def _check_process_owner(params: Dict[str, Any]) -> Dict[str, Any]:
    mod = _check_module(params["module_name"])
    out = _run(["tasklist", "/m", mod, "/fo", "csv"])
    return {"module_name": mod, "tasklist": out}


def _check_driver_info(params: Dict[str, Any]) -> Dict[str, Any]:
    # pnputil enumerates devices; pure read.
    out = _run(["pnputil", "/enum-devices", "/connected"])
    return {"pnputil_enum_devices": out}


# Strict dispatch table — anything not in this dict is refused.
CHECK_DISPATCH: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "resolve_clsid": _check_resolve_clsid,
    "resolve_appid": _check_resolve_appid,
    "service_status": _check_service_status,
    "process_owner": _check_process_owner,
    "driver_info": _check_driver_info,
    # NOTE: related_events and event_frequency are server-side (Mongo reads),
    # so they will never appear in the agent's job queue.
}


def poll_and_run_jobs() -> None:
    """Pull pending agent-side checks and execute them under the allowlist."""
    try:
        r = requests.get(
            f"{API}/agent/jobs",
            params={"hostname": HOSTNAME, "limit": 10},
            timeout=10,
        )
        r.raise_for_status()
        jobs = (r.json() or {}).get("jobs", [])
    except Exception as e:
        print(f"[syssentry] job poll failed: {e}", file=sys.stderr)
        return

    for job in jobs:
        cid = job.get("check_id")
        exec_id = job.get("exec_id")
        fn = CHECK_DISPATCH.get(cid)
        if not fn or not exec_id:
            # Refuse anything not in the allowlist.
            post(
                f"/agent/jobs/{exec_id}/result",
                {"success": False, "error": f"check_id not in agent allowlist: {cid!r}"},
            )
            continue
        try:
            result = fn(job.get("params") or {})
            post(f"/agent/jobs/{exec_id}/result", {"success": True, "result": result})
            print(f"[syssentry] ran check {cid} (exec {exec_id[:8]}…) OK")
        except ValueError as ve:
            post(f"/agent/jobs/{exec_id}/result", {"success": False, "error": f"parameter validation: {ve}"})
            print(f"[syssentry] check {cid} rejected: {ve}", file=sys.stderr)
        except Exception as e:
            post(f"/agent/jobs/{exec_id}/result", {"success": False, "error": str(e)[:300]})
            print(f"[syssentry] check {cid} failed: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def heartbeat():
    post("/agent/heartbeat", {
        "hostname": HOSTNAME,
        "os_version": OS_VERSION,
        "agent_version": "1.0.0",
    })


def send_metrics():
    m = gather_metrics()
    post("/agent/metrics", m)


def send_events():
    for log in LOG_NAMES:
        log = log.strip()
        if not log:
            continue
        try:
            events = read_new_events(log, MAX_EVENTS_PER_POLL)
        except Exception:
            traceback.print_exc()
            continue
        if events:
            post("/agent/events", {"hostname": HOSTNAME, "events": events})
            print(f"[syssentry] {log}: posted {len(events)} new events")


def main():
    print(f"[syssentry] Helper agent starting. Backend: {BACKEND_URL}")
    if not IS_WINDOWS:
        print("[syssentry] WARNING: Not running on Windows — event log reading is disabled.")
    last_metrics = 0.0
    last_events = 0.0
    last_hb = 0.0
    last_jobs = 0.0
    while True:
        now = time.time()
        try:
            if now - last_hb >= HEARTBEAT_INTERVAL:
                heartbeat()
                last_hb = now
            if now - last_events >= EVENT_POLL_INTERVAL:
                send_events()
                last_events = now
            if now - last_metrics >= METRICS_INTERVAL:
                send_metrics()
                last_metrics = now
            if now - last_jobs >= JOB_POLL_INTERVAL:
                poll_and_run_jobs()
                last_jobs = now
        except KeyboardInterrupt:
            print("\n[syssentry] Stopping.")
            return
        except Exception:
            traceback.print_exc()
        time.sleep(2)


if __name__ == "__main__":
    main()
