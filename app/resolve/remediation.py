"""Evidence-grounded remediation planner LangGraph workflow & deterministic policy validator."""

from __future__ import annotations

import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.resolve.llm_client import (
    LLMProvider,
    OpenRouterProvider,
    ProviderError,
    RequestBudget,
    _build_untrusted_payload,
)
from app.resolve.runbook_rag import get_knowledge_base, retrieve_runbooks
from app.resolve.schemas import (
    InvestigationContext,
    InvestigationResult,
    ProviderTelemetry,
    RemediationProposal,
    RunbookCitation,
    VerificationCriteria,
)

AUTO_EXECUTION_RE = re.compile(
    r"\b(auto[- ]?execute|automatically\s+apply|apply\s+automatically|ssh\s+and\s+configure)\b",
    re.I,
)


class PolicyValidationError(ValueError):
    """Raised when a remediation proposal violates deterministic safety or grounding policies."""


class RemediationGraphState(TypedDict, total=False):
    """State passed across bounded LangGraph remediation planning nodes."""

    context: InvestigationContext
    investigation: InvestigationResult
    sufficient: bool
    abstention_status: str
    abstention_reason: str
    retrieved_citations: list[RunbookCitation]
    proposal: RemediationProposal | None
    policy_errors: list[str]
    provider_telemetry: ProviderTelemetry
    trace: list[str]


def _is_admin_down_interface(context: InvestigationContext, investigation: InvestigationResult) -> bool:
    """Return True when observations explicitly indicate an administrative interface shutdown."""
    link = investigation.primary_hypothesis_link
    for ev in context.evidence:
        if link and ev.link and ev.link != link:
            continue
        obs = (ev.observation or "").lower()
        msg = ev.message.lower()
        if "admin" in obs or "administratively down" in msg or "admin down" in msg:
            return True
    for finding in context.findings:
        if link and finding.get("link") and finding.get("link") != link:
            continue
        state = str(finding.get("state", "")).upper()
        msg = str(finding.get("message", "")).lower()
        if "ADMIN" in state or "administratively down" in msg:
            return True
    return False


def _is_physical_fault(context: InvestigationContext, investigation: InvestigationResult) -> bool:
    """Distinguish suspected physical/L1 damage from administratively disabled interfaces."""
    if _is_admin_down_interface(context, investigation):
        return False
    link = investigation.primary_hypothesis_link
    for finding in context.findings:
        if link and finding.get("link") and finding.get("link") != link:
            continue
        ftype = str(finding.get("type", "")).lower()
        if "interface" in ftype or "physical" in ftype:
            return True
    for hyp in investigation.hypotheses:
        if "physical" in hyp.fault_category.lower() or "interface" in hyp.fault_category.lower():
            return True
    for cause in context.candidate_root_causes:
        if link and (cause.get("candidate_link") or cause.get("suspected_link")) != link:
            continue
        ctype = str(cause.get("type") or cause.get("fault_type") or "").lower()
        if "physical" in ctype or "interface" in ctype:
            return True
    return False


def _build_rag_query(context: InvestigationContext, investigation: InvestigationResult) -> str:
    parts = [investigation.summary]
    for hyp in investigation.hypotheses:
        parts.append(hyp.fault_category)
        parts.append(hyp.summary)
    for finding in context.findings[:10]:
        parts.append(str(finding.get("type", "")))
        parts.append(str(finding.get("message", "")))
    return " ".join(p for p in parts if p)


def _verification_criteria_for(
    context: InvestigationContext,
    investigation: InvestigationResult,
) -> VerificationCriteria:
    is_live = context.source_mode == "live_snapshot"
    mode = "FRESH_LIVE_TELEMETRY_REQUIRED" if is_live else "SIMULATED_FIXTURE_CHECK"
    label = (
        "Requires fresh post-intervention live telemetry snapshot after operator action."
        if is_live
        else "SIMULATED — recorded fixture verification only; no live router execution."
    )
    return VerificationCriteria(
        verification_mode=mode,
        requires_fresh_post_intervention_telemetry=True,
        baseline_timestamp=context.observation_timestamp,
        target_link=investigation.primary_hypothesis_link,
        required_checks=[
            "Confirm target link interface operational state is UP.",
            "Confirm BGP peering session reaches Established with expected prefixes.",
            "Confirm active bidirectional probes report 0% packet loss and normal RTT.",
        ],
        explicit_label=label,
    )


def validate_remediation_policy(
    proposal: RemediationProposal,
    *,
    context: InvestigationContext,
    investigation: InvestigationResult,
    retrieved_citations: list[RunbookCitation],
) -> None:
    """Deterministically validate a remediation proposal before surfacing to an engineer."""
    if proposal.execution_permitted is not False or proposal.advisory_mode != "READ_ONLY_ADVISORY":
        raise PolicyValidationError("Automatic execution is prohibited; advisory_mode must be READ_ONLY_ADVISORY.")

    if proposal.status in {"abstained_no_fault", "abstained_insufficient_evidence"}:
        return

    valid_links = context.valid_link_ids()
    valid_routers = context.valid_router_ids()
    try:
        proposal.assert_valid_topology_references(
            valid_link_ids=valid_links,
            valid_router_ids=valid_routers,
        )
    except ValueError as exc:
        raise PolicyValidationError(str(exc)) from exc

    valid_evidence = set(context.evidence_ids)
    try:
        proposal.assert_valid_evidence_ids(valid_evidence)
    except ValueError as exc:
        raise PolicyValidationError(str(exc)) from exc
    if valid_evidence and not proposal.cited_evidence_ids:
        raise PolicyValidationError("Proposal must cite at least one supporting evidence ID.")

    kb = get_knowledge_base()
    kb_chunk_ids = kb.valid_chunk_ids()
    retrieved_ids = {c.chunk_id for c in retrieved_citations}
    for citation in proposal.runbook_citations:
        if citation.chunk_id not in kb_chunk_ids or citation.chunk_id not in retrieved_ids:
            raise PolicyValidationError(f"Fabricated or unretrieved runbook citation: {citation.chunk_id!r}")
        canonical = kb.get_entry(citation.chunk_id)
        if canonical is None or (
            citation.doc_id != str(canonical["doc_id"])
            or citation.source_title != str(canonical["source_title"])
            or citation.source_url != str(canonical["source_url"])
            or citation.section != str(canonical["section"])
            or citation.category != str(canonical["category"])
            or citation.excerpt != str(canonical["content"])[:1500]
        ):
            raise PolicyValidationError(
                f"Runbook citation {citation.chunk_id!r} does not match canonical knowledge-base content."
            )

    if not proposal.pre_checks:
        raise PolicyValidationError("Proposal is missing required preconditions (pre_checks).")

    combined_text = " ".join([*proposal.recommended_steps, *proposal.read_only_verification_commands])
    if AUTO_EXECUTION_RE.search(combined_text):
        raise PolicyValidationError("Proposal text requests prohibited automatic execution.")

    physical = _is_physical_fault(context, investigation)
    if physical:
        if proposal.status != "escalated_physical_inspection":
            raise PolicyValidationError(
                "Suspected physical fault must use status='escalated_physical_inspection'."
            )
        steps_text = " ".join(proposal.recommended_steps).lower()
        if any(phrase in steps_text for phrase in ("bgp remote-as", "change remote-as")):
            raise PolicyValidationError(
                "Software BGP AS changes are inconsistent with a suspected physical fault."
            )


def deterministic_grounded_remediation(
    context: InvestigationContext,
    investigation: InvestigationResult,
    citations: list[RunbookCitation],
    *,
    reason: str = "Deterministic runbook-grounded advisory.",
) -> tuple[RemediationProposal, ProviderTelemetry]:
    """Build a clearly labelled deterministic fallback advisory grounded in evidence & RAG."""
    target_link = investigation.primary_hypothesis_link or "unknown"
    target_router = target_link.split("-")[0].upper() if "-" in target_link else "UNKNOWN"
    physical = _is_physical_fault(context, investigation)
    primary_hyp = investigation.hypotheses[0] if investigation.hypotheses else None
    fault_category = (
        primary_hyp.fault_category
        if primary_hyp
        else ("physical_connectivity" if physical else "bgp_session_failure")
    )

    if physical:
        status = "escalated_physical_inspection"
        recommended_steps = [
            f"Escalate to an authorized operator to inspect physical cabling, optics, or container bridge/veth state on {target_link}.",
            "Verify interface carrier and administrative state on both endpoints using read-only 'ip -br link' before any software change.",
            "Confirm alternate topology paths carry traffic safely prior to maintenance.",
        ]
        alternatives = [
            "If administrative shutdown is confirmed on the virtual/lab interface by an operator, restore via approved change procedure."
        ]
        expected_outcome = "Physical/L1 connectivity restored and verified via fresh post-intervention probes."
        risks = ["Software configuration changes cannot repair physical cable or bridge disconnection."]
    else:
        status = "proposed"
        recommended_steps = [
            f"Compare BGP neighbor configuration and intended ASN on both endpoints of {target_link}.",
            "Verify whether the peer is administratively shut down or mismatched before requesting an operator-approved config correction.",
        ]
        alternatives = [
            "Reroute or drain traffic via alternate topology path if maintenance window is not yet approved."
        ]
        expected_outcome = "BGP session reaches Established and prefix exchange resumes."
        risks = ["Modifying BGP neighbor configuration without peer verification can reset active sessions."]

    proposal = RemediationProposal(
        advisory_mode="READ_ONLY_ADVISORY",
        execution_permitted=False,
        status=status,  # type: ignore[arg-type]
        incident_summary=investigation.summary,
        fault_category=fault_category,
        suspected_cause=primary_hyp.summary if primary_hyp else investigation.summary,
        target_router=target_router,
        target_interface_or_peer=target_link,
        cited_evidence_ids=list(investigation.cited_evidence_ids),
        runbook_citations=list(citations),
        pre_checks=[
            "Confirm snapshot observation timestamp and telemetry coverage.",
            "Obtain authorized engineer approval before any manual device change.",
        ],
        recommended_steps=recommended_steps,
        alternative_recommendations=alternatives,
        read_only_verification_commands=[
            "ip -br link",
            "show ip bgp summary",
            "ping -c 5 <peer_ip>",
        ],
        expected_outcome=expected_outcome,
        operational_risks=risks,
        risk_assessment="Read-only advisory only; no commands executed.",
        verification_criteria=_verification_criteria_for(context, investigation),
        rollback_steps=[
            "Retain pre-change running configuration backup; revert manual change if BGP or probes degrade."
        ],
        uncertainty_and_limitations=(
            f"Deterministic fallback advisory ({reason}). Verify live router state independently."
        ),
        generation_mode="deterministic_fallback",
        citations_source="deterministic_fallback",
    )
    telemetry = ProviderTelemetry(
        provider="deterministic_fallback",
        model_requested="deterministic",
        model_used="deterministic_fallback",
        latency_ms=0.0,
        fallback_used=True,
        fallback_reason=reason,
        attempts=1,
    )
    return proposal, telemetry


def _evidence_sufficiency_gate_node(state: RemediationGraphState) -> RemediationGraphState:
    context = state["context"]
    investigation = state["investigation"]
    valid_links = context.valid_link_ids()

    if investigation.abstained or investigation.insufficient_evidence or not investigation.primary_hypothesis_link:
        is_healthy = len(context.findings) == 0 and len(context.candidate_root_causes) == 0
        return {
            "sufficient": False,
            "abstention_status": "abstained_no_fault" if is_healthy else "abstained_insufficient_evidence",
            "abstention_reason": (
                "No fault detected; no remediation required."
                if is_healthy
                else "Insufficient evidence to propose a safe remediation target."
            ),
            "trace": [*state.get("trace", []), "evidence_sufficiency_gate"],
        }

    if valid_links and investigation.primary_hypothesis_link not in valid_links:
        return {
            "sufficient": False,
            "abstention_status": "abstained_insufficient_evidence",
            "abstention_reason": "Primary hypothesis link does not exist in topology.",
            "trace": [*state.get("trace", []), "evidence_sufficiency_gate"],
        }

    return {
        "sufficient": True,
        "trace": [*state.get("trace", []), "evidence_sufficiency_gate"],
    }


def _retrieve_runbooks_node(state: RemediationGraphState) -> RemediationGraphState:
    if not state.get("sufficient"):
        return {
            "retrieved_citations": [],
            "trace": [*state.get("trace", []), "retrieve_runbooks"],
        }
    query = _build_rag_query(state["context"], state["investigation"])
    citations = retrieve_runbooks(query, top_k=3)
    return {
        "retrieved_citations": citations,
        "trace": [*state.get("trace", []), "retrieve_runbooks"],
    }


def _make_generate_advisory_node(provider: LLMProvider | None, budget: RequestBudget):
    def _generate_advisory_node(state: RemediationGraphState) -> RemediationGraphState:
        if not state.get("sufficient"):
            return {
                "proposal": None,
                "trace": [*state.get("trace", []), "generate_structured_advisory"],
            }

        context = state["context"]
        investigation = state["investigation"]
        citations = state.get("retrieved_citations", [])
        extra = {
            "investigation_summary": investigation.summary,
            "primary_hypothesis_link": investigation.primary_hypothesis_link,
            "retrieved_runbooks": [
                {
                    **c.model_dump(),
                    "excerpt": c.excerpt[:320],
                }
                for c in citations
            ],
        }
        try:
            active_provider = provider or OpenRouterProvider()
            proposal, telemetry = active_provider.generate_structured(
                schema_name="RemediationProposal",
                schema_cls=RemediationProposal,
                system_prompt=(
                    "Generate a concise read-only RemediationProposal JSON grounded in valid_evidence_ids, "
                    "valid_link_ids, valid_router_ids, and retrieved_runbooks. "
                    "Set advisory_mode='READ_ONLY_ADVISORY', execution_permitted=false, "
                    "target_router (from valid_router_ids), target_interface_or_peer (starting with the faulty link ID), "
                    "non-empty cited_evidence_ids, pre_checks, recommended_steps, rollback_steps, and risk_assessment. "
                    "Set status='escalated_physical_inspection' when physical_status is down; otherwise 'proposed'."
                ),
                user_prompt=_build_untrusted_payload(context, extra=extra),
                valid_evidence_ids=set(context.evidence_ids),
                valid_link_ids=context.valid_link_ids(),
                valid_router_ids=context.valid_router_ids(),
                budget=budget,
            )
            if proposal.runbook_citations:
                proposal = proposal.model_copy(update={"citations_source": "llm_generated"})
        except ProviderError as exc:
            proposal, telemetry = deterministic_grounded_remediation(
                context, investigation, citations, reason=str(exc)
            )

        return {
            "proposal": proposal,
            "provider_telemetry": telemetry,
            "trace": [*state.get("trace", []), "generate_structured_advisory"],
        }

    return _generate_advisory_node


def _deterministic_validation_node(state: RemediationGraphState) -> RemediationGraphState:
    proposal = state.get("proposal")
    if proposal is None or not state.get("sufficient"):
        return {
            "policy_errors": [],
            "trace": [*state.get("trace", []), "deterministic_validation"],
        }

    context = state["context"]
    investigation = state["investigation"]
    citations = state.get("retrieved_citations", [])
    if not proposal.runbook_citations and citations:
        proposal = proposal.model_copy(
            update={"runbook_citations": citations, "citations_source": "deterministically_attached"}
        )
    try:
        validate_remediation_policy(
            proposal,
            context=context,
            investigation=investigation,
            retrieved_citations=citations,
        )
        return {
            "proposal": proposal,
            "policy_errors": [],
            "trace": [*state.get("trace", []), "deterministic_validation"],
        }
    except PolicyValidationError as exc:
        fallback, telemetry = deterministic_grounded_remediation(
            context,
            investigation,
            citations,
            reason=f"LLM proposal rejected by policy validator: {exc}",
        )
        try:
            validate_remediation_policy(
                fallback,
                context=context,
                investigation=investigation,
                retrieved_citations=citations,
            )
            return {
                "proposal": fallback,
                "policy_errors": [str(exc)],
                "provider_telemetry": telemetry,
                "trace": [*state.get("trace", []), "deterministic_validation"],
            }
        except PolicyValidationError as fallback_exc:
            return {
                "sufficient": False,
                "abstention_status": "abstained_insufficient_evidence",
                "abstention_reason": f"Fallback proposal failed policy validation: {fallback_exc}",
                "proposal": None,
                "policy_errors": [str(exc), str(fallback_exc)],
                "provider_telemetry": telemetry,
                "trace": [*state.get("trace", []), "deterministic_validation"],
            }


def _return_or_abstain_node(state: RemediationGraphState) -> RemediationGraphState:
    return {
        "trace": [*state.get("trace", []), "return_proposal_or_abstain"],
    }


def build_remediation_graph(
    *,
    provider: LLMProvider | None = None,
    budget: RequestBudget | None = None,
):
    """Construct and compile the bounded LangGraph remediation planning workflow."""
    active_budget = budget or RequestBudget(max_calls=2, max_total_tokens=12000)
    builder = StateGraph(RemediationGraphState)
    builder.add_node("evidence_sufficiency_gate", _evidence_sufficiency_gate_node)
    builder.add_node("retrieve_runbooks", _retrieve_runbooks_node)
    builder.add_node("generate_structured_advisory", _make_generate_advisory_node(provider, active_budget))
    builder.add_node("deterministic_validation", _deterministic_validation_node)
    builder.add_node("return_proposal_or_abstain", _return_or_abstain_node)

    builder.add_edge(START, "evidence_sufficiency_gate")
    builder.add_edge("evidence_sufficiency_gate", "retrieve_runbooks")
    builder.add_edge("retrieve_runbooks", "generate_structured_advisory")
    builder.add_edge("generate_structured_advisory", "deterministic_validation")
    builder.add_edge("deterministic_validation", "return_proposal_or_abstain")
    builder.add_edge("return_proposal_or_abstain", END)
    return builder.compile()


def run_remediation_graph(
    *,
    context: InvestigationContext,
    investigation: InvestigationResult,
    provider: LLMProvider | None = None,
    budget: RequestBudget | None = None,
) -> RemediationGraphState:
    """Execute the bounded remediation planning workflow."""
    graph = build_remediation_graph(provider=provider, budget=budget)
    return graph.invoke(
        {
            "context": context,
            "investigation": investigation,
            "trace": [],
        },
        config={"recursion_limit": 12},
    )
