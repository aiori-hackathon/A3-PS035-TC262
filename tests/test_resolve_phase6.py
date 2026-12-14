"""Unit and API tests for Phase 6: Phase 5 corrections, lifecycle, SQLite store, auth, and Flask routes."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.main import app
from app.resolve.adapter import load_demo_scenario_context
from app.resolve.llm_client import MockLLMProvider, OpenRouterProvider, RequestBudget
from app.resolve.service_impact import analyze_service_impact, run_resolve_pipeline
from app.resolve.store import ConcurrentUpdateError, SQLiteResolveRepository
from app.resolve.workflow import (
    IncidentState,
    InvalidStateTransitionError,
    assert_valid_transition,
)


def _auth_headers(token: str = "valid-owner-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


class Phase5ReliabilityRegressionTests(unittest.TestCase):
    def test_icmp_probe_loss_does_not_prove_physical_failure_or_verified_e2e(self):
        ctx = load_demo_scenario_context("healthy").model_copy(
            update={
                "measurements": [
                    {
                        "link": "R1-R2",
                        "observations": [
                            {
                                "router": "r1",
                                "target": "r2",
                                "target_address": "10.0.12.2",
                                "available": True,
                                "packets_sent": 5,
                                "packets_received": 0,
                                "packet_loss_percent": 100.0,
                            }
                        ],
                    }
                ]
            }
        )
        impact = analyze_service_impact(ctx)
        self.assertEqual(impact["physically_down_links"], [])
        self.assertIn("R1-R2", impact["bgp_or_degraded_links"])
        for svc in impact["service_impacts"]:
            self.assertNotEqual(svc.observed_reachability, "verified_reachable")
            self.assertNotEqual(svc.state, "verified_reachable")

    def test_shared_budget_and_telemetry_preserved_in_pipeline(self):
        ctx = load_demo_scenario_context("bgp_failure")
        budget = RequestBudget(max_calls=2, max_total_tokens=5000)
        res = run_resolve_pipeline(
            context=ctx,
            provider=OpenRouterProvider(api_key="", model="openrouter/free"),
            budget=budget,
        )
        self.assertIn("provider_telemetry", res)
        self.assertEqual(res["provider_telemetry"]["budget"]["max_calls"], 2)
        self.assertIsNotNone(res["provider_telemetry"]["investigation"])
        self.assertIsNotNone(res["provider_telemetry"]["remediation"])


class Phase6PersistenceAndStateMachineTests(unittest.TestCase):
    def test_state_machine_rejects_invalid_transitions(self):
        assert_valid_transition(IncidentState.INVESTIGATING, IncidentState.PROPOSAL_READY)
        assert_valid_transition(IncidentState.AWAITING_OPERATOR, IncidentState.AWAITING_VERIFICATION)
        with self.assertRaises(InvalidStateTransitionError):
            assert_valid_transition(IncidentState.NO_FAULT_DETECTED, IncidentState.APPROVED)
        with self.assertRaises(InvalidStateTransitionError):
            assert_valid_transition(IncidentState.AWAITING_OPERATOR, IncidentState.RESOLVED)
        with self.assertRaises(InvalidStateTransitionError):
            assert_valid_transition(IncidentState.RESOLVED, IncidentState.INVESTIGATING)

    def test_sqlite_persists_across_restarts_and_enforces_optimistic_concurrency(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "resolve.db"
            repo1 = SQLiteResolveRepository(db_path)
            from app.resolve.workflow import ResolveRunRecord

            rec = ResolveRunRecord(
                run_id="RES-001",
                owner_uid="uid-owner",
                state=IncidentState.PROPOSAL_READY,
                snapshot_id="demo:bgp_failure:1",
                observation_timestamp="2026-10-24T11:00:15Z",
                topology_version="1",
                source_mode="recorded_demo",
                scenario_id="bgp_failure",
                proposal_revision=1,
                idempotency_key="idem-1",
                created_at="2026-10-24T11:00:15Z",
                updated_at="2026-10-24T11:00:15Z",
                version=1,
            )
            repo1.create_run(rec)

            # New repository instance simulates application restart
            repo2 = SQLiteResolveRepository(db_path)
            loaded = repo2.get_run("RES-001")
            self.assertEqual(loaded.owner_uid, "uid-owner")

            # Optimistic concurrency conflict on stale version
            repo2.update_run(loaded.model_copy(update={"state": IncidentState.APPROVED}), expected_version=1)
            with self.assertRaises(ConcurrentUpdateError):
                repo2.update_run(loaded.model_copy(update={"state": IncidentState.REJECTED}), expected_version=1)


class Phase6FlaskApiTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.telemetry_dir = Path(self.tmpdir.name)
        self.db_path = self.telemetry_dir / "resolve_runs.db"
        self.env_patch = patch.dict(
            os.environ,
            {
                "NETSCOPE_FIREBASE_PROJECT_ID": "test-proj",
                "NETSCOPE_LIVE_UIDS": "uid-owner,uid-other,uid-op",
                "NETSCOPE_OPERATOR_UIDS": "uid-op",
                "NETSCOPE_ALLOWED_ORIGINS": "https://netscope.example",
                "NETSCOPE_TELEMETRY_STORAGE": "local",
                "NETSCOPE_TELEMETRY_DIR": str(self.telemetry_dir),
                "NETSCOPE_RESOLVE_DB_PATH": str(self.db_path),
                "OPENROUTER_API_KEY": "",
            },
            clear=False,
        )
        self.env_patch.start()
        self.client = app.test_client()

    def tearDown(self):
        self.env_patch.stop()
        self.tmpdir.cleanup()

    def _mock_verify(self, token: str):
        mapping = {
            "owner-tok": {"uid": "uid-owner"},
            "other-tok": {"uid": "uid-other"},
            "op-tok": {"uid": "uid-op"},
        }
        if token in mapping:
            return mapping[token]
        from firebase_admin import auth

        raise auth.InvalidIdTokenError("bad token")

    def test_auth_cors_and_fixtures(self):
        # Missing auth -> 401
        r_unauth = self.client.get("/api/resolve/fixtures")
        self.assertEqual(r_unauth.status_code, 401)

        # Scoped CORS preflight
        r_opt_resolve = self.client.options(
            "/api/resolve/runs", headers={"Origin": "https://netscope.example"}
        )
        self.assertEqual(r_opt_resolve.status_code, 204)
        self.assertIn("POST", r_opt_resolve.headers.get("Access-Control-Allow-Methods", ""))

        r_opt_live = self.client.options(
            "/api/live/snapshot", headers={"Origin": "https://netscope.example"}
        )
        self.assertEqual(r_opt_live.status_code, 204)
        self.assertEqual(r_opt_live.headers.get("Access-Control-Allow-Methods"), "GET, OPTIONS")

        r_opt_bad = self.client.options(
            "/api/resolve/unknown", headers={"Origin": "https://netscope.example"}
        )
        self.assertEqual(r_opt_bad.status_code, 403)

        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            r_fix = self.client.get("/api/resolve/fixtures", headers=_auth_headers("owner-tok"))
            self.assertEqual(r_fix.status_code, 200)
            self.assertEqual(len(r_fix.get_json()["fixtures"]), 4)

    def test_full_lifecycle_idempotency_ownership_and_operator_handoff(self):
        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            # 1. Create run (demo bgp_failure) with idempotency key
            r_create = self.client.post(
                "/api/resolve/runs",
                headers=_auth_headers("owner-tok"),
                json={"source": "demo", "scenario_id": "bgp_failure", "idempotency_key": "req-1"},
            )
            self.assertEqual(r_create.status_code, 201)
            run = r_create.get_json()
            run_id = run["run_id"]
            self.assertEqual(run["state"], "PROPOSAL_READY")
            self.assertEqual(run["owner_uid"], "uid-owner")
            self.assertEqual(run["proposal"]["advisory_mode"], "READ_ONLY_ADVISORY")
            self.assertFalse(run["proposal"]["execution_permitted"])

            # 2. Duplicate idempotency key returns 200 with same run_id
            r_dup = self.client.post(
                "/api/resolve/runs",
                headers=_auth_headers("owner-tok"),
                json={"source": "demo", "scenario_id": "bgp_failure", "idempotency_key": "req-1"},
            )
            self.assertEqual(r_dup.status_code, 200)
            self.assertEqual(r_dup.get_json()["run_id"], run_id)

            # 3. Cross-user access denied
            r_other = self.client.get(f"/api/resolve/runs/{run_id}", headers=_auth_headers("other-tok"))
            self.assertEqual(r_other.status_code, 403)

            # 4. Stale proposal_revision rejected
            r_stale = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "approved", "proposal_revision": 99, "notes": "stale"},
            )
            self.assertEqual(r_stale.status_code, 409)

            # 5. Engineer approves revision 1
            r_app = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "approved", "proposal_revision": 1, "notes": "Approved advisory"},
            )
            self.assertEqual(r_app.status_code, 200)
            self.assertEqual(r_app.get_json()["state"], "APPROVED")

            # 6. Duplicate approval rejected
            r_dup_app = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "approved", "proposal_revision": 1},
            )
            self.assertEqual(r_dup_app.status_code, 409)

            # 7. Unauthorized operator assignment rejected
            r_bad_op = self.client.post(
                f"/api/resolve/runs/{run_id}/assign",
                headers=_auth_headers("owner-tok"),
                json={"operator_uid": "uid-other"},
            )
            self.assertEqual(r_bad_op.status_code, 403)

            # 8. Authorized operator assigned -> AWAITING_OPERATOR
            r_assign = self.client.post(
                f"/api/resolve/runs/{run_id}/assign",
                headers=_auth_headers("owner-tok"),
                json={"operator_uid": "uid-op"},
            )
            self.assertEqual(r_assign.status_code, 200)
            self.assertEqual(r_assign.get_json()["state"], "AWAITING_OPERATOR")
            self.assertEqual(r_assign.get_json()["work_order"]["assigned_operator_uid"], "uid-op")

            # 9. Assigned operator records manual intervention -> AWAITING_VERIFICATION (NOT RESOLVED)
            r_int = self.client.post(
                f"/api/resolve/runs/{run_id}/intervention",
                headers=_auth_headers("op-tok"),
                json={"completion_notes": "Corrected remote-as on R2 manually."},
            )
            self.assertEqual(r_int.status_code, 200)
            body = r_int.get_json()
            self.assertEqual(body["state"], "AWAITING_VERIFICATION")
            self.assertEqual(body["work_order"]["status"], "COMPLETED")
            self.assertGreaterEqual(len(body["audit_trail"]), 4)

    def test_healthy_demo_and_live_snapshot_run_creation(self):
        # Write a valid live snapshot into telemetry_dir
        live_snap = {
            "collected_at": "2026-10-24T12:00:00Z",
            "routers": [
                {"router": f"r{i}", "collected_at": "2026-10-24T12:00:00Z", "healthy_collection": True, "bgp": {"success": True, "output": "Total number of neighbors 0\n"}}
                for i in range(1, 6)
            ],
            "measurements": [],
            "syslog_events": [],
        }
        (self.telemetry_dir / "telemetry_20261024T120000Z.json").write_text(json.dumps(live_snap), encoding="utf-8")

        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            r_healthy = self.client.post(
                "/api/resolve/runs",
                headers=_auth_headers("owner-tok"),
                json={"source": "demo", "scenario_id": "healthy"},
            )
            self.assertEqual(r_healthy.status_code, 201)
            self.assertEqual(r_healthy.get_json()["state"], "NO_FAULT_DETECTED")

            r_live = self.client.post(
                "/api/resolve/runs",
                headers=_auth_headers("owner-tok"),
                json={"source": "live"},
            )
            self.assertEqual(r_live.status_code, 201)
            self.assertEqual(r_live.get_json()["source_mode"], "live_snapshot")


if __name__ == "__main__":
    unittest.main()
