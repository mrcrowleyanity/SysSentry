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
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.cors import CORSMiddleware

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# ---------------------------------------------------------------------------
# Mongo
# ---------------------------------------------------------------------------
mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

EMERGENT_LLM_KEY = os.environ.get("EMERGENT_LLM_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()


def _api_key_for(provider: str) -> str:
    """Prefer user-supplied per-provider keys, fall back to Emergent Universal Key."""
    if provider == "openai" and OPENAI_API_KEY:
        return OPENAI_API_KEY
    if provider == "anthropic" and ANTHROPIC_API_KEY:
        return ANTHROPIC_API_KEY
    return EMERGENT_LLM_KEY


def _key_source(provider: str) -> str:
    if provider == "openai" and OPENAI_API_KEY:
        return "user_openai"
    if provider == "anthropic" and ANTHROPIC_API_KEY:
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


class AgentStatus(BaseModel):
    connected: bool
    hostname: Optional[str] = None
    os_version: Optional[str] = None
    last_seen: Optional[str] = None
    seconds_since_last_seen: Optional[float] = None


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
    vram_gb: Optional[float] = None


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


class DiagnoseRequest(BaseModel):
    provider: str = "openai"  # "openai" or "anthropic"
    model: Optional[str] = None  # default per provider


class OptimizeRequest(BaseModel):
    provider: str = "openai"
    model: Optional[str] = None
    focus: Optional[str] = None  # disk|startup|services|memory|all


class SpecAdvisorRequest(BaseModel):
    provider: str = "openai"
    model: Optional[str] = None
    program_name: str
    program_type: str = "game"  # game|app
    notes: Optional[str] = None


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


def _default_model(provider: str) -> str:
    if provider == "anthropic":
        return "claude-sonnet-4-5-20250929"
    return "gpt-5.2"


async def _agent_doc():
    return await db.agent_state.find_one({"_id": "agent"}, {"_id": 0})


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
) -> dict:
    """Run a non-streaming LLM call and parse JSON output.

    Strategy:
      - If the user provided their own provider key (OPENAI_API_KEY / ANTHROPIC_API_KEY),
        call that provider's official SDK directly. Works locally and in Emergent.
      - Otherwise, fall back to the Emergent Universal Key via emergentintegrations
        (only available inside the Emergent platform).
    """
    api_key = _api_key_for(provider)
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail=f"No API key configured for provider '{provider}'. "
                   "Set OPENAI_API_KEY / ANTHROPIC_API_KEY or EMERGENT_LLM_KEY in backend .env.",
        )

    source = _key_source(provider)

    try:
        if provider == "openai" and source != "emergent_universal":
            text = await _call_openai_direct(api_key, model, system_message, user_message)
        elif provider == "anthropic" and source != "emergent_universal":
            text = await _call_anthropic_direct(api_key, model, system_message, user_message)
        else:
            text = await _call_emergent(api_key, provider, model, system_message, user_message, session_id)
    except HTTPException:
        raise
    except Exception as e:
        err_str = str(e)
        lower = err_str.lower()
        if "credit balance is too low" in lower or "insufficient_quota" in lower or "billing" in lower:
            raise HTTPException(
                status_code=402,
                detail=(
                    f"{provider.title()} account has insufficient credit. "
                    f"Top up your {provider} billing or switch the provider dropdown to the other model. "
                    f"(key source: {source})"
                ),
            ) from e
        if "invalid_api_key" in lower or "authentication" in lower or "401" in err_str:
            raise HTTPException(
                status_code=401,
                detail=(
                    f"{provider.title()} rejected the API key. "
                    f"Check your {provider.upper()}_API_KEY in backend .env. "
                    f"(key source: {source})"
                ),
            ) from e
        raise HTTPException(
            status_code=502,
            detail=f"{provider} call failed: {err_str[:300]}",
        ) from e

    parsed = _parse_json_blob(text)
    if not parsed:
        raise HTTPException(
            status_code=502,
            detail=f"LLM response was not valid JSON. Raw: {text[:300]}",
        )
    return parsed


async def _call_openai_direct(api_key: str, model: str, system_message: str, user_message: str) -> str:
    """Call OpenAI directly using the official SDK."""
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=api_key)
    resp = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_message},
            {"role": "user", "content": user_message},
        ],
    )
    return resp.choices[0].message.content or ""


async def _call_anthropic_direct(api_key: str, model: str, system_message: str, user_message: str) -> str:
    """Call Anthropic directly using the official SDK."""
    from anthropic import AsyncAnthropic
    client = AsyncAnthropic(api_key=api_key)
    resp = await client.messages.create(
        model=model,
        max_tokens=2048,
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
                "OPENAI_API_KEY or ANTHROPIC_API_KEY in backend/.env instead."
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
        "_id": "agent",
        "hostname": hb.hostname,
        "os_version": hb.os_version,
        "agent_version": hb.agent_version,
        "last_seen": _iso(_now()),
    }
    await db.agent_state.replace_one({"_id": "agent"}, doc, upsert=True)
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
    )


@api_router.post("/agent/metrics")
async def agent_metrics(m: SystemMetricsIn):
    doc = m.model_dump()
    doc["id"] = str(uuid.uuid4())
    doc["captured_at"] = _iso(_now())
    await db.system_metrics.insert_one({**doc})
    # Also update agent heartbeat last_seen
    await db.agent_state.update_one(
        {"_id": "agent"},
        {
            "$set": {
                "hostname": m.hostname,
                "os_version": m.os_version,
                "last_seen": _iso(_now()),
            }
        },
        upsert=True,
    )
    return {"ok": True, "id": doc["id"]}


@api_router.get("/system/metrics", response_model=Optional[SystemMetricsOut])
async def get_latest_metrics():
    doc = await db.system_metrics.find_one(
        {}, {"_id": 0}, sort=[("captured_at", -1)]
    )
    return doc


@api_router.get("/system/score")
async def system_score():
    """Compute a simple health score (0-100) from latest metrics + recent events."""
    metrics = await db.system_metrics.find_one({}, {"_id": 0}, sort=[("captured_at", -1)])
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
    crit = await db.events.count_documents(
        {"severity_bucket": "critical", "time_created": {"$gte": cutoff}}
    )
    err = await db.events.count_documents(
        {"severity_bucket": "error", "time_created": {"$gte": cutoff}}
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
            existing = await db.events.find_one(
                {
                    "computer": e.computer or batch.hostname,
                    "log_name": e.log_name,
                    "record_id": e.record_id,
                },
                {"_id": 1},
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
        await db.events.insert_many(docs)
        inserted = len(docs)
    return {"inserted": inserted, "skipped": skipped}


@api_router.get("/events", response_model=List[EventOut])
async def list_events(
    severity: Optional[str] = Query(None),
    log_name: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(50, le=500),
):
    q: dict = {}
    if severity and severity != "all":
        q["severity_bucket"] = severity
    if log_name and log_name != "all":
        q["log_name"] = log_name
    if search:
        q["$or"] = [
            {"message": {"$regex": re.escape(search), "$options": "i"}},
            {"source": {"$regex": re.escape(search), "$options": "i"}},
        ]
        # event_id numeric match
        if search.isdigit():
            q["$or"].append({"event_id": int(search)})
    cursor = db.events.find(q, {"_id": 0}).sort("time_created", -1).limit(limit)
    return await cursor.to_list(length=limit)


@api_router.get("/events/{event_id}", response_model=EventOut)
async def get_event(event_id: str):
    doc = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Event not found")
    return doc


@api_router.post("/events/{event_id}/diagnose", response_model=EventOut)
async def diagnose_event(event_id: str, req: DiagnoseRequest):
    doc = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Event not found")

    provider = req.provider.lower()
    if provider not in ("openai", "anthropic"):
        raise HTTPException(status_code=400, detail="provider must be openai or anthropic")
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
    diagnosis = {
        "plain_english": parsed.get("plain_english", ""),
        "likely_cause": parsed.get("likely_cause", ""),
        "severity": parsed.get("severity", doc["severity_bucket"]),
        "recommended_actions": parsed.get("recommended_actions", []) or [],
        "references": parsed.get("references", []) or [],
        "model_used": f"{provider}:{model}",
        "generated_at": _iso(_now()),
    }
    await db.events.update_one({"id": event_id}, {"$set": {"diagnosis": diagnosis}})
    doc["diagnosis"] = diagnosis
    return doc


# ---------------------------------------------------------------------------
# Routes — optimization & spec advisor
# ---------------------------------------------------------------------------
@api_router.post("/optimize/recommend")
async def optimize_recommend(req: OptimizeRequest):
    metrics = await db.system_metrics.find_one({}, {"_id": 0}, sort=[("captured_at", -1)])
    if not metrics:
        raise HTTPException(
            status_code=404,
            detail="No system metrics yet. Connect the helper agent first.",
        )
    provider = req.provider.lower()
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
    )
    parsed["model_used"] = f"{provider}:{model}"
    parsed["generated_at"] = _iso(_now())
    return parsed


@api_router.post("/specs/advisor")
async def specs_advisor(req: SpecAdvisorRequest):
    metrics = await db.system_metrics.find_one({}, {"_id": 0}, sort=[("captured_at", -1)])
    if not metrics:
        raise HTTPException(
            status_code=404,
            detail="No system metrics yet. Connect the helper agent first.",
        )
    provider = req.provider.lower()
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
        "gpu": {"name": "NVIDIA GeForce RTX 3070", "vram_gb": 8.0},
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
    await db.system_metrics.insert_one({**metrics})

    # agent state
    await db.agent_state.replace_one(
        {"_id": "agent"},
        {
            "_id": "agent",
            "hostname": hostname,
            "os_version": metrics["os_version"],
            "agent_version": "1.0.0-demo",
            "last_seen": _iso(now),
        },
        upsert=True,
    )

    # events
    await db.events.delete_many({"computer": hostname})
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
        await db.events.insert_many(docs)

    return {"ok": True, "events": len(docs), "metrics_id": metrics["id"]}


@api_router.get("/llm/status")
async def llm_status():
    """Report which providers have a usable key. Never exposes the key itself."""
    return {
        "openai": {
            "key_source": _key_source("openai"),
            "has_user_key": bool(OPENAI_API_KEY),
            "available": bool(_api_key_for("openai")),
            "default_model": _default_model("openai"),
        },
        "anthropic": {
            "key_source": _key_source("anthropic"),
            "has_user_key": bool(ANTHROPIC_API_KEY),
            "available": bool(_api_key_for("anthropic")),
            "default_model": _default_model("anthropic"),
        },
        "emergent_universal_available": bool(EMERGENT_LLM_KEY),
    }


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
            "README_LOCAL.md",
            "start_backend.bat",
            "start_frontend.bat",
            "start_helper_agent.bat",
            "start_all.bat",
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
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
