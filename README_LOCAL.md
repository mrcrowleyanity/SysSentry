# SysSentry AI — Local Windows Setup

Run the entire app (frontend dashboard + backend API + helper agent) on **your own Windows PC**. No deployment, no internet hosting, no external dependencies beyond MongoDB and your AI API keys.

> **Tip:** the dashboard talks to the AI providers directly from your machine. Everything else stays local.

---

## 1 · One-time install

### a. Install MongoDB Community Server (free)
- Download: https://www.mongodb.com/try/download/community
- Pick **Windows x64 · MSI installer**, run it, keep all defaults.
- It installs as a Windows service called **MongoDB** that auto-starts on boot.
- You can verify it's running: open Services (`services.msc`) → look for **MongoDB Server**.

### b. Install Python 3.11+
- Download: https://www.python.org/downloads/windows/
- ✅ Tick **"Add python.exe to PATH"** during install.

### c. Install Node.js 18+ (LTS)
- Download: https://nodejs.org/en/download
- The installer also gives you `npm`. Then install `yarn`:
  ```powershell
  npm install -g yarn
  ```

### d. Install Visual C++ Redistributable (required by `pywin32`)
Most Windows PCs already have it. If not: https://aka.ms/vs/17/release/vc_redist.x64.exe

---

## 2 · Get the code

You have two options:

**Option A — Push to your GitHub** (recommended): in this Emergent workspace click the **Save to GitHub** button in the chat input bar, then `git clone` your repo onto your PC.

**Option B — Download zip from the running preview app**:
```powershell
Invoke-WebRequest "https://error-translator-1.preview.emergentagent.com/api/local-bundle/download" -OutFile syssentry.zip
Expand-Archive syssentry.zip -DestinationPath C:\SysSentry
```

End result — you should have a folder like this on your PC:
```
C:\SysSentry\
├── backend\
│   ├── server.py
│   ├── requirements.txt
│   └── .env.example
├── frontend\
│   ├── package.json
│   └── src\
├── helper_agent\
│   ├── syssentry_agent.py
│   └── README.md
├── start_backend.bat
├── start_frontend.bat
├── start_helper_agent.bat
└── README_LOCAL.md   ← this file
```

---

## 3 · Configure your API keys

Copy `backend\.env.example` to `backend\.env` and fill in **at least one** of the keys:

```ini
MONGO_URL=mongodb://localhost:27017
DB_NAME=syssentry
CORS_ORIGINS=*

# Use either your own provider keys (recommended for local use)…
OPENAI_API_KEY=sk-...your_openai_key...
ANTHROPIC_API_KEY=sk-ant-...your_anthropic_key...

# …or leave them blank and use the Emergent Universal Key
EMERGENT_LLM_KEY=
```

Where to get keys:
- OpenAI: https://platform.openai.com/api-keys
- Anthropic: https://console.anthropic.com/settings/keys

Also create `frontend\.env`:
```ini
REACT_APP_BACKEND_URL=http://localhost:8001
```

---

## 4 · Install dependencies (one-time per folder)

Open three PowerShell windows in `C:\SysSentry`:

**Backend:**
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-local.txt
```
> ℹ️ Use **`requirements-local.txt`** (NOT `requirements.txt`). The latter contains `emergentintegrations`, a private Emergent-platform package that doesn't exist on public PyPI. The local file installs the official `openai` and `anthropic` SDKs instead — same functionality.

**Frontend:**
```powershell
cd frontend
yarn install
```

**Helper Agent:**
```powershell
cd helper_agent
pip install pywin32 psutil wmi requests
```

---

## 5 · Run it

The easiest way is the **one-click elevated launcher**.

### 5a · First-time setup (do this once)

1. Open the `C:\SysSentry` folder.
2. Double-click **`setup_shortcut.bat`**. This creates a desktop shortcut named *SysSentry AI* that always launches with Administrator rights (one UAC prompt per launch).

### 5b · Every time you want to run SysSentry

Just double-click the **SysSentry AI** shortcut on your desktop, click *Yes* on the UAC prompt, and wait ~60 seconds. The launcher will:

1. Check / start the **MongoDB** service.
2. Start the **backend** in its own console window and wait until `http://localhost:8001/api/` responds.
3. Start the **frontend** in its own console window (compiles for 30–60s).
4. Start the **helper agent** in its own console window (it gets full hardware read access because the whole stack is elevated).
5. Open `http://localhost:3000` in your default browser automatically.

> **Important:** leave the three console windows open while SysSentry runs (you can minimize them). Closing one window stops that component. This is normal for dev servers.

If you prefer to launch the pieces individually, the three `start_*.bat` scripts still exist:
- `start_backend.bat`
- `start_frontend.bat`
- `start_helper_agent.bat`

---

## 5c · Why "Run as administrator"?

The helper agent reads:
- Windows Event Log (System / Application — works without admin).
- **Tier 2 hardware health** signals (WHEA hardware errors, SMART counters, thermal events, GPU TDR history, NIC resets, battery wear).

`Get-StorageReliabilityCounter` and some event-log areas only return complete data when the helper agent runs elevated. SysSentry never writes anything — it stays read-only — it just needs read access. One UAC click per launch is the trade-off for full diagnostics.

---

## 6 · Optional: build a single .exe of the helper agent

```powershell
cd helper_agent
pip install pyinstaller
pyinstaller --onefile --name SysSentryAgent syssentry_agent.py
```

You'll get `helper_agent\dist\SysSentryAgent.exe` — a single double-clickable file. To always start on login, drop a shortcut to it in:
`%AppData%\Microsoft\Windows\Start Menu\Programs\Startup`

---

## 7 · Auto-start everything on boot (optional)

Use Windows Task Scheduler to run `start_all.bat` (also included) at logon. The script launches MongoDB (already a service), backend, frontend, and the helper agent.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `MongoNetworkError: connect ECONNREFUSED ::1:27017` | Open `services.msc` → start **MongoDB Server**. |
| Frontend says "Helper Agent OFFLINE" | Make sure `SYSSENTRY_URL` env var in the helper-agent terminal matches your backend (`http://localhost:8001`). |
| Claude returns "credit balance too low" | Top up at https://console.anthropic.com/settings/billing — or switch the dropdown to GPT-5.2. |
| `ImportError: No module named 'win32evtlog'` | Run `pip install pywin32` in the helper_agent venv. |
| Port 3000 or 8001 already in use | Edit the `.bat` files and change the port, or close whatever else is using it (`netstat -ano | findstr :3000`). |

---

## Architecture (everything runs on your PC)

```
                  ┌──────────────────────────────────────────────┐
                  │  Your Windows PC                             │
                  │                                              │
   Browser ──────► localhost:3000  (React dashboard)             │
                          │                                      │
                          ▼                                      │
                   localhost:8001  (FastAPI backend)             │
                          │                                      │
              ┌───────────┼───────────┐                          │
              ▼           ▼           ▼                          │
        MongoDB    syssentry_agent  AI providers (api.openai.com,│
        :27017    (win32evtlog +     api.anthropic.com — outbound│
                   psutil + wmi)     internet required)          │
                                                                 │
                  └──────────────────────────────────────────────┘
```

That's it. Nothing is sent anywhere except the AI providers you choose.
