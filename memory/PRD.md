# SysSentry AI — Product Requirements

## Original problem statement
> I would like to create a windows app or program that can analyze your event logs and real-time diagnose. What's going on with your computer to give you warnings and troubleshooting, and to translate the error code messages into plain Normal understandable English. I would like it to have a dark theme with green headers. Go with the dark forest green header. I would like it to be AI powered to be able to read diagnose and understand. I would also like it to be able to optimize to make specs work better.

## User choices (verbatim)
- Web-based dashboard + Python helper script (option a).
- AI providers: **GPT-5.2 (OpenAI)** and **Claude Sonnet 4.5** via the Emergent Universal LLM key.
- Optimization scope: all (disk cleanup, startup, services, memory/CPU hogs) **+ game/program spec advisor** (what settings the PC can safely handle).
- Helper script must read Event Logs via `win32evtlog` / `wevtapi` Windows API (not exported .evtx files).
- Dark theme with dark forest green (#1B3A2F) headers; accent green on dark gray/black background.

## Architecture
- **Frontend**: React 19 + Tailwind 3 + Phosphor Icons. Single-page dashboard with sidebar nav (Overview / Event Logs / Optimize / Spec Advisor / Helper Agent).
- **Backend**: FastAPI (`/app/backend/server.py`), MongoDB via Motor. All routes under `/api`. AI via `emergentintegrations.llm.chat` (LlmChat).
- **Helper Agent**: Standalone Python script (`/app/helper_agent/syssentry_agent.py`) that runs on the user's Windows PC, uses `win32evtlog` for Event Logs and `psutil`/`wmi` for system metrics, posts heartbeats / events / metrics to the backend.

## What's implemented (Jan 2026)
- Backend endpoints (all `/api`):
  - `POST /seed/demo` — populates demo metrics + 8 representative Windows events for preview.
  - `POST /agent/heartbeat`, `GET /agent/status` — connection state (90s window).
  - `POST /agent/metrics`, `GET /system/metrics` — latest snapshot.
  - `POST /agent/events`, `GET /events`, `GET /events/{id}` — ingest (dedupes by record_id), list w/ severity+log+search filters.
  - `POST /events/{id}/diagnose` — AI plain-English diagnosis (GPT-5.2 or Claude Sonnet 4.5). Persists diagnosis.
  - `POST /optimize/recommend` — AI optimization across disk/startup/services/memory/general.
  - `POST /specs/advisor` — AI game/app safe-settings advisor.
  - `GET /system/score` — computed health score 0-100.
- Frontend dashboard:
  - Dark forest green sticky header with helper-agent status pill + health score.
  - Asymmetric left sidebar nav, control-room grid layout.
  - Overview: gauge score, CPU/memory bars, disk usage, GPU, severity tiles, quick actions.
  - Event Logs: live stream with severity colours, filters, search, AI diagnosis side panel with provider toggle.
  - Optimize: AI engine with focus selector + provider toggle + risk pills + estimated gain.
  - Spec Advisor: input program/notes, verdict + per-setting tuning + bottlenecks + upgrade ideas.
  - Helper Agent: install/run instructions tuned to current backend URL.
- Helper agent script + README at `/app/helper_agent/`.
- 18/18 backend tests pass (`/app/backend/tests/backend_test.py`).

## Status
- Backend: ✅ tested end-to-end (LLM both providers verified)
- Frontend: ✅ visually verified across all tabs
- Integration: ✅ working (real GPT-5.2 and Claude Sonnet 4.5 calls succeed)

## Backlog / future
- P1: WebSocket/SSE push so new events animate in without polling.
- P1: Historical trends chart (events per day, score over time) on Overview.
- P1: One-click `chkdsk`, `SFC`, etc. commands the helper agent can execute under user confirmation.
- P2: Multi-host support (currently single Windows PC per dashboard).
- P2: PyInstaller-built `.exe` of the helper agent + Windows service mode.
- P2: Optional sign-in (currently no auth).
