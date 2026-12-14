"""Persistent incident lifecycle state machine and workflow schemas for NETSCOPE Resolve."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class IncidentState(str, Enum):
    INVESTIGATING = "INVESTIGATING"
    NEEDS_EVIDENCE = "NEEDS_EVIDENCE"
    NO_FAULT_DETECTED = "NO_FAULT_DETECTED"
    PROPOSAL_READY = "PROPOSAL_READY"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    AWAITING_OPERATOR = "AWAITING_OPERATOR"
    AWAITING_VERIFICATION = "AWAITING_VERIFICATION"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"
    FAILED = "FAILED"


ALLOWED_TRANSITIONS: dict[IncidentState, frozenset[IncidentState]] = {
    IncidentState.INVESTIGATING: frozenset({
        IncidentState.NEEDS_EVIDENCE,
        IncidentState.NO_FAULT_DETECTED,
        IncidentState.PROPOSAL_READY,
        IncidentState.ESCALATED,
        IncidentState.FAILED,
    }),
    IncidentState.NEEDS_EVIDENCE: frozenset({
        IncidentState.INVESTIGATING,
        IncidentState.ESCALATED,
        IncidentState.FAILED,
    }),
    IncidentState.NO_FAULT_DETECTED: frozenset({
        IncidentState.RESOLVED,
        IncidentState.INVESTIGATING,
    }),
    IncidentState.PROPOSAL_READY: frozenset({
        IncidentState.APPROVED,
        IncidentState.REJECTED,
        IncidentState.INVESTIGATING,
        IncidentState.AWAITING_OPERATOR,
        IncidentState.ESCALATED,
    }),
    IncidentState.APPROVED: frozenset({
        IncidentState.AWAITING_OPERATOR,
        IncidentState.AWAITING_VERIFICATION,
        IncidentState.ESCALATED,
        IncidentState.INVESTIGATING,
    }),
    IncidentState.REJECTED: frozenset({
        IncidentState.INVESTIGATING,
        IncidentState.ESCALATED,
    }),
    IncidentState.AWAITING_OPERATOR: frozenset({
        IncidentState.AWAITING_VERIFICATION,
        IncidentState.ESCALATED,
        IncidentState.FAILED,
    }),
    IncidentState.AWAITING_VERIFICATION: frozenset({
        IncidentState.RESOLVED,
        IncidentState.INVESTIGATING,
        IncidentState.ESCALATED,
        IncidentState.FAILED,
    }),
    IncidentState.ESCALATED: frozenset({
        IncidentState.AWAITING_OPERATOR,
        IncidentState.AWAITING_VERIFICATION,
        IncidentState.INVESTIGATING,
    }),
    IncidentState.RESOLVED: frozenset(),
    IncidentState.FAILED: frozenset({
        IncidentState.INVESTIGATING,
    }),
}


class InvalidStateTransitionError(ValueError):
    """Raised when an incident state transition violates ALLOWED_TRANSITIONS."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_server_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def assert_valid_transition(current: IncidentState, target: IncidentState) -> None:
    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise InvalidStateTransitionError(
            f"Transition from {current.value} to {target.value} is not permitted."
        )


class EngineerDecisionRecord(BaseModel):
    """Immutable record of an engineer's review decision bound to a proposal revision."""

    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(..., min_length=1, max_length=64)
    decision: Literal["approved", "rejected", "request_investigation"]
    actor_uid: str = Field(..., min_length=1, max_length=128)
    proposal_revision: int = Field(..., ge=1)
    snapshot_id: str = Field(..., min_length=1, max_length=128)
    decided_at: str = Field(..., min_length=1, max_length=64)
    notes: str = Field(default="", max_length=1000)


class OperatorWorkOrder(BaseModel):
    """Structured operator task for physical inspection or manual intervention."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(..., min_length=1, max_length=64)
    run_id: str = Field(..., min_length=1, max_length=64)
    affected_target: str = Field(..., min_length=1, max_length=128)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    potential_service_impact: list[str] = Field(default_factory=list)
    inspection_requirements: list[str] = Field(default_factory=list)
    assigned_operator_uid: str = Field(..., min_length=1, max_length=128)
    assigned_by_uid: str = Field(..., min_length=1, max_length=128)
    status: Literal["OPEN", "IN_PROGRESS", "COMPLETED", "CANCELLED"] = "OPEN"
    created_at: str = Field(..., min_length=1, max_length=64)
    updated_at: str = Field(..., min_length=1, max_length=64)
    completion_notes: str = Field(default="", max_length=1500)


class AuditEvent(BaseModel):
    """Append-only audit trail entry for Resolve lifecycle actions."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(..., min_length=1, max_length=64)
    timestamp: str = Field(..., min_length=1, max_length=64)
    actor_uid: str = Field(..., min_length=1, max_length=128)
    action: str = Field(..., min_length=1, max_length=64)
    from_state: Optional[IncidentState] = None
    to_state: IncidentState
    details: str = Field(default="", max_length=1000)


class ResolveRunRecord(BaseModel):
    """Durable persisted state for one NETSCOPE Resolve investigation run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(..., min_length=1, max_length=64)
    owner_uid: str = Field(..., min_length=1, max_length=128)
    state: IncidentState
    snapshot_id: str = Field(..., min_length=1, max_length=128)
    observation_timestamp: Optional[str] = Field(default=None, max_length=64)
    topology_version: str = Field(..., min_length=1, max_length=32)
    source_mode: Literal["recorded_demo", "live_snapshot"]
    scenario_id: str = Field(..., min_length=1, max_length=128)
    proposal_revision: int = Field(default=1, ge=1)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    context_snapshot: dict[str, Any] = Field(default_factory=dict)
    deterministic_baseline: dict[str, Any] = Field(default_factory=dict)
    investigation: dict[str, Any] = Field(default_factory=dict)
    proposal: Optional[dict[str, Any]] = None
    service_impact: dict[str, Any] = Field(default_factory=dict)
    what_if_assessment: dict[str, Any] = Field(default_factory=dict)
    provider_telemetry: dict[str, Any] = Field(default_factory=dict)
    decisions: list[EngineerDecisionRecord] = Field(default_factory=list)
    work_order: Optional[OperatorWorkOrder] = None
    verification_result: Optional[dict[str, Any]] = None
    advisory_rollback_guidance: list[str] = Field(default_factory=list)
    audit_trail: list[AuditEvent] = Field(default_factory=list)
    created_at: str = Field(..., min_length=1, max_length=64)
    updated_at: str = Field(..., min_length=1, max_length=64)
    version: int = Field(default=1, ge=1)


class IncidentMemoryEntry(BaseModel):
    """Persisted operational memory entry with strict provenance separation."""

    model_config = ConfigDict(extra="forbid")

    memory_id: str = Field(..., min_length=1, max_length=64)
    run_id: str = Field(..., min_length=1, max_length=64)
    owner_uid: str = Field(..., min_length=1, max_length=128)
    scenario_id: str = Field(..., min_length=1, max_length=128)
    fault_category: str = Field(..., min_length=1, max_length=128)
    target_link: Optional[str] = Field(default=None, max_length=64)
    outcome: Literal[
        "RECOVERY_CONFIRMED",
        "PARTIAL_RECOVERY",
        "RECOVERY_FAILED",
        "INSUFFICIENT_EVIDENCE",
        "STALE_TELEMETRY",
    ]
    verification_mode: Literal["LIVE_VERIFICATION", "RECORDED_REPLAY", "SIMULATED_VERIFICATION"]
    provenance: Literal["live_verified", "recorded_replay", "synthetic_demo"]
    verified_recommendation: Optional[str] = Field(default=None, max_length=1000)
    operator_feedback: str = Field(default="", max_length=1500)
    created_at: str = Field(..., min_length=1, max_length=64)
