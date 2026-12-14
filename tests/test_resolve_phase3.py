"""Unit tests for Phase 3: normalization adapter, Phase 2 reliability fixes, and LangGraph workflow."""

import json
import unittest

import httpx

from app.api.live import build_live_response
from app.diagnosis.engine import build_diagnosis
from app.resolve.adapter import (
    SUPPORTED_DEMO_SCENARIOS,
    load_demo_scenario_context,
    normalize_snapshot_to_context,
)
from app.resolve.agent_graph import run_investigation_graph
from app.resolve.llm_client import (
    MockLLMProvider,
    OpenRouterProvider,
    RequestBudget,
    _build_untrusted_payload,
    deterministic_remediation_fallback,
)


def _sample_live_snapshot() -> dict:
    return {
        "collected_at": "2026-10-24T12:00:00Z",
        "routers": [
            {
                "router": "r1",
                "collected_at": "2026-10-24T12:00:00Z",
                "healthy_collection": True,
                "bgp": {
                    "success": True,
                    "output": (
                        "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd\n"
                        "10.0.12.2 4 65002 10 10 1 0 0 00:05:00 Active\n"
                    ),
                },
                "interface_state": {"success": True, "output": "eth1 UP 10.0.12.1/30\n"},
            },
            {
                "router": "r2",
                "collected_at": "2026-10-24T12:00:00Z",
                "healthy_collection": True,
                "bgp": {
                    "success": True,
                    "output": (
                        "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd\n"
                        "10.0.12.1 4 65001 10 10 1 0 0 00:05:00 Active\n"
                    ),
                },
                "interface_state": {"success": True, "output": "eth1 UP 10.0.12.2/30\n"},
            },
            {"router": "r3", "collected_at": "2026-10-24T12:00:00Z", "healthy_collection": True, "bgp": {"success": True, "output": "Total number of neighbors 0\n"}},
            {"router": "r4", "collected_at": "2026-10-24T12:00:00Z", "healthy_collection": True, "bgp": {"success": True, "output": "Total number of neighbors 0\n"}},
            {"router": "r5", "collected_at": "2026-10-24T12:00:00Z", "healthy_collection": True, "bgp": {"success": True, "output": "Total number of neighbors 0\n"}},
        ],
        "measurements": [
            {
                "link": "R1-R2",
                "observations": [
                    {"router": "r1", "target": "r2", "target_address": "10.0.12.2", "available": True, "packets_sent": 5, "packets_received": 5, "packet_loss_percent": 0.0, "rtt_avg_ms": 1.2}
                ],
            }
        ],
        "syslog_events": [],
    }


class ResolvePhase3AdapterTests(unittest.TestCase):
    def test_all_recorded_demo_scenarios_normalize_cleanly(self):
        for scenario_id in SUPPORTED_DEMO_SCENARIOS:
            ctx = load_demo_scenario_context(scenario_id)
            self.assertEqual(ctx.source_mode, "recorded_demo")
            self.assertEqual(ctx.scenario_id, scenario_id)
            self.assertTrue(ctx.snapshot_id.startswith(f"demo:{scenario_id}:"))
            self.assertEqual(ctx.topology_version, "1")
            self.assertEqual(len(ctx.topology_links), 5)

    def test_live_response_normalizes_and_preserves_provenance(self):
        raw = _sample_live_snapshot()
        diag = build_diagnosis(raw)
        live_envelope = build_live_response(raw, diag, incidents=[])
        ctx = normalize_snapshot_to_context(live_envelope)

        self.assertEqual(ctx.source_mode, "live_snapshot")
        self.assertEqual(ctx.provenance_label, "backend_recorded_snapshot")
        self.assertEqual(ctx.observation_timestamp, "2026-10-24T12:00:00Z")
        self.assertGreater(len(ctx.evidence_ids), 0)
        self.assertEqual(ctx.candidate_root_causes[0]["candidate_link"], "R1-R2")

    def test_llm_payload_omits_ground_truth_scenario_labels(self):
        ctx = load_demo_scenario_context("bgp_failure")
        payload_text = _build_untrusted_payload(ctx)
        self.assertNotIn("bgp_failure", payload_text)
        self.assertNotIn("BGP Configuration Failure", payload_text)
        self.assertNotIn("expected_link", payload_text)


class ResolvePhase3GraphTests(unittest.TestCase):
    def test_healthy_network_abstains_without_inventing_target(self):
        ctx = load_demo_scenario_context("healthy")
        state = run_investigation_graph(context=ctx, provider=MockLLMProvider(raw_response={}))
        result = state["investigation_result"]

        self.assertTrue(result.abstained)
        self.assertTrue(result.insufficient_evidence)
        self.assertIsNone(result.primary_hypothesis_link)
        self.assertEqual(result.hypotheses, [])
        proposal, _ = deterministic_remediation_fallback(ctx, result)
        self.assertIsNone(proposal)

    def test_all_demo_scenarios_run_through_bounded_graph(self):
        expected_trace = [
            "normalize_context",
            "inspect_existing_diagnosis",
            "evaluate_competing_hypotheses",
            "inspect_evidence_and_contradictions",
            "check_evidence_sufficiency",
            "request_available_observations",
            "validate_conclusions",
            "return_or_abstain",
        ]
        for scenario_id in SUPPORTED_DEMO_SCENARIOS:
            ctx = load_demo_scenario_context(scenario_id)
            state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
            self.assertEqual(state["trace"], expected_trace)
            self.assertEqual(state["iterations"], len(expected_trace))
            self.assertIn("deterministic_baseline", state)

    def test_competing_hypotheses_and_contradictions_preserved(self):
        ctx = load_demo_scenario_context("multiple_faults")
        state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        self.assertGreaterEqual(len(state["competing_hypotheses"]), 2)
        self.assertFalse(state["investigation_result"].abstained)

        bgp_ctx = load_demo_scenario_context("bgp_failure")
        bgp_state = run_investigation_graph(context=bgp_ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        self.assertTrue(any("R2-R4" in item for item in bgp_state["contradictions"]))

    def test_invalid_evidence_and_nonexistent_topology_targets_fall_back(self):
        ctx = load_demo_scenario_context("bgp_failure")

        bad_evidence = MockLLMProvider(
            raw_response={
                "summary": "Claimed fault",
                "primary_hypothesis_link": "R2-R4",
                "hypotheses": [],
                "cited_evidence_ids": ["EV-FABRICATED"],
                "contradictions": [],
                "uncertainty_notes": [],
                "abstained": False,
                "insufficient_evidence": False,
                "generation_mode": "llm_openrouter",
                "limitations": "Test",
            }
        )
        state1 = run_investigation_graph(context=ctx, provider=bad_evidence)
        self.assertEqual(state1["investigation_result"].generation_mode, "deterministic_fallback")
        self.assertTrue(state1["provider_telemetry"].fallback_used)

        bad_link = MockLLMProvider(
            raw_response={
                "summary": "Nonexistent link",
                "primary_hypothesis_link": "R9-R10",
                "hypotheses": [],
                "cited_evidence_ids": [ctx.evidence_ids[0]],
                "contradictions": [],
                "uncertainty_notes": [],
                "abstained": False,
                "insufficient_evidence": False,
                "generation_mode": "llm_openrouter",
                "limitations": "Test",
            }
        )
        state2 = run_investigation_graph(context=ctx, provider=bad_link)
        self.assertEqual(state2["investigation_result"].generation_mode, "deterministic_fallback")
        self.assertNotEqual(state2["investigation_result"].primary_hypothesis_link, "R9-R10")

    def test_generation_mode_set_deterministically_from_provider(self):
        ctx = load_demo_scenario_context("link_failure")
        # Even if mock payload claims llm_openrouter, MockLLMProvider forces mock_provider
        mock = MockLLMProvider(
            raw_response={
                "summary": "R1-R2 physical link down.",
                "primary_hypothesis_link": "R1-R2",
                "hypotheses": [],
                "cited_evidence_ids": [ctx.evidence_ids[0]],
                "contradictions": [],
                "uncertainty_notes": [],
                "abstained": False,
                "insufficient_evidence": False,
                "generation_mode": "llm_openrouter",
                "limitations": "Mock test",
            }
        )
        state = run_investigation_graph(context=ctx, provider=mock)
        self.assertEqual(state["investigation_result"].generation_mode, "mock_provider")

    def test_insufficient_evidence_with_findings_but_no_valid_link_abstains(self):
        ctx = load_demo_scenario_context("healthy").model_copy(
            update={"findings": [{"router": "R1", "type": "UNKNOWN_ALERT", "message": "Unmapped"}]}
        )
        state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        self.assertTrue(state["investigation_result"].abstained)
        self.assertTrue(state["investigation_result"].insufficient_evidence)
        self.assertIsNone(state["investigation_result"].primary_hypothesis_link)

    def test_openrouter_rate_limit_empty_choices_and_budget_limits(self):
        ctx = load_demo_scenario_context("bgp_failure")

        def empty_choices(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"model": "openrouter/free", "choices": []})

        provider_empty = OpenRouterProvider(
            api_key="sk-or-test",
            model="openrouter/free",
            max_retries=0,
            transport=httpx.MockTransport(empty_choices),
        )
        state_empty = run_investigation_graph(context=ctx, provider=provider_empty)
        self.assertEqual(state_empty["investigation_result"].generation_mode, "deterministic_fallback")
        self.assertTrue(state_empty["provider_telemetry"].fallback_used)

        def rate_limit(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": "rate_limited"})

        provider_429 = OpenRouterProvider(
            api_key="sk-or-test",
            model="openrouter/free",
            max_retries=1,
            transport=httpx.MockTransport(rate_limit),
        )
        state_429 = run_investigation_graph(context=ctx, provider=provider_429)
        self.assertEqual(state_429["investigation_result"].generation_mode, "deterministic_fallback")

        exhausted_budget = RequestBudget(max_calls=1, max_total_tokens=1000, calls_used=1)
        state_budget = run_investigation_graph(
            context=ctx,
            provider=MockLLMProvider(raw_response={}),
            budget=exhausted_budget,
        )
        self.assertEqual(state_budget["investigation_result"].generation_mode, "deterministic_fallback")
        self.assertIn("budget exhausted", (state_budget["provider_telemetry"].fallback_reason or "").lower())


if __name__ == "__main__":
    unittest.main()
