"""
SysSentry AI backend tests — Tier 2 build brief.

Covers:
  * Seed + agent heartbeat/status/metrics/events ingest/list/filter
  * LLM status (anthropic-only contract; OpenAI fully removed)
  * Diagnose / Optimize / Specs advisor — provider field IGNORED, Anthropic used
  * Investigation catalog now returns 14 checks (Tier 1 + Tier 2)
  * Tier 1 investigate flow (Anthropic synthesis) preserved
  * Tier 2 hardware scan: empty-body, include_battery override, no-agent 400
    GET latest/by-id semantics, agent jobs polling + result POST + rollup→green
  * Tier 1 investigation agent-job dispatch still works
"""
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest
import requests


def _sqlite_connect():
    """Open the backend's SQLite file directly (tests run on the same machine).

    Honors SYSSENTRY_DB_PATH like the backend does; defaults to
    backend/syssentry.db next to server.py.
    """
    db_path = os.environ.get("SYSSENTRY_DB_PATH") or str(
        Path(__file__).resolve().parent.parent / "syssentry.db"
    )
    return sqlite3.connect(db_path)

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    from pathlib import Path
    env_file = Path("/app/frontend/.env")
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip().strip('"').rstrip("/")
                break

API = f"{BASE_URL}/api"
print(f"BASE_URL={BASE_URL}")

AI_TIMEOUT = 90  # Claude calls can be 5-15s; allow buffer
INVEST_TIMEOUT = 120


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


@pytest.fixture(scope="session", autouse=True)
def seed_demo(client):
    r = client.post(f"{API}/seed/demo", timeout=30)
    assert r.status_code == 200, f"seed failed: {r.status_code} {r.text}"
    data = r.json()
    assert data.get("ok") is True
    assert data.get("events") == 8
    return data


def _find_event(client, *, source=None, event_id=None):
    r = client.get(f"{API}/events", params={"limit": 200}, timeout=10)
    assert r.status_code == 200
    for e in r.json():
        if source and e.get("source") != source:
            continue
        if event_id is not None and e.get("event_id") != event_id:
            continue
        return e
    return None


# ---------------------------------------------------------------------------
# Basic / seed / agent
# ---------------------------------------------------------------------------
class TestSeedAndAgent:
    def test_root(self, client):
        r = client.get(f"{API}/", timeout=10)
        assert r.status_code == 200
        assert r.json().get("status") == "ok"

    def test_agent_status_after_seed(self, client):
        r = client.get(f"{API}/agent/status", timeout=10)
        assert r.status_code == 200
        d = r.json()
        assert d["connected"] is True
        assert d["hostname"] == "DEMO-PC"
        # New Tier 2 fields
        assert "elevated" in d
        assert "is_laptop" in d
        assert d["elevated"] is True
        assert d["is_laptop"] is False

    def test_agent_heartbeat_with_tier2_fields(self, client):
        payload = {
            "hostname": "TEST-HOST",
            "os_version": "Windows 11",
            "agent_version": "1.0.0",
            "elevated": True,
            "is_laptop": True,
        }
        r = client.post(f"{API}/agent/heartbeat", json=payload, timeout=10)
        assert r.status_code == 200
        assert r.json()["ok"] is True
        # Re-seed so DEMO-PC is the active agent for downstream tests
        client.post(f"{API}/seed/demo", timeout=30)

    def test_system_metrics_no_negative_zero(self, client):
        r = client.get(f"{API}/system/metrics", timeout=10)
        assert r.status_code == 200
        d = r.json()
        assert d is not None
        gpu = d.get("gpu") or {}
        assert gpu.get("vram_total_gb") == 8.0
        assert gpu.get("vram_used_gb") == 4.2
        assert gpu.get("usage_percent") == 26.0
        assert gpu.get("temp_c") == 58.0
        assert gpu.get("driver_version") == "551.86"
        # Ensure no -0.0 anywhere in metrics
        import json as _json
        s = _json.dumps(d)
        assert "-0.0" not in s, f"found -0.0 in metrics dump"

    def test_system_score(self, client):
        r = client.get(f"{API}/system/score", timeout=10)
        assert r.status_code == 200
        d = r.json()
        assert 0 <= d["score"] <= 100
        assert d["status"] in ("excellent", "good", "attention", "critical")


# ---------------------------------------------------------------------------
# Events ingest + filters
# ---------------------------------------------------------------------------
class TestEvents:
    def test_events_list(self, client):
        # Default view hides known-benign noise (seed includes DCOM 10016),
        # so 7 of the 8 seeded events show; include_benign=true shows all 8.
        r = client.get(f"{API}/events", params={"limit": 100}, timeout=10)
        assert r.status_code == 200
        assert isinstance(r.json(), list)
        assert len(r.json()) >= 7
        r2 = client.get(
            f"{API}/events", params={"limit": 100, "include_benign": "true"}, timeout=10
        )
        assert len(r2.json()) >= 8

    def test_events_filter_severity(self, client):
        r = client.get(f"{API}/events", params={"severity": "critical"}, timeout=10)
        assert r.status_code == 200
        for e in r.json():
            assert e["severity_bucket"] == "critical"

    def test_events_ingest_and_dedupe(self, client):
        rid = int(time.time())
        payload = {
            "hostname": "DEDUP-HOST",
            "events": [{
                "log_name": "System", "source": "TestSrc", "event_id": 999,
                "level": "Error",
                "time_created": datetime.now(timezone.utc).isoformat(),
                "message": "dedupe test", "record_id": rid,
            }],
        }
        r1 = client.post(f"{API}/agent/events", json=payload, timeout=10)
        assert r1.status_code == 200
        assert r1.json()["inserted"] == 1
        r2 = client.post(f"{API}/agent/events", json=payload, timeout=10)
        assert r2.json()["skipped"] == 1


# ---------------------------------------------------------------------------
# LLM status — anthropic-only contract
# ---------------------------------------------------------------------------
class TestLLMStatus:
    def test_llm_status_anthropic_only(self, client):
        r = client.get(f"{API}/llm/status", timeout=10)
        assert r.status_code == 200
        d = r.json()
        assert "anthropic" in d
        assert "openai" not in d, "openai must be removed from /llm/status"
        anth = d["anthropic"]
        assert anth["default_model"] == "claude-sonnet-4-5-20250929"
        assert anth["available"] is True


# ---------------------------------------------------------------------------
# Diagnose / Optimize / Specs — provider field IGNORED, Anthropic forced
# ---------------------------------------------------------------------------
class TestProviderIgnored:
    def test_diagnose_provider_openai_still_uses_anthropic(self, client):
        ev = _find_event(client, source="Disk", event_id=7)
        assert ev, "Disk 7 missing"
        r = client.post(
            f"{API}/events/{ev['id']}/diagnose",
            json={"provider": "openai"},  # MUST be ignored
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        diag = r.json()["diagnosis"]
        assert diag is not None
        assert diag["model_used"].startswith("anthropic:claude-sonnet-4-5-"), diag["model_used"]
        assert diag["severity"] in ("info", "warning", "critical")
        assert isinstance(diag["recommended_actions"], list)

    def test_diagnose_provider_anthropic_works(self, client):
        ev = _find_event(client, source="Kernel-Power", event_id=41)
        assert ev
        r = client.post(
            f"{API}/events/{ev['id']}/diagnose",
            json={"provider": "anthropic"},
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        assert r.json()["diagnosis"]["model_used"].startswith("anthropic:claude-sonnet-4-5-")

    def test_diagnose_provider_garbage_still_works(self, client):
        """Tier 2 contract change: bogus provider used to 400; now ignored."""
        ev = _find_event(client, source="Application Error", event_id=1000)
        assert ev
        r = client.post(
            f"{API}/events/{ev['id']}/diagnose",
            json={"provider": "bogus-xyz"},
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        assert r.json()["diagnosis"]["model_used"].startswith("anthropic:")

    def test_optimize_recommend_ignores_provider(self, client):
        r = client.post(
            f"{API}/optimize/recommend",
            json={"provider": "openai", "focus": "all"},
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        d = r.json()
        assert d["model_used"].startswith("anthropic:")
        assert "categories" in d
        assert isinstance(d["categories"], list)

    def test_specs_advisor_ignores_provider(self, client):
        r = client.post(
            f"{API}/specs/advisor",
            json={"provider": "openai", "program_name": "Cyberpunk 2077", "program_type": "game"},
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        d = r.json()
        assert d["model_used"].startswith("anthropic:")
        assert d["verdict"] in ("can_run_great", "can_run_well", "can_run_with_tweaks", "not_recommended")


# ---------------------------------------------------------------------------
# Investigation catalog (Tier 1 + Tier 2 = 14 checks)
# ---------------------------------------------------------------------------
class TestInvestigationCatalog:
    TIER1 = {
        "resolve_clsid", "resolve_appid", "service_status", "related_events",
        "process_owner", "driver_info", "event_frequency",
    }
    TIER2 = {
        "whea_errors", "thermal_events", "gpu_health", "memory_health",
        "storage_health", "nic_health", "battery_health",
    }
    COMPONENT_MAP = {
        "whea_errors": "cpu", "thermal_events": "cpu", "gpu_health": "gpu",
        "memory_health": "memory", "storage_health": "storage",
        "nic_health": "network", "battery_health": "battery",
    }

    def test_catalog_returns_14(self, client):
        r = client.get(f"{API}/investigation/catalog", timeout=10)
        assert r.status_code == 200
        checks = r.json()["checks"]
        ids = {c["id"] for c in checks}
        assert len(checks) == 14
        assert self.TIER1 | self.TIER2 == ids

    def test_tier2_entries_have_tier_and_component(self, client):
        checks = client.get(f"{API}/investigation/catalog", timeout=10).json()["checks"]
        by_id = {c["id"]: c for c in checks}
        for cid in self.TIER1:
            assert by_id[cid]["tier"] == 1
        for cid in self.TIER2:
            c = by_id[cid]
            assert c["tier"] == 2, f"{cid} tier != 2"
            assert c["component"] == self.COMPONENT_MAP[cid], f"{cid} component mismatch"
            assert c["runs_on"] == "agent"


# ---------------------------------------------------------------------------
# Investigation flow (Tier 1) — still works via Anthropic now
# ---------------------------------------------------------------------------
class TestInvestigateFlow:
    def test_investigate_unknown_event_404(self, client):
        r = client.post(
            f"{API}/events/non-existent-xyz/investigate",
            json={"provider": "anthropic"},
            timeout=15,
        )
        assert r.status_code == 404

    def test_investigate_kernel_power_anthropic(self, client):
        ev = _find_event(client, source="Kernel-Power", event_id=41)
        assert ev
        r = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "openai"},  # ignored
            timeout=INVEST_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        doc = r.json()
        assert doc["event_id"] == ev["id"]
        assert "job_id" in doc and doc["job_id"]
        assert isinstance(doc["checks"], list) and len(doc["checks"]) >= 1
        agent_pending = [c for c in doc["checks"] if c["runs_on"] == "agent" and c["status"] == "pending"]
        if not agent_pending:
            assert doc["status"] == "complete"
            assert doc["model_used"].startswith("anthropic:")


# ---------------------------------------------------------------------------
# Tier 2 — Hardware scan
# ---------------------------------------------------------------------------
class TestHardwareScan:
    def test_scan_with_seeded_desktop_agent_returns_6(self, client):
        # Seed ensures DEMO-PC desktop (is_laptop=False)
        client.post(f"{API}/seed/demo", timeout=30)
        r = client.post(f"{API}/hardware/scan", json={}, timeout=15)
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        d = r.json()
        assert d["id"]
        assert d["kind"] == "hardware"
        assert d["status"] == "running"
        assert d["hostname"] == "DEMO-PC"
        assert d["is_laptop"] is False
        assert len(d["checks"]) == 6
        ids = {c["check_id"] for c in d["checks"]}
        assert ids == {"whea_errors", "thermal_events", "gpu_health",
                       "memory_health", "storage_health", "nic_health"}
        for c in d["checks"]:
            assert c["runs_on"] == "agent"
            assert c["status"] == "pending"

    def test_scan_with_include_battery_true_returns_7(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        r = client.post(f"{API}/hardware/scan", json={"include_battery": True}, timeout=15)
        assert r.status_code == 200
        d = r.json()
        assert len(d["checks"]) == 7
        ids = {c["check_id"] for c in d["checks"]}
        assert "battery_health" in ids

    def test_scan_no_agent_returns_400(self, client):
        # Drop the agent row directly in SQLite — we don't have a DELETE endpoint.
        con = _sqlite_connect()
        con.execute("DELETE FROM agent_state")
        con.commit()
        con.close()
        r = client.post(f"{API}/hardware/scan", json={}, timeout=15)
        assert r.status_code == 400, f"got {r.status_code}: {r.text}"
        assert "helper agent" in r.text.lower()
        # Restore
        client.post(f"{API}/seed/demo", timeout=30)

    def test_get_latest_and_by_id(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        r = client.post(f"{API}/hardware/scan", json={}, timeout=15)
        scan_id = r.json()["id"]
        r1 = client.get(f"{API}/hardware/scan/latest", timeout=10)
        assert r1.status_code == 200
        assert r1.json()["id"] == scan_id
        r2 = client.get(f"{API}/hardware/scan/{scan_id}", timeout=10)
        assert r2.status_code == 200
        assert r2.json()["id"] == scan_id
        r3 = client.get(f"{API}/hardware/scan/{uuid.uuid4()}", timeout=10)
        assert r3.status_code == 404


# ---------------------------------------------------------------------------
# Tier 2 — Agent simulation: poll /agent/jobs, post results, verify rollup
# ---------------------------------------------------------------------------
FAKE_RESULTS_CLEAN = {
    "whea_errors": {"total_count": 0, "uncorrected_count": 0, "corrected_count": 0, "components": {}},
    "thermal_events": {"count": 0},
    "gpu_health": {"tdr_count": 0, "live": {"usage_percent": 26.0, "temp_c": 58.0}},
    "memory_health": {"memdiag_failures": 0, "memdiag_warnings": 0, "whea_memory_count": 0},
    "storage_health": {
        "disks": [{"friendly_name": "Samsung 980", "health_status": "Healthy",
                   "reallocated_sectors": 0, "pending_sectors": 0, "wear_percent": 5}],
        "disk_error_events": 0,
    },
    "nic_health": {"reset_events": 0, "disconnect_events": 0},
}


def _clear_running_scans():
    """Cleanup helper: remove any stale running scans before agent-sim tests
    so /agent/jobs (limit=20) returns the freshly queued 6 checks."""
    con = _sqlite_connect()
    con.execute("DELETE FROM hardware_scans WHERE json_extract(data, '$.status') = 'running'")
    con.commit()
    con.close()


class TestHardwareScanAgentSimulation:
    def test_full_hardware_scan_completes_green(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        _clear_running_scans()
        # 1. Kick off scan (6 checks for desktop)
        r = client.post(f"{API}/hardware/scan", json={}, timeout=15)
        assert r.status_code == 200
        scan_id = r.json()["id"]

        # 2. Poll /agent/jobs?hostname=DEMO-PC; expect 6 hardware jobs
        r = client.get(f"{API}/agent/jobs", params={"hostname": "DEMO-PC", "limit": 50}, timeout=10)
        assert r.status_code == 200
        jobs = r.json()["jobs"]
        hw_jobs = [j for j in jobs if j.get("kind") == "hardware" and j.get("job_id") == scan_id]
        assert len(hw_jobs) == 6, f"expected 6 hardware jobs, got {len(hw_jobs)}"
        for j in hw_jobs:
            assert j["check_id"] in FAKE_RESULTS_CLEAN

        # 3. Post clean results for each
        for j in hw_jobs:
            payload = {"success": True, "result": FAKE_RESULTS_CLEAN[j["check_id"]], "error": None}
            rr = client.post(f"{API}/agent/jobs/{j['exec_id']}/result", json=payload, timeout=10)
            assert rr.status_code == 200, f"{rr.status_code} {rr.text}"
            body = rr.json()
            assert body["ok"] is True
            assert body["kind"] == "hardware"

        # Give server a beat (asyncio.create_task for completion)
        time.sleep(2)

        # 4. Verify scan complete & green
        r = client.get(f"{API}/hardware/scan/{scan_id}", timeout=10)
        assert r.status_code == 200
        scan = r.json()
        assert scan["status"] == "complete", f"got {scan['status']}"
        comps = scan["components"]
        assert isinstance(comps, dict)
        for key in ("cpu", "memory", "storage", "gpu", "network"):
            assert key in comps, f"missing component {key}"
            assert comps[key]["status"] == "green", f"{key} not green: {comps[key]}"
        # Battery skipped for desktop
        assert "battery" not in comps
        assert scan["overall"] == "green"

    def test_uncorrected_whea_makes_cpu_red(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        _clear_running_scans()
        r = client.post(f"{API}/hardware/scan", json={}, timeout=15)
        scan_id = r.json()["id"]
        jobs = client.get(f"{API}/agent/jobs", params={"hostname": "DEMO-PC", "limit": 50}, timeout=10).json()["jobs"]
        hw_jobs = [j for j in jobs if j["job_id"] == scan_id]
        for j in hw_jobs:
            res = dict(FAKE_RESULTS_CLEAN[j["check_id"]])
            if j["check_id"] == "whea_errors":
                res = {"total_count": 2, "uncorrected_count": 2, "corrected_count": 0, "components": {}}
            client.post(f"{API}/agent/jobs/{j['exec_id']}/result",
                        json={"success": True, "result": res, "error": None}, timeout=10)
        time.sleep(2)
        scan = client.get(f"{API}/hardware/scan/{scan_id}", timeout=10).json()
        assert scan["status"] == "complete"
        assert scan["components"]["cpu"]["status"] == "red"
        assert scan["overall"] == "red"


# ---------------------------------------------------------------------------
# Tier 1 — Investigation agent simulation (preserved flow)
# ---------------------------------------------------------------------------
class TestInvestigationAgentFlow:
    def test_investigation_result_returns_kind_investigation(self, client):
        # Seed and kick off a DCOM investigation; if AI picks any agent checks, post one result
        client.post(f"{API}/seed/demo", timeout=30)
        ev = _find_event(client, source="DistributedCOM", event_id=10016)
        assert ev
        r = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "anthropic"},
            timeout=INVEST_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        doc = r.json()
        # Poll jobs; if any pending agent checks for this hostname, post a fake result
        jobs = client.get(f"{API}/agent/jobs", params={"hostname": "DEMO-PC"}, timeout=10).json()["jobs"]
        inv_jobs = [j for j in jobs if j.get("kind") == "investigation" and j.get("job_id") == doc["job_id"]]
        if not inv_jobs:
            # No agent checks were picked — server-side only, already complete
            assert doc["status"] in ("complete", "running", "synthesizing")
            return
        # Post a fake successful result for the first one
        j = inv_jobs[0]
        rr = client.post(
            f"{API}/agent/jobs/{j['exec_id']}/result",
            json={"success": True, "result": {"note": "fake"}, "error": None},
            timeout=15,
        )
        assert rr.status_code == 200, f"{rr.status_code} {rr.text}"
        body = rr.json()
        assert body["ok"] is True
        assert body["kind"] == "investigation"

    def test_agent_job_result_unknown_exec_id_404(self, client):
        r = client.post(
            f"{API}/agent/jobs/bogus-exec/result",
            json={"success": True, "result": {}, "error": None},
            timeout=10,
        )
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# Benign-noise filtering
# ---------------------------------------------------------------------------
class TestBenignFilter:
    def test_default_hides_benign_include_benign_shows_flagged(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        # Default view: DCOM 10016 (seeded demo noise) must be hidden.
        d = client.get(f"{API}/events", params={"limit": 200}, timeout=10).json()
        assert d, "no events after seed"
        assert all(e["benign"] is False for e in d)
        assert not any(
            e["event_id"] == 10016 and "distributedcom" in e["source"].lower() for e in d
        )
        # include_benign=true: DCOM appears and is flagged benign.
        d2 = client.get(
            f"{API}/events", params={"limit": 200, "include_benign": "true"}, timeout=10
        ).json()
        benign = [e for e in d2 if e["benign"]]
        assert any(e["event_id"] == 10016 for e in benign)
        assert len(d2) > len(d)
        # Non-benign events are identical in both views (nothing dropped).
        real_ids = {e["id"] for e in d}
        assert real_ids <= {e["id"] for e in d2}

    def test_benign_event_still_stored_and_fetchable(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        d2 = client.get(
            f"{API}/events", params={"limit": 200, "include_benign": "true"}, timeout=10
        ).json()
        dcom = next(e for e in d2 if e["event_id"] == 10016)
        r = client.get(f"{API}/events/{dcom['id']}", timeout=10)
        assert r.status_code == 200
        assert r.json()["benign"] is True


# ---------------------------------------------------------------------------
# PDF report export
# ---------------------------------------------------------------------------
class TestReportPdf:
    def test_pdf_endpoint_returns_valid_pdf(self, client):
        client.post(f"{API}/seed/demo", timeout=30)
        r = client.get(f"{API}/report/pdf", timeout=60)
        assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
        assert r.headers["content-type"] == "application/pdf"
        assert r.content[:5] == b"%PDF-", "response is not a PDF"
        assert "syssentry_" in r.headers.get("content-disposition", "")
        assert len(r.content) > 1000


# ---------------------------------------------------------------------------
# Auto-report email
# ---------------------------------------------------------------------------
class TestReportEmail:
    def test_report_email_configured_or_clear_error(self, client):
        """Without the three SYSSENTRY_SMTP_*/REPORT_TO env vars the endpoint
        must return a readable 400 naming the missing variables (never crash);
        with them set it either sends (200) or surfaces a readable SMTP error
        (502, e.g. bad app password)."""
        r = client.post(f"{API}/report/email", timeout=90)
        if r.status_code == 200:
            d = r.json()
            assert d["ok"] is True
            assert d["sent_to"]
            assert d["subject"].startswith("SysSentry report — ")
        elif r.status_code == 400:
            assert "Missing environment variable" in r.text
            assert "SYSSENTRY_" in r.text
        else:
            assert r.status_code == 502, f"{r.status_code} {r.text}"
            assert "SMTP" in r.text or "Gmail" in r.text

