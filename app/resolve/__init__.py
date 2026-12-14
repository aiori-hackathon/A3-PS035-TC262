"""NETSCOPE Resolve: bounded, advisory-only AI investigation, remediation & impact intelligence."""

from app.resolve.adapter import (
    SUPPORTED_DEMO_SCENARIOS,
    load_demo_scenario_context,
    normalize_snapshot_to_context,
)
from app.resolve.agent_graph import build_investigation_graph, run_investigation_graph
from app.resolve.remediation import (
    PolicyValidationError,
    build_remediation_graph,
    run_remediation_graph,
    validate_remediation_policy,
)
from app.resolve.runbook_rag import get_knowledge_base, retrieve_runbooks
from app.resolve.schemas import (
    DiagnosticHypothesis,
    EvidenceReference,
    ImpactAssessment,
    InvestigationContext,
    InvestigationResult,
    NetworkService,
    NetworkStateComparison,
    ProviderTelemetry,
    RemediationProposal,
    RunbookCitation,
    ServiceDependency,
    ServiceImpact,
    VerificationCriteria,
    WhatIfAssessment,
)
from app.resolve.service_impact import (
    analyze_service_impact,
    default_lab_services,
    run_resolve_pipeline,
    run_what_if_assessment,
    validate_services,
)

__all__ = [
    "DiagnosticHypothesis",
    "EvidenceReference",
    "ImpactAssessment",
    "InvestigationContext",
    "InvestigationResult",
    "NetworkService",
    "NetworkStateComparison",
    "PolicyValidationError",
    "ProviderTelemetry",
    "RemediationProposal",
    "RunbookCitation",
    "SUPPORTED_DEMO_SCENARIOS",
    "ServiceDependency",
    "ServiceImpact",
    "VerificationCriteria",
    "WhatIfAssessment",
    "analyze_service_impact",
    "build_investigation_graph",
    "build_remediation_graph",
    "default_lab_services",
    "get_knowledge_base",
    "load_demo_scenario_context",
    "normalize_snapshot_to_context",
    "retrieve_runbooks",
    "run_investigation_graph",
    "run_remediation_graph",
    "run_resolve_pipeline",
    "run_what_if_assessment",
    "validate_remediation_policy",
    "validate_services",
]
