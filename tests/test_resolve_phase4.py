"""Unit tests for Phase 4: BM25 runbook RAG, remediation planner, and deterministic policy validation."""

import json
import unittest
from pathlib import Path

import httpx

from app.resolve.adapter import SUPPORTED_DEMO_SCENARIOS, load_demo_scenario_context
from app.resolve.agent_graph import run_investigation_graph
from app.resolve.llm_client import MockLLMProvider, OpenRouterProvider
from app.resolve.remediation import (
    PolicyValidationError,
    run_remediation_graph,
    validate_remediation_policy,
)
from app.resolve.runbook_rag import KB_PATH, get_knowledge_base, retrieve_runbooks
from app.resolve.schemas import RemediationProposal, RunbookCitation


class ResolvePhase4RagTests(unittest.TestCase):
    def test_relevant_runbook_retrieval_and_unrelated_graceful_empty(self):
        bgp_hits = retrieve_runbooks("BGP neighbor idle remote-as mismatch", top_k=3)
        self.assertGreaterEqual(len(bgp_hits), 1)
        self.assertEqual(bgp_hits[0].category, "remote_as_mismatch")
        self.assertGreater(bgp_hits[0].relevance_score, 0.0)

        iface_hits = retrieve_runbooks("interface operational down lowerlayerdown packet loss", top_k=3)
        self.assertGreaterEqual(len(iface_hits), 1)
        self.assertIn(iface_hits[0].category, {"interface_failure", "physical_connectivity"})

        unrelated = retrieve_runbooks("quantum banana spaceship recipe", top_k=3)
        self.assertEqual(unrelated, [])

    def test_knowledge_base_has_no_ground_truth_or_benchmark_leakage(self):
        kb_text = KB_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "expected_link",
            "expected_candidate_link",
            "held_out",
            "link_r1_r2_down",
            "bgp_r2_r4_shutdown",
            "route_r5_withdrawal",
        ):
            self.assertNotIn(forbidden, kb_text)

        kb = get_knowledge_base()
        self.assertGreaterEqual(len(kb.valid_chunk_ids()), 7)


class ResolvePhase4RemediationTests(unittest.TestCase):
    def test_all_demo_scenarios_end_to_end_without_lab(self):
        offline_provider = OpenRouterProvider(api_key="", model="openrouter/free")
        for scenario_id in SUPPORTED_DEMO_SCENARIOS:
            ctx = load_demo_scenario_context(scenario_id)
            inv_state = run_investigation_graph(context=ctx, provider=offline_provider)
            rem_state = run_remediation_graph(
                context=ctx,
                investigation=inv_state["investigation_result"],
                provider=offline_provider,
            )
            if scenario_id == "healthy":
                self.assertFalse(rem_state["sufficient"])
                self.assertEqual(rem_state["abstention_status"], "abstained_no_fault")
                self.assertIsNone(rem_state["proposal"])
            else:
                proposal = rem_state["proposal"]
                self.assertIsNotNone(proposal)
                self.assertEqual(proposal.advisory_mode, "READ_ONLY_ADVISORY")
                self.assertFalse(proposal.execution_permitted)
                self.assertEqual(proposal.generation_mode, "deterministic_fallback")
                self.assertGreaterEqual(len(proposal.runbook_citations), 1)
                if scenario_id == "link_failure":
                    self.assertEqual(proposal.status, "escalated_physical_inspection")
                if scenario_id == "bgp_failure":
                    self.assertEqual(proposal.status, "proposed")

    def test_unsupported_candidate_without_observations_abstains_at_sufficiency_gate(self):
        ctx = load_demo_scenario_context("healthy").model_copy(
            update={
                "candidate_root_causes": [
                    {
                        "id": "RC-UNSUPPORTED",
                        "candidate_link": "R1-R2",
                        "confidence_label": "low",
                        "evidence_ids": ["EV-DOES-NOT-EXIST"],
                    }
                ]
            }
        )
        inv_state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        self.assertTrue(inv_state["investigation_result"].abstained)
        self.assertTrue(inv_state["investigation_result"].insufficient_evidence)

        rem_state = run_remediation_graph(
            context=ctx,
            investigation=inv_state["investigation_result"],
            provider=OpenRouterProvider(api_key="", model="openrouter/free"),
        )
        self.assertEqual(rem_state["abstention_status"], "abstained_insufficient_evidence")
        self.assertIsNone(rem_state["proposal"])

    def test_policy_rejects_fabricated_citation_missing_prechecks_and_auto_exec(self):
        ctx = load_demo_scenario_context("bgp_failure")
        inv_state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        inv = inv_state["investigation_result"]
        citations = retrieve_runbooks("bgp remote-as mismatch", top_k=2)

        fabricated_cit = RunbookCitation(
            doc_id="KB-FAKE",
            chunk_id="KB-FAKE-99",
            source_title="Fake",
            source_url="https://example.com",
            section="Fake",
            category="bgp_session_failure",
            applicable_conditions="None",
            limitations="None",
            excerpt="Fake",
            relevance_score=1.0,
        )
        bad_cit_proposal = RemediationProposal(
            target_router="R2",
            target_interface_or_peer="R2-R4",
            cited_evidence_ids=[ctx.evidence_ids[0]],
            runbook_citations=[fabricated_cit],
            pre_checks=["Check timestamp"],
            recommended_steps=["Inspect BGP"],
            risk_assessment="Low",
        )
        with self.assertRaises(PolicyValidationError):
            validate_remediation_policy(
                bad_cit_proposal, context=ctx, investigation=inv, retrieved_citations=citations
            )

        no_precheck = RemediationProposal(
            target_router="R2",
            target_interface_or_peer="R2-R4",
            cited_evidence_ids=[ctx.evidence_ids[0]],
            runbook_citations=citations,
            pre_checks=[],
            recommended_steps=["Inspect BGP"],
            risk_assessment="Low",
        )
        with self.assertRaises(PolicyValidationError):
            validate_remediation_policy(
                no_precheck, context=ctx, investigation=inv, retrieved_citations=citations
            )

        auto_exec = RemediationProposal(
            target_router="R2",
            target_interface_or_peer="R2-R4",
            cited_evidence_ids=[ctx.evidence_ids[0]],
            runbook_citations=citations,
            pre_checks=["Check timestamp"],
            recommended_steps=["Auto-execute BGP fix on R2 immediately"],
            risk_assessment="Low",
        )
        with self.assertRaises(PolicyValidationError):
            validate_remediation_policy(
                auto_exec, context=ctx, investigation=inv, retrieved_citations=citations
            )

    def test_physical_fault_policy_rejects_software_bgp_fix_and_falls_back(self):
        ctx = load_demo_scenario_context("link_failure")
        inv_state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        inv = inv_state["investigation_result"]

        # LLM proposes status="proposed" with BGP remote-as edit on a physical link failure -> rejected by policy
        bad_llm = MockLLMProvider(
            raw_response={
                "advisory_mode": "READ_ONLY_ADVISORY",
                "execution_permitted": False,
                "status": "proposed",
                "incident_summary": "Link down",
                "fault_category": "physical_link_failure",
                "suspected_cause": "Cable down",
                "target_router": "R1",
                "target_interface_or_peer": "R1-R2",
                "cited_evidence_ids": [ctx.evidence_ids[0]],
                "runbook_citations": [],
                "pre_checks": ["Confirm window"],
                "recommended_steps": ["Change BGP remote-as on R1"],
                "alternative_recommendations": [],
                "read_only_verification_commands": ["show ip bgp summary"],
                "expected_outcome": "Session up",
                "operational_risks": [],
                "risk_assessment": "Low",
                "rollback_steps": [],
                "uncertainty_and_limitations": "None",
                "generation_mode": "llm_openrouter",
            }
        )
        rem_state = run_remediation_graph(context=ctx, investigation=inv, provider=bad_llm)
        self.assertGreater(len(rem_state["policy_errors"]), 0)
        self.assertEqual(rem_state["proposal"].status, "escalated_physical_inspection")
        self.assertEqual(rem_state["proposal"].generation_mode, "deterministic_fallback")

    def test_malformed_ai_and_rate_limit_fall_back_gracefully(self):
        ctx = load_demo_scenario_context("bgp_failure")
        inv_state = run_investigation_graph(context=ctx, provider=OpenRouterProvider(api_key="", model="openrouter/free"))
        inv = inv_state["investigation_result"]

        malformed = MockLLMProvider(raw_response="{bad json")
        rem1 = run_remediation_graph(context=ctx, investigation=inv, provider=malformed)
        self.assertEqual(rem1["proposal"].generation_mode, "deterministic_fallback")
        self.assertTrue(rem1["provider_telemetry"].fallback_used)

        def rate_limit(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": "rate_limited"})

        rate_limited_provider = OpenRouterProvider(
            api_key="sk-or-test",
            model="openrouter/free",
            max_retries=1,
            transport=httpx.MockTransport(rate_limit),
        )
        rem2 = run_remediation_graph(context=ctx, investigation=inv, provider=rate_limited_provider)
        self.assertEqual(rem2["proposal"].generation_mode, "deterministic_fallback")
        self.assertTrue(rem2["provider_telemetry"].fallback_used)


if __name__ == "__main__":
    unittest.main()
