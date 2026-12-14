"""Unit tests for Phase 9: Resolve benchmark runner, security hygiene, and leakage prevention."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app.resolve.llm_client import MockLLMProvider, ProviderRateLimitError, RequestBudget
from tools.evaluate_resolve import (
    BENCHMARK_CASES,
    DEFAULT_OUTPUT,
    _strip_baseline_for_direct_llm,
    evaluate_direct_llm_case,
    load_demo_scenario_context,
    run_evaluation,
)


class Phase9EvaluationTests(unittest.TestCase):
    def test_evaluation_runs_offline_and_marks_live_llm_not_evaluated_without_key(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}, clear=False):
            report = run_evaluation(max_cases=5, max_llm_calls=2, run_llm=True)

        approaches = report["approaches"]
        self.assertEqual(approaches["deterministic_baseline"]["status"], "evaluated")
        self.assertEqual(approaches["deterministic_baseline"]["top1_accuracy"], 1.0)
        # Approach A does not generate remediation proposals -> Not Applicable (None)
        self.assertIsNone(approaches["deterministic_baseline"]["remediation_proposal_validity_rate"])
        self.assertEqual(approaches["hybrid_deterministic_fallback"]["status"], "evaluated")
        self.assertEqual(approaches["hybrid_deterministic_fallback"]["remediation_proposal_validity_rate"], 1.0)
        self.assertEqual(approaches["hybrid_deterministic_fallback"]["valid_runbook_citation_rate"], 1.0)
        self.assertEqual(approaches["direct_llm"]["status"], "not_evaluated")
        self.assertEqual(approaches["hybrid_live_llm"]["status"], "not_evaluated")

    def test_direct_llm_evaluation_works_without_baseline_and_tracks_failures(self):
        ctx = load_demo_scenario_context("bgp_failure")
        mock_ok = MockLLMProvider(
            raw_response={
                "summary": "BGP session down on R2-R4 despite healthy physical path.",
                "primary_hypothesis_link": "R2-R4",
                "hypotheses": [
                    {
                        "hypothesis_id": "H-1",
                        "candidate_link": "R2-R4",
                        "fault_category": "bgp_configuration_error",
                        "confidence": "high",
                        "summary": "Remote AS mismatch.",
                        "cited_evidence_ids": ["EV-104", "EV-106"],
                        "contradictions": [],
                        "uncertainty_notes": [],
                    }
                ],
                "cited_evidence_ids": ["EV-104", "EV-106"],
                "contradictions": [],
                "uncertainty_notes": [],
                "abstained": False,
                "insufficient_evidence": False,
                "generation_mode": "llm_openrouter",
                "limitations": "Advisory",
            },
            usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        )
        res_ok, meta_ok = evaluate_direct_llm_case(
            ctx, provider=mock_ok, budget=RequestBudget(max_calls=2, max_total_tokens=1000)
        )
        self.assertEqual(res_ok.primary_hypothesis_link, "R2-R4")
        self.assertEqual(meta_ok["successful_llm_calls"], 1)
        self.assertEqual(meta_ok["tokens"], 150)
        self.assertFalse(meta_ok["fallback_used"])

        # Denied / rate-limited LLM request must NOT be counted as successful inference
        mock_fail = MockLLMProvider(error=ProviderRateLimitError("429"))
        res_fail, meta_fail = evaluate_direct_llm_case(
            ctx, provider=mock_fail, budget=RequestBudget(max_calls=2, max_total_tokens=1000)
        )
        self.assertEqual(res_fail.generation_mode, "deterministic_fallback")
        self.assertEqual(meta_fail["successful_llm_calls"], 0)
        self.assertTrue(meta_fail["fallback_used"])

    def test_direct_llm_strips_baseline_and_bounded_max_cases(self):
        ctx = load_demo_scenario_context("bgp_failure")
        stripped = _strip_baseline_for_direct_llm(ctx)
        self.assertEqual(stripped.candidate_root_causes, [])
        self.assertEqual(stripped.diagnosis_status, "not_run")

        limited = run_evaluation(max_cases=2, run_llm=False)
        self.assertEqual(len(limited["cases"]), 2)

    def test_checked_in_resolve_benchmark_artifact_matches_schema(self):
        data = json.loads(DEFAULT_OUTPUT.read_text(encoding="utf-8"))
        self.assertEqual(len(data["cases"]), len(BENCHMARK_CASES))
        self.assertEqual(data["dataset_breakdown"]["held_out_live_observations"], 0)
        self.assertIn("dataset_provenance", data)
        self.assertIn("limitations", data)
        self.assertIn(data["approaches"]["direct_llm"]["status"], {"evaluated", "not_evaluated"})


class Phase9SecurityHygieneTests(unittest.TestCase):
    def test_no_openrouter_or_firebase_admin_secrets_in_frontend_source(self):
        frontend_src = Path(__file__).resolve().parents[1] / "frontend" / "src"
        for path in frontend_src.rglob("*"):
            if path.is_file() and path.suffix in {".js", ".jsx", ".css"}:
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("OPENROUTER_API_KEY", text, f"Found server env name in {path}")
                self.assertNotIn("BEGIN PRIVATE KEY", text, f"Found private key in {path}")
                self.assertNotIn("sk-or-v1-", text, f"Found OpenRouter key in {path}")

    def test_live_snapshot_identity_mismatch_returns_409(self):
        import os
        import tempfile
        from unittest.mock import patch

        from app.api.main import app
        from app.resolve.adapter import load_demo_scenario_context

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "resolve.db"
            env = {
                "NETSCOPE_LIVE_UIDS": "eng-1",
                "NETSCOPE_ALLOWED_ORIGINS": "http://127.0.0.1:5173",
                "NETSCOPE_RESOLVE_DB_PATH": str(db_path),
            }
            fake_ctx = load_demo_scenario_context("bgp_failure").model_copy(
                update={"source_mode": "live_snapshot", "observation_timestamp": "2026-10-24T12:00:00Z"}
            )
            with patch.dict(os.environ, env, clear=False), patch(
                "app.api.security.verify_token", return_value={"uid": "eng-1"}
            ), patch("app.api.resolve._load_live_context", return_value=fake_ctx):
                client = app.test_client()
                resp = client.post(
                    "/api/resolve/runs",
                    headers={"Authorization": "Bearer fake-token"},
                    json={
                        "source": "live",
                        "expected_observation_timestamp": "2026-10-24T11:00:00Z",
                    },
                )
                self.assertEqual(resp.status_code, 409)
                payload = resp.get_json()
                self.assertEqual(payload["code"], "SNAPSHOT_MISMATCH")


if __name__ == "__main__":
    unittest.main()
