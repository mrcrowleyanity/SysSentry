============================================================
 SysSentry AI — First-Time Setup
============================================================

SysSentry is a local Windows diagnostic tool. It reads your
Windows Event Logs and hardware health, and uses Claude (the
Anthropic API) to translate errors into plain English and
investigate root causes. Everything runs locally on your PC.

You need THREE things before it will run. Do them in order.

------------------------------------------------------------
 STEP 1 — Install MongoDB Community (required)
------------------------------------------------------------
SysSentry stores its data in a local MongoDB instance. Without
it, the launcher stops at step 1.

  1. Download MongoDB Community Server:
     https://www.mongodb.com/try/download/community
  2. Run the installer. Accept the defaults.
     IMPORTANT: keep the option to install it as a SERVICE
     (this is the default) so it starts automatically.
  3. Finish the install. You don't need MongoDB Compass
     (the GUI) unless you want it.

------------------------------------------------------------
 STEP 2 — Add your Anthropic API key (required)
------------------------------------------------------------
The AI features (error translation, investigation, optimize)
call the Anthropic API. You need YOUR OWN key, and it must
have credit on it — usage bills to your Anthropic account.

  1. Get a key from: https://console.anthropic.com
     (create an account, add billing/credit, create an API key)
  2. In the SysSentry folder, open:  backend\.env
     (open it with Notepad)
  3. Find the line that starts with:  ANTHROPIC_API_KEY=
     and paste your key right after the = sign, no spaces.
     Example:
        ANTHROPIC_API_KEY=sk-ant-xxxxxxxxxxxxxxxxxxxx
  4. Save and close the file.

  NOTE: Keep this key private. Don't share it or post it
  anywhere — anyone with it can spend your Anthropic credit.

------------------------------------------------------------
 STEP 3 — Create the shortcut and launch
------------------------------------------------------------
  1. In the SysSentry folder, double-click:  setup_shortcut.bat
     (run it ONCE — it creates a "SysSentry AI" shortcut on
     your desktop that launches with Administrator rights).
  2. Go to your desktop and double-click the new
     "SysSentry AI" shortcut.
  3. Click YES on the Windows admin (UAC) prompt.
  4. Three console windows will open (backend, frontend,
     helper agent). Leave them open — minimizing is fine,
     but closing one stops that part of the app.
  5. After about 30–60 seconds your browser opens to:
        http://localhost:3000
     That's the dashboard. You're up.

------------------------------------------------------------
 WHAT TO EXPECT / TROUBLESHOOTING
------------------------------------------------------------
* First launch is the slowest — the frontend has to compile
  (~30–60s) and the backend may install dependencies once.
  Be patient on the first run.

* "Backend did not respond after 60s" on a cold first start
  is usually harmless — it just means the backend was still
  installing/starting. Give it a minute; it catches up.

* If the helper agent window shows an error on a cold start,
  closing and re-launching the shortcut once usually clears
  it (the agent sometimes starts before the backend is ready).

* If it says MongoDB isn't found: MongoDB didn't install as a
  service. Re-run the MongoDB installer and make sure the
  "install as a service" option is checked.

* The AI features won't work until a valid, funded
  ANTHROPIC_API_KEY is in backend\.env (Step 2). If you see
  "insufficient credit" or "invalid API key" messages, that's
  the key — check it and your Anthropic billing.

* Leave the three console windows open while using SysSentry.
  To shut it down, just close them.

------------------------------------------------------------
 A NOTE ON TRUSTING THE OUTPUT
------------------------------------------------------------
SysSentry is reliable at reading YOUR system's data (which
errors happened, how often, your hardware health, your
installed driver versions). It is NOT reliable about
world-facts — e.g. "the latest driver version is X" — because
the AI doesn't have current real-world data. So:

  * Trust it on what your system shows.
  * Verify any "latest version / what's newest" claim against
    the official source (e.g. nvidia.com for GPU drivers)
    before acting.

============================================================
 Enjoy. Everything runs locally; your data stays on your PC.
============================================================
