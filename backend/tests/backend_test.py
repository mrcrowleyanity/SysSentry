"""
SysSentry AI backend tests.
Covers seed, agent (heartbeat/status/metrics/events), events list/get/filter,
AI diagnose (openai+anthropic+invalid), optimize, specs advisor, system score.
"""
import os
import time
from datetime import datetime, timezone, timedelta

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
# Fallback to frontend/.env if not set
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

AI_TIMEOUT = 60  # seconds for AI calls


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
    """Run /api/seed/demo once before all tests."""
    r = client.post(f"{API}/seed/demo", timeout=30)
    assert r.status_code == 200, f"seed failed: {r.status_code} {r.text}"
    data = r.json()
    assert data.get("ok") is True
    assert data.get("events") == 8
    return data


# ---------------------------------------------------------------------------
# Basic / seed
# ---------------------------------------------------------------------------
class TestSeedAndAgent:
    def test_root(self, client):
        r = client.get(f"{API}/", timeout=10)
        assert r.status_code == 200
        assert r.json().get("status") == "ok"

    def test_seed_demo_response_shape(self, client):
        r = client.post(f"{API}/seed/demo", timeout=30)
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert data["events"] == 8
        assert "metrics_id" in data

    def test_agent_status_connected_after_seed(self, client):
        r = client.get(f"{API}/agent/status", timeout=10)
        assert r.status_code == 200
        data = r.json()
        assert data["connected"] is True
        assert data["hostname"] == "DEMO-PC"
        assert data["last_seen"]
        assert data["seconds_since_last_seen"] is not None
        assert data["seconds_since_last_seen"] < 90

    def test_agent_heartbeat_updates_last_seen(self, client):
        payload = {
            "hostname": "TEST-HOST",
            "os_version": "Windows 11 Test",
            "agent_version": "1.0.0-test",
        }
        r = client.post(f"{API}/agent/heartbeat", json=payload, timeout=10)
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert "last_seen" in body
        # Verify status reflects new hostname
        s = client.get(f"{API}/agent/status", timeout=10).json()
        assert s["connected"] is True
        assert s["hostname"] == "TEST-HOST"

    def test_agent_metrics_post_and_get(self, client):
        payload = {
            "hostname": "TEST-METRICS",
            "os_version": "Windows 11 Test",
            "cpu": {"name": "TestCPU", "cores": 4, "threads": 8, "usage_percent": 42.0},
            "memory": {"total_gb": 16.0, "available_gb": 8.0, "used_percent": 50.0},
            "disks": [{"mount": "C:", "total_gb": 500.0, "used_gb": 250.0, "free_gb": 250.0, "used_percent": 50.0}],
            "startup_items": [{"name": "TestApp", "enabled": True, "impact": "low"}],
            "top_processes": [{"pid": 1, "name": "proc.exe", "cpu_percent": 10.0, "memory_mb": 100.0}],
        }
        r = client.post(f"{API}/agent/metrics", json=payload, timeout=10)
        assert r.status_code == 200
        assert r.json()["ok"] is True

        # Retrieve latest metrics
        g = client.get(f"{API}/system/metrics", timeout=10)
        assert g.status_code == 200
        data = g.json()
        assert data["hostname"] == "TEST-METRICS"
        assert data["cpu"]["usage_percent"] == 42.0
        assert data["memory"]["used_percent"] == 50.0
        assert len(data["disks"]) == 1
        assert "captured_at" in data
        assert "id" in data


# ---------------------------------------------------------------------------
# Events ingest / list / dedupe
# ---------------------------------------------------------------------------
class TestEvents:
    def _make_batch(self, host="DEDUP-HOST", record_start=99000):
        now = datetime.now(timezone.utc).isoformat()
        return {
            "hostname": host,
            "events": [
                {
                    "log_name": "System",
                    "source": "TestSource",
                    "event_id": 1234,
                    "level": "Error",
                    "time_created": now,
                    "computer": host,
                    "message": "Test event message #1",
                    "record_id": record_start,
                },
                {
                    "log_name": "Application",
                    "source": "TestApp",
                    "event_id": 5678,
                    "level": "Warning",
                    "time_created": now,
                    "computer": host,
                    "message": "Test event message #2",
                    "record_id": record_start + 1,
                },
            ],
        }

    def test_events_ingest_and_dedupe(self, client):
        # Use a fresh record_id range each run to avoid collisions with prior iterations
        rec_start = int(time.time())
        batch = self._make_batch(host="DEDUP-HOST", record_start=rec_start)
        r1 = client.post(f"{API}/agent/events", json=batch, timeout=15)
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["inserted"] == 2
        assert b1["skipped"] == 0

        # Re-post same batch — should dedupe entirely
        r2 = client.post(f"{API}/agent/events", json=batch, timeout=15)
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["inserted"] == 0
        assert b2["skipped"] == 2

    def test_list_events_default(self, client):
        r = client.get(f"{API}/events", timeout=10)
        assert r.status_code == 200
        events = r.json()
        assert isinstance(events, list)
        assert len(events) >= 8  # demo seed gives 8
        # Must be most-recent first
        times = [e["time_created"] for e in events]
        assert times == sorted(times, reverse=True)

    def test_list_events_severity_filter(self, client):
        for sev in ["critical", "error", "warning", "info"]:
            r = client.get(f"{API}/events", params={"severity": sev}, timeout=10)
            assert r.status_code == 200
            data = r.json()
            for e in data:
                assert e["severity_bucket"] == sev, f"expected {sev} got {e['severity_bucket']}"

    def test_list_events_log_name_filter(self, client):
        for ln in ["System", "Application", "Security"]:
            r = client.get(f"{API}/events", params={"log_name": ln}, timeout=10)
            assert r.status_code == 200
            for e in r.json():
                assert e["log_name"] == ln

    def test_list_events_search(self, client):
        r = client.get(f"{API}/events", params={"search": "chrome"}, timeout=10)
        assert r.status_code == 200
        data = r.json()
        assert len(data) >= 1
        assert any("chrome" in e["message"].lower() for e in data)

    def test_list_events_limit(self, client):
        r = client.get(f"{API}/events", params={"limit": 3}, timeout=10)
        assert r.status_code == 200
        assert len(r.json()) <= 3

    def test_get_event_by_id_and_404(self, client):
        # Pull one ID from list
        r = client.get(f"{API}/events", params={"limit": 1}, timeout=10)
        ev = r.json()[0]
        eid = ev["id"]
        g = client.get(f"{API}/events/{eid}", timeout=10)
        assert g.status_code == 200
        assert g.json()["id"] == eid

        # 404
        nf = client.get(f"{API}/events/non-existent-id-xyz", timeout=10)
        assert nf.status_code == 404


# ---------------------------------------------------------------------------
# AI Diagnose
# ---------------------------------------------------------------------------
class TestDiagnose:
    def _get_event_id(self, client, severity="error"):
        r = client.get(f"{API}/events", params={"severity": severity, "limit": 1}, timeout=10)
        events = r.json()
        assert events, f"no {severity} events to diagnose"
        return events[0]["id"]

    def test_diagnose_invalid_provider_returns_400(self, client):
        eid = self._get_event_id(client)
        r = client.post(
            f"{API}/events/{eid}/diagnose",
            json={"provider": "invalid"},
            timeout=10,
        )
        assert r.status_code == 400

    def test_diagnose_openai(self, client):
        eid = self._get_event_id(client, severity="critical")
        r = client.post(
            f"{API}/events/{eid}/diagnose",
            json={"provider": "openai"},
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"openai diagnose failed: {r.status_code} {r.text}"
        data = r.json()
        assert data["id"] == eid
        diag = data["diagnosis"]
        assert diag is not None
        assert isinstance(diag["plain_english"], str) and len(diag["plain_english"]) > 0
        assert isinstance(diag["likely_cause"], str)
        assert diag["severity"] in ("info", "warning", "critical")
        assert isinstance(diag["recommended_actions"], list)
        assert isinstance(diag["references"], list)
        assert diag["model_used"].startswith("openai:gpt-5.2"), f"model_used={diag['model_used']}"
        assert "generated_at" in diag

        # Verify persistence
        g = client.get(f"{API}/events/{eid}", timeout=10)
        assert g.status_code == 200
        gdoc = g.json()
        assert gdoc["diagnosis"] is not None
        assert gdoc["diagnosis"]["model_used"].startswith("openai:gpt-5.2")

    def test_diagnose_anthropic(self, client):
        eid = self._get_event_id(client, severity="warning")
        r = client.post(
            f"{API}/events/{eid}/diagnose",
            json={"provider": "anthropic"},
            timeout=AI_TIMEOUT,
        )
        if r.status_code == 401:
            pytest.skip("ANTHROPIC_API_KEY is rotated/empty per build brief — anthropic provider not exercised")
        assert r.status_code == 200, f"anthropic diagnose failed: {r.status_code} {r.text}"
        diag = r.json()["diagnosis"]
        assert diag["model_used"].startswith("anthropic:claude-sonnet-4-5-20250929")


# ---------------------------------------------------------------------------
# Optimization & Spec Advisor
# ---------------------------------------------------------------------------
class TestOptimizeAndSpecs:
    def test_optimize_recommend_openai(self, client):
        r = client.post(
            f"{API}/optimize/recommend",
            json={"provider": "openai"},
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"optimize failed: {r.status_code} {r.text}"
        data = r.json()
        assert "summary" in data
        assert "categories" in data
        assert isinstance(data["categories"], list)
        assert len(data["categories"]) >= 1
        for cat in data["categories"]:
            assert "name" in cat
            assert "recommendations" in cat
            assert isinstance(cat["recommendations"], list)
        assert data["model_used"].startswith("openai:gpt-5.2")

    def test_specs_advisor_openai(self, client):
        r = client.post(
            f"{API}/specs/advisor",
            json={
                "provider": "openai",
                "program_name": "Cyberpunk 2077",
                "program_type": "game",
            },
            timeout=AI_TIMEOUT,
        )
        assert r.status_code == 200, f"specs advisor failed: {r.status_code} {r.text}"
        data = r.json()
        assert "verdict" in data
        assert "summary" in data
        assert "recommended_settings" in data
        assert "per_setting" in data
        assert isinstance(data["per_setting"], list)
        assert "bottlenecks" in data
        assert isinstance(data["bottlenecks"], list)
        assert "upgrade_suggestions" in data
        assert isinstance(data["upgrade_suggestions"], list)
        assert data["model_used"].startswith("openai:gpt-5.2")


# ---------------------------------------------------------------------------
# Investigation (Tier 1)
# ---------------------------------------------------------------------------
INVEST_TIMEOUT = 120  # plan + synth + server checks


def _find_event(client, *, source=None, event_id=None, severity=None):
    r = client.get(f"{API}/events", params={"limit": 200}, timeout=10)
    assert r.status_code == 200
    for e in r.json():
        if source and e.get("source") != source:
            continue
        if event_id is not None and e.get("event_id") != event_id:
            continue
        if severity and e.get("severity_bucket") != severity:
            continue
        return e
    return None


class TestInvestigationCatalog:
    EXPECTED_IDS = {
        "resolve_clsid", "resolve_appid", "service_status", "related_events",
        "process_owner", "driver_info", "event_frequency",
    }

    def test_catalog_shape(self, client):
        r = client.get(f"{API}/investigation/catalog", timeout=10)
        assert r.status_code == 200
        data = r.json()
        assert "checks" in data and isinstance(data["checks"], list)
        ids = {c["id"] for c in data["checks"]}
        assert ids == self.EXPECTED_IDS, f"catalog mismatch: {ids}"
        for c in data["checks"]:
            assert {"id", "label", "description", "runs_on", "params"} <= set(c.keys())
            assert c["runs_on"] in ("agent", "server")
            assert isinstance(c["params"], dict)
            for pname, pdef in c["params"].items():
                assert "required" in pdef
                assert "description" in pdef


class TestInvestigateEvent:
    def test_investigate_invalid_provider_400(self, client):
        ev = _find_event(client, source="Kernel-Power", event_id=41)
        assert ev, "Kernel-Power 41 missing in seed"
        r = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "bogus"},
            timeout=15,
        )
        assert r.status_code == 400

    def test_investigate_unknown_event_404(self, client):
        r = client.post(
            f"{API}/events/non-existent-event-xyz/investigate",
            json={"provider": "openai"},
            timeout=15,
        )
        assert r.status_code == 404

    def test_investigate_kernel_power_openai_returns_doc(self, client):
        ev = _find_event(client, source="Kernel-Power", event_id=41)
        assert ev, "Kernel-Power 41 missing"
        r = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "openai"},
            timeout=INVEST_TIMEOUT,
        )
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        doc = r.json()
        assert doc["event_id"] == ev["id"]
        assert "job_id" in doc and doc["job_id"]
        assert doc["status"] in ("complete", "running", "synthesizing")
        assert isinstance(doc.get("plan_summary"), str)
        assert isinstance(doc["checks"], list) and len(doc["checks"]) >= 1
        for c in doc["checks"]:
            assert "check_id" in c and "status" in c and "runs_on" in c
            assert c["runs_on"] in ("agent", "server")
        # If no agent-side checks are pending, it should be complete with synthesis
        agent_pending = [c for c in doc["checks"] if c["runs_on"] == "agent" and c["status"] == "pending"]
        if not agent_pending:
            assert doc["status"] == "complete", f"expected complete, got {doc['status']} err={doc.get('error')}"
            assert isinstance(doc["root_cause"], str) and len(doc["root_cause"]) > 0
            assert doc["confidence"] in ("high", "medium", "low")
            assert isinstance(doc["evidence"], list)
            assert isinstance(doc["recommended_actions"], list)
            assert isinstance(doc["affected_component"], str)
            assert doc["model_used"].startswith("openai:gpt-5.2"), f"model_used={doc['model_used']}"

    def test_get_investigation_returns_latest(self, client):
        ev = _find_event(client, source="Disk", event_id=7)
        assert ev, "Disk 7 event missing"
        # Investigate once
        r1 = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "openai"},
            timeout=INVEST_TIMEOUT,
        )
        assert r1.status_code == 200, r1.text
        first_job_id = r1.json()["job_id"]
        # GET investigation
        g = client.get(f"{API}/events/{ev['id']}/investigation", timeout=15)
        assert g.status_code == 200
        gdoc = g.json()
        assert gdoc is not None
        assert gdoc["job_id"] == first_job_id

        # Investigate AGAIN — new doc, but GET returns most-recent
        time.sleep(1)  # ensure created_at differs
        r2 = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "openai"},
            timeout=INVEST_TIMEOUT,
        )
        assert r2.status_code == 200, r2.text
        second_job_id = r2.json()["job_id"]
        assert second_job_id != first_job_id

        g2 = client.get(f"{API}/events/{ev['id']}/investigation", timeout=15)
        assert g2.status_code == 200
        assert g2.json()["job_id"] == second_job_id

    def test_event_list_mirrors_investigation(self, client):
        ev = _find_event(client, source="Kernel-Power", event_id=41)
        assert ev
        # Investigate (idempotent — creates a fresh one)
        r = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "openai"},
            timeout=INVEST_TIMEOUT,
        )
        assert r.status_code == 200
        doc = r.json()
        # Poll a bit if status not yet complete (agent-side checks may be pending)
        if doc["status"] != "complete":
            pytest.skip(f"investigation not complete inline (status={doc['status']}) — covered by agent simulation test")
        g = client.get(f"{API}/events/{ev['id']}", timeout=10)
        assert g.status_code == 200
        edoc = g.json()
        inv = edoc.get("investigation")
        assert inv is not None, "event.investigation field not mirrored"
        assert inv.get("root_cause")
        assert inv.get("job_id") == doc["job_id"]


class TestAgentJobs:
    def test_agent_jobs_returns_list_shape(self, client):
        r = client.get(f"{API}/agent/jobs", params={"hostname": "NO-SUCH-HOST-XYZ"}, timeout=10)
        assert r.status_code == 200
        data = r.json()
        assert "jobs" in data and isinstance(data["jobs"], list)
        assert data["jobs"] == []

    def test_agent_result_nonexistent_404(self, client):
        r = client.post(
            f"{API}/agent/jobs/non-existent-exec-id/result",
            json={"success": True, "result": {"x": 1}},
            timeout=10,
        )
        assert r.status_code == 404

    def test_full_agent_simulation_dcom(self, client):
        """Simulate the helper agent: investigate DCOM 10016 (likely picks resolve_clsid),
        poll /agent/jobs, post fake results, expect investigation to complete."""
        ev = _find_event(client, source="DistributedCOM", event_id=10016)
        if not ev:
            pytest.skip("DCOM 10016 not seeded")
        r = client.post(
            f"{API}/events/{ev['id']}/investigate",
            json={"provider": "openai"},
            timeout=INVEST_TIMEOUT,
        )
        assert r.status_code == 200, r.text
        doc = r.json()
        job_id = doc["job_id"]

        # Find pending agent-side checks for DEMO-PC matching this job
        deadline = time.time() + 30
        my_jobs = []
        while time.time() < deadline:
            jr = client.get(f"{API}/agent/jobs", params={"hostname": "DEMO-PC"}, timeout=10)
            assert jr.status_code == 200
            my_jobs = [j for j in jr.json()["jobs"] if j["job_id"] == job_id]
            if my_jobs or doc["status"] == "complete":
                break
            time.sleep(1)

        if not my_jobs:
            # No agent-side checks were picked by the AI; investigation should already be complete
            inv = client.get(f"{API}/events/{ev['id']}/investigation", timeout=10).json()
            assert inv["status"] == "complete", f"expected complete, got {inv['status']}"
            return

        # Post fake successful result for each agent-side check
        for j in my_jobs:
            payload = {
                "success": True,
                "result": {
                    "simulated": True,
                    "check_id": j["check_id"],
                    "params": j["params"],
                    "note": "Fake helper-agent result from pytest",
                },
            }
            # The LAST result triggers inline AI synthesis on the server, so use a generous timeout
            rr = client.post(f"{API}/agent/jobs/{j['exec_id']}/result", json=payload, timeout=INVEST_TIMEOUT)
            assert rr.status_code == 200, rr.text
            assert rr.json().get("ok") is True

        # Poll investigation until complete (synthesis is an AI call)
        deadline = time.time() + INVEST_TIMEOUT
        final = None
        while time.time() < deadline:
            ir = client.get(f"{API}/events/{ev['id']}/investigation", timeout=15)
            assert ir.status_code == 200
            final = ir.json()
            if final and final.get("status") in ("complete", "failed"):
                break
            time.sleep(2)
        assert final is not None
        assert final["status"] == "complete", f"final status={final.get('status')}, err={final.get('error')}"
        assert isinstance(final.get("root_cause"), str) and len(final["root_cause"]) > 0
        assert final["confidence"] in ("high", "medium", "low")
        assert final["model_used"].startswith("openai:gpt-5.2")
        # Every check should be settled
        for c in final["checks"]:
            assert c["status"] in ("done", "failed", "skipped"), f"check {c['check_id']} status={c['status']}"


class TestExistingEndpointsStillWork:
    """Smoke: pre-Tier-1 endpoints still return 200 after Tier-1 additions."""

    def test_agent_status(self, client):
        r = client.get(f"{API}/agent/status", timeout=10)
        assert r.status_code == 200
        assert "connected" in r.json()

    def test_system_metrics(self, client):
        r = client.get(f"{API}/system/metrics", timeout=10)
        assert r.status_code == 200
        assert "cpu" in r.json()

    def test_system_score(self, client):
        r = client.get(f"{API}/system/score", timeout=10)
        assert r.status_code == 200
        assert "score" in r.json()


# ---------------------------------------------------------------------------
# System score
# ---------------------------------------------------------------------------
class TestSystemScore:
    def test_system_score(self, client):
        r = client.get(f"{API}/system/score", timeout=10)
        assert r.status_code == 200
        data = r.json()
        assert isinstance(data["score"], int)
        assert 0 <= data["score"] <= 100
        assert data["status"] in ("excellent", "good", "attention", "critical")
        assert isinstance(data["factors"], list)
        assert "computed_at" in data
