"""Backend regression tests for Phase 7 UI integration requirements."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.main import app


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


class Phase7BackendCorrectionsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.telemetry_dir = Path(self.tmpdir.name)
        self.db_path = self.telemetry_dir / "resolve_runs.db"
        self.env_patch = patch.dict(
            os.environ,
            {
                "NETSCOPE_FIREBASE_PROJECT_ID": "test-proj",
                "NETSCOPE_LIVE_UIDS": "uid-owner,uid-op,uid-other",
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
            "op-tok": {"uid": "uid-op"},
            "other-tok": {"uid": "uid-other"},
        }
        return mapping[token]

    def test_persisted_context_reinvestigation_approval_gate_and_operator_discovery(self):
        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            # 1. Create bgp_failure run
            r_create = self.client.post(
                "/api/resolve/runs",
                headers=_auth_headers("owner-tok"),
                json={"source": "demo", "scenario_id": "bgp_failure"},
            )
            self.assertEqual(r_create.status_code, 201)
            run = r_create.get_json()
            run_id = run["run_id"]
            self.assertIn("evidence", run["context_snapshot"])
            self.assertIn("topology_links", run["context_snapshot"])
            self.assertIn("candidate_root_causes", run["deterministic_baseline"])

            # 2. Cannot assign corrective intervention before approval
            r_unapproved_assign = self.client.post(
                f"/api/resolve/runs/{run_id}/assign",
                headers=_auth_headers("owner-tok"),
                json={"operator_uid": "uid-op"},
            )
            self.assertEqual(r_unapproved_assign.status_code, 409)

            # 3. Reject & request reinvestigation -> increments revision and returns to PROPOSAL_READY (not stuck)
            r_rej = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "rejected", "proposal_revision": 1, "notes": "Need another check"},
            )
            self.assertEqual(r_rej.status_code, 200)
            self.assertEqual(r_rej.get_json()["state"], "REJECTED")

            r_reinv = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "request_investigation", "proposal_revision": 1, "notes": "Re-evaluate"},
            )
            self.assertEqual(r_reinv.status_code, 200)
            reinv_body = r_reinv.get_json()
            self.assertEqual(reinv_body["state"], "PROPOSAL_READY")
            self.assertEqual(reinv_body["proposal_revision"], 2)

            # 4. Approve revision 2, then assign uid-op
            r_app = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "approved", "proposal_revision": 2, "notes": "Approved rev 2"},
            )
            self.assertEqual(r_app.status_code, 200)

            r_assign = self.client.post(
                f"/api/resolve/runs/{run_id}/assign",
                headers=_auth_headers("owner-tok"),
                json={"operator_uid": "uid-op"},
            )
            self.assertEqual(r_assign.status_code, 200)

            # 5. Operator discovers assigned task without seeing unrelated runs
            r_op_list = self.client.get("/api/resolve/runs?role=assigned", headers=_auth_headers("op-tok"))
            self.assertEqual(r_op_list.status_code, 200)
            runs = r_op_list.get_json()["runs"]
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["run_id"], run_id)
            self.assertEqual(runs[0]["role_for_user"], "assigned_operator")

            r_other_list = self.client.get("/api/resolve/runs?role=assigned", headers=_auth_headers("other-tok"))
            self.assertEqual(r_other_list.status_code, 200)
            self.assertEqual(r_other_list.get_json()["runs"], [])


if __name__ == "__main__":
    unittest.main()
