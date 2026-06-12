# SysSentry AI — Product Requirements

## Original problem statement
> I would like to create a windows app or program that can analyze your event logs and real-time diagnose. What's going on with your computer to give you warnings and troubleshooting, and to translate the error code messages into plain Normal understandable English. I would like it to have a dark theme with green headers. Go with the dark forest green header. I would like it to be AI powered to be able to read diagnose and understand. I would also like it to be able to optimize to make specs work better.

## User choices (verbatim)
- Web-based dashboard + Python helper script (option a).
- AI providers: **GPT-5.2 (OpenAI)** and **Claude Sonnet 4.5** via the Emergent Universal LLM key (with hand-off to user-supplied keys when running locally).
- Optimization scope: all (disk cleanup, startup, services, memory/CPU hogs) **+ game/program spec advisor** (what settings the PC can safely handle).
- Helper script must read Event Logs via `win32evtlog` / `wevtapi` Windows API (not exported .evtx files).
- Dark theme with dark forest green (#1B3A2F) headers; accent green on dark gray/black background.

## Architecture
- **Frontend**: React 19 + Tailwind 3 + Phosphor Icons. Dashboard with sidebar nav (Overview / Event Logs / Optimize / Spec Advisor / Helper Agent).
- **Backend**: FastAPI (`/app/backend/server.py`), MongoDB via Motor. All routes under `/api`. LLM calls use the official `openai` and `anthropic` SDKs directly when user keys are present; falls back to `emergentintegrations` Universal Key only when running on Emergent.
- **Helper Agent**: Standalone Python script (`/app/helper_agent/syssentry_agent.py`) running on the user's Windows PC. Uses `win32evtlog` for Event Logs, `psutil`/`wmi` for metrics, **and now polls `/api/agent/jobs` to execute read-only investigation checks under a strict allowlist**.

## What's implemented

### Phase 1 — MVP (delivered Jan 2026)
- Event log ingest + browse + filter + AI translation (GPT-5.2 / Claude Sonnet 4.5).
- System metrics ingest + health score.
- AI Optimization engine (disk / startup / services / memory).
- AI Game/App Spec Advisor.
- Demo data seeding for preview.

### Phase 2 — Local-first + key management
- Per-provider API key resolution (`OPENAI_API_KEY` / `ANTHROPIC_API_KEY` from env), Emergent Universal Key as fallback.
- Direct SDK calls (no Emergent dependency on local install).
- `requirements-local.txt`, `.env.example`, `start_*.bat` launchers, `README_LOCAL.md`, one-click `/api/local-bundle/download` zip.
- CORS bug fix (`allow_credentials=False` + `*` is now browser-safe).
- Error mapping: 402 for billing, 401 for invalid key, 502 for transport errors.

### Phase 3 — Tier 1 Read-Only Investigation Agent (just delivered)
Implements the SysSentry build brief's Part 2 verbatim:
- Fixed catalog of 7 read-only checks: `resolve_clsid`, `resolve_appid`, `service_status`, `related_events`, `process_owner`, `driver_info`, `event_frequency`.
- **AI never emits shell commands** — it selects checks by ID and supplies parameters.
- Server validates every parameter (regex per type) AND the agent re-validates with its own allowlist (defence in depth).
- Server-side checks (`related_events`, `event_frequency`) run inline; agent-side checks queue via `/api/agent/jobs`.
- Every execution recorded in `db.check_results` with timestamps — substrate for Tier 3 trend analysis.
- AI synthesizes a grounded root-cause report from the actual findings (no invented facts; explicit `confidence: high|medium|low`).
- New endpoints:
  - `GET /api/investigation/catalog`
  - `POST /api/events/{event_id}/investigate`
  - `GET /api/events/{event_id}/investigation`
  - `GET /api/agent/jobs?hostname=…`
  - `POST /api/agent/jobs/{exec_id}/result`
- Synthesis runs as a background task so the agent's POST returns immediately.
- Frontend: **Investigate** button in event detail, live progress + collapsible check results, root-cause card with confidence + evidence + affected component + recommended manual steps.

## Status
- Backend: ✅ 29/29 tests pass (`/app/test_reports/iteration_2.json`)
- Frontend: ✅ Investigation UI verified visually end-to-end (Kernel-Power 41 → 2 server checks → root-cause synthesized in ~2.5s)
- Integration: ✅ GPT-5.2 and Claude Sonnet 4.5 paths both wired through direct SDKs

## Backlog
### Tier 2 — Hardware health (next)
- SMART disk health (`smartctl` integration on Windows, or `Get-PhysicalDisk` PowerShell).
- Memory diagnostic results from `mdsched`.
- WHEA error breakdown by component.
- Battery wear (laptops): `powercfg /batteryreport`.
- GPU temp / driver crash trends from DXGI.

### Tier 3 — Trend-based early warning
- Mine `db.check_results` history per host: detect frequency-rising errors, growing service flap rates, expanding bad-block clusters.
- Surface predictive cards: *"Disk 0 bad-block events grew 3 → 11 → 24 in the last 3 weeks — replace drive within 30 days."*
- Schema for `check_results` is already time-stamped per execution; no migration needed.

### Other backlog
- P1: WebSocket/SSE push (currently 15s polling).
- P1: One-click safe remediation actions (user-confirmed) — chkdsk, SFC, startup-item toggle.
- P2: Multi-host fleet view, PyInstaller `.exe`, Windows service mode, optional sign-in.

## Files
- `/app/backend/server.py` — single-file FastAPI app, ~1500 lines, sectioned: Models, Helpers, Events, AI, Optimize/Specs, Investigation (Tier 1), Agent download, Local bundle.
- `/app/backend/requirements.txt` (Emergent — has comments noting `emergentintegrations` is preinstalled in base image)
- `/app/backend/requirements-local.txt` (local Windows install — no Emergent deps)
- `/app/helper_agent/syssentry_agent.py` — heartbeat + event poll + metrics + investigation job executor
- `/app/frontend/src/App.js` — single-file React app, sectioned by view
- `/app/README_LOCAL.md`, `start_*.bat`
