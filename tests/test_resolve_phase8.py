"""Unit and API tests for Phase 8: Recovery Assurance, strict live verification, and Incident Memory."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.api.main import app
from app.resolve.adapter import load_demo_scenario_context
from app.resolve.schemas import EvidenceReference
from app.resolve.store import SQLiteResolveRepository
from app.resolve.verification import verify_recovery
from app.resolve.verification_fixtures import load_simulated_recovery_context
from app.resolve.workflow import IncidentState, ResolveRunRecord


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _live_snapshot_payload(collected_at: str, *, healthy: bool = True) -> dict:
    from app.topology import load_topology

    topo = load_topology()
    measurements = []
    for link in topo["links"]:
        loss = 0.0 if healthy or link["id"] != "R1-R2" else 100.0
        recv = 5 if loss == 0.0 else 0
        measurements.append({
            "link": link["id"],
            "observations": [
                {
                    "router": link["a"],
                    "target": link["b"],
                    "target_address": link["b_endpoint"]["address"],
                    "available": True,
                    "packets_sent": 5,
                    "packets_received": recv,
                    "packet_loss_percent": loss,
                    "rtt_avg_ms": 1.2 if loss == 0.0 else None,
                },
                {
                    "router": link["b"],
                    "target": link["a"],
                    "target_address": link["a_endpoint"]["address"],
                    "available": True,
                    "packets_sent": 5,
                    "packets_received": recv,
                    "packet_loss_percent": loss,
                    "rtt_avg_ms": 1.3 if loss == 0.0 else None,
                },
            ],
        })
    routers = []
    for r in topo["routers"]:
        if not healthy and r["id"] == "r1":
            bgp_out = (
                "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd\n"
                "10.0.12.2 4 65002 10 10 1 0 0 00:05:00 Active\n"
            )
        elif healthy and r["id"] == "r1":
            bgp_out = (
                "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd\n"
                "10.0.12.2 4 65002 10 10 1 0 0 00:05:00 1\n"
            )
        elif healthy and r["id"] == "r2":
            bgp_out = (
                "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd\n"
                "10.0.12.1 4 65001 10 10 1 0 0 00:05:00 1\n"
            )
        else:
            bgp_out = "Total number of neighbors 0\n"
        routers.append({
            "router": r["id"],
            "collected_at": collected_at,
            "healthy_collection": True,
            "bgp": {"success": True, "output": bgp_out},
            "interface_state": {"success": True, "output": "eth1 UP\neth2 UP\neth3 UP\n"},
        })
    return {
        "collected_at": collected_at,
        "routers": routers,
        "measurements": measurements,
        "syslog_events": [],
    }


def _sample_record(link_id: str = "R1-R2") -> ResolveRunRecord:
    now = datetime.now(timezone.utc)
    return ResolveRunRecord(
        run_id="RES-TEST-01",
        owner_uid="uid-owner",
        state=IncidentState.AWAITING_VERIFICATION,
        snapshot_id="live:2026-10-24T12:00:00Z",
        observation_timestamp=(now - timedelta(minutes=5)).isoformat(),
        topology_version="1",
        source_mode="live_snapshot",
        scenario_id="live_network",
        proposal_revision=1,
        context_snapshot={"candidate_root_causes": [{"candidate_link": link_id}], "findings": []},
        service_impact={"affected_links": [link_id], "isolated_routers": []},
        investigation={"primary_hypothesis_link": link_id},
        created_at=(now - timedelta(minutes=5)).isoformat(),
        updated_at=(now - timedelta(minutes=2)).isoformat(),
        version=1,
    )


class Phase8VerificationLogicRegressionTests(unittest.TestCase):
    def test_missing_bgp_observations_despite_no_alerts_is_unknown(self):
        rec = _sample_record("R1-R2")
        now = datetime.now(timezone.utc)
        post = load_simulated_recovery_context("interface_restored", target_link="R1-R2")
        # Remove BGP evidence and bgp_status -> absence of BGP alerts must NOT pass
        clean_links = [{k: v for k, v in l.items() if k not in {"bgp_status", "bgp_established"}} for l in post.topology_links]
        clean_ev = [ev for ev in post.evidence if ev.source != "bgp"]
        post_no_bgp = post.model_copy(
            update={
                "source_mode": "live_snapshot",
                "observation_timestamp": now.isoformat(),
                "topology_links": clean_links,
                "evidence": clean_ev,
                "evidence_ids": [e.evidence_id for e in clean_ev],
            }
        )
        res = verify_recovery(rec, post_no_bgp, verification_mode="LIVE_VERIFICATION", now=now)
        self.assertEqual(res.outcome, "INSUFFICIENT_EVIDENCE")
        bgp_chk = next(c for c in res.checks if c.category == "bgp_session")
        self.assertEqual(bgp_chk.status, "UNKNOWN")

    def test_successful_ping_with_unknown_interface_state_does_not_confirm(self):
        rec = _sample_record("R1-R2")
        now = datetime.now(timezone.utc)
        post = load_simulated_recovery_context("interface_restored", target_link="R1-R2")
        # Keep probe_reachable, but strip explicit interface_state and interface evidence
        clean_links = [{k: v for k, v in l.items() if k not in {"interface_state", "interface_ok"}} for l in post.topology_links]
        clean_ev = [ev for ev in post.evidence if ev.source != "interface"]
        post_ping_only = post.model_copy(
            update={
                "source_mode": "live_snapshot",
                "observation_timestamp": now.isoformat(),
                "topology_links": clean_links,
                "evidence": clean_ev,
                "evidence_ids": [e.evidence_id for e in clean_ev],
            }
        )
        res = verify_recovery(rec, post_ping_only, verification_mode="LIVE_VERIFICATION", now=now)
        self.assertEqual(res.outcome, "INSUFFICIENT_EVIDENCE")
        if_chk = next(c for c in res.checks if c.category == "interface_state")
        self.assertEqual(if_chk.status, "UNKNOWN")

    def test_missing_directional_probe_and_missing_packet_loss_remain_unknown(self):
        rec = _sample_record("R1-R2")
        now = datetime.now(timezone.utc)
        post = load_simulated_recovery_context("interface_restored", target_link="R1-R2")

        # Only 1 directional probe on R1-R2
        one_dir_meas = [
            {"link": m["link"], "observations": m["observations"][:1] if m["link"] == "R1-R2" else m["observations"]}
            for m in post.measurements
        ]
        res1 = verify_recovery(
            rec,
            post.model_copy(update={"source_mode": "live_snapshot", "observation_timestamp": now.isoformat(), "measurements": one_dir_meas}),
            verification_mode="LIVE_VERIFICATION",
            now=now,
        )
        self.assertEqual(res1.outcome, "INSUFFICIENT_EVIDENCE")
        self.assertEqual(next(c for c in res1.checks if c.category == "bidirectional_probes").status, "UNKNOWN")

        # Missing packet_loss_percent (None) on R1-R2
        null_loss_meas = [
            {
                "link": m["link"],
                "observations": [
                    {**p, "packet_loss_percent": None} if m["link"] == "R1-R2" else p
                    for p in m["observations"]
                ],
            }
            for m in post.measurements
        ]
        res2 = verify_recovery(
            rec,
            post.model_copy(update={"source_mode": "live_snapshot", "observation_timestamp": now.isoformat(), "measurements": null_loss_meas}),
            verification_mode="LIVE_VERIFICATION",
            now=now,
        )
        self.assertEqual(res2.outcome, "INSUFFICIENT_EVIDENCE")
        self.assertEqual(next(c for c in res2.checks if c.category == "bidirectional_probes").status, "UNKNOWN")

    def test_stale_future_and_incomplete_coverage_rejected(self):
        rec = _sample_record("R1-R2")
        now = datetime.now(timezone.utc)
        post = load_simulated_recovery_context("interface_restored", target_link="R1-R2").model_copy(
            update={"source_mode": "live_snapshot"}
        )

        # Future-dated
        res_fut = verify_recovery(
            rec,
            post.model_copy(update={"observation_timestamp": (now + timedelta(minutes=5)).isoformat()}),
            verification_mode="LIVE_VERIFICATION",
            now=now,
        )
        self.assertEqual(res_fut.outcome, "STALE_TELEMETRY")

        # Incomplete collection coverage (3/5 routers)
        res_cov = verify_recovery(
            rec,
            post.model_copy(
                update={
                    "observation_timestamp": now.isoformat(),
                    "coverage": {"routers_total": 5, "routers_collected": 3},
                }
            ),
            verification_mode="LIVE_VERIFICATION",
            now=now,
        )
        self.assertEqual(res_cov.outcome, "INSUFFICIENT_EVIDENCE")
        self.assertEqual(next(c for c in res_cov.checks if c.category == "coverage").status, "UNKNOWN")

        # Synthetic evidence rejected for LIVE_VERIFICATION
        sim = load_simulated_recovery_context("interface_restored", target_link="R1-R2")
        with self.assertRaises(ValueError):
            verify_recovery(rec, sim, verification_mode="LIVE_VERIFICATION", now=now)


class Phase8RecoveryVerificationTests(unittest.TestCase):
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
        return {
            "owner-tok": {"uid": "uid-owner"},
            "op-tok": {"uid": "uid-op"},
            "other-tok": {"uid": "uid-other"},
        }[token]

    def _advance_to_awaiting_verification(self, *, source: str, scenario_id: str | None = None) -> str:
        r_create = self.client.post(
            "/api/resolve/runs",
            headers=_auth_headers("owner-tok"),
            json={"source": source, **({"scenario_id": scenario_id} if scenario_id else {})},
        )
        self.assertEqual(r_create.status_code, 201)
        run = r_create.get_json()
        run_id = run["run_id"]
        if run["state"] == "PROPOSAL_READY" and run["proposal"]["status"] == "proposed":
            r_app = self.client.post(
                f"/api/resolve/runs/{run_id}/decision",
                headers=_auth_headers("owner-tok"),
                json={"decision": "approved", "proposal_revision": 1},
            )
            self.assertEqual(r_app.status_code, 200)
        r_assign = self.client.post(
            f"/api/resolve/runs/{run_id}/assign",
            headers=_auth_headers("owner-tok"),
            json={"operator_uid": "uid-op"},
        )
        self.assertEqual(r_assign.status_code, 200)
        r_int = self.client.post(
            f"/api/resolve/runs/{run_id}/intervention",
            headers=_auth_headers("op-tok"),
            json={"completion_notes": "Operator performed manual step."},
        )
        self.assertEqual(r_int.status_code, 200)
        self.assertEqual(r_int.get_json()["state"], "AWAITING_VERIFICATION")
        return run_id

    def test_simulated_recovery_outcomes_and_memory_isolation(self):
        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            run_id = self._advance_to_awaiting_verification(source="demo", scenario_id="bgp_failure")
            r_inc = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "simulated", "fixture_id": "incomplete_evidence"},
            )
            self.assertEqual(r_inc.status_code, 200)
            self.assertEqual(r_inc.get_json()["verification_result"]["outcome"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(r_inc.get_json()["state"], "AWAITING_VERIFICATION")

            r_fail = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "simulated", "fixture_id": "failed_recovery"},
            )
            self.assertEqual(r_fail.status_code, 200)
            self.assertEqual(r_fail.get_json()["verification_result"]["outcome"], "RECOVERY_FAILED")
            self.assertEqual(r_fail.get_json()["state"], "AWAITING_VERIFICATION")
            self.assertGreater(len(r_fail.get_json()["advisory_rollback_guidance"]), 0)

            r_ok = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "simulated", "fixture_id": "bgp_recovery"},
            )
            self.assertEqual(r_ok.status_code, 200)
            ok_body = r_ok.get_json()
            self.assertEqual(ok_body["verification_result"]["outcome"], "RECOVERY_CONFIRMED")
            self.assertTrue(ok_body["verification_result"]["simulated"])
            self.assertEqual(ok_body["state"], "RESOLVED")

            r_dup = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "simulated", "fixture_id": "bgp_recovery"},
            )
            self.assertEqual(r_dup.status_code, 409)

            r_mem_default = self.client.get("/api/resolve/memory", headers=_auth_headers("owner-tok"))
            self.assertEqual(r_mem_default.status_code, 200)
            self.assertEqual(r_mem_default.get_json()["memory"], [])

            r_mem_syn = self.client.get(
                "/api/resolve/memory?include_synthetic=true", headers=_auth_headers("owner-tok")
            )
            self.assertEqual(r_mem_syn.status_code, 200)
            self.assertGreaterEqual(len(r_mem_syn.get_json()["memory"]), 1)

            reloaded = SQLiteResolveRepository(self.db_path).get_run(run_id)
            self.assertEqual(reloaded.state.value, "RESOLVED")
            self.assertEqual(reloaded.verification_result["outcome"], "RECOVERY_CONFIRMED")

    def test_multiple_faults_partial_recovery(self):
        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            run_id = self._advance_to_awaiting_verification(source="demo", scenario_id="multiple_faults")
            r_part = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "simulated", "fixture_id": "partial_recovery"},
            )
            self.assertEqual(r_part.status_code, 200)
            body = r_part.get_json()
            self.assertEqual(body["verification_result"]["outcome"], "PARTIAL_RECOVERY")
            self.assertEqual(body["state"], "AWAITING_VERIFICATION")
            self.assertGreater(len(body["advisory_rollback_guidance"]), 0)

    def test_strict_live_verification_freshness_and_isolation(self):
        now = datetime.now(timezone.utc)
        old_ts = (now - timedelta(minutes=10)).isoformat()
        pre_file = self.telemetry_dir / "telemetry_20261213T000001Z.json"
        pre_file.write_text(json.dumps(_live_snapshot_payload(old_ts, healthy=False)), encoding="utf-8")

        with patch("app.api.security.verify_token", side_effect=self._mock_verify):
            run_id = self._advance_to_awaiting_verification(source="live")

            r_unauth = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("other-tok"),
                json={"mode": "live"},
            )
            self.assertEqual(r_unauth.status_code, 403)

            r_sim_on_live = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "simulated", "fixture_id": "bgp_recovery"},
            )
            self.assertEqual(r_sim_on_live.status_code, 400)

            r_stale = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "live"},
            )
            self.assertEqual(r_stale.status_code, 200)
            self.assertEqual(r_stale.get_json()["verification_result"]["outcome"], "STALE_TELEMETRY")
            self.assertEqual(r_stale.get_json()["state"], "AWAITING_VERIFICATION")

            fresh_ts = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
            post_file = self.telemetry_dir / "telemetry_20261213T999999Z.json"
            post_file.write_text(json.dumps(_live_snapshot_payload(fresh_ts, healthy=True)), encoding="utf-8")

            r_live_ok = self.client.post(
                f"/api/resolve/runs/{run_id}/verify",
                headers=_auth_headers("owner-tok"),
                json={"mode": "live"},
            )
            self.assertEqual(r_live_ok.status_code, 200)
            body = r_live_ok.get_json()
            self.assertEqual(body["verification_result"]["outcome"], "RECOVERY_CONFIRMED")
            self.assertFalse(body["verification_result"]["simulated"])
            self.assertEqual(body["state"], "RESOLVED")

            r_mem = self.client.get("/api/resolve/memory", headers=_auth_headers("owner-tok"))
            self.assertEqual(r_mem.status_code, 200)
            self.assertEqual(len(r_mem.get_json()["memory"]), 1)
            self.assertEqual(r_mem.get_json()["memory"][0]["provenance"], "live_verified")


if __name__ == "__main__":
    unittest.main()
