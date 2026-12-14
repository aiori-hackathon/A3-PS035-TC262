"""Reproducible evaluation runner for NETSCOPE Resolve (Approaches A, B, and C)."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from app.resolve.adapter import load_demo_scenario_context
from app.resolve.llm_client import (
    LLMProvider,
    OpenRouterProvider,
    ProviderError,
    RequestBudget,
    _build_untrusted_payload,
    deterministic_investigation_fallback,
)
from app.resolve.remediation import PolicyValidationError, validate_remediation_policy
from app.resolve.runbook_rag import get_knowledge_base
from app.resolve.schemas import InvestigationContext, InvestigationResult
from app.resolve.service_impact import run_resolve_pipeline

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "frontend" / "public" / "demo" / "resolve_benchmark_results.json"

# Held separate from KB, incident memory, and LLM prompts.
BENCHMARK_CASES = [
    {
        "case_id": "demo_healthy",
        "source_category": "precomputed_demo_scenario",
        "scenario_id": "healthy",
        "expected_links": [],
        "expect_abstain": True,
    },
    {
        "case_id": "demo_link_failure",
        "source_category": "precomputed_demo_scenario",
        "scenario_id": "link_failure",
        "expected_links": ["R2-R4"],
        "expect_abstain": False,
    },
    {
        "case_id": "demo_bgp_failure",
        "source_category": "precomputed_demo_scenario",
        "scenario_id": "bgp_failure",
        "expected_links": ["R2-R4"],
        "expect_abstain": False,
    },
    {
        "case_id": "demo_multiple_faults",
        "source_category": "precomputed_demo_scenario",
        "scenario_id": "multiple_faults",
        "expected_links": ["R2-R4", "R4-R5"],
        "expect_abstain": False,
    },
    {
        "case_id": "synthetic_incomplete_evidence",
        "source_category": "synthetic_test_scenario",
        "scenario_id": "healthy",
        "expected_links": [],
        "expect_abstain": True,
        "override_findings": [{"router": "R1", "type": "UNKNOWN_SIGNAL", "message": "Unmapped signal"}],
        "override_causes": [{"id": "RC-UNSUP", "candidate_link": "R1-R2", "evidence_ids": ["EV-MISSING"]}],
    },
]


def _load_case_context(case: dict[str, Any]) -> InvestigationContext:
    ctx = load_demo_scenario_context(case["scenario_id"])
    if case.get("override_findings") is not None or case.get("override_causes") is not None:
        ctx = ctx.model_copy(
            update={
                "findings": case.get("override_findings", ctx.findings),
                "candidate_root_causes": case.get("override_causes", ctx.candidate_root_causes),
            }
        )
    return ctx


def _strip_baseline_for_direct_llm(ctx: InvestigationContext) -> InvestigationContext:
    """Remove deterministic candidate_root_causes so Direct LLM reasons from raw observations only."""
    return ctx.model_copy(
        update={
            "candidate_root_causes": [],
            "impact_analysis": {},
            "diagnosis_status": "not_run",
        }
    )


def _check_evidence_ids_and_relevance(
    ctx: InvestigationContext,
    cited_ids: list[str],
    expected_links: list[str],
) -> tuple[bool, bool | None]:
    valid_ids = set(ctx.evidence_ids)
    all_valid = all(eid in valid_ids for eid in cited_ids)
    if not expected_links:
        return all_valid, None
    ev_by_id = {ev.evidence_id: ev for ev in ctx.evidence}
    relevant = any(
        ev_by_id.get(eid) and ev_by_id[eid].link in expected_links
        for eid in cited_ids
    )
    return all_valid, relevant


def _check_runbook_citations(citations: list[Any]) -> bool:
    if not citations:
        return False
    kb = get_knowledge_base()
    for cit in citations:
        entry = kb.get_entry(cit.chunk_id)
        if entry is None or cit.excerpt != str(entry["content"])[:1500]:
            return False
    return True


def evaluate_direct_llm_case(
    ctx: InvestigationContext,
    *,
    provider: LLMProvider,
    budget: RequestBudget,
) -> tuple[InvestigationResult, dict[str, Any]]:
    """Direct LLM evaluation using raw sanitized observations without baseline hypotheses."""
    direct_ctx = _strip_baseline_for_direct_llm(ctx)
    t0 = time.monotonic()
    try:
        result, telemetry = provider.generate_structured(
            schema_name="InvestigationResult",
            schema_cls=InvestigationResult,
            system_prompt=(
                "Analyze the raw network observations and produce an InvestigationResult JSON. "
                "If evidence is healthy or insufficient, set abstained=true, insufficient_evidence=true, "
                "and primary_hypothesis_link=null. Cite ONLY valid_evidence_ids and valid_link_ids."
            ),
            user_prompt=_build_untrusted_payload(direct_ctx),
            valid_evidence_ids=set(direct_ctx.evidence_ids),
            valid_link_ids=direct_ctx.valid_link_ids(),
            valid_router_ids=direct_ctx.valid_router_ids(),
            budget=budget,
        )
        return result, {
            "llm_attempts": telemetry.attempts,
            "successful_llm_calls": 1,
            "tokens": telemetry.total_tokens or 0,
            "fallback_used": False,
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }
    except ProviderError as exc:
        fallback_res, _ = deterministic_investigation_fallback(direct_ctx, reason=str(exc))
        return fallback_res, {
            "llm_attempts": 1,
            "successful_llm_calls": 0,
            "tokens": 0,
            "fallback_used": True,
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }


def _score_predictions(records: list[dict[str, Any]], *, supports_remediation: bool) -> dict[str, Any]:
    fault_cases = [r for r in records if not r["expect_abstain"]]
    abstain_cases = [r for r in records if r["expect_abstain"]]

    top1_hits = sum(
        1 for r in fault_cases if r["predicted_links"] and r["predicted_links"][0] in r["expected_links"]
    )
    top3_hits = sum(
        1 for r in fault_cases if any(l in r["expected_links"] for l in r["predicted_links"][:3])
    )
    multi_cases = [r for r in fault_cases if len(r["expected_links"]) > 1]
    multi_expected = sum(len(r["expected_links"]) for r in multi_cases)
    multi_detected = sum(
        len(set(r["expected_links"]) & set(r["predicted_links"])) for r in multi_cases
    )

    abstain_correct = sum(1 for r in abstain_cases if r["abstained"])
    false_conclusions = sum(1 for r in abstain_cases if not r["abstained"])
    valid_citations = sum(1 for r in records if r["evidence_ids_valid"])
    relevant_cases = [r for r in fault_cases if r["evidence_relevant"] is not None]
    relevant_hits = sum(1 for r in relevant_cases if r["evidence_relevant"])

    if supports_remediation:
        valid_proposals = sum(1 for r in fault_cases if r["proposal_valid"])
        proposal_validity_rate = round(valid_proposals / len(fault_cases), 4) if fault_cases else None
        runbook_valid_hits = sum(1 for r in fault_cases if r["runbook_citations_valid"])
        runbook_validity_rate = round(runbook_valid_hits / len(fault_cases), 4) if fault_cases else None
        policy_rejected = sum(r.get("policy_rejected_count", 0) for r in records)
    else:
        proposal_validity_rate = None
        runbook_validity_rate = None
        policy_rejected = None

    fallback_count = sum(1 for r in records if r.get("fallback_used"))
    inv_fallback_count = sum(1 for r in records if r.get("investigation_fallback_used", r.get("fallback_used")))
    rem_fallback_count = sum(1 for r in records if r.get("remediation_fallback_used")) if supports_remediation else None
    total_attempts = sum(r.get("llm_attempts", 0) for r in records)
    successful_calls = sum(r.get("successful_llm_calls", 0) for r in records)
    failed_calls = sum(r.get("failed_llm_calls", max(0, r.get("llm_attempts", 0) - r.get("successful_llm_calls", 0))) for r in records)
    total_tokens = sum(r.get("tokens", 0) for r in records)
    avg_latency = round(sum(r.get("latency_ms", 0.0) for r in records) / max(1, len(records)), 2)

    llm_gen_proposals = sum(1 for r in fault_cases if r.get("proposal_generation_mode") == "llm_openrouter") if supports_remediation else None
    llm_gen_citations = sum(1 for r in fault_cases if r.get("citations_source") == "llm_generated") if supports_remediation else None
    det_att_citations = sum(1 for r in fault_cases if r.get("citations_source") == "deterministically_attached") if supports_remediation else None

    return {
        "status": "evaluated",
        "dataset_size": len(records),
        "fault_cases": len(fault_cases),
        "abstention_cases": len(abstain_cases),
        "top1_accuracy": round(top1_hits / len(fault_cases), 4) if fault_cases else None,
        "top1_denominator": len(fault_cases),
        "top3_accuracy": round(top3_hits / len(fault_cases), 4) if fault_cases else None,
        "top3_denominator": len(fault_cases),
        "multi_fault_coverage": round(multi_detected / multi_expected, 4) if multi_expected else None,
        "multi_fault_denominator": multi_expected,
        "abstention_accuracy": round(abstain_correct / len(abstain_cases), 4) if abstain_cases else None,
        "unsupported_conclusion_rate": round(false_conclusions / len(abstain_cases), 4) if abstain_cases else None,
        "abstention_denominator": len(abstain_cases),
        "evidence_citation_validity_rate": round(valid_citations / len(records), 4) if records else None,
        "evidence_relevance_rate": round(relevant_hits / len(relevant_cases), 4) if relevant_cases else None,
        "valid_runbook_citation_rate": runbook_validity_rate,
        "remediation_proposal_validity_rate": proposal_validity_rate,
        "policy_rejected_count": policy_rejected,
        "fallback_frequency": round(fallback_count / len(records), 4) if records else None,
        "investigation_fallback_count": inv_fallback_count,
        "remediation_fallback_count": rem_fallback_count,
        "llm_generated_proposal_count": llm_gen_proposals,
        "llm_generated_citation_count": llm_gen_citations,
        "deterministically_attached_citation_count": det_att_citations,
        "avg_latency_ms": avg_latency,
        "llm_attempts": total_attempts,
        "successful_llm_calls": successful_calls,
        "failed_llm_calls": failed_calls,
        "total_tokens": total_tokens,
        "per_case_results": [
            {
                "case_id": r["case_id"],
                "expected_links": r["expected_links"],
                "predicted_links": r["predicted_links"],
                "abstained": r["abstained"],
                "evidence_ids_valid": r["evidence_ids_valid"],
                "evidence_relevant": r["evidence_relevant"],
                "proposal_generation_mode": r.get("proposal_generation_mode"),
                "citations_source": r.get("citations_source"),
                "investigation_fallback_used": r.get("investigation_fallback_used", r.get("fallback_used")),
                "remediation_fallback_used": r.get("remediation_fallback_used"),
                "llm_attempts": r.get("llm_attempts", 0),
                "successful_llm_calls": r.get("successful_llm_calls", 0),
                "failed_llm_calls": r.get("failed_llm_calls", 0),
                "tokens": r.get("tokens", 0),
                "latency_ms": r.get("latency_ms", 0.0),
            }
            for r in records
        ],
    }


def run_evaluation(
    *,
    max_cases: int = 10,
    max_llm_calls: int = 6,
    run_llm: bool = False,
    llm_provider: LLMProvider | None = None,
) -> dict[str, Any]:
    cases = BENCHMARK_CASES[: max(1, max_cases)]
    has_key = bool(os.environ.get("OPENROUTER_API_KEY", "").strip())
    model_id = os.environ.get("OPENROUTER_MODEL", "openrouter/free")

    # Approach A: Existing Deterministic Diagnosis Baseline
    a_records = []
    for case in cases:
        t0 = time.monotonic()
        ctx = _load_case_context(case)
        valid_eids = set(ctx.evidence_ids)
        supported = [
            c for c in ctx.candidate_root_causes
            if any(eid in valid_eids for eid in (c.get("evidence_ids") or []))
            or any(f.get("link") == c.get("candidate_link") for f in ctx.findings)
        ]
        predicted = [str(c.get("candidate_link")) for c in supported if c.get("candidate_link")]
        cited = [eid for c in supported for eid in (c.get("evidence_ids") or []) if eid in valid_eids]
        ev_valid, ev_rel = _check_evidence_ids_and_relevance(ctx, cited, case["expected_links"])
        a_records.append({
            "case_id": case["case_id"],
            "expected_links": case["expected_links"],
            "expect_abstain": case["expect_abstain"],
            "predicted_links": predicted,
            "abstained": len(predicted) == 0,
            "evidence_ids_valid": ev_valid,
            "evidence_relevant": ev_rel,
            "fallback_used": False,
            "llm_attempts": 0,
            "successful_llm_calls": 0,
            "tokens": 0,
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
        })

    # Approach C (Deterministic Fallback Mode): Full Resolve Pipeline without live OpenRouter
    c_det_records = []
    offline_provider = OpenRouterProvider(api_key="", model="openrouter/free")
    for case in cases:
        t0 = time.monotonic()
        ctx = _load_case_context(case)
        res = run_resolve_pipeline(context=ctx, provider=offline_provider)
        inv: InvestigationResult = res["investigation"]
        prop = res.get("proposal")
        predicted = [h.candidate_link for h in inv.hypotheses]
        ev_valid, ev_rel = _check_evidence_ids_and_relevance(ctx, inv.cited_evidence_ids, case["expected_links"])
        prop_valid = False
        rb_valid = False
        rejected = 0
        if prop is not None:
            rb_valid = _check_runbook_citations(prop.runbook_citations)
            try:
                validate_remediation_policy(
                    prop,
                    context=ctx,
                    investigation=inv,
                    retrieved_citations=prop.runbook_citations,
                )
                prop_valid = True
            except PolicyValidationError:
                rejected = 1
        c_det_records.append({
            "case_id": case["case_id"],
            "expected_links": case["expected_links"],
            "expect_abstain": case["expect_abstain"],
            "predicted_links": predicted,
            "abstained": inv.abstained,
            "evidence_ids_valid": ev_valid,
            "evidence_relevant": ev_rel,
            "runbook_citations_valid": rb_valid,
            "proposal_valid": prop_valid,
            "policy_rejected_count": rejected,
            "fallback_used": not inv.abstained,
            "llm_attempts": 0,
            "successful_llm_calls": 0,
            "tokens": 0,
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
        })

    # Approach B (Direct LLM) and Approach C (Live OpenRouter), each with an independent bounded budget
    if (run_llm and has_key) or llm_provider is not None:
        budget_b = RequestBudget(max_calls=max_llm_calls, max_total_tokens=25000)
        budget_c = RequestBudget(max_calls=max_llm_calls, max_total_tokens=25000)
        active_provider = llm_provider or OpenRouterProvider(model=model_id)
        b_records = []
        c_live_records = []
        for case in cases:
            ctx = _load_case_context(case)
            inv_b, meta_b = evaluate_direct_llm_case(ctx, provider=active_provider, budget=budget_b)
            ev_valid_b, ev_rel_b = _check_evidence_ids_and_relevance(ctx, inv_b.cited_evidence_ids, case["expected_links"])
            b_records.append({
                "case_id": case["case_id"],
                "expected_links": case["expected_links"],
                "expect_abstain": case["expect_abstain"],
                "predicted_links": [h.candidate_link for h in inv_b.hypotheses] or ([inv_b.primary_hypothesis_link] if inv_b.primary_hypothesis_link else []),
                "abstained": inv_b.abstained,
                "evidence_ids_valid": ev_valid_b,
                "evidence_relevant": ev_rel_b,
                "investigation_fallback_used": meta_b.get("fallback_used", False),
                "remediation_fallback_used": False,
                "failed_llm_calls": max(0, meta_b.get("llm_attempts", 0) - meta_b.get("successful_llm_calls", 0)),
                **meta_b,
            })

            t1 = time.monotonic()
            res_c = run_resolve_pipeline(context=ctx, provider=active_provider, budget=budget_c)
            inv_c: InvestigationResult = res_c["investigation"]
            prop_c = res_c.get("proposal")
            tel_inv = res_c["provider_telemetry"]["investigation"]
            tel_rem = res_c["provider_telemetry"]["remediation"]
            inv_is_det = getattr(tel_inv, "provider", "") == "deterministic_fallback"
            rem_is_det = not tel_rem or getattr(tel_rem, "provider", "") == "deterministic_fallback"
            inv_fb = bool(getattr(tel_inv, "fallback_used", False))
            rem_fb = bool(tel_rem and getattr(tel_rem, "fallback_used", False))
            inv_attempts = 0 if (inv_is_det and not inv_fb) else 1
            rem_attempts = 0 if (not tel_rem or (rem_is_det and not rem_fb)) else 1
            inv_succ = 1 if (not inv_fb and not inv_is_det) else 0
            rem_succ = 1 if (tel_rem and not rem_fb and not rem_is_det) else 0
            attempts_c = inv_attempts + rem_attempts
            succ_c = inv_succ + rem_succ
            failed_c = attempts_c - succ_c
            tokens_c = ((getattr(tel_inv, "total_tokens", 0) or 0) + (getattr(tel_rem, "total_tokens", 0) or 0))
            ev_valid_c, ev_rel_c = _check_evidence_ids_and_relevance(ctx, inv_c.cited_evidence_ids, case["expected_links"])
            prop_valid_c = bool(prop_c is not None)
            rb_valid_c = bool(prop_c and _check_runbook_citations(prop_c.runbook_citations))
            c_live_records.append({
                "case_id": case["case_id"],
                "expected_links": case["expected_links"],
                "expect_abstain": case["expect_abstain"],
                "predicted_links": [h.candidate_link for h in inv_c.hypotheses],
                "abstained": inv_c.abstained,
                "evidence_ids_valid": ev_valid_c,
                "evidence_relevant": ev_rel_c,
                "runbook_citations_valid": rb_valid_c,
                "proposal_valid": prop_valid_c,
                "policy_rejected_count": 0,
                "proposal_generation_mode": prop_c.generation_mode if prop_c else None,
                "citations_source": prop_c.citations_source if prop_c else None,
                "fallback_used": inv_fb or rem_fb,
                "investigation_fallback_used": inv_fb,
                "remediation_fallback_used": rem_fb,
                "llm_attempts": attempts_c,
                "successful_llm_calls": succ_c,
                "failed_llm_calls": failed_c,
                "tokens": tokens_c,
                "latency_ms": round((time.monotonic() - t1) * 1000.0, 2),
            })

        approach_b = {
            "label": "Direct LLM Diagnosis (No Baseline)",
            "model": model_id if llm_provider is None else "mock_provider",
            **_score_predictions(b_records, supports_remediation=False),
        }
        approach_c_live = {
            "label": "NETSCOPE Hybrid (Live OpenRouter)" if llm_provider is None else "NETSCOPE Hybrid (Mock Provider)",
            "model": model_id if llm_provider is None else "mock_provider",
            **_score_predictions(c_live_records, supports_remediation=True),
        }
    else:
        reason = "Not evaluated (OPENROUTER_API_KEY not configured on evaluation host)."
        approach_b = {"label": "Direct LLM Diagnosis (No Baseline)", "status": "not_evaluated", "reason": reason, "model": model_id}
        approach_c_live = {"label": "NETSCOPE Hybrid (Live OpenRouter)", "status": "not_evaluated", "reason": reason, "model": model_id}

    return {
        "schema_version": 2,
        "dataset_breakdown": {
            "precomputed_demo_scenarios": sum(1 for c in cases if c["source_category"] == "precomputed_demo_scenario"),
            "synthetic_test_scenarios": sum(1 for c in cases if c["source_category"] == "synthetic_test_scenario"),
            "held_out_live_observations": 0,
        },
        "dataset_provenance": "4 precomputed demo scenarios + 1 synthetic incomplete-evidence case; 0 held-out live lab observations.",
        "limitations": (
            "5 demonstration/synthetic cases verify functional correctness and policy compliance only; "
            "they do not establish general diagnostic accuracy. Real OpenRouter inference requires OPENROUTER_API_KEY."
        ),
        "cases": [
            {
                "case_id": c["case_id"],
                "source_category": c["source_category"],
                "expected_links": c["expected_links"],
                "expect_abstain": c["expect_abstain"],
            }
            for c in cases
        ],
        "approaches": {
            "deterministic_baseline": {
                "label": "Deterministic Diagnosis Baseline",
                "model": "rule_engine_v1",
                **_score_predictions(a_records, supports_remediation=False),
            },
            "direct_llm": approach_b,
            "hybrid_deterministic_fallback": {
                "label": "NETSCOPE Hybrid (Deterministic Fallback + RAG + Policy)",
                "model": "deterministic_fallback",
                **_score_predictions(c_det_records, supports_remediation=True),
            },
            "hybrid_live_llm": approach_c_live,
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-cases", type=int, default=10)
    parser.add_argument("--max-llm-calls", type=int, default=6)
    parser.add_argument("--run-llm", action="store_true")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    report = run_evaluation(
        max_cases=args.max_cases,
        max_llm_calls=args.max_llm_calls,
        run_llm=args.run_llm,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Wrote Resolve benchmark report to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
