"""Unit tests for Phase 2: AI infrastructure, OpenRouter free-tier client, and data contracts."""

import json
import os
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from app.resolve.llm_client import (
    FabricatedEvidenceError,
    MissingApiKeyError,
    MockLLMProvider,
    OpenRouterProvider,
    PaidModelRejectedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    UnsupportedModelError,
    investigate_with_fallback,
    propose_remediation_with_fallback,
)
from app.resolve.schemas import (
    DiagnosticHypothesis,
    EvidenceReference,
    ImpactAssessment,
    InvestigationContext,
    InvestigationResult,
    RemediationProposal,
    VerificationCriteria,
)


def _sample_context() -> InvestigationContext:
    return InvestigationContext(
        snapshot_id="snap-bgp-001",
        observation_timestamp="2026-10-24T11:00:15Z",
        source_mode="recorded_demo",
        provenance_label="recorded_demo_fixture",
        topology_version="1",
        scenario_id="bgp_failure",
        scenario_name="BGP Configuration Failure",
        evidence=[
            EvidenceReference(
                evidence_id="EV-104",
                source="bgp",
                router="r2",
                link="R2-R4",
                observation="idle",
                message="R2 BGP adjacency with R4 is not established.",
                timestamp="2026-10-24T11:00:07Z",
            ),
            EvidenceReference(
                evidence_id="EV-106",
                source="bgp_config",
                router="r2",
                link="R2-R4",
                observation="remote_as_mismatch",
                message="Incorrect remote AS setting on R2 for R4 neighbor.",
                timestamp="2026-10-24T11:00:10Z",
            ),
        ],
        findings=[{"id": "F-101", "type": "bgp_session_down", "router": "r2", "link": "R2-R4"}],
        candidate_root_causes=[
            {
                "id": "RC-101",
                "candidate_link": "R2-R4",
                "type": "bgp_configuration_error",
                "confidence_label": "high",
                "evidence_ids": ["EV-104", "EV-106"],
                "explanation": "BGP session down despite healthy physical path.",
            }
        ],
        diagnosis_status="ranked_hypotheses",
    )


def _valid_investigation_payload(cited=("EV-104", "EV-106"), mode="llm_openrouter") -> dict:
    return {
        "summary": "BGP adjacency on R2-R4 is down due to remote AS mismatch.",
        "primary_hypothesis_link": "R2-R4",
        "hypotheses": [
            {
                "hypothesis_id": "HYP-001",
                "candidate_link": "R2-R4",
                "fault_category": "bgp_configuration_error",
                "confidence": "high",
                "summary": "R2 and R4 physical link is up while BGP is Idle.",
                "cited_evidence_ids": list(cited),
                "contradictions": [],
                "uncertainty_notes": ["Verify running config before manual edit."],
            }
        ],
        "cited_evidence_ids": list(cited),
        "contradictions": [],
        "uncertainty_notes": [],
        "generation_mode": mode,
        "limitations": "Advisory investigation only.",
    }


class ResolvePhase2SchemaTests(unittest.TestCase):
    def test_context_preserves_provenance_and_evidence_ids(self):
        ctx = _sample_context()
        self.assertEqual(ctx.snapshot_id, "snap-bgp-001")
        self.assertEqual(ctx.observation_timestamp, "2026-10-24T11:00:15Z")
        self.assertEqual(ctx.source_mode, "recorded_demo")
        self.assertEqual(ctx.topology_version, "1")
        self.assertEqual(ctx.evidence_ids, ["EV-104", "EV-106"])

    def test_remediation_rejects_execution_permitted_and_non_advisory(self):
        with self.assertRaises(ValidationError):
            RemediationProposal(
                advisory_mode="AUTO_EXECUTE",  # type: ignore[arg-type]
                execution_permitted=False,
                target_router="R2",
                target_interface_or_peer="10.0.24.2",
                recommended_steps=["Inspect BGP config"],
                risk_assessment="Low",
            )
        with self.assertRaises(ValidationError):
            RemediationProposal(
                advisory_mode="READ_ONLY_ADVISORY",
                execution_permitted=True,  # type: ignore[arg-type]
                target_router="R2",
                target_interface_or_peer="10.0.24.2",
                recommended_steps=["Inspect BGP config"],
                risk_assessment="Low",
            )

    def test_impact_and_verification_contracts(self):
        impact = ImpactAssessment(
            blast_radius_routers=["R2", "R4"],
            affected_links=["R2-R4"],
            partition_risk=False,
            alternate_paths=["R2-R1-R3-R4"],
            service_risk_level="medium",
            summary="Alternate topology path exists.",
        )
        criteria = VerificationCriteria(
            verification_mode="FRESH_LIVE_TELEMETRY_REQUIRED",
            requires_fresh_post_intervention_telemetry=True,
            baseline_timestamp="2026-10-24T11:00:15Z",
            target_link="R2-R4",
            required_checks=["BGP neighbor 10.0.24.2 Established"],
            explicit_label="Requires fresh post-intervention snapshot.",
        )
        self.assertEqual(impact.analysis_type, "TOPOLOGY_BASED_ESTIMATE")
        self.assertTrue(criteria.requires_fresh_post_intervention_telemetry)


class ResolvePhase2ProviderTests(unittest.TestCase):
    def test_successful_openrouter_structured_response_and_zero_price_routing(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "model": "meta-llama/llama-3.3-70b-instruct:free",
                    "usage": {"prompt_tokens": 210, "completion_tokens": 95, "total_tokens": 305},
                    "choices": [
                        {"message": {"content": json.dumps(_valid_investigation_payload())}}
                    ],
                },
            )

        provider = OpenRouterProvider(
            api_key="sk-or-test-secret",
            model="openrouter/free",
            transport=httpx.MockTransport(handler),
        )
        ctx = _sample_context()
        result, telemetry = investigate_with_fallback(ctx, provider=provider)

        self.assertEqual(result.generation_mode, "llm_openrouter")
        self.assertEqual(result.primary_hypothesis_link, "R2-R4")
        self.assertFalse(telemetry.fallback_used)
        self.assertEqual(telemetry.model_used, "meta-llama/llama-3.3-70b-instruct:free")
        self.assertEqual(telemetry.total_tokens, 305)
        self.assertGreaterEqual(telemetry.latency_ms, 0.0)
        self.assertEqual(captured["body"]["provider"]["allow_fallbacks"], False)
        self.assertEqual(captured["body"]["provider"]["require_parameters"], True)
        self.assertEqual(captured["body"]["provider"]["max_price"], {"prompt": 0, "completion": 0})
        self.assertEqual(captured["body"]["response_format"]["type"], "json_schema")
        self.assertTrue(captured["body"]["response_format"]["json_schema"]["strict"])

    def test_paid_model_and_unsupported_model_rejected(self):
        for paid_model in ("openai/gpt-4o", "anthropic/claude-3.5-sonnet", "meta-llama/llama-3.3-70b-instruct"):
            with self.assertRaises(PaidModelRejectedError):
                OpenRouterProvider(api_key="sk-or-test", model=paid_model)

        for bad_model in ("", "   ", "gpt4free"):
            with self.assertRaises(UnsupportedModelError):
                OpenRouterProvider(api_key="sk-or-test", model=bad_model)

    def test_missing_api_key_raises_and_falls_back_deterministically(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "", "OPENROUTER_MODEL": "openrouter/free"}, clear=False):
            provider = OpenRouterProvider()
            with self.assertRaises(MissingApiKeyError):
                provider.generate_structured(
                    schema_name="InvestigationResult",
                    schema_cls=InvestigationResult,
                    system_prompt="test",
                    user_prompt="test",
                    valid_evidence_ids={"EV-104"},
                )

            ctx = _sample_context()
            result, telemetry = investigate_with_fallback(ctx, provider=provider)
            self.assertEqual(result.generation_mode, "deterministic_fallback")
            self.assertTrue(telemetry.fallback_used)
            self.assertEqual(telemetry.provider, "deterministic_fallback")
            self.assertIn("EV-104", result.cited_evidence_ids)

    def test_malformed_json_triggers_error_and_deterministic_fallback(self):
        mock = MockLLMProvider(raw_response="{not valid json")
        ctx = _sample_context()
        with self.assertRaises(ProviderResponseError):
            mock.generate_structured(
                schema_name="InvestigationResult",
                schema_cls=InvestigationResult,
                system_prompt="test",
                user_prompt="test",
                valid_evidence_ids=set(ctx.evidence_ids),
            )
        result, telemetry = investigate_with_fallback(ctx, provider=mock)
        self.assertEqual(result.generation_mode, "deterministic_fallback")
        self.assertTrue(telemetry.fallback_used)

    def test_fabricated_evidence_id_rejected(self):
        payload = _valid_investigation_payload(cited=("EV-104", "EV-999-FAKE"), mode="mock_provider")
        mock = MockLLMProvider(raw_response=payload)
        ctx = _sample_context()
        with self.assertRaises(FabricatedEvidenceError):
            mock.generate_structured(
                schema_name="InvestigationResult",
                schema_cls=InvestigationResult,
                system_prompt="test",
                user_prompt="test",
                valid_evidence_ids=set(ctx.evidence_ids),
            )
        result, telemetry = investigate_with_fallback(ctx, provider=mock)
        self.assertEqual(result.generation_mode, "deterministic_fallback")
        self.assertTrue(telemetry.fallback_used)
        self.assertNotIn("EV-999-FAKE", result.cited_evidence_ids)

    def test_timeout_retries_and_falls_back(self):
        attempts = {"count": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            raise httpx.ReadTimeout("simulated timeout")

        provider = OpenRouterProvider(
            api_key="sk-or-test",
            model="openrouter/free",
            max_retries=1,
            transport=httpx.MockTransport(handler),
        )
        ctx = _sample_context()
        with self.assertRaises(ProviderTimeoutError):
            provider.generate_structured(
                schema_name="InvestigationResult",
                schema_cls=InvestigationResult,
                system_prompt="test",
                user_prompt="test",
                valid_evidence_ids=set(ctx.evidence_ids),
            )
        self.assertEqual(attempts["count"], 2)

        result, telemetry = investigate_with_fallback(ctx, provider=provider)
        self.assertEqual(result.generation_mode, "deterministic_fallback")
        self.assertTrue(telemetry.fallback_used)

    def test_rate_limit_retries_and_falls_back(self):
        attempts = {"count": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})

        provider = OpenRouterProvider(
            api_key="sk-or-test",
            model="openrouter/free",
            max_retries=1,
            transport=httpx.MockTransport(handler),
        )
        ctx = _sample_context()
        with self.assertRaises(ProviderRateLimitError):
            provider.generate_structured(
                schema_name="InvestigationResult",
                schema_cls=InvestigationResult,
                system_prompt="test",
                user_prompt="test",
                valid_evidence_ids=set(ctx.evidence_ids),
            )
        self.assertEqual(attempts["count"], 2)

        result, telemetry = investigate_with_fallback(ctx, provider=provider)
        self.assertEqual(result.generation_mode, "deterministic_fallback")
        self.assertTrue(telemetry.fallback_used)

    def test_remediation_fallback_stays_read_only(self):
        ctx = _sample_context()
        inv, _ = investigate_with_fallback(ctx, provider=MockLLMProvider(error=ProviderTimeoutError("timeout")))
        proposal, telemetry = propose_remediation_with_fallback(
            ctx, inv, provider=MockLLMProvider(error=ProviderTimeoutError("timeout"))
        )
        self.assertEqual(proposal.advisory_mode, "READ_ONLY_ADVISORY")
        self.assertFalse(proposal.execution_permitted)
        self.assertEqual(proposal.generation_mode, "deterministic_fallback")
        self.assertTrue(telemetry.fallback_used)


if __name__ == "__main__":
    unittest.main()
