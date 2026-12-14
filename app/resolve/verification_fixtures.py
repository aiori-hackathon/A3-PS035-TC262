"""Clearly labelled synthetic before/after recovery verification fixtures for demo mode."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.resolve.adapter import normalize_snapshot_to_context
from app.resolve.schemas import InvestigationContext
from app.topology import load_topology

SIMULATED_VERIFICATION_FIXTURES = (
    {
        "id": "bgp_recovery",
        "label": "Simulated BGP Configuration Recovery",
        "description": "R2-R4 BGP session reaches Established with 0% probe loss after operator config fix.",
        "simulated": True,
        "verification_mode": "SIMULATED_VERIFICATION",
    },
    {
        "id": "interface_restored",
        "label": "Simulated Interface & BGP Restoration",
        "description": "R1-R2 physical interface is UP, BGP is Established, and bidirectional probes pass.",
        "simulated": True,
        "verification_mode": "SIMULATED_VERIFICATION",
    },
    {
        "id": "partial_recovery",
        "label": "Simulated Partial Recovery (Multi-Fault)",
        "description": "R1-R2 recovers while R3-R4 / R2-R4 remains degraded.",
        "simulated": True,
        "verification_mode": "SIMULATED_VERIFICATION",
    },
    {
        "id": "failed_recovery",
        "label": "Simulated Failed Recovery",
        "description": "Target link and BGP session remain down after operator intervention.",
        "simulated": True,
        "verification_mode": "SIMULATED_VERIFICATION",
    },
    {
        "id": "incomplete_evidence",
        "label": "Simulated Incomplete Recovery Evidence",
        "description": "No fault alerts, but active probes are unavailable so recovery cannot be confirmed.",
        "simulated": True,
        "verification_mode": "SIMULATED_VERIFICATION",
    },
)

SIMULATED_FIXTURE_IDS = tuple(item["id"] for item in SIMULATED_VERIFICATION_FIXTURES)


def _fresh_post_timestamp(intervention_timestamp: str | None) -> str:
    now = datetime.now(timezone.utc)
    if intervention_timestamp:
        try:
            int_dt = datetime.fromisoformat(intervention_timestamp.replace("Z", "+00:00"))
            if int_dt >= now:
                return (int_dt + timedelta(seconds=30)).isoformat()
        except ValueError:
            pass
    return now.isoformat()


def _base_healthy_raw(collected_at: str) -> dict[str, Any]:
    topo = load_topology()
    measurements = []
    for link in topo["links"]:
        measurements.append({
            "link": link["id"],
            "observations": [
                {
                    "router": link["a"],
                    "target": link["b"],
                    "target_address": link["b_endpoint"]["address"],
                    "available": True,
                    "packets_sent": 5,
                    "packets_received": 5,
                    "packet_loss_percent": 0.0,
                    "rtt_avg_ms": 1.4,
                },
                {
                    "router": link["b"],
                    "target": link["a"],
                    "target_address": link["a_endpoint"]["address"],
                    "available": True,
                    "packets_sent": 5,
                    "packets_received": 5,
                    "packet_loss_percent": 0.0,
                    "rtt_avg_ms": 1.5,
                },
            ],
        })
    routers = [
        {
            "router": r["id"],
            "collected_at": collected_at,
            "healthy_collection": True,
            "bgp": {"success": True, "output": "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd\n"},
            "interface_state": {"success": True, "output": "eth1 UP\neth2 UP\neth3 UP\n"},
        }
        for r in topo["routers"]
    ]
    return {
        "source": "live",
        "provenance": "simulated_recovery_fixture",
        "collected_at": collected_at,
        "observed_at": collected_at,
        "routers": routers,
        "topology": {
            "links": [
                {
                    "id": link["id"],
                    "a": link["a"].upper(),
                    "b": link["b"].upper(),
                    "subnet": link["subnet"],
                    "physical_status": "probe_reachable",
                    "status": "observed_healthy",
                }
                for link in topo["links"]
            ]
        },
        "measurements": measurements,
        "syslog_events": [],
        "incidents": [],
    }


def load_simulated_recovery_context(
    fixture_id: str,
    *,
    intervention_timestamp: str | None = None,
    target_link: str | None = None,
) -> InvestigationContext:
    """Build a clearly labelled synthetic post-intervention InvestigationContext for demo mode."""
    if fixture_id not in SIMULATED_FIXTURE_IDS:
        raise ValueError(f"Unsupported simulated recovery fixture: {fixture_id!r}")

    ts = _fresh_post_timestamp(intervention_timestamp)
    raw = _base_healthy_raw(ts)
    link_id = target_link or ("R1-R2" if fixture_id == "interface_restored" else "R2-R4")

    if fixture_id in {"bgp_recovery", "interface_restored"}:
        for l in raw["topology"]["links"]:
            l["interface_state"] = "up"
            l["bgp_status"] = "established"
        raw["diagnosis"] = {
            "snapshot_timestamp": ts,
            "routers_analyzed": 5,
            "finding_count": 0,
            "findings": [],
            "candidate_root_causes": [],
            "diagnosis_status": "insufficient_evidence",
            "coverage": {"routers_total": 5, "routers_collected": 5, "links_total": 5, "links_measured": 5, "syslog_events": 0},
            "measurements": raw["measurements"],
            "syslog_events": [],
            "impact_analysis": {"affected_links": [], "connected_components": [["R1", "R2", "R3", "R4", "R5"]]},
        }
        raw["evidence"] = [
            {
                "id": f"SIM-POST-{fixture_id.upper()}-IF",
                "source": "interface",
                "router": link_id.split("-")[0],
                "link": link_id,
                "observation": "up",
                "message": f"[SIMULATED] {link_id} interface operational state is UP.",
                "timestamp": ts,
            },
            {
                "id": f"SIM-POST-{fixture_id.upper()}-BGP",
                "source": "bgp",
                "router": link_id.split("-")[0],
                "link": link_id,
                "observation": "established",
                "message": f"[SIMULATED] {link_id} BGP peering session is Established.",
                "timestamp": ts,
            },
            {
                "id": f"SIM-POST-{fixture_id.upper()}-PRB",
                "source": "active_probe",
                "router": link_id.split("-")[0],
                "link": link_id,
                "observation": "direct_link_reachable",
                "message": f"[SIMULATED] Bidirectional probes on {link_id} report 0% loss.",
                "timestamp": ts,
            },
        ]
    elif fixture_id == "partial_recovery":
        rem_link = "R3-R4" if link_id != "R3-R4" else "R2-R4"
        for l in raw["topology"]["links"]:
            if l["id"] == rem_link:
                l["status"] = "suspected"
                l["physical_status"] = "probe_packet_loss"
                l["interface_state"] = "up"
                l["bgp_status"] = "idle"
            else:
                l["interface_state"] = "up"
                l["bgp_status"] = "established"
        raw["diagnosis"] = {
            "snapshot_timestamp": ts,
            "routers_analyzed": 5,
            "finding_count": 1,
            "findings": [
                {
                    "id": "SIM-PARTIAL-F1",
                    "router": rem_link.split("-")[0],
                    "link": rem_link,
                    "type": "BGP_SESSION_NOT_ESTABLISHED",
                    "severity": "CRITICAL",
                    "message": f"[SIMULATED] {rem_link} BGP session remains unestablished.",
                }
            ],
            "candidate_root_causes": [
                {
                    "id": "SIM-PARTIAL-RC1",
                    "candidate_link": rem_link,
                    "severity": "CRITICAL",
                    "confidence_label": "high",
                    "evidence_ids": ["SIM-POST-PARTIAL-1"],
                    "assessment": f"[SIMULATED] {rem_link} remains faulted.",
                }
            ],
            "diagnosis_status": "ranked_hypotheses",
            "coverage": {"routers_total": 5, "routers_collected": 5, "links_total": 5, "links_measured": 5, "syslog_events": 0},
            "measurements": raw["measurements"],
            "syslog_events": [],
            "impact_analysis": {"affected_links": [{"link": rem_link, "impact": "REDUNDANT_PATH_AVAILABLE", "assessment": "Alternate path exists."}]},
        }
        raw["evidence"] = [
            {
                "id": "SIM-POST-PARTIAL-1",
                "source": "bgp",
                "router": rem_link.split("-")[0],
                "link": rem_link,
                "observation": "idle",
                "message": f"[SIMULATED] {rem_link} remains in Idle state while {link_id} recovered.",
                "timestamp": ts,
            }
        ]
    elif fixture_id == "failed_recovery":
        for l in raw["topology"]["links"]:
            if l["id"] == link_id:
                l["status"] = "suspected"
                l["physical_status"] = "probe_unreachable"
        for m in raw["measurements"]:
            if m["link"] == link_id:
                for p in m["observations"]:
                    p["packets_received"] = 0
                    p["packet_loss_percent"] = 100.0
                    p["rtt_avg_ms"] = None
        raw["diagnosis"] = {
            "snapshot_timestamp": ts,
            "routers_analyzed": 5,
            "finding_count": 1,
            "findings": [
                {
                    "id": "SIM-FAIL-F1",
                    "router": link_id.split("-")[0],
                    "link": link_id,
                    "type": "INTERFACE_NOT_UP",
                    "severity": "CRITICAL",
                    "message": f"[SIMULATED] {link_id} remains down after intervention.",
                }
            ],
            "candidate_root_causes": [
                {
                    "id": "SIM-FAIL-RC1",
                    "candidate_link": link_id,
                    "severity": "CRITICAL",
                    "confidence_label": "high",
                    "evidence_ids": ["SIM-POST-FAIL-1"],
                    "assessment": f"[SIMULATED] {link_id} fault persists.",
                }
            ],
            "diagnosis_status": "ranked_hypotheses",
            "coverage": {"routers_total": 5, "routers_collected": 5, "links_total": 5, "links_measured": 5, "syslog_events": 0},
            "measurements": raw["measurements"],
            "syslog_events": [],
            "impact_analysis": {"affected_links": [{"link": link_id, "impact": "REDUNDANT_PATH_AVAILABLE", "assessment": "Fault persists."}]},
        }
        raw["evidence"] = [
            {
                "id": "SIM-POST-FAIL-1",
                "source": "interface",
                "router": link_id.split("-")[0],
                "link": link_id,
                "observation": "down",
                "message": f"[SIMULATED] {link_id} interface remains down after intervention.",
                "timestamp": ts,
            }
        ]
    else:  # incomplete_evidence
        for m in raw["measurements"]:
            for p in m["observations"]:
                p["available"] = False
                p["packets_sent"] = None
                p["packets_received"] = None
                p["packet_loss_percent"] = None
                p["rtt_avg_ms"] = None
        for l in raw["topology"]["links"]:
            l["physical_status"] = "not_measured"
            l["status"] = "unknown"
        raw["diagnosis"] = {
            "snapshot_timestamp": ts,
            "routers_analyzed": 5,
            "finding_count": 0,
            "findings": [],
            "candidate_root_causes": [],
            "diagnosis_status": "insufficient_evidence",
            "coverage": {"routers_total": 5, "routers_collected": 3, "links_total": 5, "links_measured": 0, "syslog_events": 0},
            "measurements": raw["measurements"],
            "syslog_events": [],
            "impact_analysis": {"affected_links": []},
        }
        raw["evidence"] = []

    ctx = normalize_snapshot_to_context(raw, source_hint="live_snapshot")
    return ctx.model_copy(
        update={
            "snapshot_id": f"simulated:{fixture_id}:{ts}",
            "source_mode": "recorded_demo",
            "provenance_label": f"simulated_recovery_fixture:{fixture_id}",
            "scenario_id": fixture_id,
            "scenario_name": f"Simulated Recovery ({fixture_id})",
        }
    )
