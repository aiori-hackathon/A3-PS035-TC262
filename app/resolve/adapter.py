"""Typed normalization adapter mapping recorded demo and live snapshots into InvestigationContext."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.diagnosis.engine import build_diagnosis
from app.topology import load_topology
from app.resolve.schemas import EvidenceReference, InvestigationContext

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEMO_SCENARIOS_DIR = PROJECT_ROOT / "frontend" / "public" / "demo" / "scenarios"
SUPPORTED_DEMO_SCENARIOS = ("healthy", "link_failure", "bgp_failure", "multiple_faults")


def _normalize_routers(raw_routers: list[Any], fallback_routers: list[Any] | None = None) -> list[dict[str, Any]]:
    items = raw_routers or fallback_routers or []
    normalized: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            normalized.append({"id": item.upper(), "router": item.lower(), "status": "unknown"})
        elif isinstance(item, dict):
            rid = str(item.get("id") or item.get("router") or "UNKNOWN").upper()
            normalized.append({"id": rid, **item})
    return normalized


def _normalize_links(raw_links: list[Any], configured_topology: dict[str, Any]) -> list[dict[str, Any]]:
    configured_by_id = {link["id"]: link for link in configured_topology.get("links", [])}
    normalized: list[dict[str, Any]] = []
    for item in raw_links or configured_topology.get("links", []):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        lid = str(item["id"])
        base = configured_by_id.get(lid, {})
        a_node = str(item.get("a") or base.get("a") or lid.split("-")[0]).upper()
        b_node = str(item.get("b") or base.get("b") or (lid.split("-")[1] if "-" in lid else "")).upper()
        normalized.append({
            "id": lid,
            "a": a_node,
            "b": b_node,
            "subnet": item.get("subnet") or base.get("subnet"),
            "status": item.get("status", "unknown"),
            "physical_status": item.get("physical_status", item.get("status", "unknown")),
            **({"bgp_status": item["bgp_status"]} if "bgp_status" in item else {}),
            **({"interface_state": item["interface_state"]} if "interface_state" in item else {}),
            **({"interface_ok": item["interface_ok"]} if "interface_ok" in item else {}),
            **({"bgp_established": item["bgp_established"]} if "bgp_established" in item else {}),
            **({"prefixes_received": item["prefixes_received"]} if "prefixes_received" in item else {}),
        })
    return normalized


def _normalize_evidence(raw_evidence: list[Any], findings: list[dict[str, Any]], timestamp: str | None) -> list[EvidenceReference]:
    items = raw_evidence or []
    refs: list[EvidenceReference] = []
    if items:
        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            eid = str(item.get("id") or item.get("evidence_id") or f"finding-{index}")
            refs.append(
                EvidenceReference(
                    evidence_id=eid,
                    source=str(item.get("source") or item.get("evidence_source") or "stored_telemetry"),
                    router=str(item["router"]).upper() if item.get("router") else None,
                    link=str(item["link"]) if item.get("link") else None,
                    observation=str(item["observation"]) if item.get("observation") else str(item.get("type") or ""),
                    message=str(item.get("message") or item.get("observation") or "")[:1000],
                    timestamp=str(item["timestamp"]) if item.get("timestamp") else timestamp,
                )
            )
        return refs

    for index, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict):
            continue
        refs.append(
            EvidenceReference(
                evidence_id=str(finding.get("id") or f"finding-{index}"),
                source=str(finding.get("evidence_source") or "diagnosis_finding"),
                router=str(finding["router"]).upper() if finding.get("router") else None,
                link=str(finding["link"]) if finding.get("link") else None,
                observation=str(finding.get("type") or "finding"),
                message=str(finding.get("message") or "")[:1000],
                timestamp=timestamp,
            )
        )
    return refs


def _normalize_causes(raw_causes: list[Any]) -> list[dict[str, Any]]:
    causes: list[dict[str, Any]] = []
    for index, cause in enumerate(raw_causes or [], start=1):
        if not isinstance(cause, dict):
            continue
        link = str(cause.get("candidate_link") or cause.get("suspected_link") or "")
        causes.append({
            **cause,
            "id": str(cause.get("id") or f"RC-{index:03d}"),
            "candidate_link": link,
            "suspected_link": link,
        })
    return causes


def normalize_snapshot_to_context(
    payload: dict[str, Any],
    *,
    source_hint: str | None = None,
) -> InvestigationContext:
    """Normalize either a recorded demo scenario or a live/raw backend snapshot into InvestigationContext."""
    if not isinstance(payload, dict):
        raise ValueError("Snapshot payload must be a JSON object.")

    configured_topology = load_topology()
    topology_version = str(configured_topology.get("schema_version", 1))

    # Case 1: Live API envelope from build_live_response()
    if payload.get("source") == "live" or source_hint == "live_snapshot":
        if "diagnosis" in payload and isinstance(payload.get("routers"), list):
            diagnosis = payload["diagnosis"]
            observed_at = payload.get("observed_at") or diagnosis.get("snapshot_timestamp")
            findings = list(diagnosis.get("findings", []))
            evidence = _normalize_evidence(payload.get("evidence", []), findings, observed_at)
            causes = _normalize_causes(diagnosis.get("candidate_root_causes", []))
            routers = _normalize_routers(payload.get("routers", []))
            links = _normalize_links((payload.get("topology") or {}).get("links", []), configured_topology)
            return InvestigationContext(
                snapshot_id=f"live:{observed_at or 'unknown'}",
                observation_timestamp=observed_at,
                source_mode="live_snapshot",
                provenance_label=str(payload.get("provenance") or "backend_recorded_snapshot"),
                topology_version=topology_version,
                scenario_id="live_network",
                scenario_name="Live Network Snapshot",
                evidence_ids=[item.evidence_id for item in evidence],
                evidence=evidence,
                routers=routers,
                topology_links=links,
                measurements=list(payload.get("measurements") or diagnosis.get("measurements", [])),
                syslog_events=list(payload.get("syslog_events") or diagnosis.get("syslog_events", [])),
                findings=findings,
                candidate_root_causes=causes,
                impact_analysis=dict(diagnosis.get("impact_analysis") or {}),
                incidents=list(payload.get("incidents") or []),
                coverage=dict(diagnosis.get("coverage") or {}),
                diagnosis_status=str(
                    diagnosis.get("diagnosis_status")
                    or ("ranked_hypotheses" if causes else "insufficient_evidence")
                ),
            )

        # Raw collector snapshot -> run deterministic diagnosis engine
        if isinstance(payload.get("routers"), list):
            diagnosis = build_diagnosis(payload)
            observed_at = payload.get("collected_at") or diagnosis.get("snapshot_timestamp")
            findings = list(diagnosis.get("findings", []))
            evidence = _normalize_evidence([], findings, observed_at)
            causes = _normalize_causes(diagnosis.get("candidate_root_causes", []))
            routers = _normalize_routers(payload.get("routers", []))
            links = _normalize_links((payload.get("topology") or {}).get("links", []), configured_topology)
            return InvestigationContext(
                snapshot_id=f"live:{observed_at or 'unknown'}",
                observation_timestamp=observed_at,
                source_mode="live_snapshot",
                provenance_label="backend_raw_snapshot",
                topology_version=topology_version,
                scenario_id="live_network",
                scenario_name="Live Network Snapshot",
                evidence_ids=[item.evidence_id for item in evidence],
                evidence=evidence,
                routers=routers,
                topology_links=links,
                measurements=list(diagnosis.get("measurements", [])),
                syslog_events=list(diagnosis.get("syslog_events", [])),
                findings=findings,
                candidate_root_causes=causes,
                impact_analysis=dict(diagnosis.get("impact_analysis") or {}),
                incidents=[],
                coverage=dict(diagnosis.get("coverage") or {}),
                diagnosis_status=str(diagnosis.get("diagnosis_status") or "insufficient_evidence"),
            )

    # Case 2: Recorded demo scenario JSON
    scenario = payload.get("scenario")
    telemetry = payload.get("telemetry")
    diagnosis = payload.get("diagnosis")
    if isinstance(scenario, dict) and isinstance(telemetry, dict) and isinstance(diagnosis, dict):
        scenario_id = str(scenario.get("id") or "demo_unknown")
        observed_at = telemetry.get("collected_at") or diagnosis.get("snapshot_timestamp")
        findings = list(diagnosis.get("findings", []))
        evidence = _normalize_evidence(payload.get("evidence", []), findings, observed_at)
        causes = _normalize_causes(diagnosis.get("candidate_root_causes", []))
        routers = _normalize_routers(
            telemetry.get("routers", []),
            fallback_routers=(payload.get("topology") or {}).get("routers"),
        )
        links = _normalize_links((payload.get("topology") or {}).get("links", []), configured_topology)
        return InvestigationContext(
            snapshot_id=f"demo:{scenario_id}:{observed_at or 'undated'}",
            observation_timestamp=observed_at,
            source_mode="recorded_demo",
            provenance_label="recorded_demo_fixture",
            topology_version=topology_version,
            scenario_id=scenario_id,
            scenario_name=str(scenario.get("name") or scenario_id),
            evidence_ids=[item.evidence_id for item in evidence],
            evidence=evidence,
            routers=routers,
            topology_links=links,
            measurements=list(diagnosis.get("measurements", [])),
            syslog_events=list(diagnosis.get("syslog_events", [])),
            findings=findings,
            candidate_root_causes=causes,
            impact_analysis=dict(diagnosis.get("impact_analysis") or {}),
            incidents=list(payload.get("incidents") or []),
            coverage=dict(diagnosis.get("coverage") or {}),
            diagnosis_status=str(
                diagnosis.get("diagnosis_status")
                or ("ranked_hypotheses" if causes else "insufficient_evidence")
            ),
        )

    raise ValueError("Unsupported snapshot structure for InvestigationContext normalization.")


def load_demo_scenario_context(scenario_id: str) -> InvestigationContext:
    """Load and normalize one of the four recorded demo scenarios."""
    if scenario_id not in SUPPORTED_DEMO_SCENARIOS:
        raise ValueError(f"Unsupported demo scenario: {scenario_id!r}")
    path = DEMO_SCENARIOS_DIR / f"{scenario_id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    return normalize_snapshot_to_context(payload)
