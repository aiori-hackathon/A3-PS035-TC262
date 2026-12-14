"""Unit tests for Phase 5: Phase 4 corrections, RFC 9417 service impact, and what-if engine."""

import copy
import unittest

from app.resolve.adapter import load_demo_scenario_context
from app.resolve.llm_client import OpenRouterProvider
from app.resolve.remediation import (
    PolicyValidationError,
    run_remediation_graph,
    validate_remediation_policy,
)
from app.resolve.runbook_rag import retrieve_runbooks
from app.resolve.schemas import (
    EvidenceReference,
    InvestigationResult,
    NetworkService,
    RemediationProposal,
)
from app.resolve.service_impact import (
    analyze_service_impact,
    default_lab_services,
    run_resolve_pipeline,
    run_what_if_assessment,
    validate_services,
)


def _synthetic_link_down_context(link_id: str, *, admin_down: bool = False):
    """Clearly labelled synthetic fixture based on healthy topology for partition/redundancy cases."""
    base = load_demo_scenario_context("healthy")
    a_node, b_node = link_id.split("-")
    links = []
    for link in base.topology_links:
        if link["id"] == link_id:
            links.append({**link, "status": "down", "physical_status": "down", "bgp_status": "down"})
        else:
            links.append({**link, "status": "healthy", "physical_status": "up"})

    obs = "administratively_down" if admin_down else "down"
    msg = (
        f"{a_node} interface toward {b_node} is administratively down."
        if admin_down
        else f"{a_node} interface toward {b_node} is down (carrier lost)."
    )
    ev1 = EvidenceReference(
        evidence_id="SYN-EV-1",
        source="interface",
        router=a_node,
        link=link_id,
        observation=obs,
        message=msg,
    )
    ev2 = EvidenceReference(
        evidence_id="SYN-EV-2",
        source="active_probe",
        router=a_node,
        link=link_id,
        observation="unreachable",
        message=f"100% packet loss from {a_node} to {b_node}.",
    )
    return base.model_copy(
        update={
            "snapshot_id": f"synthetic:{link_id}",
            "scenario_id": f"synthetic_{link_id.lower()}",
            "scenario_name": f"Synthetic {link_id} Fault",
            "topology_links": links,
            "evidence": [ev1, ev2],
            "evidence_ids": ["SYN-EV-1", "SYN-EV-2"],
            "findings": [
                {
                    "id": "SYN-F-1",
                    "type": "INTERFACE_NOT_UP",
                    "severity": "CRITICAL",
                    "router": a_node,
                    "link": link_id,
                    "state": "ADMIN_DOWN" if admin_down else "DOWN",
                    "message": msg,
                }
            ],
            "candidate_root_causes": [
                {
                    "id": "SYN-RC-1",
                    "candidate_link": link_id,
                    "suspected_link": link_id,
                    "type": "physical_link_failure",
                    "confidence_label": "high",
                    "evidence_ids": ["SYN-EV-1", "SYN-EV-2"],
                    "explanation": msg,
                }
            ],
            "diagnosis_status": "ranked_hypotheses",
        }
    )


class ResolvePhase4CorrectionsTests(unittest.TestCase):
    def test_tampered_citation_content_and_unretrieved_citation_rejected(self):
        ctx = load_demo_scenario_context("bgp_failure")
        citations = retrieve_runbooks("bgp remote-as mismatch", top_k=2)
        inv = InvestigationResult(
            summary="BGP failure",
            primary_hypothesis_link="R2-R4",
            cited_evidence_ids=[ctx.evidence_ids[0]],
        )
        tampered = citations[0].model_copy(update={"excerpt": "Tampered unauthorized text"})
        proposal = RemediationProposal(
            target_router="R2",
            target_interface_or_peer="R2-R4",
            cited_evidence_ids=[ctx.evidence_ids[0]],
            runbook_citations=[tampered],
            pre_checks=["Confirm timestamp"],
            recommended_steps=["Inspect BGP config"],
            risk_assessment="Low",
        )
        with self.assertRaises(PolicyValidationError):
            validate_remediation_policy(
                proposal, context=ctx, investigation=inv, retrieved_citations=citations
            )

        # Unretrieved citation (valid in KB, but not in retrieved_citations)
        all_other = retrieve_runbooks("packet loss netem latency", top_k=1)
        unretrieved_proposal = proposal.model_copy(update={"runbook_citations": all_other})
        with self.assertRaises(PolicyValidationError):
            validate_remediation_policy(
                unretrieved_proposal, context=ctx, investigation=inv, retrieved_citations=citations
            )

    def test_admin_down_distinguished_from_physical_damage(self):
        offline = OpenRouterProvider(api_key="", model="openrouter/free")
        admin_ctx = _synthetic_link_down_context("R1-R2", admin_down=True)
        admin_pipe = run_resolve_pipeline(context=admin_ctx, provider=offline)
        self.assertEqual(admin_pipe["proposal"].status, "proposed")

        phys_ctx = _synthetic_link_down_context("R1-R2", admin_down=False)
        phys_pipe = run_resolve_pipeline(context=phys_ctx, provider=offline)
        self.assertEqual(phys_pipe["proposal"].status, "escalated_physical_inspection")


class ResolvePhase5ImpactAndWhatIfTests(unittest.TestCase):
    def test_healthy_topology_and_missing_telemetry_remains_unknown(self):
        ctx = load_demo_scenario_context("healthy")
        impact = analyze_service_impact(ctx)
        self.assertEqual(impact["connected_components"], [["R1", "R2", "R3", "R4", "R5"]])
        self.assertEqual(impact["isolated_routers"], [])
        self.assertEqual(impact["redundancy_score"], 1.0)
        # healthy.json has no measurements -> observed_reachability must be "unknown", not "verified_reachable"
        for svc in impact["service_impacts"]:
            self.assertEqual(svc.observed_reachability, "unknown")
            self.assertEqual(svc.state, "potentially_available")

    def test_scenario_a_redundant_link_failure_r2_r4(self):
        ctx = _synthetic_link_down_context("R2-R4")
        impact = analyze_service_impact(ctx)
        self.assertEqual(impact["connected_components"], [["R1", "R2", "R3", "R4", "R5"]])
        self.assertEqual(impact["isolated_routers"], [])
        # R2 -> R5 still has alternate path through R2-R1-R3-R4-R5
        reg_conn = next(s for s in impact["service_impacts"] if s.service_id == "SVC-REG-CONN")
        self.assertTrue(reg_conn.physical_path_available)
        self.assertEqual(reg_conn.active_path, ["R2", "R1", "R3", "R4", "R5"])

    def test_scenario_b_isolation_risk_r4_r5_and_what_if(self):
        ctx = _synthetic_link_down_context("R4-R5")
        offline = OpenRouterProvider(api_key="", model="openrouter/free")
        res = run_resolve_pipeline(context=ctx, provider=offline)
        what_if = res["what_if_assessment"]
        comp = what_if.comparison

        self.assertEqual(comp.current_connected_components, [["R1", "R2", "R3", "R4"], ["R5"]])
        self.assertEqual(comp.current_isolated_routers, ["R5"])
        self.assertEqual(comp.predicted_connected_components, [["R1", "R2", "R3", "R4", "R5"]])
        self.assertEqual(comp.predicted_isolated_routers, [])
        self.assertTrue(what_if.intervention_simulated)
        # Interface restoration must NOT automatically imply BGP recovery
        pred_ent = next(s for s in comp.predicted_service_impacts if s.service_id == "SVC-ENT-APP")
        self.assertTrue(pred_ent.physical_path_available)
        self.assertFalse(pred_ent.bgp_control_plane_healthy)
        self.assertEqual(pred_ent.state, "degraded")

    def test_scenario_c_bgp_failure_and_what_if(self):
        ctx = load_demo_scenario_context("bgp_failure")
        offline = OpenRouterProvider(api_key="", model="openrouter/free")
        res = run_resolve_pipeline(context=ctx, provider=offline)
        what_if = res["what_if_assessment"]
        comp = what_if.comparison

        self.assertEqual(comp.current_connected_components, [["R1", "R2", "R3", "R4", "R5"]])
        self.assertIn("R2-R4", comp.current_affected_links)
        self.assertNotIn("R2-R4", comp.predicted_affected_links)
        # BGP correction does NOT fabricate verified end-to-end reachability without fresh probes
        for svc in comp.predicted_service_impacts:
            self.assertNotEqual(svc.observed_reachability, "verified_reachable")

    def test_scenario_d_multiple_simultaneous_faults(self):
        ctx = load_demo_scenario_context("multiple_faults")
        offline = OpenRouterProvider(api_key="", model="openrouter/free")
        res = run_resolve_pipeline(context=ctx, provider=offline)
        impact = res["service_impact"]
        self.assertGreaterEqual(len(impact["affected_links"]), 2)
        self.assertTrue(res["what_if_assessment"].intervention_simulated)

    def test_invalid_service_endpoints_rejected(self):
        ctx = load_demo_scenario_context("healthy")
        bad_svc = [
            NetworkService(
                service_id="SVC-BAD",
                name="Invalid",
                source_router="R1",
                destination_router="R99",
            )
        ]
        with self.assertRaises(ValueError):
            validate_services(bad_svc, ctx.valid_router_ids())

    def test_unsupported_proposal_and_immutability_and_determinism(self):
        ctx = load_demo_scenario_context("healthy")
        snapshot_before = copy.deepcopy(ctx.model_dump())
        what_if = run_what_if_assessment(ctx, None)
        self.assertFalse(what_if.intervention_simulated)
        self.assertEqual(ctx.model_dump(), snapshot_before)

        bgp_ctx = load_demo_scenario_context("bgp_failure")
        bgp_before = copy.deepcopy(bgp_ctx.model_dump())
        offline = OpenRouterProvider(api_key="", model="openrouter/free")
        run1 = run_resolve_pipeline(context=bgp_ctx, provider=offline)
        run2 = run_resolve_pipeline(context=bgp_ctx, provider=offline)
        self.assertEqual(bgp_ctx.model_dump(), bgp_before)
        self.assertEqual(run1["what_if_assessment"].model_dump(), run2["what_if_assessment"].model_dump())
        self.assertEqual(len(default_lab_services()), 3)


if __name__ == "__main__":
    unittest.main()
