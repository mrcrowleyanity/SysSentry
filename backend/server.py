"""
SysSentry AI — Windows Event Log diagnostic & optimization backend.

Endpoints (all prefixed with /api):
  Agent ↔ backend:
    POST /api/agent/heartbeat            — helper agent ping (status, hostname, uptime)
    POST /api/agent/metrics              — helper agent posts system metrics
    POST /api/agent/events               — helper agent posts batched event-log rows
  Dashboard ↔ backend:
    GET  /api/agent/status               — connection status of helper agent
    GET  /api/system/metrics             — latest system metrics snapshot
    GET  /api/system/score               — computed system health score
    GET  /api/events                     — list of ingested events (filter/severity)
    GET  /api/events/{id}                — single event with diagnosis (if any)
    POST /api/events/{id}/diagnose       — AI: translate + diagnose a single event
    POST /api/optimize/recommend         — AI optimization recommendations
    POST /api/specs/advisor              — AI game/program spec advisor
    POST /api/seed/demo                  — populate demo data (for preview/testing)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import smtplib
import ssl
import uuid
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import aiosqlite
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.cors import CORSMiddleware

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# ---------------------------------------------------------------------------
# SQLite (replaces MongoDB) — one portable file next to the app, zero install
# residue on a client PC. Override the location with SYSSENTRY_DB_PATH.
#
# Schema philosophy: each former Mongo collection becomes a table with real
# columns ONLY for the fields the code filters/sorts on, plus a single JSON
# TEXT `data` column holding the full document. Reads return json.loads(data),
# so every API response keeps the exact same shape as before the migration.
# ---------------------------------------------------------------------------
DB_PATH = Path(os.environ.get("SYSSENTRY_DB_PATH") or (ROOT_DIR / "syssentry.db"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id              TEXT PRIMARY KEY,
    time_created    TEXT,
    computer        TEXT,
    severity_bucket TEXT,
    data            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_time_created ON events(time_created);
CREATE INDEX IF NOT EXISTS idx_events_computer     ON events(computer);

CREATE TABLE IF NOT EXISTS investigations (
    job_id TEXT PRIMARY KEY,
    status TEXT,
    data   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hardware_scans (
    id         TEXT PRIMARY KEY,
    created_at TEXT,
    data       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_metrics (
    captured_at TEXT,
    data        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_metrics_captured_at ON system_metrics(captured_at);

CREATE TABLE IF NOT EXISTS agent_state (
    key  TEXT PRIMARY KEY,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS check_results (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL
);
"""

_db_conn: Optional[aiosqlite.Connection] = None


async def _init_db() -> None:
    """Open the SQLite file (creating it and its tables if missing)."""
    global _db_conn
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _db_conn = await aiosqlite.connect(DB_PATH)
    await _db_conn.execute("PRAGMA journal_mode=WAL")
    await _db_conn.executescript(_SCHEMA)
    await _db_conn.commit()


async def _close_db() -> None:
    global _db_conn
    if _db_conn is not None:
        await _db_conn.close()
        _db_conn = None


def _dbc() -> aiosqlite.Connection:
    if _db_conn is None:
        raise RuntimeError("Database not initialized (startup event has not run).")
    return _db_conn


def _dumps(doc: dict) -> str:
    return json.dumps(doc, default=str)


async def _db_fetch_doc(sql: str, params=()) -> Optional[dict]:
    """Run a SELECT whose first column is the JSON `data` blob; return one doc."""
    async with _dbc().execute(sql, params) as cur:
        row = await cur.fetchone()
    return json.loads(row[0]) if row else None


async def _db_fetch_docs(sql: str, params=()) -> List[dict]:
    async with _dbc().execute(sql, params) as cur:
        rows = await cur.fetchall()
    return [json.loads(r[0]) for r in rows]


async def _db_count(sql: str, params=()) -> int:
    async with _dbc().execute(sql, params) as cur:
        row = await cur.fetchone()
    return int(row[0]) if row else 0


async def _db_exec(sql: str, params=()) -> None:
    await _dbc().execute(sql, params)
    await _dbc().commit()


async def _db_exec_many(sql: str, seq_of_params) -> None:
    await _dbc().executemany(sql, seq_of_params)
    await _dbc().commit()


# --- agent_state (single row keyed "agent") --------------------------------
async def _agent_state_put(doc: dict) -> None:
    """Mongo replace_one(..., upsert=True) → INSERT ON CONFLICT DO UPDATE."""
    await _db_exec(
        "INSERT INTO agent_state (key, data) VALUES ('agent', ?) "
        "ON CONFLICT(key) DO UPDATE SET data = excluded.data",
        (_dumps(doc),),
    )


async def _agent_state_merge(fields: dict) -> None:
    """Mongo update_one($set, upsert=True): merge fields into the single row."""
    doc = await _db_fetch_doc("SELECT data FROM agent_state WHERE key = 'agent'") or {}
    doc.update(fields)
    await _agent_state_put(doc)


# --- system_metrics ---------------------------------------------------------
async def _metrics_insert(doc: dict) -> None:
    await _db_exec(
        "INSERT INTO system_metrics (captured_at, data) VALUES (?, ?)",
        (doc["captured_at"], _dumps(doc)),
    )


async def _latest_metrics() -> Optional[dict]:
    return await _db_fetch_doc(
        "SELECT data FROM system_metrics ORDER BY captured_at DESC LIMIT 1"
    )


# --- events -----------------------------------------------------------------
async def _events_insert_many(docs: List[dict]) -> None:
    await _db_exec_many(
        "INSERT INTO events (id, time_created, computer, severity_bucket, data) VALUES (?, ?, ?, ?, ?)",
        [
            (d["id"], d["time_created"], d.get("computer"), d["severity_bucket"], _dumps(d))
            for d in docs
        ],
    )


async def _event_by_id(event_id: str) -> Optional[dict]:
    return await _db_fetch_doc("SELECT data FROM events WHERE id = ?", (event_id,))


async def _event_set_field(event_id: str, field: str, value: dict) -> None:
    """Mongo update_one($set: {field: subdoc}) → json_set on the data blob.

    `field` is a trusted literal from our own code, never user input.
    """
    await _db_exec(
        f"UPDATE events SET data = json_set(data, '$.{field}', json(?)) WHERE id = ?",
        (_dumps(value), event_id),
    )


def _like_pattern(term: str) -> str:
    """Substring match for SQLite LIKE (was Mongo $regex with re.escape)."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# --- investigations / hardware_scans ----------------------------------------
# Nested `checks[].id` / `checks[].status` lookups: we use SQLite's json_each()
# to scan the checks array inside the JSON blob instead of maintaining a side-
# index table. Rationale: this is a single-user local app with small job
# counts, json_each is plenty fast at that scale, and it avoids the dual-write
# consistency problem a side table would introduce (checks are rewritten
# wholesale every time a result comes in).
async def _inv_get(job_id: str) -> Optional[dict]:
    return await _db_fetch_doc("SELECT data FROM investigations WHERE job_id = ?", (job_id,))


async def _inv_insert(job: dict) -> None:
    await _db_exec(
        "INSERT INTO investigations (job_id, status, data) VALUES (?, ?, ?)",
        (job["job_id"], job.get("status"), _dumps(job)),
    )


async def _inv_merge(job_id: str, fields: dict) -> None:
    """Mongo update_one($set) → read-merge-write of the JSON doc (+ status col)."""
    doc = await _inv_get(job_id)
    if doc is None:
        return
    doc.update(fields)
    await _db_exec(
        "UPDATE investigations SET status = ?, data = ? WHERE job_id = ?",
        (doc.get("status"), _dumps(doc), job_id),
    )


async def _inv_latest_for_event(event_id: str) -> Optional[dict]:
    return await _db_fetch_doc(
        "SELECT data FROM investigations WHERE json_extract(data, '$.event_id') = ? "
        "ORDER BY json_extract(data, '$.created_at') DESC LIMIT 1",
        (event_id,),
    )


async def _inv_by_exec_id(exec_id: str) -> Optional[dict]:
    return await _db_fetch_doc(
        "SELECT data FROM investigations WHERE EXISTS ("
        "  SELECT 1 FROM json_each(investigations.data, '$.checks') AS je"
        "  WHERE json_extract(je.value, '$.id') = ?"
        ") LIMIT 1",
        (exec_id,),
    )


async def _inv_with_pending_checks(hostname: str) -> List[dict]:
    return await _db_fetch_docs(
        "SELECT data FROM investigations "
        "WHERE json_extract(data, '$.hostname') = ? AND status IN ('running', 'planning') "
        "AND EXISTS ("
        "  SELECT 1 FROM json_each(investigations.data, '$.checks') AS je"
        "  WHERE json_extract(je.value, '$.status') = 'pending'"
        ") ORDER BY json_extract(data, '$.created_at') DESC",
        (hostname,),
    )


async def _hw_get(scan_id: str) -> Optional[dict]:
    return await _db_fetch_doc("SELECT data FROM hardware_scans WHERE id = ?", (scan_id,))


async def _hw_insert(doc: dict) -> None:
    await _db_exec(
        "INSERT INTO hardware_scans (id, created_at, data) VALUES (?, ?, ?)",
        (doc["id"], doc.get("created_at"), _dumps(doc)),
    )


async def _hw_merge(scan_id: str, fields: dict) -> None:
    doc = await _hw_get(scan_id)
    if doc is None:
        return
    doc.update(fields)
    await _db_exec(
        "UPDATE hardware_scans SET data = ? WHERE id = ?",
        (_dumps(doc), scan_id),
    )


async def _hw_latest(hostname: Optional[str] = None) -> Optional[dict]:
    if hostname:
        return await _db_fetch_doc(
            "SELECT data FROM hardware_scans WHERE json_extract(data, '$.hostname') = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (hostname,),
        )
    return await _db_fetch_doc(
        "SELECT data FROM hardware_scans ORDER BY created_at DESC LIMIT 1"
    )


async def _hw_by_exec_id(exec_id: str) -> Optional[dict]:
    return await _db_fetch_doc(
        "SELECT data FROM hardware_scans WHERE EXISTS ("
        "  SELECT 1 FROM json_each(hardware_scans.data, '$.checks') AS je"
        "  WHERE json_extract(je.value, '$.id') = ?"
        ") LIMIT 1",
        (exec_id,),
    )


async def _hw_with_pending_checks(hostname: str) -> List[dict]:
    return await _db_fetch_docs(
        "SELECT data FROM hardware_scans "
        "WHERE json_extract(data, '$.hostname') = ? "
        "AND json_extract(data, '$.status') = 'running' "
        "AND EXISTS ("
        "  SELECT 1 FROM json_each(hardware_scans.data, '$.checks') AS je"
        "  WHERE json_extract(je.value, '$.status') = 'pending'"
        ") ORDER BY created_at DESC",
        (hostname,),
    )

EMERGENT_LLM_KEY = os.environ.get("EMERGENT_LLM_KEY", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()


def _api_key_for(provider: str) -> str:
    """Prefer user-supplied Anthropic key, fall back to Emergent Universal Key."""
    if ANTHROPIC_API_KEY:
        return ANTHROPIC_API_KEY
    return EMERGENT_LLM_KEY


def _key_source(provider: str) -> str:
    if ANTHROPIC_API_KEY:
        return "user_anthropic"
    return "emergent_universal"

# ---------------------------------------------------------------------------
# App + router
# ---------------------------------------------------------------------------
app = FastAPI(title="SysSentry AI")
api_router = APIRouter(prefix="/api")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("syssentry")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.isoformat()


class AgentHeartbeat(BaseModel):
    hostname: str
    os_version: Optional[str] = None
    agent_version: Optional[str] = "1.0.0"
    elevated: Optional[bool] = None              # Tier 2: agent running as Admin?
    is_laptop: Optional[bool] = None             # used to hide battery card on desktops


class AgentStatus(BaseModel):
    connected: bool
    hostname: Optional[str] = None
    os_version: Optional[str] = None
    last_seen: Optional[str] = None
    seconds_since_last_seen: Optional[float] = None
    elevated: Optional[bool] = None
    is_laptop: Optional[bool] = None


class CPUInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    cores: Optional[int] = None
    threads: Optional[int] = None
    usage_percent: Optional[float] = None
    frequency_mhz: Optional[float] = None


class MemoryInfo(BaseModel):
    total_gb: Optional[float] = None
    available_gb: Optional[float] = None
    used_percent: Optional[float] = None


class DiskInfo(BaseModel):
    mount: str
    total_gb: float
    used_gb: float
    free_gb: float
    used_percent: float


class GPUInfo(BaseModel):
    name: Optional[str] = None
    vram_gb: Optional[float] = None              # legacy / total VRAM
    vram_total_gb: Optional[float] = None
    vram_used_gb: Optional[float] = None
    usage_percent: Optional[float] = None
    temp_c: Optional[float] = None
    driver_version: Optional[str] = None


class StartupItem(BaseModel):
    name: str
    command: Optional[str] = None
    enabled: bool = True
    impact: Optional[str] = None  # low/medium/high


class TopProcess(BaseModel):
    pid: int
    name: str
    cpu_percent: float = 0.0
    memory_mb: float = 0.0


class SystemMetricsIn(BaseModel):
    hostname: str
    os_version: Optional[str] = None
    cpu: CPUInfo = Field(default_factory=CPUInfo)
    memory: MemoryInfo = Field(default_factory=MemoryInfo)
    disks: List[DiskInfo] = Field(default_factory=list)
    gpu: Optional[GPUInfo] = None
    uptime_seconds: Optional[float] = None
    startup_items: List[StartupItem] = Field(default_factory=list)
    top_processes: List[TopProcess] = Field(default_factory=list)
    boot_time: Optional[str] = None


class SystemMetricsOut(SystemMetricsIn):
    id: str
    captured_at: str


class EventIn(BaseModel):
    log_name: str  # System, Application, Security
    source: str
    event_id: int
    level: str  # Critical, Error, Warning, Information, Verbose
    time_created: str  # ISO
    computer: Optional[str] = None
    user: Optional[str] = None
    message: str
    record_id: Optional[int] = None


class EventBatchIn(BaseModel):
    hostname: str
    events: List[EventIn]


class Diagnosis(BaseModel):
    plain_english: str
    likely_cause: str
    severity: str  # info/warning/critical
    # Action urgency — separate from severity (which drives event-list
    # filtering/coloring). Optional so records created before the field
    # existed still load.
    urgency: Optional[str] = None         # act_now|act_soon|monitor|ignore
    urgency_reason: Optional[str] = None  # one short sentence
    recommended_actions: List[str]
    references: List[str] = Field(default_factory=list)
    model_used: str
    generated_at: str


class EventOut(BaseModel):
    id: str
    log_name: str
    source: str
    event_id: int
    level: str
    severity_bucket: str  # critical|error|warning|info
    time_created: str
    computer: Optional[str] = None
    user: Optional[str] = None
    message: str
    record_id: Optional[int] = None
    ingested_at: str
    diagnosis: Optional[Diagnosis] = None
    investigation: Optional[dict] = None
    # Computed on read from BENIGN_EVENT_SIGNATURES — never stored (additive field).
    benign: bool = False


class DiagnoseRequest(BaseModel):
    provider: str = "anthropic"  # ignored — Anthropic is the only provider (Tier 2 brief)
    model: Optional[str] = None  # default per provider


class OptimizeRequest(BaseModel):
    provider: str = "anthropic"  # ignored
    model: Optional[str] = None
    focus: Optional[str] = None  # disk|startup|services|memory|all


class SpecAdvisorRequest(BaseModel):
    provider: str = "anthropic"  # ignored
    model: Optional[str] = None
    program_name: str
    program_type: str = "game"  # game|app
    notes: Optional[str] = None


# ---------------------------------------------------------------------------
# Investigation (Tier 1) — read-only root-cause investigation models
# ---------------------------------------------------------------------------
class InvestigateRequest(BaseModel):
    provider: str = "anthropic"  # local default per build brief
    model: Optional[str] = None


class CheckExecution(BaseModel):
    """One check the agent (or server) will run for an investigation."""
    id: str                              # unique uuid per execution
    check_id: str                        # catalog id (e.g. "resolve_clsid")
    params: dict = Field(default_factory=dict)
    reason: Optional[str] = None         # AI's rationale for choosing this check
    runs_on: str = "agent"               # "agent" or "server"
    status: str = "pending"              # pending|running|done|failed|skipped
    result: Optional[dict] = None        # whatever the check returned
    error: Optional[str] = None
    queued_at: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None


class InvestigationEvidence(BaseModel):
    check: str
    finding: str


class Investigation(BaseModel):
    job_id: str
    event_id: str
    hostname: Optional[str] = None
    status: str = "planning"             # planning|running|synthesizing|complete|failed
    plan_summary: Optional[str] = None
    checks: List[CheckExecution] = Field(default_factory=list)
    # AI synthesis (populated when all checks are done)
    root_cause: Optional[str] = None
    evidence: List[InvestigationEvidence] = Field(default_factory=list)
    confidence: Optional[str] = None     # high|medium|low
    urgency: Optional[str] = None        # act_now|act_soon|monitor|ignore (optional: pre-existing records)
    urgency_reason: Optional[str] = None # one short sentence
    affected_component: Optional[str] = None
    recommended_actions: List[str] = Field(default_factory=list)
    references: List[str] = Field(default_factory=list)
    model_used: Optional[str] = None
    created_at: str
    completed_at: Optional[str] = None
    error: Optional[str] = None


class AgentCheckResultIn(BaseModel):
    """Posted by the helper agent when a single check completes."""
    success: bool
    result: Optional[dict] = None
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
SEVERITY_MAP = {
    "Critical": "critical",
    "Error": "error",
    "Warning": "warning",
    "Information": "info",
    "Verbose": "info",
    "1": "critical",
    "2": "error",
    "3": "warning",
    "4": "info",
    "5": "info",
}


def _severity_bucket(level: str) -> str:
    return SEVERITY_MAP.get(level, "info")


# Action urgency shown on diagnosis / investigation results. Deliberately a
# NEW field: severity keeps driving event-list filtering/coloring unchanged.
URGENCY_LEVELS = ("act_now", "act_soon", "monitor", "ignore")

SEVERITY_TO_URGENCY = {
    "critical": "act_now",
    "error": "act_soon",
    "warning": "monitor",
    "info": "ignore",
}


def _resolve_urgency(raw_urgency, raw_reason, severity: str) -> tuple:
    """Validate the model's urgency; fall back to a severity-derived value so
    the field is never blank on a fresh diagnosis/investigation."""
    urgency = str(raw_urgency or "").strip().lower()
    if urgency in URGENCY_LEVELS:
        reason = str(raw_reason or "").strip() or f"The AI rated this '{urgency.replace('_', ' ')}'."
        return urgency, reason
    fallback = SEVERITY_TO_URGENCY.get(str(severity or "").strip().lower(), "monitor")
    return fallback, f"Derived from event severity '{severity}' (AI did not return an urgency)."


# ---------------------------------------------------------------------------
# Benign-noise event signatures.
#
# Events matching one of these signatures are STILL collected and stored
# exactly like every other event — nothing is dropped at ingestion and
# nothing is deleted. They are only:
#   * hidden from the default dashboard view (GET /api/events, unless
#     include_benign=true), and
#   * rolled up into a single summary line in the diagnostic report instead
#     of being listed individually.
#
# Matching is (source fragment, event_id): the fragment is compared
# case-insensitively as a substring of the event source, so both
# "DistributedCOM" and "Microsoft-Windows-DistributedCOM" match the same
# signature. The label is used in report summary lines.
#
# TO ADD MORE KNOWN NOISE: append ("source fragment", event_id, "label").
# ---------------------------------------------------------------------------
BENIGN_EVENT_SIGNATURES = [
    # DCOM permission warnings — ubiquitous Windows noise, harmless.
    ("distributedcom", 10016, "DCOM 10016"),
    # Certificate AutoEnrollment failing on non-domain machines.
    ("autoenrollment", 64, "AutoEnrollment 64"),
    # Microsoft-Windows-WMI IntelMEProv provider-registration warning.
    # (Full provider prefix so unrelated sources merely containing "wmi"
    # with event id 63 don't get swept up.)
    ("microsoft-windows-wmi", 63, "WMI 63"),
]


def _benign_label(source, event_id) -> Optional[str]:
    """Return the signature label if (source, event_id) is known-benign."""
    src = str(source or "").lower()
    for fragment, eid, label in BENIGN_EVENT_SIGNATURES:
        if eid == event_id and fragment in src:
            return label
    return None


def _mark_benign(doc: dict) -> dict:
    """Computed on READ only — stored event data is never altered."""
    doc["benign"] = _benign_label(doc.get("source"), doc.get("event_id")) is not None
    return doc


def _benign_exclusion_sql(where: List[str], params: List) -> None:
    """Append SQL that filters known-benign events out of an events query."""
    for fragment, eid, _label in BENIGN_EVENT_SIGNATURES:
        where.append(
            "NOT (instr(lower(json_extract(data, '$.source')), ?) > 0 "
            "AND json_extract(data, '$.event_id') = ?)"
        )
        params.extend([fragment, eid])


def _default_model(provider: str) -> str:
    # Per Tier 2 build brief, Anthropic is the only provider.
    return "claude-sonnet-4-5-20250929"


def _resolve_provider(_requested: Optional[str]) -> str:
    """Tier 2 brief: ignore the request's provider field; always use Anthropic."""
    return "anthropic"


async def _agent_doc():
    return await _db_fetch_doc("SELECT data FROM agent_state WHERE key = 'agent'")


def _parse_json_blob(text: str) -> Optional[dict]:
    """Extract first JSON object from an LLM response."""
    if not text:
        return None
    # Strip code fences
    text = re.sub(r"^```(?:json)?", "", text.strip(), flags=re.MULTILINE)
    text = re.sub(r"```$", "", text.strip(), flags=re.MULTILINE)
    # Try whole
    try:
        return json.loads(text)
    except Exception:
        pass
    # Find first {...} block (greedy)
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


async def _llm_json(
    *,
    provider: str,
    model: str,
    system_message: str,
    user_message: str,
    session_id: str,
    max_tokens: int = 2048,
) -> dict:
    """Run a non-streaming LLM call and parse JSON output.

    Tier 2 brief: Anthropic only. We ignore the requested provider, force
    'anthropic', and call the official Anthropic SDK directly. Emergent
    Universal Key is used as a fallback ONLY when running on the Emergent
    platform (which preinstalls emergentintegrations); locally, the user's
    own ANTHROPIC_API_KEY is required.
    """
    provider = "anthropic"
    model = model or _default_model(provider)
    api_key = _api_key_for(provider)
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="No Anthropic API key configured. Set ANTHROPIC_API_KEY in backend/.env.",
        )

    source = _key_source(provider)

    try:
        if source == "emergent_universal":
            text = await _call_emergent(api_key, provider, model, system_message, user_message, session_id)
        else:
            text = await _call_anthropic_direct(api_key, model, system_message, user_message, max_tokens=max_tokens)
    except HTTPException:
        raise
    except Exception as e:
        err_str = str(e)
        lower = err_str.lower()
        if "credit balance is too low" in lower or "insufficient_quota" in lower or "billing" in lower:
            raise HTTPException(
                status_code=402,
                detail=(
                    "Anthropic account has insufficient credit. Top up your Anthropic billing "
                    f"to keep AI features working. (key source: {source})"
                ),
            ) from e
        if "invalid_api_key" in lower or "authentication" in lower or "401" in err_str:
            raise HTTPException(
                status_code=401,
                detail=(
                    "Anthropic rejected the API key. Check your ANTHROPIC_API_KEY in backend/.env. "
                    f"(key source: {source})"
                ),
            ) from e
        raise HTTPException(
            status_code=502,
            detail=f"Anthropic call failed: {err_str[:300]}",
        ) from e

    parsed = _parse_json_blob(text)
    if not parsed:
        raise HTTPException(
            status_code=502,
            detail=f"LLM response was not valid JSON. Raw: {text[:300]}",
        )
    return parsed


async def _call_anthropic_direct(api_key: str, model: str, system_message: str, user_message: str, max_tokens: int = 2048) -> str:
    """Call Anthropic directly using the official SDK."""
    from anthropic import AsyncAnthropic
    client = AsyncAnthropic(api_key=api_key)
    resp = await client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system_message,
        messages=[{"role": "user", "content": user_message}],
    )
    parts = []
    for block in resp.content:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


async def _call_emergent(
    api_key: str, provider: str, model: str, system_message: str, user_message: str, session_id: str
) -> str:
    """Call via Emergent Universal Key (only available on the Emergent platform)."""
    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage
    except ImportError as e:
        raise HTTPException(
            status_code=500,
            detail=(
                "Emergent Universal Key is configured, but the `emergentintegrations` library "
                "is not installed (it only runs on the Emergent platform). For local use, set "
                "ANTHROPIC_API_KEY in backend/.env instead."
            ),
        ) from e
    chat = LlmChat(
        api_key=api_key,
        session_id=session_id,
        system_message=system_message,
    ).with_model(provider, model)
    raw = await chat.send_message(UserMessage(text=user_message))
    return raw if isinstance(raw, str) else getattr(raw, "content", str(raw))


# ---------------------------------------------------------------------------
# Routes — basic
# ---------------------------------------------------------------------------
@api_router.get("/")
async def root():
    return {"name": "SysSentry AI", "status": "ok", "time": _iso(_now())}


# ---------------------------------------------------------------------------
# Routes — agent ingest
# ---------------------------------------------------------------------------
@api_router.post("/agent/heartbeat")
async def agent_heartbeat(hb: AgentHeartbeat):
    doc = {
        "hostname": hb.hostname,
        "os_version": hb.os_version,
        "agent_version": hb.agent_version,
        "elevated": hb.elevated,
        "is_laptop": hb.is_laptop,
        "last_seen": _iso(_now()),
    }
    await _agent_state_put(doc)
    return {"ok": True, "last_seen": doc["last_seen"]}


@api_router.get("/agent/status", response_model=AgentStatus)
async def agent_status():
    doc = await _agent_doc()
    if not doc or not doc.get("last_seen"):
        return AgentStatus(connected=False)
    last_seen = datetime.fromisoformat(doc["last_seen"])
    delta = (_now() - last_seen).total_seconds()
    return AgentStatus(
        connected=delta < 90,
        hostname=doc.get("hostname"),
        os_version=doc.get("os_version"),
        last_seen=doc["last_seen"],
        seconds_since_last_seen=delta,
        elevated=doc.get("elevated"),
        is_laptop=doc.get("is_laptop"),
    )


@api_router.post("/agent/metrics")
async def agent_metrics(m: SystemMetricsIn):
    doc = m.model_dump()
    doc["id"] = str(uuid.uuid4())
    doc["captured_at"] = _iso(_now())
    await _metrics_insert(doc)
    # Also update agent heartbeat last_seen
    await _agent_state_merge(
        {
            "hostname": m.hostname,
            "os_version": m.os_version,
            "last_seen": _iso(_now()),
        }
    )
    return {"ok": True, "id": doc["id"]}


@api_router.get("/system/metrics", response_model=Optional[SystemMetricsOut])
async def get_latest_metrics():
    return await _latest_metrics()


@api_router.get("/system/score")
async def system_score():
    """Compute a simple health score (0-100) from latest metrics + recent events."""
    metrics = await _latest_metrics()
    score = 100
    factors: List[dict] = []

    if metrics:
        cpu_use = (metrics.get("cpu") or {}).get("usage_percent") or 0
        if cpu_use > 85:
            score -= 15
            factors.append({"name": "CPU usage", "value": f"{cpu_use:.0f}%", "delta": -15})
        elif cpu_use > 70:
            score -= 7
            factors.append({"name": "CPU usage", "value": f"{cpu_use:.0f}%", "delta": -7})

        mem_use = (metrics.get("memory") or {}).get("used_percent") or 0
        if mem_use > 90:
            score -= 15
            factors.append({"name": "Memory pressure", "value": f"{mem_use:.0f}%", "delta": -15})
        elif mem_use > 75:
            score -= 7
            factors.append({"name": "Memory pressure", "value": f"{mem_use:.0f}%", "delta": -7})

        for d in metrics.get("disks", []) or []:
            up = d.get("used_percent", 0)
            if up > 90:
                score -= 10
                factors.append({"name": f"Disk {d.get('mount')} almost full", "value": f"{up:.0f}%", "delta": -10})
            elif up > 80:
                score -= 4
                factors.append({"name": f"Disk {d.get('mount')} filling up", "value": f"{up:.0f}%", "delta": -4})

    # recent critical / error events in last 24h
    cutoff = _iso(_now() - timedelta(hours=24))
    crit = await _db_count(
        "SELECT COUNT(*) FROM events WHERE severity_bucket = ? AND time_created >= ?",
        ("critical", cutoff),
    )
    err = await _db_count(
        "SELECT COUNT(*) FROM events WHERE severity_bucket = ? AND time_created >= ?",
        ("error", cutoff),
    )
    if crit:
        d = min(25, crit * 5)
        score -= d
        factors.append({"name": f"{crit} critical events / 24h", "value": str(crit), "delta": -d})
    if err:
        d = min(15, err * 2)
        score -= d
        factors.append({"name": f"{err} error events / 24h", "value": str(err), "delta": -d})

    score = max(0, min(100, score))
    status = "excellent" if score >= 85 else "good" if score >= 70 else "attention" if score >= 50 else "critical"
    return {"score": score, "status": status, "factors": factors, "computed_at": _iso(_now())}


# ---------------------------------------------------------------------------
# Routes — events
# ---------------------------------------------------------------------------
@api_router.post("/agent/events")
async def agent_events(batch: EventBatchIn):
    inserted = 0
    skipped = 0
    docs = []
    for e in batch.events:
        # de-dupe on (hostname, log_name, record_id) when record_id present
        if e.record_id is not None:
            existing = await _db_count(
                "SELECT COUNT(*) FROM events WHERE computer = ? "
                "AND json_extract(data, '$.log_name') = ? "
                "AND json_extract(data, '$.record_id') = ?",
                (e.computer or batch.hostname, e.log_name, e.record_id),
            )
            if existing:
                skipped += 1
                continue
        ev = {
            "id": str(uuid.uuid4()),
            "log_name": e.log_name,
            "source": e.source,
            "event_id": e.event_id,
            "level": e.level,
            "severity_bucket": _severity_bucket(e.level),
            "time_created": e.time_created,
            "computer": e.computer or batch.hostname,
            "user": e.user,
            "message": e.message,
            "record_id": e.record_id,
            "ingested_at": _iso(_now()),
            "diagnosis": None,
        }
        docs.append(ev)
    if docs:
        await _events_insert_many(docs)
        inserted = len(docs)
    return {"inserted": inserted, "skipped": skipped}


@api_router.get("/events", response_model=List[EventOut])
async def list_events(
    severity: Optional[str] = Query(None),
    log_name: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(50, le=500),
    include_benign: bool = Query(False),
):
    where: List[str] = []
    params: List = []
    if not include_benign:
        _benign_exclusion_sql(where, params)
    if severity and severity != "all":
        where.append("severity_bucket = ?")
        params.append(severity)
    if log_name and log_name != "all":
        where.append("json_extract(data, '$.log_name') = ?")
        params.append(log_name)
    if search:
        # SQLite LIKE is case-insensitive for ASCII (same as $regex/$options:"i")
        like = _like_pattern(search)
        ors = [
            "json_extract(data, '$.message') LIKE ? ESCAPE '\\'",
            "json_extract(data, '$.source') LIKE ? ESCAPE '\\'",
        ]
        params.extend([like, like])
        # event_id numeric match
        if search.isdigit():
            ors.append("json_extract(data, '$.event_id') = ?")
            params.append(int(search))
        where.append("(" + " OR ".join(ors) + ")")
    sql = "SELECT data FROM events"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY time_created DESC LIMIT ?"
    params.append(limit)
    return [_mark_benign(d) for d in await _db_fetch_docs(sql, params)]


@api_router.get("/events/{event_id}", response_model=EventOut)
async def get_event(event_id: str):
    doc = await _event_by_id(event_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Event not found")
    return _mark_benign(doc)


@api_router.post("/events/{event_id}/diagnose", response_model=EventOut)
async def diagnose_event(event_id: str, req: DiagnoseRequest):
    doc = await _event_by_id(event_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Event not found")

    provider = _resolve_provider(req.provider)
    model = req.model or _default_model(provider)

    system_msg = (
        "You are SysSentry AI — a senior Windows systems engineer who translates "
        "raw Windows Event Log entries into clear plain English a non-technical user "
        "can understand, then gives concrete troubleshooting steps. "
        "Always respond with STRICT JSON only — no prose, no markdown, no code fences. "
        "Schema: {"
        '"plain_english": string (2-3 sentences, plain English), '
        '"likely_cause": string (one paragraph), '
        '"severity": "info"|"warning"|"critical", '
        '"urgency": "act_now"|"act_soon"|"monitor"|"ignore" (how urgently the user should act), '
        '"urgency_reason": string (one short sentence explaining the urgency), '
        '"recommended_actions": [string, ...] (3-6 concrete steps), '
        '"references": [string, ...] (URLs or KB IDs, can be empty)'
        "}"
    )
    user_msg = (
        "Translate and diagnose this Windows event.\n"
        f"Log: {doc['log_name']}\n"
        f"Source: {doc['source']}\n"
        f"Event ID: {doc['event_id']}\n"
        f"Level: {doc['level']}\n"
        f"Time: {doc['time_created']}\n"
        f"Computer: {doc.get('computer')}\n"
        f"User: {doc.get('user')}\n"
        f"Message:\n{doc['message']}\n\n"
        "Return JSON only."
    )

    parsed = await _llm_json(
        provider=provider,
        model=model,
        system_message=system_msg,
        user_message=user_msg,
        session_id=f"diag-{event_id}",
    )
    severity = parsed.get("severity", doc["severity_bucket"])
    urgency, urgency_reason = _resolve_urgency(
        parsed.get("urgency"), parsed.get("urgency_reason"), severity
    )
    diagnosis = {
        "plain_english": parsed.get("plain_english", ""),
        "likely_cause": parsed.get("likely_cause", ""),
        "severity": severity,
        "urgency": urgency,
        "urgency_reason": urgency_reason,
        "recommended_actions": parsed.get("recommended_actions", []) or [],
        "references": parsed.get("references", []) or [],
        "model_used": f"{provider}:{model}",
        "generated_at": _iso(_now()),
    }
    await _event_set_field(event_id, "diagnosis", diagnosis)
    doc["diagnosis"] = diagnosis
    return _mark_benign(doc)


# ---------------------------------------------------------------------------
# Routes — optimization & spec advisor
# ---------------------------------------------------------------------------
@api_router.post("/optimize/recommend")
async def optimize_recommend(req: OptimizeRequest):
    metrics = await _latest_metrics()
    if not metrics:
        raise HTTPException(
            status_code=404,
            detail="No system metrics yet. Connect the helper agent first.",
        )
    provider = _resolve_provider(req.provider)
    model = req.model or _default_model(provider)

    system_msg = (
        "You are SysSentry AI's optimization engine. Given a Windows machine's metrics, "
        "produce safe, concrete tuning recommendations covering disk cleanup, startup programs, "
        "Windows services, memory/CPU hogs, and general performance. "
        "STRICT JSON ONLY. Schema: {"
        '"summary": string, '
        '"categories": ['
        '{"name": "Disk Cleanup"|"Startup"|"Services"|"Memory & CPU"|"General",'
        '"recommendations":[{"title":string,"why":string,"how":string,"risk":"low"|"medium"|"high","estimated_gain":string}]}'
        "]}"
    )
    payload = {
        "focus": req.focus or "all",
        "cpu": metrics.get("cpu"),
        "memory": metrics.get("memory"),
        "disks": metrics.get("disks"),
        "gpu": metrics.get("gpu"),
        "startup_items": metrics.get("startup_items"),
        "top_processes": metrics.get("top_processes"),
        "uptime_seconds": metrics.get("uptime_seconds"),
        "os_version": metrics.get("os_version"),
    }
    user_msg = (
        "Recommend safe optimizations for the following Windows machine. "
        "Only suggest changes a careful user can do themselves. "
        "Mention risk and estimated gain. Return JSON only.\n\n"
        f"METRICS: {json.dumps(payload, default=str)}"
    )
    parsed = await _llm_json(
        provider=provider,
        model=model,
        system_message=system_msg,
        user_message=user_msg,
        session_id=f"opt-{uuid.uuid4()}",
        max_tokens=4096,  # optimize emits summary + 5 categories ⇒ larger budget
    )
    parsed["model_used"] = f"{provider}:{model}"
    parsed["generated_at"] = _iso(_now())
    return parsed


@api_router.post("/specs/advisor")
async def specs_advisor(req: SpecAdvisorRequest):
    metrics = await _latest_metrics()
    if not metrics:
        raise HTTPException(
            status_code=404,
            detail="No system metrics yet. Connect the helper agent first.",
        )
    provider = _resolve_provider(req.provider)
    model = req.model or _default_model(provider)

    system_msg = (
        "You are SysSentry AI's spec advisor. Given a Windows machine's hardware and a program/game, "
        "decide what settings the machine can SAFELY handle. "
        "STRICT JSON ONLY. Schema: {"
        '"verdict": "can_run_great"|"can_run_well"|"can_run_with_tweaks"|"not_recommended", '
        '"summary": string, '
        '"recommended_settings": {"resolution": string, "preset": string, "framerate_target": string, "notes": string}, '
        '"per_setting": [{"name": string, "value": string, "reason": string}], '
        '"bottlenecks": [string], '
        '"upgrade_suggestions": [string]'
        "}"
    )
    payload = {
        "program_name": req.program_name,
        "program_type": req.program_type,
        "notes": req.notes,
        "cpu": metrics.get("cpu"),
        "memory": metrics.get("memory"),
        "disks": metrics.get("disks"),
        "gpu": metrics.get("gpu"),
        "os_version": metrics.get("os_version"),
    }
    user_msg = (
        "Recommend safe settings for this program on the given machine. JSON only.\n\n"
        f"INPUT: {json.dumps(payload, default=str)}"
    )
    parsed = await _llm_json(
        provider=provider,
        model=model,
        system_message=system_msg,
        user_message=user_msg,
        session_id=f"spec-{uuid.uuid4()}",
    )
    parsed["model_used"] = f"{provider}:{model}"
    parsed["generated_at"] = _iso(_now())
    parsed["program_name"] = req.program_name
    return parsed


# ---------------------------------------------------------------------------
# Demo seed (for preview environment without a Windows agent)
# ---------------------------------------------------------------------------
DEMO_EVENTS = [
    {
        "log_name": "System",
        "source": "Disk",
        "event_id": 7,
        "level": "Error",
        "message": "The device, \\Device\\Harddisk0\\DR0, has a bad block.",
    },
    {
        "log_name": "System",
        "source": "Kernel-Power",
        "event_id": 41,
        "level": "Critical",
        "message": "The system has rebooted without cleanly shutting down first. This error could be caused if the system stopped responding, crashed, or lost power unexpectedly.",
    },
    {
        "log_name": "Application",
        "source": "Application Error",
        "event_id": 1000,
        "level": "Error",
        "message": "Faulting application name: chrome.exe, version: 130.0.6723.117, time stamp: 0x66f8a2cd, Faulting module name: KERNELBASE.dll, Exception code: 0xc0000409.",
    },
    {
        "log_name": "System",
        "source": "DistributedCOM",
        "event_id": 10016,
        "level": "Warning",
        "message": "The application-specific permission settings do not grant Local Activation permission for the COM Server application with CLSID {D63B10C5-BB46-4990-A94F-E40B9D520160} to the user NT AUTHORITY\\LOCAL SERVICE SID.",
    },
    {
        "log_name": "System",
        "source": "Service Control Manager",
        "event_id": 7034,
        "level": "Error",
        "message": "The Windows Search service terminated unexpectedly. It has done this 3 time(s).",
    },
    {
        "log_name": "Application",
        "source": "MsiInstaller",
        "event_id": 1033,
        "level": "Information",
        "message": "Windows Installer installed the product. Product Name: Visual C++ 2022 Redistributable.",
    },
    {
        "log_name": "System",
        "source": "WHEA-Logger",
        "event_id": 18,
        "level": "Critical",
        "message": "A fatal hardware error has occurred. Component: Processor Core. Error Source: Machine Check Exception.",
    },
    {
        "log_name": "Security",
        "source": "Microsoft-Windows-Security-Auditing",
        "event_id": 4625,
        "level": "Warning",
        "message": "An account failed to log on. Failure Reason: Unknown user name or bad password. Account For Which Logon Failed: admin.",
    },
]


@api_router.post("/seed/demo")
async def seed_demo():
    """Populate demo system metrics + recent events so the dashboard isn't empty in preview."""
    hostname = "DEMO-PC"
    now = _now()

    # metrics
    metrics = {
        "id": str(uuid.uuid4()),
        "hostname": hostname,
        "os_version": "Windows 11 Pro 23H2 (build 22631.4317)",
        "cpu": {
            "name": "AMD Ryzen 7 5800X 8-Core",
            "cores": 8,
            "threads": 16,
            "usage_percent": 38.4,
            "frequency_mhz": 3800.0,
        },
        "memory": {"total_gb": 32.0, "available_gb": 11.2, "used_percent": 65.0},
        "disks": [
            {"mount": "C:", "total_gb": 931.5, "used_gb": 812.0, "free_gb": 119.5, "used_percent": 87.2},
            {"mount": "D:", "total_gb": 1863.0, "used_gb": 540.0, "free_gb": 1323.0, "used_percent": 29.0},
        ],
        "gpu": {
            "name": "NVIDIA GeForce RTX 3070",
            "vram_gb": 8.0,
            "vram_total_gb": 8.0,
            "vram_used_gb": 4.2,
            "usage_percent": 26.0,
            "temp_c": 58.0,
            "driver_version": "551.86",
        },
        "uptime_seconds": 56700.0,
        "boot_time": _iso(now - timedelta(seconds=56700)),
        "startup_items": [
            {"name": "Steam", "command": "C:\\Program Files (x86)\\Steam\\steam.exe -silent", "enabled": True, "impact": "high"},
            {"name": "Discord", "command": "C:\\Users\\demo\\AppData\\Local\\Discord\\Update.exe", "enabled": True, "impact": "medium"},
            {"name": "OneDrive", "command": "C:\\Users\\demo\\AppData\\Local\\Microsoft\\OneDrive\\OneDrive.exe", "enabled": True, "impact": "medium"},
            {"name": "Spotify", "command": "C:\\Users\\demo\\AppData\\Roaming\\Spotify\\Spotify.exe", "enabled": True, "impact": "low"},
            {"name": "Adobe Updater", "command": "C:\\Program Files (x86)\\Common Files\\Adobe\\Updater\\AdobeUpdater.exe", "enabled": True, "impact": "high"},
        ],
        "top_processes": [
            {"pid": 1234, "name": "chrome.exe", "cpu_percent": 18.2, "memory_mb": 2840.0},
            {"pid": 2456, "name": "Discord.exe", "cpu_percent": 6.4, "memory_mb": 410.0},
            {"pid": 3120, "name": "Code.exe", "cpu_percent": 9.1, "memory_mb": 1320.0},
            {"pid": 980, "name": "MsMpEng.exe", "cpu_percent": 5.7, "memory_mb": 290.0},
            {"pid": 5520, "name": "Spotify.exe", "cpu_percent": 1.2, "memory_mb": 270.0},
        ],
        "captured_at": _iso(now),
    }
    await _metrics_insert(metrics)

    # agent state
    await _agent_state_put(
        {
            "hostname": hostname,
            "os_version": metrics["os_version"],
            "agent_version": "1.0.0-demo",
            "elevated": True,
            "is_laptop": False,
            "last_seen": _iso(now),
        }
    )

    # events
    await _db_exec("DELETE FROM events WHERE computer = ?", (hostname,))
    docs = []
    for i, e in enumerate(DEMO_EVENTS):
        t = now - timedelta(minutes=8 * i + 3)
        docs.append({
            "id": str(uuid.uuid4()),
            "log_name": e["log_name"],
            "source": e["source"],
            "event_id": e["event_id"],
            "level": e["level"],
            "severity_bucket": _severity_bucket(e["level"]),
            "time_created": _iso(t),
            "computer": hostname,
            "user": None,
            "message": e["message"],
            "record_id": 10000 + i,
            "ingested_at": _iso(now),
            "diagnosis": None,
        })
    if docs:
        await _events_insert_many(docs)

    return {"ok": True, "events": len(docs), "metrics_id": metrics["id"]}


@api_router.get("/llm/status")
async def llm_status():
    """Report Anthropic key availability. Never exposes the key itself."""
    return {
        "anthropic": {
            "key_source": _key_source("anthropic"),
            "has_user_key": bool(ANTHROPIC_API_KEY),
            "available": bool(_api_key_for("anthropic")),
            "default_model": _default_model("anthropic"),
        },
        "emergent_universal_available": bool(EMERGENT_LLM_KEY),
    }


# ---------------------------------------------------------------------------
# Investigation (Tier 1) — read-only root-cause investigation agent
#
# Safety design (from the SysSentry build brief, Part 2):
#   * The AI never emits free-form shell commands. It selects checks by ID from
#     a FIXED catalog and supplies constrained parameters.
#   * The server validates every parameter against a regex before queueing the
#     check, and the helper agent ALSO validates again before executing — defence
#     in depth.
#   * Every check is strictly READ-ONLY. No writes, no repairs, no config changes.
#   * Every check result is time-stamped and stored in the `check_results` table so that
#     Tier 3 (trend warnings) can mine history without any schema changes.
# ---------------------------------------------------------------------------
GUID_RE = re.compile(r"^\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?$")
SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9_\.\-]{1,64}$")
MODULE_NAME_RE = re.compile(r"^[A-Za-z0-9_\.\- ]{1,128}$")
EVENT_ID_RE = re.compile(r"^[0-9]{1,7}$")


def _v_guid(v: str) -> str:
    if not isinstance(v, str) or not GUID_RE.match(v):
        raise HTTPException(status_code=400, detail=f"Invalid GUID/CLSID/AppID: {v!r}")
    return v.strip("{}").upper()


def _v_service(v: str) -> str:
    if not isinstance(v, str) or not SERVICE_NAME_RE.match(v):
        raise HTTPException(status_code=400, detail=f"Invalid service name: {v!r}")
    return v


def _v_module(v: str) -> str:
    if not isinstance(v, str) or not MODULE_NAME_RE.match(v):
        raise HTTPException(status_code=400, detail=f"Invalid module/file name: {v!r}")
    return v


def _v_int(v, lo: int, hi: int) -> int:
    try:
        n = int(v)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Expected integer, got {v!r}") from e
    if n < lo or n > hi:
        raise HTTPException(status_code=400, detail=f"Out of range [{lo},{hi}]: {n}")
    return n


def _v_days(v) -> int:
    """Days window helper for Tier 2 checks."""
    return _v_int(v, 1, 365)


# Catalog: id -> definition. `runs_on="server"` checks execute in-process here
# (purely DB reads); `runs_on="agent"` checks are dispatched to the local Windows
# helper agent which has its OWN matching allowlist of safe commands.
CHECK_CATALOG: Dict[str, dict] = {
    "resolve_clsid": {
        "label": "Resolve CLSID",
        "description": "Translate a COM/DCOM CLSID into its component or owning binary.",
        "runs_on": "agent",
        "params": {
            "guid": {"required": True, "validator": _v_guid, "description": "CLSID (with or without braces)."},
        },
    },
    "resolve_appid": {
        "label": "Resolve AppID",
        "description": "Resolve a DCOM AppID to the owning Windows service or app.",
        "runs_on": "agent",
        "params": {
            "guid": {"required": True, "validator": _v_guid, "description": "AppID (with or without braces)."},
        },
    },
    "service_status": {
        "label": "Service status",
        "description": "Read-only status + config of a named Windows service (sc query / sc qc).",
        "runs_on": "agent",
        "params": {
            "service_name": {"required": True, "validator": _v_service, "description": "Short service name."},
        },
    },
    "related_events": {
        "label": "Nearby events",
        "description": "Events from this machine that occurred close to the target event's timestamp.",
        "runs_on": "server",
        "params": {
            "minutes_window": {"required": False, "validator": lambda v: _v_int(v, 1, 1440), "default": 10},
        },
    },
    "process_owner": {
        "label": "Process / module owner",
        "description": "Find which running process(es) loaded a given module (tasklist /m).",
        "runs_on": "agent",
        "params": {
            "module_name": {"required": True, "validator": _v_module, "description": "Module filename, e.g. KERNELBASE.dll"},
        },
    },
    "driver_info": {
        "label": "Driver enumeration",
        "description": "Enumerate installed drivers (pnputil /enum-devices, read-only).",
        "runs_on": "agent",
        "params": {
            "device_class": {"required": False, "validator": _v_module, "description": "Optional device class filter."},
        },
    },
    "event_frequency": {
        "label": "Event frequency",
        "description": "How often this same (source, event_id) has been seen recently — pure DB read.",
        "runs_on": "server",
        "params": {
            "days_window": {"required": False, "validator": lambda v: _v_int(v, 1, 90), "default": 30},
        },
    },
    # ----------------- Tier 2 hardware-health checks (all agent-side, read-only) -----------------
    "whea_errors": {
        "label": "WHEA hardware errors",
        "description": "Read Windows Hardware Error Architecture events (CPU MCE, memory, PCIe, cache).",
        "runs_on": "agent",
        "tier": 2,
        "component": "cpu",
        "params": {
            "days_window": {"required": False, "validator": _v_days, "default": 14},
        },
    },
    "thermal_events": {
        "label": "CPU thermal throttling",
        "description": "Kernel-Processor-Power event ID 37 (processor was throttled due to thermal).",
        "runs_on": "agent",
        "tier": 2,
        "component": "cpu",
        "params": {
            "days_window": {"required": False, "validator": _v_days, "default": 14},
        },
    },
    "gpu_health": {
        "label": "GPU health",
        "description": "nvidia-smi util/temp/VRAM + Display 4101 driver-timeout (TDR) history.",
        "runs_on": "agent",
        "tier": 2,
        "component": "gpu",
        "params": {
            "days_window": {"required": False, "validator": _v_days, "default": 30},
        },
    },
    "memory_health": {
        "label": "Memory health",
        "description": "MemoryDiagnostics-Results events plus memory-category WHEA errors.",
        "runs_on": "agent",
        "tier": 2,
        "component": "memory",
        "params": {
            "days_window": {"required": False, "validator": _v_days, "default": 60},
        },
    },
    "storage_health": {
        "label": "Storage / SMART health",
        "description": "Get-PhysicalDisk reliability counters + disk error events (IDs 7/11/51/153).",
        "runs_on": "agent",
        "tier": 2,
        "component": "storage",
        "params": {
            "days_window": {"required": False, "validator": _v_days, "default": 14},
        },
    },
    "nic_health": {
        "label": "Network adapter health",
        "description": "NIC reset / media-disconnect events from NDIS / Intel e2f* sources.",
        "runs_on": "agent",
        "tier": 2,
        "component": "network",
        "params": {
            "days_window": {"required": False, "validator": _v_days, "default": 14},
        },
    },
    "battery_health": {
        "label": "Battery wear (laptops)",
        "description": "powercfg /batteryreport — design vs full-charge capacity.",
        "runs_on": "agent",
        "tier": 2,
        "component": "battery",
        "params": {},
    },
}


def _public_catalog() -> List[dict]:
    out = []
    for cid, defn in CHECK_CATALOG.items():
        out.append({
            "id": cid,
            "label": defn["label"],
            "description": defn["description"],
            "runs_on": defn["runs_on"],
            "tier": defn.get("tier", 1),
            "component": defn.get("component"),
            "params": {
                k: {
                    "required": p.get("required", False),
                    "description": p.get("description", ""),
                    "default": p.get("default"),
                }
                for k, p in defn["params"].items()
            },
        })
    return out


def _validate_check_request(check_id: str, raw_params: dict) -> dict:
    """Reject anything not in the catalog; coerce/validate each parameter."""
    if check_id not in CHECK_CATALOG:
        raise HTTPException(status_code=400, detail=f"Unknown check_id: {check_id!r}")
    defn = CHECK_CATALOG[check_id]
    raw_params = raw_params or {}
    clean: dict = {}
    for pname, pdef in defn["params"].items():
        if pname in raw_params and raw_params[pname] not in (None, ""):
            clean[pname] = pdef["validator"](raw_params[pname])
        elif pdef.get("required"):
            raise HTTPException(
                status_code=400,
                detail=f"Check {check_id} requires parameter '{pname}'",
            )
        elif "default" in pdef:
            clean[pname] = pdef["default"]
    # Reject any unknown params (defence in depth)
    extra = set(raw_params.keys()) - set(defn["params"].keys())
    if extra:
        raise HTTPException(
            status_code=400,
            detail=f"Check {check_id} got unexpected parameters: {sorted(extra)}",
        )
    return clean


# ---------------------------------------------------------------------------
# Server-side check implementations (run inline, no agent needed)
# ---------------------------------------------------------------------------
async def _run_server_check(check_id: str, params: dict, event: dict) -> dict:
    if check_id == "related_events":
        minutes = params.get("minutes_window", 10)
        try:
            t0 = datetime.fromisoformat(event["time_created"])
        except Exception:
            t0 = _now()
        lo = _iso(t0 - timedelta(minutes=minutes))
        hi = _iso(t0 + timedelta(minutes=minutes))
        rows = await _db_fetch_docs(
            "SELECT data FROM events WHERE computer = ? "
            "AND time_created >= ? AND time_created <= ? AND id != ? "
            "ORDER BY time_created ASC LIMIT 30",
            (event.get("computer"), lo, hi, event["id"]),
        )
        return {
            "window_minutes": minutes,
            "count": len(rows),
            "events": [
                {
                    "log_name": r["log_name"],
                    "source": r["source"],
                    "event_id": r["event_id"],
                    "level": r["level"],
                    "time_created": r["time_created"],
                    "message": (r.get("message") or "")[:240],
                }
                for r in rows
            ],
        }
    if check_id == "event_frequency":
        days = params.get("days_window", 30)
        cutoff = _iso(_now() - timedelta(days=days))
        count = await _db_count(
            "SELECT COUNT(*) FROM events WHERE computer = ? "
            "AND json_extract(data, '$.source') = ? "
            "AND json_extract(data, '$.event_id') = ? "
            "AND time_created >= ?",
            (event.get("computer"), event["source"], event["event_id"], cutoff),
        )
        return {
            "days_window": days,
            "matches": count,
            "source": event["source"],
            "event_id": event["event_id"],
        }
    raise HTTPException(status_code=500, detail=f"No server impl for check {check_id}")


async def _record_check_result(*, hostname: str, check_id: str, params: dict, result: dict, success: bool, error: Optional[str]):
    """Append every check execution to a time-stamped history (Tier 3 substrate)."""
    await _db_exec(
        "INSERT INTO check_results (data) VALUES (?)",
        (_dumps({
            "id": str(uuid.uuid4()),
            "hostname": hostname,
            "check_id": check_id,
            "params": params,
            "success": success,
            "result": result,
            "error": error,
            "captured_at": _iso(_now()),
        }),),
    )


# ---------------------------------------------------------------------------
# Investigation orchestration
# ---------------------------------------------------------------------------
INVEST_PLAN_SYSTEM_PROMPT = (
    "You are SysSentry AI's investigation planner. Given one Windows Event Log entry, "
    "you must decide which read-only diagnostic checks to run from a FIXED catalog. "
    "You MUST NOT invent checks. You MUST NOT produce shell commands. You MUST "
    "respond with STRICT JSON only — no prose, no markdown. "
    "Schema: { "
    '"plan_summary": string (1-2 sentences explaining your strategy), '
    '"checks": [ { "check_id": one_of_catalog_ids, "params": object, "reason": string } ] '
    "}. "
    "Pick 1-5 highly relevant checks. Skip checks whose required parameters cannot be "
    "extracted from the event."
)

INVEST_SYNTH_SYSTEM_PROMPT = (
    "You are SysSentry AI. You translated a Windows event AND directed read-only "
    "diagnostic checks on the affected machine. Synthesize a root-cause analysis "
    "from the actual findings (do not invent facts not present in the findings). "
    "If the evidence is inconclusive, set confidence to 'low' and say so plainly. "
    "STRICT JSON ONLY. Schema: { "
    '"root_cause": string (1-2 sentences, plain English), '
    '"evidence": [ {"check": string, "finding": string} ], '
    '"confidence": "high"|"medium"|"low", '
    '"urgency": "act_now"|"act_soon"|"monitor"|"ignore" (how urgently the user should act), '
    '"urgency_reason": string (one short sentence explaining the urgency), '
    '"affected_component": string, '
    '"recommended_actions": [string, ...]   (manual steps for the user; the agent does NOT execute), '
    '"references": [string, ...]'
    "}"
)


def _catalog_for_prompt() -> str:
    """Render a compact, deterministic catalog the AI can pick from."""
    lines = ["Available read-only checks (use these IDs exactly):"]
    for cid, defn in CHECK_CATALOG.items():
        params_doc = ", ".join(
            f"{pn}{'?' if not p.get('required') else ''}={p.get('description','')}"
            for pn, p in defn["params"].items()
        ) or "(no params)"
        lines.append(f"- {cid} :: {defn['label']} :: params: {params_doc}")
    return "\n".join(lines)


async def _ai_plan_investigation(event: dict, provider: str, model: str) -> dict:
    user_msg = (
        "Plan a read-only investigation for this Windows event.\n\n"
        f"{_catalog_for_prompt()}\n\n"
        "EVENT:\n"
        f"  log_name: {event['log_name']}\n"
        f"  source:   {event['source']}\n"
        f"  event_id: {event['event_id']}\n"
        f"  level:    {event['level']}\n"
        f"  time:     {event['time_created']}\n"
        f"  computer: {event.get('computer')}\n"
        f"  message:\n{event['message']}\n\n"
        "Return JSON ONLY."
    )
    return await _llm_json(
        provider=provider,
        model=model,
        system_message=INVEST_PLAN_SYSTEM_PROMPT,
        user_message=user_msg,
        session_id=f"invest-plan-{event['id']}",
    )


async def _ai_synthesize_investigation(event: dict, checks: List[dict], provider: str, model: str) -> dict:
    findings_block = []
    for c in checks:
        findings_block.append({
            "check_id": c["check_id"],
            "params": c.get("params") or {},
            "status": c.get("status"),
            "result": c.get("result"),
            "error": c.get("error"),
        })
    user_msg = (
        "Synthesize a root-cause analysis from these read-only check results.\n\n"
        "ORIGINAL EVENT:\n"
        f"  source: {event['source']}\n  event_id: {event['event_id']}\n  level: {event['level']}\n"
        f"  message: {event['message']}\n\n"
        "CHECK FINDINGS (JSON):\n"
        f"{json.dumps(findings_block, default=str)}\n\n"
        "Return JSON ONLY."
    )
    return await _llm_json(
        provider=provider,
        model=model,
        system_message=INVEST_SYNTH_SYSTEM_PROMPT,
        user_message=user_msg,
        session_id=f"invest-synth-{event['id']}",
    )


async def _maybe_complete_investigation(job_id: str):
    """If all agent checks are settled, run server checks (already done) + AI synthesis."""
    job = await _inv_get(job_id)
    if not job:
        return
    if job.get("status") in ("complete", "failed"):
        return
    unfinished = [c for c in job["checks"] if c["status"] in ("pending", "running")]
    if unfinished:
        # still waiting on the agent
        await _inv_merge(job_id, {"status": "running"})
        return
    # All checks settled — run AI synthesis
    await _inv_merge(job_id, {"status": "synthesizing"})
    event = await _event_by_id(job["event_id"])
    if not event:
        await _inv_merge(
            job_id,
            {"status": "failed", "error": "Event not found", "completed_at": _iso(_now())},
        )
        return
    provider = job.get("provider", "anthropic")
    model = job.get("model") or _default_model(provider)
    try:
        synth = await _ai_synthesize_investigation(event, job["checks"], provider, model)
    except HTTPException as e:
        await _inv_merge(
            job_id,
            {
                "status": "failed",
                "error": e.detail if isinstance(e.detail, str) else str(e.detail),
                "completed_at": _iso(_now()),
            },
        )
        return
    except Exception as e:
        await _inv_merge(
            job_id,
            {"status": "failed", "error": str(e)[:300], "completed_at": _iso(_now())},
        )
        return

    urgency, urgency_reason = _resolve_urgency(
        synth.get("urgency"), synth.get("urgency_reason"), event.get("severity_bucket", "")
    )
    update = {
        "status": "complete",
        "completed_at": _iso(_now()),
        "root_cause": synth.get("root_cause", ""),
        "evidence": synth.get("evidence", []) or [],
        "confidence": synth.get("confidence", "low"),
        "urgency": urgency,
        "urgency_reason": urgency_reason,
        "affected_component": synth.get("affected_component", ""),
        "recommended_actions": synth.get("recommended_actions", []) or [],
        "references": synth.get("references", []) or [],
        "model_used": f"{provider}:{model}",
    }
    await _inv_merge(job_id, update)
    # Mirror onto the event so the dashboard can show the latest investigation at a glance.
    await _event_set_field(
        job["event_id"],
        "investigation",
        {**update, "job_id": job_id, "checks": job["checks"]},
    )


# ---------------------------------------------------------------------------
# Investigation routes
# ---------------------------------------------------------------------------
@api_router.get("/investigation/catalog")
async def investigation_catalog():
    """Public catalog of available read-only checks the AI can pick from."""
    return {"checks": _public_catalog()}


@api_router.post("/events/{event_id}/investigate")
async def investigate_event(event_id: str, req: InvestigateRequest):
    event = await _event_by_id(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")

    provider = _resolve_provider(req.provider)
    model = req.model or _default_model(provider)

    # 1. Ask AI to plan
    plan = await _ai_plan_investigation(event, provider, model)
    raw_checks = plan.get("checks") or []
    if not isinstance(raw_checks, list):
        raise HTTPException(status_code=502, detail="AI plan was malformed (checks must be a list)")

    # 2. Validate against the catalog & instantiate executions
    now_iso = _iso(_now())
    executions: List[dict] = []
    for c in raw_checks[:8]:  # hard cap
        cid = c.get("check_id")
        if cid not in CHECK_CATALOG:
            continue
        try:
            clean_params = _validate_check_request(cid, c.get("params") or {})
        except HTTPException:
            # Skip checks whose params don't validate rather than aborting the whole job
            continue
        executions.append({
            "id": str(uuid.uuid4()),
            "check_id": cid,
            "params": clean_params,
            "reason": (c.get("reason") or "")[:280],
            "runs_on": CHECK_CATALOG[cid]["runs_on"],
            "status": "pending",
            "result": None,
            "error": None,
            "queued_at": now_iso,
            "started_at": None,
            "completed_at": None,
        })
    if not executions:
        raise HTTPException(
            status_code=422,
            detail="AI did not pick any valid catalog checks for this event.",
        )

    job_id = str(uuid.uuid4())
    job = {
        "job_id": job_id,
        "event_id": event_id,
        "hostname": event.get("computer"),
        "status": "running",
        "plan_summary": (plan.get("plan_summary") or "")[:500],
        "checks": executions,
        "provider": provider,
        "model": model,
        "created_at": now_iso,
        "completed_at": None,
        "root_cause": None,
        "evidence": [],
        "confidence": None,
        "urgency": None,
        "urgency_reason": None,
        "affected_component": None,
        "recommended_actions": [],
        "references": [],
        "model_used": None,
        "error": None,
    }
    await _inv_insert(job)

    # 3. Run server-side checks inline
    for exe in executions:
        if exe["runs_on"] != "server":
            continue
        exe["status"] = "running"
        exe["started_at"] = _iso(_now())
        try:
            res = await _run_server_check(exe["check_id"], exe["params"], event)
            exe["result"] = res
            exe["status"] = "done"
            await _record_check_result(
                hostname=job["hostname"] or "unknown",
                check_id=exe["check_id"],
                params=exe["params"],
                result=res,
                success=True,
                error=None,
            )
        except HTTPException as he:
            exe["status"] = "failed"
            exe["error"] = str(he.detail)
        except Exception as e:
            exe["status"] = "failed"
            exe["error"] = str(e)[:300]
        exe["completed_at"] = _iso(_now())

    await _inv_merge(job_id, {"checks": executions})

    # 4. If the only checks were server-side, we can finish right now
    await _maybe_complete_investigation(job_id)

    final = await _inv_get(job_id)
    return final


@api_router.get("/events/{event_id}/investigation")
async def get_event_investigation(event_id: str):
    """Return the latest investigation for this event (poll target for the UI)."""
    doc = await _inv_latest_for_event(event_id)
    if not doc:
        return None
    return doc


# ---------------------------------------------------------------------------
# Agent ↔ backend job plumbing (Tier 1)
# ---------------------------------------------------------------------------
@api_router.get("/agent/jobs")
async def agent_jobs(hostname: str = Query(...), limit: int = Query(20, le=50)):
    """Return pending agent-side checks for this host. Agent polls this endpoint.

    Searches BOTH `investigations` (Tier 1, AI-planned) and `hardware_scans`
    (Tier 2, fixed batch). Tagged with `kind` so /jobs/{exec_id}/result can
    route the result back to the right collection.
    """
    pending: List[dict] = []

    for inv in await _inv_with_pending_checks(hostname):
        for c in inv.get("checks", []):
            if c["status"] == "pending" and c["runs_on"] == "agent":
                pending.append({
                    "kind": "investigation",
                    "job_id": inv["job_id"],
                    "event_id": inv.get("event_id"),
                    "exec_id": c["id"],
                    "check_id": c["check_id"],
                    "params": c.get("params") or {},
                })
                if len(pending) >= limit:
                    return {"jobs": pending}

    for scan in await _hw_with_pending_checks(hostname):
        for c in scan.get("checks", []):
            if c["status"] == "pending" and c["runs_on"] == "agent":
                pending.append({
                    "kind": "hardware",
                    "job_id": scan["id"],
                    "event_id": None,
                    "exec_id": c["id"],
                    "check_id": c["check_id"],
                    "params": c.get("params") or {},
                })
                if len(pending) >= limit:
                    return {"jobs": pending}

    return {"jobs": pending}


async def _maybe_complete_hardware_scan(scan_id: str):
    scan = await _hw_get(scan_id)
    if not scan or scan.get("status") == "complete":
        return
    unfinished = [c for c in scan["checks"] if c["status"] in ("pending", "running")]
    if unfinished:
        return
    rollup = _components_rollup(scan["checks"], scan.get("elevated_at_start"), scan.get("is_laptop"))
    await _hw_merge(scan_id, {
        "status": "complete",
        "completed_at": _iso(_now()),
        "components": rollup["components"],
        "overall": rollup["overall"],
    })


@api_router.post("/agent/jobs/{exec_id}/result")
async def agent_job_result(exec_id: str, payload: AgentCheckResultIn):
    """Helper agent posts the result of a single check execution.

    Looks the exec_id up in BOTH `investigations` and `hardware_scans`.
    """
    # Try Tier 1 investigation first
    inv = await _inv_by_exec_id(exec_id)
    if inv:
        new_checks = []
        target = None
        for c in inv["checks"]:
            if c["id"] == exec_id:
                c["status"] = "done" if payload.success else "failed"
                c["result"] = payload.result
                c["error"] = payload.error
                c["completed_at"] = _iso(_now())
                target = c
            new_checks.append(c)
        if target is None:
            raise HTTPException(status_code=404, detail="exec_id not found in investigation")
        await _inv_merge(inv["job_id"], {"checks": new_checks})
        await _record_check_result(
            hostname=inv.get("hostname") or "unknown",
            check_id=target["check_id"],
            params=target.get("params") or {},
            result=payload.result or {},
            success=payload.success,
            error=payload.error,
        )
        asyncio.create_task(_maybe_complete_investigation(inv["job_id"]))
        return {"ok": True, "kind": "investigation"}

    # Then Tier 2 hardware scan
    scan = await _hw_by_exec_id(exec_id)
    if scan:
        new_checks = []
        target = None
        for c in scan["checks"]:
            if c["id"] == exec_id:
                c["status"] = "done" if payload.success else "failed"
                c["result"] = payload.result
                c["error"] = payload.error
                c["completed_at"] = _iso(_now())
                target = c
            new_checks.append(c)
        await _hw_merge(scan["id"], {"checks": new_checks})
        await _record_check_result(
            hostname=scan.get("hostname") or "unknown",
            check_id=target["check_id"],
            params=target.get("params") or {},
            result=payload.result or {},
            success=payload.success,
            error=payload.error,
        )
        asyncio.create_task(_maybe_complete_hardware_scan(scan["id"]))
        return {"ok": True, "kind": "hardware"}

    raise HTTPException(status_code=404, detail="No job found for this exec_id")


# ---------------------------------------------------------------------------
# Hardware scan (Tier 2) — fixed batch of hardware-health checks, no AI plan
# ---------------------------------------------------------------------------
HARDWARE_CHECK_IDS = (
    "whea_errors",
    "thermal_events",
    "gpu_health",
    "memory_health",
    "storage_health",
    "nic_health",
    "battery_health",
)


class HardwareScanRequest(BaseModel):
    hostname: Optional[str] = None
    include_battery: Optional[bool] = None  # auto-decide from agent state if None


def _components_rollup(checks: List[dict], elevated: Optional[bool], is_laptop: Optional[bool]) -> dict:
    """Deterministic per-component status from raw Tier 2 check results.

    Rules are intentionally simple and conservative:
      - any uncorrected WHEA → red
      - any corrected WHEA / pending sector / TDR in window → amber
      - clean check with data → green
      - check failed to run → unknown
    Each check's result is expected to include the structured dict produced by
    the helper agent's _check_* functions (see syssentry_agent.py).
    """
    by_id = {c["check_id"]: c for c in checks}

    def _take(check_id: str) -> tuple[Optional[dict], str]:
        ex = by_id.get(check_id)
        if not ex:
            return None, "missing"
        if ex.get("status") != "done":
            return ex.get("result") or {}, "failed"
        return ex.get("result") or {}, "done"

    def _card(status: str, note: str, evidence: List[str], result: Optional[dict] = None) -> dict:
        return {"status": status, "note": note, "evidence": evidence, "result": result}

    # ------ CPU (whea_errors + thermal_events) ------
    whea, whea_st = _take("whea_errors")
    therm, therm_st = _take("thermal_events")
    cpu_evidence: List[str] = []
    cpu_status = "green"
    cpu_note = "No CPU-level hardware errors and no thermal throttling in the window."
    if whea_st == "done":
        uncorr = int((whea or {}).get("uncorrected_count", 0))
        corr = int((whea or {}).get("corrected_count", 0))
        if uncorr > 0:
            cpu_status = "red"
            cpu_note = f"{uncorr} uncorrected WHEA hardware errors recorded."
            cpu_evidence.append(f"WHEA uncorrected: {uncorr}")
        elif corr > 0:
            cpu_status = "amber"
            cpu_note = f"{corr} corrected WHEA errors — hardware coped but is being stressed."
            cpu_evidence.append(f"WHEA corrected: {corr}")
        else:
            cpu_evidence.append("WHEA clean")
    else:
        cpu_status = "unknown" if cpu_status == "green" else cpu_status
        cpu_evidence.append(f"WHEA check {whea_st}")
    if therm_st == "done":
        tcount = int((therm or {}).get("count", 0))
        if tcount > 0:
            # Throttling alone shouldn't downgrade past red
            cpu_status = "red" if cpu_status == "red" else "amber"
            if "No CPU-level" in cpu_note:
                cpu_note = f"CPU thermally throttled {tcount} time(s) — check cooling."
            cpu_evidence.append(f"Thermal throttle events: {tcount}")
        else:
            cpu_evidence.append("No thermal throttling")
    else:
        cpu_evidence.append(f"Thermal check {therm_st}")

    # ------ Memory ------
    mem, mem_st = _take("memory_health")
    mem_evidence: List[str] = []
    mem_status = "green"
    mem_note = "Memory diagnostics clean; no memory-category hardware errors."
    if mem_st == "done":
        fails = int((mem or {}).get("memdiag_failures", 0))
        warnings = int((mem or {}).get("memdiag_warnings", 0))
        whea_mem = int((mem or {}).get("whea_memory_count", 0))
        if fails or whea_mem:
            mem_status = "red"
            mem_note = "Memory errors detected — run MemTest86, then reseat / replace RAM if it persists."
        elif warnings:
            mem_status = "amber"
            mem_note = "Memory diagnostics produced warnings — investigate XMP/EXPO stability."
        mem_evidence.append(f"MemDiag failures={fails}, warnings={warnings}, WHEA memory={whea_mem}")
    else:
        mem_status = "unknown"
        mem_evidence.append(f"Memory check {mem_st}")

    # ------ Storage ------
    stor, stor_st = _take("storage_health")
    stor_evidence: List[str] = []
    stor_status = "green"
    stor_note = "All physical disks report healthy SMART counters and no recent disk-class errors."
    if stor_st == "done":
        bad_drives = []
        warn_drives = []
        for d in (stor or {}).get("disks", []) or []:
            health = (d.get("health_status") or "").lower()
            realloc = int(d.get("reallocated_sectors", 0) or 0)
            pending = int(d.get("pending_sectors", 0) or 0)
            wear = d.get("wear_percent")
            if health and health not in ("healthy", "ok") or realloc > 0 or pending > 0:
                bad_drives.append(d.get("friendly_name") or d.get("device_id") or "?")
            elif isinstance(wear, (int, float)) and wear >= 80:
                warn_drives.append(f"{d.get('friendly_name') or '?'} wear={wear}%")
        disk_evt = int((stor or {}).get("disk_error_events", 0) or 0)
        if bad_drives:
            stor_status = "red"
            stor_note = "Drives showing SMART warnings: " + ", ".join(bad_drives)
        elif disk_evt > 0 or warn_drives:
            stor_status = "amber"
            stor_note = "Storage shows early warning signs — back up important data soon."
        stor_evidence.append(f"disk_error_events={disk_evt}, bad_drives={len(bad_drives)}, wear_warn={len(warn_drives)}")
    else:
        stor_status = "unknown"
        stor_evidence.append(f"Storage check {stor_st}")

    # ------ GPU ------
    gpu, gpu_st = _take("gpu_health")
    gpu_evidence: List[str] = []
    gpu_status = "green"
    gpu_note = "GPU temperatures and driver stability look healthy."
    if gpu_st == "done":
        tdrs = int((gpu or {}).get("tdr_count", 0) or 0)
        live = (gpu or {}).get("live") or {}
        temp = live.get("temp_c")
        if tdrs >= 3 or (isinstance(temp, (int, float)) and temp >= 92):
            gpu_status = "red"
            gpu_note = "GPU has multiple driver timeouts or is running very hot — update driver / improve airflow."
        elif tdrs >= 1 or (isinstance(temp, (int, float)) and temp >= 82):
            gpu_status = "amber"
            gpu_note = "GPU showed a driver timeout or elevated temperature — keep an eye on it."
        gpu_evidence.append(f"TDR events={tdrs}; live temp={temp}°C; util={live.get('usage_percent')}%")
    else:
        gpu_status = "unknown"
        gpu_evidence.append(f"GPU check {gpu_st}")

    # ------ Network ------
    nic, nic_st = _take("nic_health")
    nic_evidence: List[str] = []
    nic_status = "green"
    nic_note = "Network adapter has no reset / disconnect events in the window."
    if nic_st == "done":
        resets = int((nic or {}).get("reset_events", 0) or 0)
        disconns = int((nic or {}).get("disconnect_events", 0) or 0)
        if resets + disconns >= 10:
            nic_status = "red"
            nic_note = f"{resets} adapter resets + {disconns} disconnects — driver or hardware issue."
        elif resets + disconns >= 1:
            nic_status = "amber"
            nic_note = f"A few adapter resets/disconnects ({resets + disconns}) — monitor."
        nic_evidence.append(f"resets={resets}, disconnects={disconns}")
    else:
        nic_status = "unknown"
        nic_evidence.append(f"Network check {nic_st}")

    # ------ Battery (laptops only) ------
    bat, bat_st = _take("battery_health")
    bat_card = None
    if is_laptop is False:
        bat_card = None
    elif bat_st == "done" and (bat or {}).get("has_battery"):
        wear = float((bat or {}).get("wear_percent", 0.0))
        if wear >= 40:
            bs, bn = "red", f"Battery wear {wear:.0f}% — capacity is significantly degraded."
        elif wear >= 20:
            bs, bn = "amber", f"Battery wear {wear:.0f}% — keep an eye on it."
        else:
            bs, bn = "green", f"Battery wear {wear:.0f}% — healthy."
        bat_card = _card(bs, bn, [f"design={bat.get('design_capacity_mwh')}, full={bat.get('full_charge_capacity_mwh')}"], bat)
    elif bat_st == "done" and not (bat or {}).get("has_battery"):
        # No battery → desktop. Skip card entirely.
        bat_card = None
    elif bat_st in ("failed", "missing"):
        # Unknown — only surface card if we actually expected one (laptops).
        if is_laptop is True:
            bat_card = _card("unknown", "Battery report check did not complete.", [f"battery check {bat_st}"], bat)

    components = {
        "cpu": _card(cpu_status, cpu_note, cpu_evidence, whea),
        "memory": _card(mem_status, mem_note, mem_evidence, mem),
        "storage": _card(stor_status, stor_note, stor_evidence, stor),
        "gpu": _card(gpu_status, gpu_note, gpu_evidence, gpu),
        "network": _card(nic_status, nic_note, nic_evidence, nic),
    }
    if bat_card is not None:
        components["battery"] = bat_card

    # Overall: worst component wins.
    rank = {"red": 0, "amber": 1, "unknown": 2, "green": 3}
    worst = min((rank.get(c["status"], 2) for c in components.values()), default=3)
    overall = {0: "red", 1: "amber", 2: "unknown", 3: "green"}[worst]

    return {
        "components": components,
        "overall": overall,
        "elevated": elevated,
        "is_laptop": is_laptop,
    }


@api_router.post("/hardware/scan")
async def hardware_scan(req: HardwareScanRequest):
    """Queue all 7 Tier 2 hardware checks for the helper agent."""
    agent = await _agent_doc()
    hostname = req.hostname or (agent.get("hostname") if agent else None)
    if not hostname:
        raise HTTPException(
            status_code=400,
            detail="No helper agent connected. Start the helper agent on your PC first.",
        )

    is_laptop = agent.get("is_laptop") if agent else None
    elevated = agent.get("elevated") if agent else None

    check_ids = [c for c in HARDWARE_CHECK_IDS if not (c == "battery_health" and is_laptop is False)]
    if req.include_battery is True and "battery_health" not in check_ids:
        check_ids.append("battery_health")

    now_iso = _iso(_now())
    executions = []
    for cid in check_ids:
        params = _validate_check_request(cid, {})  # all defaults are fine
        executions.append({
            "id": str(uuid.uuid4()),
            "check_id": cid,
            "params": params,
            "reason": "Hardware health scan (Tier 2)",
            "runs_on": CHECK_CATALOG[cid]["runs_on"],
            "status": "pending",
            "result": None,
            "error": None,
            "queued_at": now_iso,
            "started_at": None,
            "completed_at": None,
        })

    job_id = str(uuid.uuid4())
    doc = {
        "id": job_id,
        "kind": "hardware",
        "hostname": hostname,
        "status": "running",
        "checks": executions,
        "elevated_at_start": elevated,
        "is_laptop": is_laptop,
        "components": None,
        "created_at": now_iso,
        "completed_at": None,
        "error": None,
    }
    await _hw_insert(doc)
    return doc


@api_router.get("/hardware/scan/latest")
async def hardware_scan_latest(hostname: Optional[str] = None):
    return await _hw_latest(hostname)


@api_router.get("/hardware/scan/{job_id}")
async def hardware_scan_get(job_id: str):
    doc = await _hw_get(job_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Scan not found")
    return doc


# ---------------------------------------------------------------------------
# Auto-report email — mails the latest diagnostic via Gmail SMTP.
#
# Config comes from environment variables ONLY (never source code):
#   SYSSENTRY_SMTP_USER          sending Gmail address
#   SYSSENTRY_SMTP_APP_PASSWORD  16-char Gmail App Password
#   SYSSENTRY_REPORT_TO          destination address (mailed directly)
# ---------------------------------------------------------------------------
# Host/port are Gmail by default; overridable only for testing against a
# local SMTP server (they carry no secrets).
SMTP_HOST = os.environ.get("SYSSENTRY_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SYSSENTRY_SMTP_PORT", "587"))


async def _event_severity_counts(cutoff: Optional[str] = None) -> Dict[str, int]:
    sql = "SELECT severity_bucket, COUNT(*) FROM events"
    params: tuple = ()
    if cutoff:
        sql += " WHERE time_created >= ?"
        params = (cutoff,)
    sql += " GROUP BY severity_bucket"
    async with _dbc().execute(sql, params) as cur:
        rows = await cur.fetchall()
    return {r[0]: r[1] for r in rows}


def _fmt_counts(counts: Dict[str, int]) -> str:
    order = ["critical", "error", "warning", "info"]
    parts = [f"{k}: {counts.get(k, 0)}" for k in order]
    return ", ".join(parts) + f"  (total: {sum(counts.values())})"


def _fmt_urgency_counts(counts: Dict[str, int]) -> str:
    return (
        f"Action now: {counts.get('act_now', 0)} · "
        f"Address soon: {counts.get('act_soon', 0)} · "
        f"Monitor: {counts.get('monitor', 0)} · "
        f"Ignore: {counts.get('ignore', 0)}"
    )


def _subject_urgency_prefix(counts: Dict[str, int]) -> str:
    """Highest urgency across the report drives a subject flag."""
    if counts.get("act_now", 0) > 0:
        return "⚠ ACTION NEEDED — "
    if counts.get("act_soon", 0) > 0:
        return "Address soon — "
    return ""


async def _build_diagnostic_report() -> dict:
    """Gather the latest state of everything into a plain-text diagnostic."""
    now = _now()
    agent = await _agent_doc() or {}
    metrics = await _latest_metrics() or {}
    hostname = agent.get("hostname") or metrics.get("hostname") or "unknown-host"
    score = await system_score()
    counts_24h = await _event_severity_counts(_iso(now - timedelta(hours=24)))
    counts_all = await _event_severity_counts()
    # Real events only — benign noise is rolled up into one summary line
    # (the events themselves stay in the database untouched).
    where: List[str] = []
    params: List = []
    _benign_exclusion_sql(where, params)
    recent = await _db_fetch_docs(
        "SELECT data FROM events WHERE " + " AND ".join(where)
        + " ORDER BY time_created DESC LIMIT 50",
        params,
    )
    benign_breakdown: List[tuple] = []  # [(label, count), ...] with count > 0
    for fragment, eid, label in BENIGN_EVENT_SIGNATURES:
        n = await _db_count(
            "SELECT COUNT(*) FROM events "
            "WHERE instr(lower(json_extract(data, '$.source')), ?) > 0 "
            "AND json_extract(data, '$.event_id') = ?",
            (fragment, eid),
        )
        if n:
            benign_breakdown.append((label, n))
    benign_total = sum(n for _, n in benign_breakdown)
    benign_summary = (
        f"Benign noise suppressed: {benign_total} event{'s' if benign_total != 1 else ''}"
    )
    if benign_breakdown:
        benign_summary += " (" + ", ".join(f"{label} ×{n}" for label, n in benign_breakdown) + ")"
    scan = await _hw_latest()

    # Urgency rollup across the diagnoses/investigations included in this
    # report (drives the subject prefix + a summary line in the body).
    urgency_counts = {level: 0 for level in URGENCY_LEVELS}
    for e in recent:
        for u in (
            (e.get("diagnosis") or {}).get("urgency"),
            (e.get("investigation") or {}).get("urgency"),
        ):
            if u in urgency_counts:
                urgency_counts[u] += 1

    lines: List[str] = []
    add = lines.append
    add("=" * 70)
    add("SysSentry AI — diagnostic report")
    add(f"Host:      {hostname}")
    add(f"Generated: {_iso(now)}")
    add("=" * 70)

    add("")
    add(f"HEALTH SCORE: {score['score']}/100 ({score['status']})")
    for f in score.get("factors", []):
        add(f"  - {f['name']}: {f['value']} ({f['delta']:+d})")

    add("")
    add("EVENT COUNTS")
    add(f"  last 24h: {_fmt_counts(counts_24h)}")
    add(f"  all time: {_fmt_counts(counts_all)}")
    add(f"  urgency:  {_fmt_urgency_counts(urgency_counts)}")

    add("")
    add("AGENT")
    if agent:
        add(f"  hostname:  {agent.get('hostname')}")
        add(f"  os:        {agent.get('os_version')}")
        add(f"  version:   {agent.get('agent_version')}")
        add(f"  elevated:  {agent.get('elevated')}")
        add(f"  last_seen: {agent.get('last_seen')}")
    else:
        add("  no helper agent has connected yet")

    add("")
    add("SYSTEM METRICS (latest snapshot)")
    if metrics:
        cpu = metrics.get("cpu") or {}
        mem = metrics.get("memory") or {}
        gpu = metrics.get("gpu") or {}
        add(f"  captured:  {metrics.get('captured_at')}")
        add(f"  cpu:       {cpu.get('name')} — {cpu.get('usage_percent')}% used")
        add(f"  memory:    {mem.get('used_percent')}% of {mem.get('total_gb')} GB used")
        for d in metrics.get("disks", []) or []:
            add(f"  disk {d.get('mount')}:   {d.get('used_percent')}% used ({d.get('free_gb')} GB free)")
        if gpu:
            add(f"  gpu:       {gpu.get('name')} — {gpu.get('temp_c')}°C, {gpu.get('usage_percent')}% used")
        add(f"  uptime:    {metrics.get('uptime_seconds')} s")
    else:
        add("  no metrics captured yet")

    add("")
    add("HARDWARE SCAN (latest)")
    if scan:
        add(f"  scanned:   {scan.get('created_at')}  status: {scan.get('status')}  overall: {scan.get('overall')}")
        for name, card in (scan.get("components") or {}).items():
            add(f"  {name:<8}  [{card.get('status')}] {card.get('note')}")
    else:
        add("  no hardware scan run yet")

    add("")
    add(f"RECENT EVENTS (newest first, up to 50 — showing {len(recent)}, benign suppressed)")
    add(f"  {benign_summary}")
    for e in recent:
        add(f"  [{e.get('severity_bucket', '?').upper():<8}] {e.get('time_created')}  "
            f"{e.get('log_name')}/{e.get('source')} (id {e.get('event_id')})")
        add(f"             {(e.get('message') or '').strip()[:200]}")
        diag = e.get("diagnosis")
        if diag:
            add(f"             AI diagnosis: {(diag.get('plain_english') or '')[:200]}")

    add("")
    add("=" * 70)
    add("End of report. Generated locally by SysSentry AI.")

    return {
        "hostname": hostname,
        "generated_at": now,
        "text": "\n".join(lines),
        "counts_24h": counts_24h,
        "counts_all": counts_all,
        "urgency_counts": urgency_counts,
        "score": score,
        # Structured pieces (reused by the PDF renderer):
        "agent": agent,
        "metrics": metrics,
        "scan": scan,
        "events_real": recent,
        "benign_total": benign_total,
        "benign_breakdown": benign_breakdown,
        "benign_summary": benign_summary,
    }


# ---------------------------------------------------------------------------
# PDF rendering of the diagnostic report (pure-Python reportlab — installs
# cleanly on Windows, no system dependencies). Reuses the structured pieces
# returned by _build_diagnostic_report, so txt/PDF/email always agree.
# ---------------------------------------------------------------------------
_PDF_STATUS_COLORS = {
    "excellent": "#1f9d55",
    "good": "#1f9d55",
    "attention": "#d97706",
    "critical": "#dc2626",
}
_PDF_SEV_COLORS = {
    "critical": "#dc2626",
    "error": "#ea580c",
    "warning": "#d97706",
    "info": "#2563eb",
}


def _pdf_escape(text) -> str:
    """Escape text for reportlab Paragraph markup."""
    return (
        str(text if text is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _build_pdf_report(report: dict) -> bytes:
    """Render the diagnostic report as a clean, client-ready PDF. Blocking —
    run via asyncio.to_thread."""
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        HRFlowable,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    hostname = report["hostname"]
    generated: datetime = report["generated_at"]
    score = report["score"]
    metrics = report.get("metrics") or {}
    urgency = report["urgency_counts"]

    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontSize=20, spaceAfter=2, alignment=0)
    sub = ParagraphStyle("sub", parent=ss["Normal"], fontSize=9, textColor=colors.HexColor("#6b7280"))
    section = ParagraphStyle("section", parent=ss["Heading2"], fontSize=12, spaceBefore=12, spaceAfter=4)
    body = ParagraphStyle("body", parent=ss["Normal"], fontSize=9, leading=12)
    small = ParagraphStyle("small", parent=ss["Normal"], fontSize=8, leading=10, textColor=colors.HexColor("#374151"))
    note = ParagraphStyle("note", parent=ss["Normal"], fontSize=8, textColor=colors.HexColor("#6b7280"), spaceBefore=2)

    story = []

    # --- Header ---------------------------------------------------------
    story.append(Paragraph("SysSentry AI — Diagnostic Report", h1))
    story.append(Paragraph(
        f"Host: <b>{_pdf_escape(hostname)}</b> &nbsp;·&nbsp; Generated: {_pdf_escape(_iso(generated))}",
        sub,
    ))
    story.append(Spacer(1, 4))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#d1d5db")))

    # --- Health score (prominent) ----------------------------------------
    status_color = _PDF_STATUS_COLORS.get(score.get("status", ""), "#374151")
    score_style = ParagraphStyle("score", parent=body, fontSize=26, leading=32, spaceAfter=4)
    story.append(Spacer(1, 8))
    story.append(Paragraph(
        f'<font color="{status_color}"><b>{score["score"]}/100</b></font> '
        f'<font size="12" color="{status_color}">{_pdf_escape(score.get("status", "").upper())}</font>',
        score_style,
    ))
    for f in score.get("factors", []):
        story.append(Paragraph(
            f"• {_pdf_escape(f.get('name'))}: {_pdf_escape(f.get('value'))} ({f.get('delta', 0):+d})",
            small,
        ))

    # --- Urgency summary --------------------------------------------------
    story.append(Paragraph("Action urgency", section))
    urg_table = Table(
        [[
            Paragraph(f'<font color="#dc2626"><b>{urgency.get("act_now", 0)}</b></font><br/>Action now', body),
            Paragraph(f'<font color="#ea580c"><b>{urgency.get("act_soon", 0)}</b></font><br/>Address soon', body),
            Paragraph(f'<font color="#d97706"><b>{urgency.get("monitor", 0)}</b></font><br/>Monitor', body),
            Paragraph(f'<font color="#1f9d55"><b>{urgency.get("ignore", 0)}</b></font><br/>Safe to ignore', body),
        ]],
        colWidths=[42 * mm] * 4,
    )
    urg_table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e5e7eb")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(urg_table)

    # --- System metrics snapshot -----------------------------------------
    story.append(Paragraph("System metrics (latest snapshot)", section))
    if metrics:
        cpu = metrics.get("cpu") or {}
        mem = metrics.get("memory") or {}
        gpu = metrics.get("gpu") or {}
        rows = [
            ["CPU", f"{cpu.get('name') or '—'} — {cpu.get('usage_percent')}% used"],
            ["Memory", f"{mem.get('used_percent')}% of {mem.get('total_gb')} GB used"],
        ]
        for d in metrics.get("disks", []) or []:
            rows.append([f"Disk {d.get('mount')}", f"{d.get('used_percent')}% used ({d.get('free_gb')} GB free)"])
        if gpu:
            rows.append(["GPU", f"{gpu.get('name') or '—'} — {gpu.get('temp_c')}°C, {gpu.get('usage_percent')}% used"])
        rows.append(["OS", f"{metrics.get('os_version') or '—'}"])
        rows.append(["Captured", f"{metrics.get('captured_at') or '—'}"])
        mt = Table(
            [[Paragraph(f"<b>{_pdf_escape(k)}</b>", small), Paragraph(_pdf_escape(v), small)] for k, v in rows],
            colWidths=[30 * mm, 138 * mm],
        )
        mt.setStyle(TableStyle([
            ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(mt)
    else:
        story.append(Paragraph("No metrics captured yet.", small))

    # --- Recent real events (benign suppressed) ---------------------------
    events = report.get("events_real") or []
    story.append(Paragraph(f"Recent events — real only, newest first (showing {len(events)})", section))
    story.append(Paragraph(_pdf_escape(report.get("benign_summary", "")), note))
    if events:
        header = [
            Paragraph("<b>Time</b>", small),
            Paragraph("<b>Severity</b>", small),
            Paragraph("<b>Source</b>", small),
            Paragraph("<b>ID</b>", small),
            Paragraph("<b>Message</b>", small),
        ]
        data = [header]
        for e in events:
            sev = (e.get("severity_bucket") or "info").lower()
            sev_color = _PDF_SEV_COLORS.get(sev, "#374151")
            data.append([
                Paragraph(_pdf_escape((e.get("time_created") or "")[:16].replace("T", " ")), small),
                Paragraph(f'<font color="{sev_color}"><b>{_pdf_escape(sev.upper())}</b></font>', small),
                Paragraph(_pdf_escape(e.get("source")), small),
                Paragraph(_pdf_escape(e.get("event_id")), small),
                Paragraph(_pdf_escape((e.get("message") or "").strip()[:220]), small),
            ])
        et = Table(data, colWidths=[24 * mm, 22 * mm, 34 * mm, 11 * mm, 80 * mm], repeatRows=1)
        et.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e7eb")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
            ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e5e7eb")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(et)
    else:
        story.append(Paragraph("No non-benign events recorded.", small))

    # --- Footer -----------------------------------------------------------
    story.append(Spacer(1, 10))
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#d1d5db")))
    story.append(Paragraph(
        "Generated locally by SysSentry AI. Event data is read directly from this machine's "
        "Windows Event Log; nothing leaves the machine except this report.",
        note,
    ))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        title=f"SysSentry report — {hostname}",
        author="SysSentry AI",
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )
    doc.build(story)
    return buf.getvalue()


@api_router.get("/report/pdf")
async def download_report_pdf():
    """Download the current diagnostic report as a PDF."""
    report = await _build_diagnostic_report()
    try:
        pdf = await asyncio.to_thread(_build_pdf_report, report)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PDF generation failed: {str(e)[:300]}") from e
    fname = f"syssentry_{report['hostname']}_{report['generated_at'].strftime('%Y%m%d_%H%M')}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


def _send_report_email(
    user: str, password: str, to_addr: str, report: dict, pdf: Optional[bytes] = None
) -> str:
    """Blocking SMTP send (run via asyncio.to_thread). Returns the subject."""
    hostname = report["hostname"]
    generated: datetime = report["generated_at"]
    prefix = _subject_urgency_prefix(report["urgency_counts"])
    subject = f"{prefix}SysSentry report — {hostname} — {generated.date().isoformat()}"
    stem = f"syssentry_{hostname}_{generated.strftime('%Y%m%d_%H%M')}"
    attachment_name = f"{stem}.txt"
    pdf_name = f"{stem}.pdf"

    score = report["score"]
    body = (
        f"SysSentry diagnostic report for {hostname}\n"
        f"Generated: {_iso(generated)}\n"
        f"\n"
        f"Health score: {score['score']}/100 ({score['status']})\n"
        f"Events last 24h: {_fmt_counts(report['counts_24h'])}\n"
        f"Events all time: {_fmt_counts(report['counts_all'])}\n"
        f"Urgency: {_fmt_urgency_counts(report['urgency_counts'])}\n"
        f"{report['benign_summary']}\n"
        f"\n"
        + (
            f"The full diagnostic is attached as {pdf_name} (PDF) and {attachment_name} (plain text).\n"
            if pdf
            else f"The full diagnostic is attached as {attachment_name}.\n"
        )
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to_addr
    msg.set_content(body)
    msg.add_attachment(
        report["text"],
        subtype="plain",
        filename=attachment_name,
    )
    if pdf:
        msg.add_attachment(
            pdf,
            maintype="application",
            subtype="pdf",
            filename=pdf_name,
        )

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(user, password)
        smtp.send_message(msg)
    return subject


@api_router.post("/report/email")
async def email_report():
    """Email the latest diagnostic to SYSSENTRY_REPORT_TO via Gmail SMTP."""
    user = (os.environ.get("SYSSENTRY_SMTP_USER") or "").strip()
    password = (os.environ.get("SYSSENTRY_SMTP_APP_PASSWORD") or "").strip()
    to_addr = (os.environ.get("SYSSENTRY_REPORT_TO") or "").strip()
    missing = [
        name
        for name, value in (
            ("SYSSENTRY_SMTP_USER", user),
            ("SYSSENTRY_SMTP_APP_PASSWORD", password),
            ("SYSSENTRY_REPORT_TO", to_addr),
        )
        if not value
    ]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                "Email report is not configured. Missing environment variable(s): "
                + ", ".join(missing)
                + ". Set them in backend/.env (see .env.example)."
            ),
        )

    report = await _build_diagnostic_report()

    # Attach the PDF alongside the .txt. If PDF rendering ever fails, the
    # email still goes out with the plain-text diagnostic.
    pdf: Optional[bytes] = None
    try:
        pdf = await asyncio.to_thread(_build_pdf_report, report)
    except Exception as e:
        logger.warning("PDF generation failed; sending text-only report: %s", str(e)[:200])

    # NOTE: never log or echo the app password anywhere below.
    try:
        subject = await asyncio.to_thread(_send_report_email, user, password, to_addr, report, pdf)
    except smtplib.SMTPAuthenticationError as e:
        detail = e.smtp_error.decode("utf-8", "replace") if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
        raise HTTPException(
            status_code=502,
            detail=(
                "Gmail rejected the login. Check SYSSENTRY_SMTP_USER and "
                "SYSSENTRY_SMTP_APP_PASSWORD (must be a 16-character Gmail App "
                f"Password, not your normal password). Server said: {detail[:200]}"
            ),
        ) from e
    except (smtplib.SMTPException, OSError) as e:
        raise HTTPException(
            status_code=502,
            detail=f"SMTP send failed ({e.__class__.__name__}): {str(e)[:300]}",
        ) from e

    logger.info("Report emailed to %s (subject: %s)", to_addr, subject)
    return {"ok": True, "sent_to": to_addr, "subject": subject, "pdf_attached": pdf is not None}


# ---------------------------------------------------------------------------
# Helper agent download
# ---------------------------------------------------------------------------
HELPER_AGENT_PATH = (ROOT_DIR.parent / "helper_agent" / "syssentry_agent.py").resolve()
HELPER_README_PATH = (ROOT_DIR.parent / "helper_agent" / "README.md").resolve()


@api_router.get("/helper-agent/download")
async def download_helper_agent():
    if not HELPER_AGENT_PATH.exists():
        raise HTTPException(status_code=404, detail="Helper agent script not found on server.")
    return FileResponse(
        path=str(HELPER_AGENT_PATH),
        media_type="text/x-python",
        filename="syssentry_agent.py",
    )


@api_router.get("/helper-agent/source", response_class=PlainTextResponse)
async def view_helper_agent():
    if not HELPER_AGENT_PATH.exists():
        raise HTTPException(status_code=404, detail="Helper agent script not found on server.")
    return PlainTextResponse(HELPER_AGENT_PATH.read_text(encoding="utf-8"), media_type="text/plain")


@api_router.get("/helper-agent/readme", response_class=PlainTextResponse)
async def view_helper_agent_readme():
    if not HELPER_README_PATH.exists():
        raise HTTPException(status_code=404, detail="Helper agent README not found on server.")
    return PlainTextResponse(HELPER_README_PATH.read_text(encoding="utf-8"), media_type="text/markdown")


# ---------------------------------------------------------------------------
# Local bundle download (everything needed to run on a Windows PC)
# ---------------------------------------------------------------------------
APP_ROOT = ROOT_DIR.parent
BUNDLE_EXCLUDES = {
    "node_modules", ".venv", "__pycache__", ".git", ".emergent",
    "build", "dist", "tests", "test_reports", "memory",
}
BUNDLE_FILE_EXCLUDES = {".env", "yarn.lock", "package-lock.json"}


@api_router.get("/local-bundle/download")
async def download_local_bundle():
    """Stream a zip of the entire codebase, ready to unzip + run locally on Windows."""
    import io
    import zipfile
    from fastapi.responses import StreamingResponse

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for sub in ["backend", "frontend", "helper_agent"]:
            base = APP_ROOT / sub
            if not base.exists():
                continue
            for p in base.rglob("*"):
                if not p.is_file():
                    continue
                if any(part in BUNDLE_EXCLUDES for part in p.parts):
                    continue
                if p.name in BUNDLE_FILE_EXCLUDES:
                    continue
                arcname = str(p.relative_to(APP_ROOT))
                zf.write(p, arcname=arcname)
        # Top-level helper files
        for fname in (
            "README.txt",                 # ← First-time setup guide (open this first)
            "README_LOCAL.md",
            "start_backend.bat",
            "start_frontend.bat",
            "start_helper_agent.bat",
            "start_all.bat",
            "setup_shortcut.bat",
        ):
            fp = APP_ROOT / fname
            if fp.exists():
                zf.write(fp, arcname=fname)

    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="SysSentry-local.zip"'},
    )


# ---------------------------------------------------------------------------
# Wire up app
# ---------------------------------------------------------------------------
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    # NOTE: allow_credentials must be False when CORS_ORIGINS is "*" — browsers reject
    # the combination of credentials + wildcard origin, which silently breaks every
    # dashboard request while curl works fine. We don't use cookie auth anywhere, so
    # turning credentials off is safe. (See SysSentry build brief, Part 1, change #3.)
    allow_credentials=False,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup_db():
    await _init_db()
    logger.info("SQLite ready at %s", DB_PATH)


@app.on_event("shutdown")
async def shutdown_db():
    await _close_db()
