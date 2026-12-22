# SysSentry AI

**An AI-powered Windows health monitor that reads your event logs, explains errors in plain English, and tells you what actually needs attention.**

Windows logs thousands of events, and most of them are harmless noise. SysSentry collects them, filters out known-benign noise (without ever deleting it), and sorts the rest by urgency: **act now, act soon, monitor, or ignore**. When something looks wrong, it runs a read-only investigation on your PC and explains the likely root cause, with a stated confidence level.

Everything runs locally on your own Windows PC. There's no cloud hosting and no database server. Data lives in a single SQLite file, and the only outside connection is to the AI provider.

---

## What it does

- **Event log triage.** Pulls Application and System logs, hides known Windows noise by default, and ranks what's left by urgency.
- **Plain-English diagnosis.** Translates cryptic error IDs into what happened, why it matters, and what to do next.
- **Root-cause investigations.** The AI picks from a fixed catalog of 14 read-only checks (service status, process owner, driver info, related events, event frequency, CLSID/AppID lookup and more). The helper agent runs them and the AI writes a conclusion grounded in the actual findings.
- **Hardware health scan.** One click checks CPU (WHEA errors), thermal throttling, GPU (live temp, VRAM and driver resets via `nvidia-smi`), memory, storage reliability counters, network adapter resets and laptop battery wear. Each component gets a green, yellow or red rating.
- **Optimization advice.** AI recommendations for disk, startup programs, services and memory, plus a game and app spec advisor.
- **Reports.** Export the diagnostic as a PDF, or have it emailed automatically.

## Real problems it found

On my own PC, SysSentry tracked down:
- drivers that were crashing repeatedly,
- a driver that was blocking a Windows security feature from turning on, and
- network port exhaustion causing connection failures.

## Built with security in mind

- **Read-only by design.** Investigations and hardware scans only read information. Nothing is changed on the system.
- **Strict allowlist, checked twice.** The AI can only request checks from a fixed catalog. Both the server and the helper agent validate every request against that list, so a bad AI response can't run arbitrary commands.
- **No shell injection.** All system commands run with `shell=False` and validated parameters.
- **Secrets stay out of the code.** API keys and the email app password live only in a local `.env` file, which is never committed.
- **Local data.** Logs and results stay in a SQLite file on your machine.

## How it works

| Part | What it is |
|---|---|
| **Helper agent** (`helper_agent/`) | A Python script that runs on the PC. Sends a heartbeat every 30 seconds, reads event logs with `win32evtlog`, reports system metrics, and runs approved investigation jobs. |
| **Backend** (`backend/`) | A FastAPI server with a SQLite database. Stores events and results, talks to the AI, and builds reports. |
| **Dashboard** (`frontend/`) | A React and Tailwind web app with pages for Overview, Event Logs, Hardware Health, Optimize, Spec Advisor and Helper Agent. |
| **AI** | Anthropic Claude, used for translation, triage, investigation planning and root-cause summaries. |

## Getting started

Full step-by-step Windows setup is in **[README_LOCAL.md](README_LOCAL.md)**. The short version:

1. Install Python 3.11+ and Node.js 18+.
2. Copy `backend\.env.example` to `backend\.env` and add your Anthropic API key.
3. Run `setup_shortcut.bat` once to create a desktop shortcut, or run `start_all.bat` as Administrator. It starts the backend, the dashboard and the helper agent, then opens your browser.

## Roadmap

- **Early warnings from trends.** Spot errors that are growing over time, like *"disk bad-block events grew 3 → 11 → 24 in three weeks; replace the drive soon."*
- **One-click safe fixes** (with your confirmation), such as `chkdsk`, `sfc` and turning off startup items.
- Live push updates instead of polling, a standalone `.exe`, and a multi-PC view.

## About

Built by Alan Kessler using AI-assisted development. I designed the features, directed the build, and tested it against real problems on my own hardware.
