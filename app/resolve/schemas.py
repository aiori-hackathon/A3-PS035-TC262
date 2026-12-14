"""Validated Pydantic v2 data contracts for NETSCOPE Resolve."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EvidenceReference(BaseModel):
    """Canonical reference to a single telemetry or log observation."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(..., min_length=1, max_length=128)
    source: str = Field(..., min_length=1, max_length=64)
    router: Optional[str] = Field(default=None, max_length=64)
    link: Optional[str] = Field(default=None, max_length=64)
    observation: Optional[str] = Field(default=None, max_length=128)
    message: str = Field(default="", max_length=1000)
    timestamp: Optional[str] = Field(default=None, max_length=64)


class RunbookCitation(BaseModel):
    """Verified local knowledge-base citation retrieved via deterministic BM25."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str = Field(..., min_length=1, max_length=64)
    chunk_id: str = Field(..., min_length=1, max_length=64)
    source_title: str = Field(..., min_length=1, max_length=256)
    source_url: str = Field(..., min_length=1, max_length=512)
    section: str = Field(..., min_length=1, max_length=256)
    category: str = Field(..., min_length=1, max_length=64)
    applicable_conditions: str = Field(..., min_length=1, max_length=512)
    limitations: str = Field(..., min_length=1, max_length=512)
    excerpt: str = Field(..., min_length=1, max_length=1500)
    relevance_score: float = Field(..., ge=0.0)


class InvestigationContext(BaseModel):
    """Canonical input context normalized from recorded demo or live snapshots."""

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(..., min_length=1, max_length=128)
    observation_timestamp: Optional[str] = Field(default=None, max_length=64)
    source_mode: Literal["recorded_demo", "live_snapshot"]
    provenance_label: str = Field(..., min_length=1, max_length=128)
    topology_version: str = Field(default="1", min_length=1, max_length=32)
    scenario_id: str = Field(..., min_length=1, max_length=128)
    scenario_name: str = Field(..., min_length=1, max_length=256)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    routers: list[dict[str, Any]] = Field(default_factory=list)
    topology_links: list[dict[str, Any]] = Field(default_factory=list)
    measurements: list[dict[str, Any]] = Field(default_factory=list)
    syslog_events: list[dict[str, Any]] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    candidate_root_causes: list[dict[str, Any]] = Field(default_factory=list)
    impact_analysis: dict[str, Any] = Field(default_factory=dict)
    incidents: list[dict[str, Any]] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)
    diagnosis_status: str = Field(default="insufficient_evidence", max_length=64)

    @model_validator(mode="after")
    def _sync_evidence_ids(self) -> "InvestigationContext":
        derived = [item.evidence_id for item in self.evidence]
        if not self.evidence_ids and derived:
            self.evidence_ids = derived
        elif self.evidence_ids and derived:
            missing = set(derived) - set(self.evidence_ids)
            if missing:
                raise ValueError(f"evidence_ids missing entries present in evidence: {sorted(missing)}")
        return self

    def valid_router_ids(self) -> set[str]:
        """Return uppercase router IDs present in this context."""
        ids: set[str] = set()
        for router in self.routers:
            rid = router.get("id") or router.get("router")
            if isinstance(rid, str) and rid.strip():
                ids.add(rid.strip().upper())
        for link in self.topology_links:
            for side in ("a", "b"):
                node = link.get(side)
                if isinstance(node, str) and node.strip():
                    ids.add(node.strip().upper())
            lid = link.get("id")
            if isinstance(lid, str) and "-" in lid:
                for part in lid.split("-"):
                    if part.strip():
                        ids.add(part.strip().upper())
        return ids

    def valid_link_ids(self) -> set[str]:
        """Return topology link IDs present in this context."""
        return {
            str(link["id"]).strip()
            for link in self.topology_links
            if isinstance(link, dict) and isinstance(link.get("id"), str) and link["id"].strip()
        }


class DiagnosticHypothesis(BaseModel):
    """Structured hypothesis grounded in cited evidence IDs."""

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str = Field(..., min_length=1, max_length=64)
    candidate_link: str = Field(..., min_length=1, max_length=64)
    fault_category: str = Field(..., min_length=1, max_length=128)
    confidence: Literal["low", "medium", "high"]
    summary: str = Field(..., min_length=1, max_length=1500)
    cited_evidence_ids: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)


class InvestigationResult(BaseModel):
    """Structured AI or deterministic investigation summary."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1, max_length=2000)
    primary_hypothesis_link: Optional[str] = Field(default=None, max_length=64)
    hypotheses: list[DiagnosticHypothesis] = Field(default_factory=list)
    cited_evidence_ids: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)
    abstained: bool = False
    insufficient_evidence: bool = False
    generation_mode: Literal["llm_openrouter", "deterministic_fallback", "mock_provider"] = "deterministic_fallback"
    limitations: str = Field(
        default="Advisory investigation grounded in recorded observations only; verify before any operational action.",
        max_length=500,
    )

    def assert_valid_evidence_ids(self, valid_ids: set[str]) -> None:
        """Reject any fabricated evidence identifier not present in the context."""
        referenced = set(self.cited_evidence_ids)
        for hypothesis in self.hypotheses:
            referenced.update(hypothesis.cited_evidence_ids)
        fabricated = sorted(referenced - valid_ids)
        if fabricated:
            raise ValueError(f"Fabricated evidence IDs rejected: {fabricated}")

    def assert_valid_topology_references(
        self,
        *,
        valid_link_ids: set[str],
        valid_router_ids: set[str] | None = None,
    ) -> None:
        """Reject link or router identifiers not present in the topology context."""
        if self.primary_hypothesis_link is not None and valid_link_ids:
            if self.primary_hypothesis_link not in valid_link_ids:
                raise ValueError(
                    f"Nonexistent topology link referenced: {self.primary_hypothesis_link!r}"
                )
        for hypothesis in self.hypotheses:
            if valid_link_ids and hypothesis.candidate_link not in valid_link_ids:
                raise ValueError(
                    f"Nonexistent topology link in hypothesis: {hypothesis.candidate_link!r}"
                )
            if valid_router_ids and "-" in hypothesis.candidate_link:
                parts = [p.strip().upper() for p in hypothesis.candidate_link.split("-") if p.strip()]
                unknown = [p for p in parts if p not in valid_router_ids]
                if unknown:
                    raise ValueError(f"Nonexistent router IDs in hypothesis link: {unknown}")


class ImpactAssessment(BaseModel):
    """Topology-based blast-radius and service risk estimate."""

    model_config = ConfigDict(extra="forbid")

    analysis_type: Literal["TOPOLOGY_BASED_ESTIMATE"] = "TOPOLOGY_BASED_ESTIMATE"
    blast_radius_routers: list[str] = Field(default_factory=list)
    affected_links: list[str] = Field(default_factory=list)
    partition_risk: bool = False
    alternate_paths: list[str] = Field(default_factory=list)
    service_risk_level: Literal["low", "medium", "high", "critical"] = "low"
    summary: str = Field(..., min_length=1, max_length=1500)
    limitations: str = Field(
        default="Topology-based estimate only; does not confirm live forwarding or prefix reachability.",
        max_length=500,
    )


class VerificationCriteria(BaseModel):
    """Explicit criteria and provenance rules for post-intervention verification."""

    model_config = ConfigDict(extra="forbid")

    verification_mode: Literal["SIMULATED_FIXTURE_CHECK", "FRESH_LIVE_TELEMETRY_REQUIRED"]
    requires_fresh_post_intervention_telemetry: bool = True
    baseline_timestamp: Optional[str] = Field(default=None, max_length=64)
    target_link: Optional[str] = Field(default=None, max_length=64)
    required_checks: list[str] = Field(default_factory=list)
    explicit_label: str = Field(..., min_length=1, max_length=256)


class RemediationProposal(BaseModel):
    """Read-only, evidence-grounded advisory remediation proposal; execution is never permitted."""

    model_config = ConfigDict(extra="forbid")

    advisory_mode: Literal["READ_ONLY_ADVISORY"] = "READ_ONLY_ADVISORY"
    execution_permitted: Literal[False] = False
    status: Literal[
        "proposed",
        "abstained_no_fault",
        "abstained_insufficient_evidence",
        "escalated_physical_inspection",
    ] = "proposed"
    incident_summary: str = Field(default="", max_length=2000)
    fault_category: str = Field(default="unknown", max_length=128)
    suspected_cause: str = Field(default="", max_length=1000)
    target_router: str = Field(..., min_length=1, max_length=64)
    target_interface_or_peer: str = Field(..., min_length=1, max_length=128)
    cited_evidence_ids: list[str] = Field(default_factory=list)
    runbook_citations: list[RunbookCitation] = Field(default_factory=list)
    pre_checks: list[str] = Field(default_factory=list)
    recommended_steps: list[str] = Field(default_factory=list, min_length=1)
    alternative_recommendations: list[str] = Field(default_factory=list)
    read_only_verification_commands: list[str] = Field(default_factory=list)
    expected_outcome: str = Field(default="", max_length=1000)
    operational_risks: list[str] = Field(default_factory=list)
    risk_assessment: str = Field(..., min_length=1, max_length=1000)
    verification_criteria: Optional[VerificationCriteria] = None
    rollback_steps: list[str] = Field(default_factory=list)
    uncertainty_and_limitations: str = Field(
        default="Advisory only. No automated commands are executed; operator verification is required.",
        max_length=1000,
    )
    generation_mode: Literal["llm_openrouter", "deterministic_fallback", "mock_provider"] = "deterministic_fallback"
    citations_source: Literal[
        "llm_generated",
        "deterministically_attached",
        "deterministic_fallback",
    ] = "deterministic_fallback"

    @field_validator("advisory_mode")
    @classmethod
    def _must_be_advisory(cls, value: str) -> str:
        if value != "READ_ONLY_ADVISORY":
            raise ValueError("advisory_mode must remain READ_ONLY_ADVISORY")
        return value

    def assert_valid_evidence_ids(self, valid_ids: set[str]) -> None:
        fabricated = sorted(set(self.cited_evidence_ids) - valid_ids)
        if fabricated:
            raise ValueError(f"Fabricated evidence IDs rejected: {fabricated}")

    def assert_valid_topology_references(
        self,
        *,
        valid_link_ids: set[str],
        valid_router_ids: set[str] | None = None,
    ) -> None:
        if self.status in {"abstained_no_fault", "abstained_insufficient_evidence"}:
            return
        if valid_router_ids and self.target_router.strip().upper() not in valid_router_ids:
            raise ValueError(f"Nonexistent target_router referenced: {self.target_router!r}")
        if valid_link_ids and "-" in self.target_interface_or_peer:
            token = self.target_interface_or_peer.split()[0].strip()
            if token.upper().startswith("R") and token not in valid_link_ids:
                raise ValueError(f"Nonexistent link referenced in target_interface_or_peer: {token!r}")


class NetworkService(BaseModel):
    """Illustrative network service definition mapped to source/destination routers."""

    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    source_router: str = Field(..., min_length=1, max_length=64)
    destination_router: str = Field(..., min_length=1, max_length=64)
    criticality: Literal["low", "medium", "high", "critical"] = "medium"
    illustrative_lab_service: Literal[True] = True
    description: str = Field(default="", max_length=500)


class ServiceDependency(BaseModel):
    """Topology path dependencies for a configured network service."""

    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(..., min_length=1, max_length=64)
    required_routers: list[str] = Field(default_factory=list)
    candidate_paths: list[list[str]] = Field(default_factory=list)
    primary_path: list[str] = Field(default_factory=list)
    alternate_paths: list[list[str]] = Field(default_factory=list)
    redundant_paths_count: int = Field(default=0, ge=0)


class ServiceImpact(BaseModel):
    """RFC 9417-inspired service assurance impact state separating L1, BGP, and reachability."""

    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(..., min_length=1, max_length=64)
    service_name: str = Field(..., min_length=1, max_length=128)
    source_router: str = Field(..., min_length=1, max_length=64)
    destination_router: str = Field(..., min_length=1, max_length=64)
    illustrative_lab_service: Literal[True] = True
    state: Literal[
        "potentially_available",
        "degraded",
        "potentially_unreachable",
        "verified_reachable",
        "verified_unreachable",
        "unknown",
    ]
    physical_path_available: bool
    bgp_control_plane_healthy: bool
    observed_reachability: Literal[
        "verified_reachable",
        "verified_unreachable",
        "degraded",
        "unknown",
    ]
    active_path: list[str] = Field(default_factory=list)
    alternate_paths: list[list[str]] = Field(default_factory=list)
    reason: str = Field(..., min_length=1, max_length=1000)


class NetworkStateComparison(BaseModel):
    """Side-by-side comparison of current vs hypothetical post-intervention topology & services."""

    model_config = ConfigDict(extra="forbid")

    current_connected_components: list[list[str]] = Field(default_factory=list)
    predicted_connected_components: list[list[str]] = Field(default_factory=list)
    current_isolated_routers: list[str] = Field(default_factory=list)
    predicted_isolated_routers: list[str] = Field(default_factory=list)
    current_affected_links: list[str] = Field(default_factory=list)
    predicted_affected_links: list[str] = Field(default_factory=list)
    current_alternate_paths: dict[str, list[list[str]]] = Field(default_factory=dict)
    predicted_alternate_paths: dict[str, list[list[str]]] = Field(default_factory=dict)
    current_redundancy_score: float = Field(..., ge=0.0, le=1.0)
    predicted_redundancy_score: float = Field(..., ge=0.0, le=1.0)
    current_service_impacts: list[ServiceImpact] = Field(default_factory=list)
    predicted_service_impacts: list[ServiceImpact] = Field(default_factory=list)


class WhatIfAssessment(BaseModel):
    """Read-only hypothetical post-remediation estimate without mutating live or recorded state."""

    model_config = ConfigDict(extra="forbid")

    assessment_mode: Literal["SIMULATED_WHAT_IF_ESTIMATE"] = "SIMULATED_WHAT_IF_ESTIMATE"
    proposal_status: str = Field(..., min_length=1, max_length=64)
    target_link: Optional[str] = Field(default=None, max_length=64)
    intervention_simulated: bool = False
    comparison: NetworkStateComparison
    assumptions: list[str] = Field(default_factory=list)
    limitations: str = Field(..., min_length=1, max_length=1000)
    summary: str = Field(..., min_length=1, max_length=1500)


class ProviderTelemetry(BaseModel):
    """Audit metadata for LLM or fallback invocation (never stores secrets or raw telemetry)."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["openrouter", "deterministic_fallback", "mock"]
    model_requested: str
    model_used: str
    latency_ms: float = Field(..., ge=0.0)
    prompt_tokens: Optional[int] = Field(default=None, ge=0)
    completion_tokens: Optional[int] = Field(default=None, ge=0)
    total_tokens: Optional[int] = Field(default=None, ge=0)
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    attempts: int = Field(default=1, ge=1)
    error: Optional[str] = None
