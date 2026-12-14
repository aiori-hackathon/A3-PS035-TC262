"""Deterministic, evidence-driven recovery assurance and verification engine."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.resolve.schemas import InvestigationContext
from app.resolve.service_impact import analyze_service_impact
from app.resolve.workflow import IncidentState, ResolveRunRecord


class VerificationCheck(BaseModel):
    """Single deterministic verification check grounded in observations."""

    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(..., min_length=1, max_length=64)
    category: str = Field(..., min_length=1, max_length=64)
    target: str = Field(..., min_length=1, max_length=64)
    status: Literal["PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE"]
    before_value: str = Field(default="unknown", max_length=256)
    after_value: str = Field(default="unknown", max_length=256)
    evidence_ref: Optional[str] = Field(default=None, max_length=256)
    details: str = Field(..., min_length=1, max_length=500)


class VerificationResult(BaseModel):
    """Structured deterministic recovery verification report."""

    model_config = ConfigDict(extra="forbid")

    verification_mode: Literal["LIVE_VERIFICATION", "RECORDED_REPLAY", "SIMULATED_VERIFICATION"]
    outcome: Literal[
        "RECOVERY_CONFIRMED",
        "PARTIAL_RECOVERY",
        "RECOVERY_FAILED",
        "INSUFFICIENT_EVIDENCE",
        "STALE_TELEMETRY",
    ]
    simulated: bool
    recommended_state: IncidentState
    observed_at: Optional[str] = None
    intervention_at: Optional[str] = None
    recovered_links: list[str] = Field(default_factory=list)
    unresolved_links: list[str] = Field(default_factory=list)
    checks: list[VerificationCheck] = Field(default_factory=list)
    before_service_impact: dict[str, Any] = Field(default_factory=dict)
    after_service_impact: dict[str, Any] = Field(default_factory=dict)
    advisory_rollback_guidance: list[str] = Field(default_factory=list)
    summary: str = Field(..., min_length=1, max_length=1000)
    explicit_label: str = Field(..., min_length=1, max_length=256)


def _parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _immutable_intervention_timestamp(record: ResolveRunRecord) -> str | None:
    for event in reversed(record.audit_trail):
        if event.action == "operator_intervention_recorded":
            return event.timestamp
    if record.work_order is not None:
        return record.work_order.updated_at
    return record.updated_at


def _incident_scoped_links(record: ResolveRunRecord) -> list[str]:
    links: list[str] = []
    for item in record.service_impact.get("affected_links") or []:
        if isinstance(item, str) and item not in links:
            links.append(item)
    for cause in (record.context_snapshot.get("candidate_root_causes") or []):
        lid = cause.get("candidate_link") or cause.get("suspected_link")
        if isinstance(lid, str) and lid and lid not in links:
            links.append(lid)
    primary = (record.investigation or {}).get("primary_hypothesis_link")
    if isinstance(primary, str) and primary and primary not in links:
        links.append(primary)
    return links


def _incident_requires_prefix_check(record: ResolveRunRecord, link_id: str) -> bool:
    for finding in record.context_snapshot.get("findings") or []:
        if finding.get("link") and finding.get("link") != link_id:
            continue
        ftype = str(finding.get("type", "")).lower()
        if "prefix" in ftype or "withdrawal" in ftype:
            return True
    return False


def _advisory_rollback(record: ResolveRunRecord, unresolved: list[str]) -> list[str]:
    proposal = record.proposal or {}
    steps = list(proposal.get("rollback_steps") or [])
    if not steps:
        steps = ["Retain pre-change running configuration backup before manual rollback."]
    steps.append(
        f"ADVISORY ONLY: No automatic rollback was executed. Unresolved links: {', '.join(unresolved) or 'none'}."
    )
    return steps


def _has_explicit_interface_up(
    lid: str,
    link_info: dict[str, Any],
    post_context: InvestigationContext,
) -> bool:
    if link_info.get("interface_state") == "up" or link_info.get("interface_ok") is True:
        return True
    for ev in post_context.evidence:
        if ev.link == lid and ev.source == "interface" and (ev.observation or "").lower() == "up":
            return True
    return False


def _has_explicit_bgp_established(
    lid: str,
    link_info: dict[str, Any],
    post_context: InvestigationContext,
) -> tuple[bool, int | None]:
    if link_info.get("bgp_established") is True or str(link_info.get("bgp_status", "")).lower() == "established":
        pfx = link_info.get("prefixes_received")
        return True, pfx if isinstance(pfx, int) else None
    for ev in post_context.evidence:
        if ev.link == lid and ev.source in {"bgp", "bgp_summary"} and (ev.observation or "").lower() == "established":
            return True, None
    return False, None


def verify_recovery(
    record: ResolveRunRecord,
    post_context: InvestigationContext,
    *,
    verification_mode: Literal["LIVE_VERIFICATION", "RECORDED_REPLAY", "SIMULATED_VERIFICATION"],
    now: datetime | None = None,
    stale_after_seconds: int = 180,
) -> VerificationResult:
    """Deterministically verify whether post-intervention observations resolve all incident-scoped faults."""
    now_dt = now or datetime.now(timezone.utc)
    intervention_ts = _immutable_intervention_timestamp(record)
    intervention_dt = _parse_iso(intervention_ts)
    observed_dt = _parse_iso(post_context.observation_timestamp)
    simulated = verification_mode != "LIVE_VERIFICATION"

    explicit_label = (
        "LIVE RECOVERY VERIFICATION (FRESH TELEMETRY)"
        if verification_mode == "LIVE_VERIFICATION"
        else f"{verification_mode} — SYNTHETIC/RECORDED CHECK ONLY (NOT LIVE NETWORK PROOF)"
    )

    scoped_links = _incident_scoped_links(record)
    after_impact = analyze_service_impact(post_context)
    after_impact_serialized = {
        **after_impact,
        "service_dependencies": [d.model_dump() for d in after_impact.get("service_dependencies", [])],
        "service_impacts": [s.model_dump() for s in after_impact.get("service_impacts", [])],
    }

    # 1. Timestamp & topology checks
    if observed_dt is None:
        return VerificationResult(
            verification_mode=verification_mode,
            outcome="INSUFFICIENT_EVIDENCE",
            simulated=simulated,
            recommended_state=IncidentState.AWAITING_VERIFICATION,
            observed_at=post_context.observation_timestamp,
            intervention_at=intervention_ts,
            unresolved_links=scoped_links,
            checks=[
                VerificationCheck(
                    check_id="CHK-TS-01",
                    category="freshness",
                    target="snapshot",
                    status="UNKNOWN",
                    before_value=str(record.observation_timestamp or "unknown"),
                    after_value="missing",
                    details="Post-intervention snapshot lacks a valid UTC observation timestamp.",
                )
            ],
            before_service_impact=record.service_impact,
            after_service_impact=after_impact_serialized,
            advisory_rollback_guidance=[],
            summary="Cannot verify recovery: post-intervention observation timestamp is missing or invalid.",
            explicit_label=explicit_label,
        )

    if verification_mode == "LIVE_VERIFICATION":
        if post_context.source_mode != "live_snapshot":
            raise ValueError("Recorded or simulated fixtures cannot satisfy LIVE_VERIFICATION.")
        if post_context.topology_version != record.topology_version:
            raise ValueError("Post-intervention topology version does not match incident topology.")
        if (observed_dt - now_dt).total_seconds() > 60:
            return VerificationResult(
                verification_mode=verification_mode,
                outcome="STALE_TELEMETRY",
                simulated=False,
                recommended_state=IncidentState.AWAITING_VERIFICATION,
                observed_at=post_context.observation_timestamp,
                intervention_at=intervention_ts,
                unresolved_links=scoped_links,
                checks=[
                    VerificationCheck(
                        check_id="CHK-TS-FUTURE",
                        category="freshness",
                        target="snapshot",
                        status="FAIL",
                        before_value=str(record.observation_timestamp or "unknown"),
                        after_value=str(post_context.observation_timestamp),
                        details="Observation timestamp is in the future; rejected.",
                    )
                ],
                before_service_impact=record.service_impact,
                after_service_impact=after_impact_serialized,
                summary="Verification rejected: observation timestamp is future-dated.",
                explicit_label=explicit_label,
            )
        if intervention_dt and observed_dt <= intervention_dt:
            return VerificationResult(
                verification_mode=verification_mode,
                outcome="STALE_TELEMETRY",
                simulated=False,
                recommended_state=IncidentState.AWAITING_VERIFICATION,
                observed_at=post_context.observation_timestamp,
                intervention_at=intervention_ts,
                unresolved_links=scoped_links,
                checks=[
                    VerificationCheck(
                        check_id="CHK-TS-PRE",
                        category="freshness",
                        target="snapshot",
                        status="FAIL",
                        before_value=str(intervention_ts),
                        after_value=str(post_context.observation_timestamp),
                        details="Post-intervention observation timestamp is not newer than intervention time.",
                    )
                ],
                before_service_impact=record.service_impact,
                after_service_impact=after_impact_serialized,
                summary="Stale telemetry: post-intervention snapshot predates or matches the intervention time.",
                explicit_label=explicit_label,
            )
        if (now_dt - observed_dt).total_seconds() > stale_after_seconds:
            return VerificationResult(
                verification_mode=verification_mode,
                outcome="STALE_TELEMETRY",
                simulated=False,
                recommended_state=IncidentState.AWAITING_VERIFICATION,
                observed_at=post_context.observation_timestamp,
                intervention_at=intervention_ts,
                unresolved_links=scoped_links,
                checks=[
                    VerificationCheck(
                        check_id="CHK-TS-STALE",
                        category="freshness",
                        target="snapshot",
                        status="FAIL",
                        before_value=str(intervention_ts),
                        after_value=str(post_context.observation_timestamp),
                        details=f"Snapshot is older than {stale_after_seconds}s freshness window.",
                    )
                ],
                before_service_impact=record.service_impact,
                after_service_impact=after_impact_serialized,
                summary="Stale telemetry: collect a fresh live snapshot after intervention.",
                explicit_label=explicit_label,
            )

    # 2. Coverage check
    checks: list[VerificationCheck] = []
    cov = post_context.coverage or {}
    r_total = cov.get("routers_total")
    r_coll = cov.get("routers_collected")
    if not isinstance(r_total, int) or not isinstance(r_coll, int):
        checks.append(
            VerificationCheck(
                check_id="CHK-COV-01",
                category="coverage",
                target="routers",
                status="UNKNOWN",
                before_value="unknown",
                after_value="unknown",
                details="Router collection coverage is missing; cannot confirm complete observation.",
            )
        )
    elif r_coll < r_total:
        checks.append(
            VerificationCheck(
                check_id="CHK-COV-01",
                category="coverage",
                target="routers",
                status="UNKNOWN",
                before_value=f"{r_total} expected",
                after_value=f"{r_coll}/{r_total} collected",
                evidence_ref="coverage.routers_collected",
                details="Incomplete router collection; missing telemetry remains UNKNOWN.",
            )
        )
    else:
        checks.append(
            VerificationCheck(
                check_id="CHK-COV-01",
                category="coverage",
                target="routers",
                status="PASS",
                before_value=f"{r_total} expected",
                after_value=f"{r_coll}/{r_total} collected",
                evidence_ref="coverage.routers_collected",
                details="All configured routers reported telemetry.",
            )
        )

    # 3. Evaluate each incident-scoped link
    measurements_by_link = {
        m.get("link"): m.get("observations") or []
        for m in post_context.measurements
        if isinstance(m, dict) and m.get("link")
    }
    links_by_id = {l["id"]: l for l in post_context.topology_links if isinstance(l, dict) and l.get("id")}
    recovered_links: list[str] = []
    unresolved_links: list[str] = []
    has_unknown_required = any(c.status == "UNKNOWN" for c in checks)

    for idx, lid in enumerate(scoped_links, start=1):
        link_info = links_by_id.get(lid, {})
        phys_status = str(link_info.get("physical_status") or "unknown").lower()
        link_findings = [f for f in post_context.findings if f.get("link") == lid]
        probes = [p for p in measurements_by_link.get(lid, []) if p.get("available")]
        link_failed = False
        link_unknown = False

        # A. Explicit Interface Operational State (never inferred from ping alone!)
        if any("interface" in str(f.get("type", "")).lower() for f in link_findings) or phys_status in {"down", "failed"}:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-IF-{idx}",
                    category="interface_state",
                    target=lid,
                    status="FAIL",
                    before_value="faulted",
                    after_value=phys_status,
                    evidence_ref=f"link:{lid}",
                    details=f"Interface operational state on {lid} remains {phys_status}.",
                )
            )
            link_failed = True
        elif _has_explicit_interface_up(lid, link_info, post_context):
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-IF-{idx}",
                    category="interface_state",
                    target=lid,
                    status="PASS",
                    before_value="faulted",
                    after_value="up",
                    evidence_ref=f"interface:{lid}",
                    details=f"Explicit interface operational state on {lid} is UP.",
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-IF-{idx}",
                    category="interface_state",
                    target=lid,
                    status="UNKNOWN",
                    before_value="faulted",
                    after_value=phys_status,
                    details=f"No explicit post-intervention interface state observation for {lid} (ping alone does not prove interface state).",
                )
            )
            link_unknown = True

        # B. Explicit BGP Session Establishment (never inferred from absence of alerts!)
        bgp_faults = [
            f for f in link_findings
            if "bgp" in str(f.get("type", "")).lower() or "prefix" in str(f.get("type", "")).lower()
        ]
        bgp_established, pfx_count = _has_explicit_bgp_established(lid, link_info, post_context)
        if bgp_faults or str(link_info.get("bgp_status", "")).lower() in {"down", "idle", "active"}:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-BGP-{idx}",
                    category="bgp_session",
                    target=lid,
                    status="FAIL",
                    before_value="unestablished",
                    after_value=str(bgp_faults[0].get("type")) if bgp_faults else str(link_info.get("bgp_status")),
                    evidence_ref=f"findings:{lid}",
                    details=f"BGP session or prefix fault persists on {lid}.",
                )
            )
            link_failed = True
        elif bgp_established:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-BGP-{idx}",
                    category="bgp_session",
                    target=lid,
                    status="PASS",
                    before_value="unestablished",
                    after_value="established",
                    evidence_ref=f"bgp:{lid}",
                    details=f"Explicit BGP Established observation confirmed on {lid}.",
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-BGP-{idx}",
                    category="bgp_session",
                    target=lid,
                    status="UNKNOWN",
                    before_value="unestablished",
                    after_value="unknown",
                    details=f"No explicit BGP Established observation recorded for {lid}; absence of alerts is insufficient.",
                )
            )
            link_unknown = True

        # C. Expected prefix check when incident involved prefix withdrawal
        if _incident_requires_prefix_check(record, lid):
            if any("no_prefixes" in str(f.get("type", "")).lower() for f in link_findings) or pfx_count == 0:
                checks.append(
                    VerificationCheck(
                        check_id=f"CHK-PFX-{idx}",
                        category="prefix_availability",
                        target=lid,
                        status="FAIL",
                        before_value="withdrawn",
                        after_value="0 prefixes",
                        evidence_ref=f"bgp:{lid}",
                        details=f"Expected BGP prefixes are still missing on {lid}.",
                    )
                )
                link_failed = True
            elif isinstance(pfx_count, int) and pfx_count > 0:
                checks.append(
                    VerificationCheck(
                        check_id=f"CHK-PFX-{idx}",
                        category="prefix_availability",
                        target=lid,
                        status="PASS",
                        before_value="withdrawn",
                        after_value=f"{pfx_count} prefixes",
                        evidence_ref=f"bgp:{lid}",
                        details=f"Expected prefixes present ({pfx_count}) on {lid}.",
                    )
                )
            else:
                checks.append(
                    VerificationCheck(
                        check_id=f"CHK-PFX-{idx}",
                        category="prefix_availability",
                        target=lid,
                        status="UNKNOWN",
                        before_value="withdrawn",
                        after_value="unknown",
                        details=f"Prefix count not observed on {lid}.",
                    )
                )
                link_unknown = True

        # D. Bidirectional active probes (require BOTH directions, non-null loss & RTT)
        directions = {
            (str(p.get("router", "")).upper(), str(p.get("target", "")).upper())
            for p in probes
            if p.get("router") and p.get("target")
        }
        if len(probes) < 2 or len(directions) < 2:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-PRB-{idx}",
                    category="bidirectional_probes",
                    target=lid,
                    status="UNKNOWN",
                    before_value="baseline",
                    after_value=f"{len(directions)}/2 directions",
                    details=f"Both directional probes are required for {lid}; missing direction remains UNKNOWN.",
                )
            )
            link_unknown = True
        else:
            missing_metrics = any(
                not isinstance(p.get("packet_loss_percent"), (int, float))
                or not isinstance(p.get("rtt_avg_ms"), (int, float))
                for p in probes
            )
            if missing_metrics:
                checks.append(
                    VerificationCheck(
                        check_id=f"CHK-PRB-{idx}",
                        category="bidirectional_probes",
                        target=lid,
                        status="UNKNOWN",
                        before_value="baseline",
                        after_value="missing_metrics",
                        details=f"Packet loss or RTT measurement is missing for {lid}; remains UNKNOWN.",
                    )
                )
                link_unknown = True
            else:
                max_loss = max(float(p["packet_loss_percent"]) for p in probes)
                max_rtt = max(float(p["rtt_avg_ms"]) for p in probes)
                if max_loss > 0.0 or max_rtt >= 100.0:
                    checks.append(
                        VerificationCheck(
                            check_id=f"CHK-PRB-{idx}",
                            category="bidirectional_probes",
                            target=lid,
                            status="FAIL",
                            before_value="degraded",
                            after_value=f"loss={max_loss}%, rtt={max_rtt}ms",
                            evidence_ref=f"measurements:{lid}",
                            details=f"Bidirectional probes on {lid} show packet loss or elevated latency.",
                        )
                    )
                    link_failed = True
                else:
                    checks.append(
                        VerificationCheck(
                            check_id=f"CHK-PRB-{idx}",
                            category="bidirectional_probes",
                            target=lid,
                            status="PASS",
                            before_value="faulted",
                            after_value=f"loss=0%, rtt={max_rtt}ms",
                            evidence_ref=f"measurements:{lid}",
                            details=f"Both directional probes on {lid} passed with 0% loss.",
                        )
                    )

        if link_failed or link_unknown:
            if link_unknown:
                has_unknown_required = True
            unresolved_links.append(lid)
        else:
            recovered_links.append(lid)

    # 4. Connectivity & remaining faults
    iso = after_impact.get("isolated_routers") or []
    checks.append(
        VerificationCheck(
            check_id="CHK-CONN-01",
            category="network_connectivity",
            target="topology",
            status="FAIL" if iso else "PASS",
            before_value=f"isolated={len(record.service_impact.get('isolated_routers') or [])}",
            after_value=f"isolated={len(iso)}",
            evidence_ref="topology.connected_components",
            details="All topology routers connected." if not iso else f"Isolated routers remain: {iso}",
        )
    )
    for extra_idx, extra in enumerate(after_impact.get("affected_links") or [], start=1):
        if extra not in scoped_links and extra not in unresolved_links:
            checks.append(
                VerificationCheck(
                    check_id=f"CHK-EXTRA-{extra_idx}",
                    category="remaining_faults",
                    target=extra,
                    status="FAIL",
                    before_value="unaffected",
                    after_value="affected",
                    evidence_ref=f"link:{extra}",
                    details=f"Remaining or newly observed fault on {extra}.",
                )
            )
            unresolved_links.append(extra)

    # 5. Outcome policy
    has_fail = any(c.status == "FAIL" for c in checks)
    if has_fail or unresolved_links:
        if recovered_links and unresolved_links and has_fail:
            outcome = "PARTIAL_RECOVERY"
            summary = f"Partial recovery: {', '.join(recovered_links)} recovered, while {', '.join(unresolved_links)} remain unresolved."
        elif has_unknown_required and not has_fail:
            outcome = "INSUFFICIENT_EVIDENCE"
            summary = "Insufficient post-intervention evidence: required observations remain UNKNOWN."
        else:
            outcome = "RECOVERY_FAILED"
            summary = f"Recovery failed: fault(s) persist on {', '.join(unresolved_links) or 'target'}."
        return VerificationResult(
            verification_mode=verification_mode,
            outcome=outcome,  # type: ignore[arg-type]
            simulated=simulated,
            recommended_state=IncidentState.AWAITING_VERIFICATION,
            observed_at=post_context.observation_timestamp,
            intervention_at=intervention_ts,
            recovered_links=recovered_links,
            unresolved_links=unresolved_links,
            checks=checks,
            before_service_impact=record.service_impact,
            after_service_impact=after_impact_serialized,
            advisory_rollback_guidance=_advisory_rollback(record, unresolved_links) if has_fail else [],
            summary=summary,
            explicit_label=explicit_label,
        )

    if has_unknown_required or not checks:
        return VerificationResult(
            verification_mode=verification_mode,
            outcome="INSUFFICIENT_EVIDENCE",
            simulated=simulated,
            recommended_state=IncidentState.AWAITING_VERIFICATION,
            observed_at=post_context.observation_timestamp,
            intervention_at=intervention_ts,
            recovered_links=recovered_links,
            unresolved_links=unresolved_links,
            checks=checks,
            before_service_impact=record.service_impact,
            after_service_impact=after_impact_serialized,
            summary="Insufficient evidence: missing post-intervention observations remain UNKNOWN.",
            explicit_label=explicit_label,
        )

    return VerificationResult(
        verification_mode=verification_mode,
        outcome="RECOVERY_CONFIRMED",
        simulated=simulated,
        recommended_state=IncidentState.RESOLVED,
        observed_at=post_context.observation_timestamp,
        intervention_at=intervention_ts,
        recovered_links=recovered_links,
        unresolved_links=[],
        checks=checks,
        before_service_impact=record.service_impact,
        after_service_impact=after_impact_serialized,
        advisory_rollback_guidance=[],
        summary=(
            f"Recovery confirmed ({verification_mode}): all {len(recovered_links)} incident-scoped "
            "link(s) passed interface, BGP, and bidirectional probe checks."
        ),
        explicit_label=explicit_label,
    )
