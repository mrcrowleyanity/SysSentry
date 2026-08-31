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
import ctypes  # stdlib; needed for the Windows admin/elevation check below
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
BACKEND_URL = os.environ.get("SYSSENTRY_URL", "http://localhost:8000").rstrip("/")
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


def is_elevated() -> bool:
    """Best-effort 'am I running as Administrator?' check (Windows only)."""
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def detect_is_laptop() -> Optional[bool]:
    """Heuristic: a 'laptop' is a Win32_Battery present + system chassis type."""
    if wmi is None:
        return None
    try:
        c = wmi.WMI()
        batts = list(c.Win32_Battery())
        if batts:
            return True
        # Chassis types 8,9,10,11,14,30,31,32 = laptop family
        for sys_enc in c.Win32_SystemEnclosure():
            for t in (sys_enc.ChassisTypes or []):
                if int(t) in (8, 9, 10, 11, 14, 30, 31, 32):
                    return True
        return False
    except Exception:
        return None


ELEVATED = is_elevated()
IS_LAPTOP = detect_is_laptop()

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


def _run_nvidia_smi() -> Optional[Dict[str, Any]]:
    """Read live GPU stats from nvidia-smi (no system changes). Returns None if not NVIDIA."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True, text=True, shell=False, timeout=10,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        # Take first GPU
        line = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            return None
        name, drv, util, mem_used, mem_total, temp = parts
        return {
            "name": name,
            "driver_version": drv,
            "usage_percent": float(util) if util.replace(".", "").isdigit() else None,
            "vram_used_gb": round(float(mem_used) / 1024.0, 2) if mem_used.replace(".", "").isdigit() else None,
            "vram_total_gb": round(float(mem_total) / 1024.0, 2) if mem_total.replace(".", "").isdigit() else None,
            "vram_gb": round(float(mem_total) / 1024.0, 2) if mem_total.replace(".", "").isdigit() else None,
            "temp_c": float(temp) if temp.replace(".", "").isdigit() else None,
        }
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    except Exception:
        return None


def gather_gpu() -> Optional[Dict[str, Any]]:
    """Prefer nvidia-smi for real values. Fall back to WMI for non-NVIDIA, but
    skip the buggy 32-bit AdapterRAM field that returns -0.0 for >2 GB cards."""
    nv = _run_nvidia_smi()
    if nv:
        return nv
    if wmi is None:
        return None
    try:
        c = wmi.WMI()
        for g in c.Win32_VideoController():
            return {
                "name": g.Name,
                "driver_version": getattr(g, "DriverVersion", None),
                # Do NOT trust Win32_VideoController.AdapterRAM — it's a 32-bit
                # signed value that overflows for any modern GPU. Better to
                # return None than to lie.
                "vram_gb": None,
                "vram_total_gb": None,
                "vram_used_gb": None,
                "usage_percent": None,
                "temp_c": None,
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


def _event_level_str(ev: Any) -> str:
    """Map a legacy win32evtlog record to a severity string.

    The old EventType field has NO 'Critical' value (that is a modern *Level*,
    not an EventType). Critical events surface here as EventType=1 (Error).  We
    recover them by inspecting the modern Level via StringInserts is not
    possible on the legacy API, so we treat EventType=1 as Error and let the
    server-side classifier promote known-critical (event_id, source) pairs.

    EventType: 1=Error, 2=Warning, 4=Information, 8=AuditSuccess, 16=AuditFailure
    """
    return {
        1: "Error",
        2: "Warning",
        4: "Information",
        8: "Information",
        16: "Warning",
    }.get(getattr(ev, "EventType", 4), "Information")


def _format_event_time(ev: Any) -> str:
    time_generated = ev.TimeGenerated
    if hasattr(time_generated, "Format"):
        raw = time_generated.Format()  # type: ignore[attr-defined]
        try:
            # TimeGenerated.Format() returns LOCAL wall-clock time. The prior
            # code labeled it UTC without converting, producing a fixed offset
            # error (e.g. -04:00 EDT read as 4 hours behind). Parse it as naive,
            # then attach the machine's real local offset via astimezone().
            naive = datetime.strptime(raw, "%a %b %d %H:%M:%S %Y")
            return naive.astimezone().isoformat()
        except Exception:
            return datetime.now().astimezone().isoformat()
    return datetime.now().astimezone().isoformat()


# Hard ceiling on how many raw records we will scan backwards in a single poll,
# independent of how many pass the severity filter. Stops a huge backlog (or a
# cold start) from hanging one poll cycle.
_MAX_SCAN_RECORDS = int(os.environ.get("SYSSENTRY_MAX_SCAN", "2000"))


def read_new_events(log_name: str, max_events: int = 50) -> List[Dict[str, Any]]:
    """Return NEW event-log records since the last poll for this log.

    The Windows event-log API only supports BACKWARDS_READ efficiently, so we
    always walk newest -> oldest. The previous implementation broke the scan on
    the FIRST already-seen record, which -- because a backwards batch interleaves
    fresh Information records above older Error records -- could step over genuine
    new errors sitting lower in the same batch. Those events advanced the
    watermark and were then never re-read. This version instead SKIPS already-seen
    records and keeps scanning until it either exhausts the log, hits the scan
    ceiling, or descends fully past the watermark. Results are returned oldest
    -> newest.
    """
    if not IS_WINDOWS or win32evtlog is None:
        return []
    server = None  # local machine
    flags = win32evtlog.EVENTLOG_BACKWARDS_READ | win32evtlog.EVENTLOG_SEQUENTIAL_READ
    h = win32evtlog.OpenEventLog(server, log_name)
    found: List[Dict[str, Any]] = []
    last_seen = _event_state.get(log_name, 0)
    new_highest = last_seen
    cold_start = last_seen == 0
    scanned = 0
    try:
        stop = False
        while not stop:
            events = win32evtlog.ReadEventLog(h, flags, 0)
            if not events:
                break
            for ev in events:
                rec = ev.RecordNumber
                new_highest = max(new_highest, rec)

                # On a cold start we do not emit history: we only learn the
                # current high-water mark, then return nothing. Real events
                # start flowing on the next poll (<= EVENT_POLL_INTERVAL later).
                if cold_start:
                    continue

                scanned += 1
                if scanned > _MAX_SCAN_RECORDS:
                    stop = True
                    break

                # Already processed on a prior poll -> skip, but DO NOT abort the
                # scan: a newer-but-unseen record can sit below this one in a
                # backwards batch.
                if rec <= last_seen:
                    continue

                level_str = _event_level_str(ev)
                rank = {"Critical": 1, "Error": 2, "Warning": 3, "Information": 4, "Verbose": 5}[level_str]
                if rank > MIN_LEVEL:
                    continue

                try:
                    msg = win32evtlogutil.SafeFormatMessage(ev, log_name) or ""
                except Exception:
                    msg = ""
                if not msg:
                    msg = " ".join(ev.StringInserts or [])

                found.append({
                    "log_name": log_name,
                    "source": ev.SourceName,
                    "event_id": ev.EventID & 0xFFFF,  # mask qualifier bits
                    "level": level_str,
                    "time_created": _format_event_time(ev),
                    "computer": ev.ComputerName,
                    "user": str(ev.Sid) if ev.Sid else None,
                    "message": msg.strip(),
                    "record_id": rec,
                })
                if len(found) >= max_events:
                    stop = True
                    break
    finally:
        win32evtlog.CloseEventLog(h)

    _event_state[log_name] = new_highest
    # Backwards read produced newest-first; hand back chronological order.
    found.sort(key=lambda e: e["record_id"])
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


# ---------------------------------------------------------------------------
# Tier 2 hardware-health checks — all read-only, allowlisted, no shell=True.
# Some return richer data when run elevated; we degrade gracefully if not.
# ---------------------------------------------------------------------------
def _days_window(params: Dict[str, Any], default: int = 14) -> int:
    v = params.get("days_window", default)
    try:
        n = int(v)
    except Exception as e:
        raise ValueError(f"bad days_window: {v!r}") from e
    if n < 1 or n > 365:
        raise ValueError(f"days_window out of range: {n}")
    return n


def _run_powershell(script: str, timeout: int = 30) -> Dict[str, Any]:
    """Run a PowerShell snippet (read-only) and return raw stdout."""
    return _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        timeout=timeout,
    )


def _check_whea_errors(params: Dict[str, Any]) -> Dict[str, Any]:
    days = _days_window(params, 14)
    script = (
        f"$since = (Get-Date).AddDays(-{days}); "
        "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-WHEA-Logger'; StartTime=$since} "
        "-ErrorAction SilentlyContinue | "
        "Select-Object TimeCreated, Id, LevelDisplayName, Message | "
        "ConvertTo-Json -Depth 3 -Compress"
    )
    out = _run_powershell(script)
    rows: List[Dict[str, Any]] = []
    if out["exit_code"] == 0 and out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(out["stdout"])
            if isinstance(data, dict):
                data = [data]
            rows = data or []
        except Exception:
            rows = []
    uncorrected = 0
    corrected = 0
    components: Dict[str, int] = {}
    samples = []
    for r in rows[:50]:
        msg = (r.get("Message") or "").lower()
        lvl = (r.get("LevelDisplayName") or "").lower()
        if "uncorrected" in msg or "fatal" in msg or "uncorrectable" in msg or lvl == "critical":
            uncorrected += 1
        else:
            corrected += 1
        for kw in ("processor", "memory", "pci", "cache", "platform"):
            if kw in msg:
                components[kw] = components.get(kw, 0) + 1
        if len(samples) < 5:
            samples.append({"time": r.get("TimeCreated"), "id": r.get("Id"), "level": r.get("LevelDisplayName"), "snippet": (r.get("Message") or "")[:240]})
    return {
        "days_window": days,
        "total_count": len(rows),
        "uncorrected_count": uncorrected,
        "corrected_count": corrected,
        "components": components,
        "samples": samples,
        "elevated": ELEVATED,
        "raw": out,
    }


def _check_thermal_events(params: Dict[str, Any]) -> Dict[str, Any]:
    days = _days_window(params, 14)
    script = (
        f"$since = (Get-Date).AddDays(-{days}); "
        "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-Kernel-Processor-Power'; Id=37; StartTime=$since} "
        "-ErrorAction SilentlyContinue | "
        "Select-Object TimeCreated, Id | ConvertTo-Json -Depth 2 -Compress"
    )
    out = _run_powershell(script)
    rows: List[Dict[str, Any]] = []
    if out["exit_code"] == 0 and out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(out["stdout"])
            if isinstance(data, dict):
                data = [data]
            rows = data or []
        except Exception:
            rows = []
    return {
        "days_window": days,
        "count": len(rows),
        "samples": [{"time": r.get("TimeCreated")} for r in rows[:10]],
        "raw": out,
    }


def _check_gpu_health(params: Dict[str, Any]) -> Dict[str, Any]:
    days = _days_window(params, 30)
    live = _run_nvidia_smi() or {}
    # TDRs: Display source, event id 4101 in the System log.
    script = (
        f"$since = (Get-Date).AddDays(-{days}); "
        "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Display'; Id=4101; StartTime=$since} "
        "-ErrorAction SilentlyContinue | "
        "Select-Object TimeCreated, Id, Message | ConvertTo-Json -Depth 2 -Compress"
    )
    out = _run_powershell(script)
    rows: List[Dict[str, Any]] = []
    if out["exit_code"] == 0 and out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(out["stdout"])
            if isinstance(data, dict):
                data = [data]
            rows = data or []
        except Exception:
            rows = []
    return {
        "days_window": days,
        "tdr_count": len(rows),
        "tdr_samples": [{"time": r.get("TimeCreated"), "snippet": (r.get("Message") or "")[:200]} for r in rows[:10]],
        "live": live,
        "raw": out,
    }


def _check_memory_health(params: Dict[str, Any]) -> Dict[str, Any]:
    days = _days_window(params, 60)
    # MemoryDiagnostics-Results event log
    script = (
        f"$since = (Get-Date).AddDays(-{days}); "
        "Get-WinEvent -LogName 'Microsoft-Windows-MemoryDiagnostics-Results/Debug', "
        "             'Microsoft-Windows-MemoryDiagnostics-Results/Operational', "
        "             System -ErrorAction SilentlyContinue | "
        "Where-Object { $_.ProviderName -like '*MemoryDiagnostics*' -and $_.TimeCreated -ge $since } | "
        "Select-Object TimeCreated, Id, LevelDisplayName, Message | ConvertTo-Json -Depth 2 -Compress"
    )
    out = _run_powershell(script)
    rows: List[Dict[str, Any]] = []
    if out["exit_code"] == 0 and out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(out["stdout"])
            if isinstance(data, dict):
                data = [data]
            rows = data or []
        except Exception:
            rows = []
    failures = sum(1 for r in rows if (r.get("LevelDisplayName") or "").lower() in ("error", "critical"))
    warnings = sum(1 for r in rows if (r.get("LevelDisplayName") or "").lower() == "warning")
    # Memory-category WHEA — reuse the WHEA query but filter for "memory"
    whea = _check_whea_errors({"days_window": days})
    whea_mem = whea.get("components", {}).get("memory", 0)
    return {
        "days_window": days,
        "memdiag_count": len(rows),
        "memdiag_failures": failures,
        "memdiag_warnings": warnings,
        "whea_memory_count": whea_mem,
        "samples": [{"time": r.get("TimeCreated"), "level": r.get("LevelDisplayName"), "snippet": (r.get("Message") or "")[:200]} for r in rows[:5]],
        "raw": out,
    }


def _check_storage_health(params: Dict[str, Any]) -> Dict[str, Any]:
    days = _days_window(params, 14)
    # 1) SMART / reliability counters per physical disk
    smart_script = (
        "Get-PhysicalDisk | ForEach-Object { "
        "  $d = $_; $r = $d | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue; "
        "  [PSCustomObject]@{ "
        "    DeviceId=$d.DeviceId; FriendlyName=$d.FriendlyName; MediaType=$d.MediaType; "
        "    HealthStatus=$d.HealthStatus; OperationalStatus=$d.OperationalStatus; "
        "    SizeGB=[math]::Round($d.Size/1GB,2); "
        "    Reallocated=$r.ReadErrorsUncorrected; Pending=$r.WriteErrorsUncorrected; "
        "    Wear=$r.Wear; Temperature=$r.Temperature "
        "  } "
        "} | ConvertTo-Json -Depth 3 -Compress"
    )
    smart_out = _run_powershell(smart_script)
    disks: List[Dict[str, Any]] = []
    if smart_out["exit_code"] == 0 and smart_out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(smart_out["stdout"])
            if isinstance(data, dict):
                data = [data]
            for d in (data or []):
                disks.append({
                    "device_id": d.get("DeviceId"),
                    "friendly_name": d.get("FriendlyName"),
                    "media_type": d.get("MediaType"),
                    "health_status": d.get("HealthStatus"),
                    "operational_status": d.get("OperationalStatus"),
                    "size_gb": d.get("SizeGB"),
                    "reallocated_sectors": d.get("Reallocated") or 0,
                    "pending_sectors": d.get("Pending") or 0,
                    "wear_percent": d.get("Wear"),
                    "temperature_c": d.get("Temperature"),
                })
        except Exception:
            disks = []

    # 2) Disk error events in window (IDs 7, 11, 51, 153 from source 'disk')
    err_script = (
        f"$since = (Get-Date).AddDays(-{days}); "
        "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='disk'; Id=7,11,51,153; StartTime=$since} "
        "-ErrorAction SilentlyContinue | "
        "Select-Object TimeCreated, Id, LevelDisplayName, Message | ConvertTo-Json -Depth 2 -Compress"
    )
    err_out = _run_powershell(err_script)
    rows: List[Dict[str, Any]] = []
    if err_out["exit_code"] == 0 and err_out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(err_out["stdout"])
            if isinstance(data, dict):
                data = [data]
            rows = data or []
        except Exception:
            rows = []
    return {
        "days_window": days,
        "disks": disks,
        "disk_error_events": len(rows),
        "disk_error_samples": [{"time": r.get("TimeCreated"), "id": r.get("Id"), "snippet": (r.get("Message") or "")[:200]} for r in rows[:10]],
        "elevated": ELEVATED,
        "raw_smart_exit": smart_out["exit_code"],
        "raw_events_exit": err_out["exit_code"],
    }


def _check_nic_health(params: Dict[str, Any]) -> Dict[str, Any]:
    days = _days_window(params, 14)
    # NDIS + Intel e2f* + Tcpip media events. Read-only.
    script = (
        f"$since = (Get-Date).AddDays(-{days}); "
        "$providers = 'Microsoft-Windows-NDIS','e2fexpress','e2fnda','Tcpip'; "
        "Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName=$providers; StartTime=$since} "
        "-ErrorAction SilentlyContinue | "
        "Select-Object TimeCreated, Id, ProviderName, LevelDisplayName, Message | ConvertTo-Json -Depth 2 -Compress"
    )
    out = _run_powershell(script)
    rows: List[Dict[str, Any]] = []
    if out["exit_code"] == 0 and out["stdout"].strip():
        try:
            import json as _json
            data = _json.loads(out["stdout"])
            if isinstance(data, dict):
                data = [data]
            rows = data or []
        except Exception:
            rows = []
    resets = 0
    disconns = 0
    for r in rows:
        msg = (r.get("Message") or "").lower()
        if "reset" in msg:
            resets += 1
        if "disconnected" in msg or "media disconnected" in msg or "link down" in msg:
            disconns += 1
    return {
        "days_window": days,
        "total_events": len(rows),
        "reset_events": resets,
        "disconnect_events": disconns,
        "samples": [{"time": r.get("TimeCreated"), "id": r.get("Id"), "provider": r.get("ProviderName"), "snippet": (r.get("Message") or "")[:200]} for r in rows[:5]],
        "raw": out,
    }


def _check_battery_health(params: Dict[str, Any]) -> Dict[str, Any]:
    # Write the report to a temp dir we can read back. /batteryreport WRITES a
    # file but does not change any configuration — read-only diagnostic.
    import tempfile, os as _os
    tmp_dir = tempfile.gettempdir()
    out_html = _os.path.join(tmp_dir, "syssentry_battery.html")
    out = _run(["powercfg", "/batteryreport", "/output", out_html], timeout=20)
    has_battery = False
    design = None
    full = None
    cycles = None
    try:
        if _os.path.exists(out_html):
            with open(out_html, "r", encoding="utf-8", errors="ignore") as f:
                html = f.read()
            # Cheap parsing — look for the well-known capacity values.
            import re as _re
            m = _re.search(r"DESIGN CAPACITY.*?([\d,]+)\s*mWh", html, _re.I | _re.S)
            if m:
                has_battery = True
                design = int(m.group(1).replace(",", ""))
            m = _re.search(r"FULL CHARGE CAPACITY.*?([\d,]+)\s*mWh", html, _re.I | _re.S)
            if m:
                full = int(m.group(1).replace(",", ""))
            m = _re.search(r"CYCLE COUNT.*?(\d+)", html, _re.I | _re.S)
            if m:
                cycles = int(m.group(1))
    except Exception:
        pass
    wear_percent = None
    if design and full:
        wear_percent = round(max(0.0, (1.0 - (full / design))) * 100.0, 1)
    return {
        "has_battery": has_battery,
        "design_capacity_mwh": design,
        "full_charge_capacity_mwh": full,
        "cycle_count": cycles,
        "wear_percent": wear_percent or 0.0,
        "raw_exit": out["exit_code"],
    }


# Strict dispatch table — anything not in this dict is refused.
CHECK_DISPATCH: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    # Tier 1
    "resolve_clsid": _check_resolve_clsid,
    "resolve_appid": _check_resolve_appid,
    "service_status": _check_service_status,
    "process_owner": _check_process_owner,
    "driver_info": _check_driver_info,
    # Tier 2
    "whea_errors": _check_whea_errors,
    "thermal_events": _check_thermal_events,
    "gpu_health": _check_gpu_health,
    "memory_health": _check_memory_health,
    "storage_health": _check_storage_health,
    "nic_health": _check_nic_health,
    "battery_health": _check_battery_health,
    # NOTE: related_events and event_frequency are server-side (database reads),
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
        "agent_version": "1.1.0",
        "elevated": ELEVATED,
        "is_laptop": IS_LAPTOP,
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
