"""Bounded LangGraph StateGraph for advisory network fault investigation."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.resolve.adapter import normalize_snapshot_to_context
from app.resolve.llm_client import (
    LLMProvider,
    OpenRouterProvider,
    ProviderError,
    RequestBudget,
    _build_untrusted_payload,
    deterministic_investigation_fallback,
)
from app.resolve.schemas import InvestigationContext, InvestigationResult, ProviderTelemetry


class InvestigationGraphState(TypedDict, total=False):
    """State passed across bounded LangGraph investigation nodes."""

    raw_payload: dict[str, Any]
    source_hint: str | None
    context: InvestigationContext
    deterministic_baseline: dict[str, Any]
    competing_hypotheses: list[dict[str, Any]]
    contradictions: list[str]
    evidence_gaps: list[str]
    sufficient_evidence: bool
    sufficiency_reason: str
    available_observations: list[str]
    investigation_result: InvestigationResult
    provider_telemetry: ProviderTelemetry
    trace: list[str]
    iterations: int
    max_iterations: int


def _normalize_context_node(state: InvestigationGraphState) -> InvestigationGraphState:
    context = state.get("context")
    if context is None:
        raw_payload = state.get("raw_payload")
        if raw_payload is None:
            raise ValueError("Either 'context' or 'raw_payload' must be provided.")
        context = normalize_snapshot_to_context(raw_payload, source_hint=state.get("source_hint"))

    baseline = {
        "diagnosis_status": context.diagnosis_status,
        "finding_count": len(context.findings),
        "candidate_root_causes": list(context.candidate_root_causes),
        "impact_analysis": dict(context.impact_analysis),
    }
    return {
        "context": context,
        "deterministic_baseline": baseline,
        "trace": [*state.get("trace", []), "normalize_context"],
        "iterations": state.get("iterations", 0) + 1,
    }


def _inspect_existing_diagnosis_node(state: InvestigationGraphState) -> InvestigationGraphState:
    context = state["context"]
    gaps: list[str] = []
    routers_total = context.coverage.get("routers_total")
    routers_collected = context.coverage.get("routers_collected")
    if isinstance(routers_total, int) and isinstance(routers_collected, int) and routers_collected < routers_total:
        gaps.append(f"Incomplete router collection: {routers_collected}/{routers_total} routers.")
    if not context.evidence and not context.findings:
        gaps.append("No findings or supporting evidence recorded in snapshot.")

    return {
        "evidence_gaps": gaps,
        "trace": [*state.get("trace", []), "inspect_existing_diagnosis"],
        "iterations": state.get("iterations", 0) + 1,
    }


def _evaluate_competing_hypotheses_node(state: InvestigationGraphState) -> InvestigationGraphState:
    context = state["context"]
    valid_links = context.valid_link_ids()
    competing: list[dict[str, Any]] = []
    for cause in context.candidate_root_causes:
        link = str(cause.get("candidate_link") or cause.get("suspected_link") or "").strip()
        if not link or (valid_links and link not in valid_links):
            continue
        competing.append({
            "link": link,
            "confidence_label": str(cause.get("confidence_label") or "low").lower(),
            "score": cause.get("score"),
            "type": cause.get("type") or cause.get("fault_type") or "EVIDENCE_RANKED_HYPOTHESIS",
            "evidence_ids": list(cause.get("evidence_ids") or []),
        })

    return {
        "competing_hypotheses": competing,
        "trace": [*state.get("trace", []), "evaluate_competing_hypotheses"],
        "iterations": state.get("iterations", 0) + 1,
    }


def _inspect_evidence_and_contradictions_node(state: InvestigationGraphState) -> InvestigationGraphState:
    context = state["context"]
    contradictions: list[str] = []

    for link in context.topology_links:
        lid = str(link.get("id") or "")
        physical_ok = link.get("physical_status") in {"up", "probe_reachable", "observed_healthy"} or link.get("status") == "observed_healthy"
        bgp_fault = link.get("bgp_status") == "down" or any(
            f.get("link") == lid and "bgp" in str(f.get("type", "")).lower()
            for f in context.findings
        )
        if physical_ok and bgp_fault:
            contradictions.append(
                f"{lid}: Physical path appears reachable while BGP/control-plane session fails."
            )

    for measurement in context.measurements:
        obs = [p for p in (measurement.get("observations") or []) if p.get("available")]
        if len(obs) >= 2:
            losses = [p.get("packet_loss_percent") for p in obs if p.get("packet_loss_percent") is not None]
            if any(loss == 0 for loss in losses) and any(loss > 0 for loss in losses):
                contradictions.append(
                    f"{measurement.get('link')}: Directional probe asymmetry detected."
                )

    return {
        "contradictions": contradictions,
        "trace": [*state.get("trace", []), "inspect_evidence_and_contradictions"],
        "iterations": state.get("iterations", 0) + 1,
    }


def _check_evidence_sufficiency_node(state: InvestigationGraphState) -> InvestigationGraphState:
    context = state["context"]
    competing = state.get("competing_hypotheses", [])
    valid_evidence_ids = set(context.evidence_ids)
    valid_links = context.valid_link_ids()

    # Verify that at least one candidate hypothesis is backed by genuine observations
    # (resolved evidence IDs, link-matched findings, or link-matched measurements).
    supported_candidates = []
    for cand in competing:
        link = cand.get("link")
        if not link or (valid_links and link not in valid_links):
            continue
        cited_ok = any(eid in valid_evidence_ids for eid in cand.get("evidence_ids", []))
        finding_ok = any(f.get("link") == link for f in context.findings)
        evidence_ok = any(ev.link == link for ev in context.evidence)
        measurement_ok = any(
            m.get("link") == link and any(p.get("available") for p in (m.get("observations") or []))
            for m in context.measurements
        )
        if cited_ok or finding_ok or evidence_ok or measurement_ok:
            supported_candidates.append(cand)

    if not context.findings and not supported_candidates:
        sufficient = False
        reason = "No fault findings or supported hypotheses in snapshot; abstaining."
    elif not supported_candidates:
        sufficient = False
        reason = (
            "Candidate hypotheses lack resolving observations, findings, or measurements "
            "in the current snapshot; abstaining."
        )
    else:
        sufficient = True
        reason = (
            f"Sufficient evidence: {len(context.findings)} findings and "
            f"{len(supported_candidates)} observation-backed candidate link(s)."
        )

    return {
        "competing_hypotheses": supported_candidates,
        "sufficient_evidence": sufficient,
        "sufficiency_reason": reason,
        "trace": [*state.get("trace", []), "check_evidence_sufficiency"],
        "iterations": state.get("iterations", 0) + 1,
    }


def _request_available_observations_node(state: InvestigationGraphState) -> InvestigationGraphState:
    """Query only existing read-only observations in the snapshot; never fabricate probes."""
    context = state["context"]
    observations: list[str] = []

    for measurement in context.measurements:
        link = measurement.get("link")
        for probe in measurement.get("observations") or []:
            if probe.get("available"):
                observations.append(
                    f"probe {link} {probe.get('router')}->{probe.get('target')}: "
                    f"loss={probe.get('packet_loss_percent')}% rtt={probe.get('rtt_avg_ms')}ms"
                )
            else:
                observations.append(
                    f"probe {link} {probe.get('router')}->{probe.get('target')}: unavailable"
                )

    for event in context.syslog_events[:20]:
        observations.append(
            f"syslog {event.get('router')} {event.get('event_type')}: {event.get('message', '')[:120]}"
        )

    return {
        "available_observations": observations,
        "trace": [*state.get("trace", []), "request_available_observations"],
        "iterations": state.get("iterations", 0) + 1,
    }


def _make_validate_conclusions_node(provider: LLMProvider | None, budget: RequestBudget):
    def _validate_conclusions_node(state: InvestigationGraphState) -> InvestigationGraphState:
        context = state["context"]
        sufficient = state.get("sufficient_evidence", False)
        contradictions = state.get("contradictions", [])
        gaps = state.get("evidence_gaps", [])

        if not sufficient:
            result = InvestigationResult(
                summary=state.get("sufficiency_reason", "Insufficient evidence; abstaining."),
                primary_hypothesis_link=None,
                hypotheses=[],
                cited_evidence_ids=[],
                contradictions=contradictions,
                uncertainty_notes=gaps or [state.get("sufficiency_reason", "No fault conclusion supported.")],
                abstained=True,
                insufficient_evidence=True,
                generation_mode="deterministic_fallback",
                limitations="Abstained due to healthy or insufficient evidence; no fault target invented.",
            )
            telemetry = ProviderTelemetry(
                provider="deterministic_fallback",
                model_requested="deterministic",
                model_used="deterministic_abstention",
                latency_ms=0.0,
                fallback_used=False,
                fallback_reason=state.get("sufficiency_reason"),
                attempts=1,
            )
            return {
                "investigation_result": result,
                "provider_telemetry": telemetry,
                "trace": [*state.get("trace", []), "validate_conclusions"],
                "iterations": state.get("iterations", 0) + 1,
            }

        valid_ids = set(context.evidence_ids)
        valid_links = context.valid_link_ids()
        valid_routers = context.valid_router_ids()
        extra = {
            "competing_hypotheses": state.get("competing_hypotheses", []),
            "detected_contradictions": contradictions,
            "available_observations": state.get("available_observations", []),
        }
        try:
            active_provider = provider or OpenRouterProvider()
            result, telemetry = active_provider.generate_structured(
                schema_name="InvestigationResult",
                schema_cls=InvestigationResult,
                system_prompt=(
                    "Evaluate the observations, competing_hypotheses, and detected_contradictions. "
                    "If a fault is supported by the observations, populate primary_hypothesis_link, "
                    "non-empty hypotheses (one DiagnosticHypothesis per supported faulty link), and non-empty cited_evidence_ids. "
                    "Abstain only if telemetry is healthy or evidence is genuinely missing. "
                    "Cite ONLY verbatim IDs from valid_evidence_ids and valid_link_ids."
                ),
                user_prompt=_build_untrusted_payload(context, extra=extra),
                valid_evidence_ids=valid_ids,
                valid_link_ids=valid_links,
                valid_router_ids=valid_routers,
                budget=budget,
            )
            merged_contradictions = list(dict.fromkeys([*contradictions, *result.contradictions]))
            result = result.model_copy(update={"contradictions": merged_contradictions})
        except ProviderError as exc:
            result, telemetry = deterministic_investigation_fallback(context, reason=str(exc))
            merged_contradictions = list(dict.fromkeys([*contradictions, *result.contradictions]))
            result = result.model_copy(update={"contradictions": merged_contradictions})

        return {
            "investigation_result": result,
            "provider_telemetry": telemetry,
            "trace": [*state.get("trace", []), "validate_conclusions"],
            "iterations": state.get("iterations", 0) + 1,
        }

    return _validate_conclusions_node


def _return_or_abstain_node(state: InvestigationGraphState) -> InvestigationGraphState:
    return {
        "trace": [*state.get("trace", []), "return_or_abstain"],
        "iterations": state.get("iterations", 0) + 1,
    }


def build_investigation_graph(
    *,
    provider: LLMProvider | None = None,
    budget: RequestBudget | None = None,
):
    """Construct and compile the bounded LangGraph investigation workflow."""
    active_budget = budget or RequestBudget(max_calls=2, max_total_tokens=12000)
    builder = StateGraph(InvestigationGraphState)
    builder.add_node("normalize_context", _normalize_context_node)
    builder.add_node("inspect_existing_diagnosis", _inspect_existing_diagnosis_node)
    builder.add_node("evaluate_competing_hypotheses", _evaluate_competing_hypotheses_node)
    builder.add_node("inspect_evidence_and_contradictions", _inspect_evidence_and_contradictions_node)
    builder.add_node("check_evidence_sufficiency", _check_evidence_sufficiency_node)
    builder.add_node("request_available_observations", _request_available_observations_node)
    builder.add_node("validate_conclusions", _make_validate_conclusions_node(provider, active_budget))
    builder.add_node("return_or_abstain", _return_or_abstain_node)

    builder.add_edge(START, "normalize_context")
    builder.add_edge("normalize_context", "inspect_existing_diagnosis")
    builder.add_edge("inspect_existing_diagnosis", "evaluate_competing_hypotheses")
    builder.add_edge("evaluate_competing_hypotheses", "inspect_evidence_and_contradictions")
    builder.add_edge("inspect_evidence_and_contradictions", "check_evidence_sufficiency")
    builder.add_edge("check_evidence_sufficiency", "request_available_observations")
    builder.add_edge("request_available_observations", "validate_conclusions")
    builder.add_edge("validate_conclusions", "return_or_abstain")
    builder.add_edge("return_or_abstain", END)

    return builder.compile()


def run_investigation_graph(
    *,
    raw_payload: dict[str, Any] | None = None,
    context: InvestigationContext | None = None,
    source_hint: str | None = None,
    provider: LLMProvider | None = None,
    budget: RequestBudget | None = None,
    max_iterations: int = 16,
) -> InvestigationGraphState:
    """Execute the bounded LangGraph investigation workflow and return final state."""
    bounded_limit = max(8, min(32, int(max_iterations)))
    graph = build_investigation_graph(provider=provider, budget=budget)
    initial_state: InvestigationGraphState = {
        "trace": [],
        "iterations": 0,
        "max_iterations": bounded_limit,
    }
    if raw_payload is not None:
        initial_state["raw_payload"] = raw_payload
    if context is not None:
        initial_state["context"] = context
    if source_hint is not None:
        initial_state["source_hint"] = source_hint

    return graph.invoke(initial_state, config={"recursion_limit": bounded_limit})
