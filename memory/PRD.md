# SysSentry AI — Product Requirements

## Original problem statement
Build an AI-powered Windows event-log diagnostic + optimization web dashboard with dark forest green theme. Helper agent reads Event Logs via `win32evtlog`. Optimization covers disk/startup/services/memory + game-spec advisor. AI translates errors into plain English.

## Architecture
- **Frontend**: React 19 + Tailwind 3 + Phosphor Icons. Dashboard with sidebar nav: Overview / Event Logs / **Hardware Health** / Optimize / Spec Advisor / Helper Agent.
- **Backend**: FastAPI (`/app/backend/server.py`), MongoDB via Motor. All routes under `/api`. **Anthropic Claude Sonnet 4.5 is the sole AI provider** — the `provider` field in any request is ignored. Direct `anthropic` SDK locally; Emergent Universal Key fallback on the Emergent platform.
- **Helper Agent**: Standalone Python script (`/app/helper_agent/syssentry_agent.py`). Heartbeats every 30s, polls Event Logs every 30s, posts metrics every 2min, **and polls `/api/agent/jobs` every 10s to execute investigation + hardware-scan checks under a strict allowlist**.

## What's implemented

### Phase 1 — MVP
- Event log ingest + browse + filter + AI translation (Claude Sonnet 4.5).
- System metrics + health score.
- AI Optimization engine (disk / startup / services / memory).
- AI Game/App Spec Advisor.
- Demo data seeding.

### Phase 2 — Local-first + key management
- Direct SDK calls (no Emergent dependency on local install).
- `requirements-local.txt`, `.env.example`, `start_*.bat` launchers, `README_LOCAL.md`, `/api/local-bundle/download` zip.
- CORS bug fix (`allow_credentials=False` + `*` is browser-safe).
- Per-provider key resolution + 402/401 error mapping.

### Phase 3 — Tier 1 Read-Only Investigation Agent
- 7-check catalog: `resolve_clsid`, `resolve_appid`, `service_status`, `related_events`, `process_owner`, `driver_info`, `event_frequency`.
- AI selects checks by ID + parameters; server + agent each validate against the same allowlist (defence in depth).
- Endpoints: catalog, investigate, get-investigation, agent-jobs poll, agent-result post.
- AI synthesis grounded in actual findings (explicit confidence high|medium|low).
- Synthesis runs as background task — agent POST returns immediately.
- Every execution recorded in `db.check_results` (Tier 3 substrate).
- Frontend: Investigate button + live progress + root-cause card.

### Phase 4 — Tier 2 Hardware Health (just delivered)
**Catalog expanded to 14 checks.** Added 7 hardware checks, all `runs_on="agent"`, all strictly read-only:
- `whea_errors` — WHEA-Logger events (CPU MCE, memory, PCIe, cache).
- `thermal_events` — Kernel-Processor-Power 37 throttle events.
- `gpu_health` — nvidia-smi live util/temp/VRAM + Display 4101 TDR history.
- `memory_health` — MemoryDiagnostics-Results + WHEA memory category.
- `storage_health` — `Get-PhysicalDisk` + `Get-StorageReliabilityCounter` + disk error events.
- `nic_health` — NDIS/Tcpip/Intel adapter reset + disconnect events.
- `battery_health` — `powercfg /batteryreport`, design vs full-charge capacity → wear%.

**Hardware Scan endpoint** — `POST /api/hardware/scan` queues all 7 as a fixed batch (no AI plan needed). Battery auto-skipped on desktops (`is_laptop=false`). Deterministic per-component rollup (`_components_rollup`): worst component wins for `overall`. Uncorrected WHEA → cpu red; clean = green; etc.

**Helper agent updates**:
- nvidia-smi GPU metrics (fixes the `vram_gb=-0.0` bug from Win32_VideoController.AdapterRAM 32-bit overflow).
- Elevation detection (`IsUserAnAdmin`) + laptop heuristic (battery present or chassis type) sent in heartbeat.
- 7 new dispatch functions for Tier 2 checks; all use `subprocess shell=False` + parameter validators.

**Overview improvements**:
- GPU usage% + temp°C + VRAM used/total + driver version surfaced.
- 24h Critical/Error/Warning/Info tiles are now **clickable** → jump to Event Logs pre-filtered by severity.

**OpenAI removed**:
- `_resolve_provider` always returns `"anthropic"`; `_llm_json` forces anthropic; OPENAI_API_KEY no longer read.
- `/api/llm/status` returns only Anthropic.
- All provider dropdowns removed from frontend.

**One-click elevated launcher**:
- New `start_all.bat` sequences MongoDB check → backend wait-for-ready → frontend → helper agent → browser open.
- New `setup_shortcut.bat` creates a desktop shortcut with the "Run as Administrator" flag pre-set, so one UAC click per launch.

## Status
- Backend: ✅ 26/26 tests pass (`/app/test_reports/iteration_3.json`)
- Frontend: ✅ verified visually — Overview live GPU stats, clickable tiles, Hardware Health page with all 5 component cards green
- Integration: ✅ Anthropic Claude Sonnet 4.5 works through both direct SDK and Emergent Universal fallback

## Backlog
### Tier 3 — Trend-based early warning (next)
- Mine `db.check_results` history per host: detect frequency-rising errors, growing service flap rates, expanding bad-block clusters.
- Surface predictive cards: *"Disk 0 bad-block events grew 3 → 11 → 24 in 3 weeks — replace drive within 30 days."*

### Other
- WebSocket/SSE push instead of 15s polling.
- One-click safe remediation actions (user-confirmed) — chkdsk, SFC, startup-item toggle.
- Multi-host fleet view, PyInstaller .exe, Windows service mode, optional sign-in.

## Files
- `/app/backend/server.py` — single-file FastAPI app (~80KB, well sectioned).
- `/app/backend/requirements.txt` (Emergent) and `requirements-local.txt` (local Windows).
- `/app/helper_agent/syssentry_agent.py` — heartbeat + event poll + metrics + investigation/hardware job executor.
- `/app/frontend/src/App.js` — single-file React app, ~65KB.
- `/app/README_LOCAL.md`, `start_backend.bat`, `start_frontend.bat`, `start_helper_agent.bat`, **`start_all.bat`** (elevated launcher), **`setup_shortcut.bat`** (desktop shortcut creator).
