"""RFC 9417-inspired deterministic service impact intelligence and read-only what-if engine."""

from __future__ import annotations

import copy
from collections import deque
from typing import Any

from app.diagnosis.impact_analysis import analyze_impact
from app.resolve.adapter import normalize_snapshot_to_context
from app.resolve.agent_graph import run_investigation_graph
from app.resolve.llm_client import LLMProvider, RequestBudget
from app.resolve.remediation import run_remediation_graph
from app.resolve.schemas import (
    InvestigationContext,
    NetworkService,
    NetworkStateComparison,
    RemediationProposal,
    ServiceDependency,
    ServiceImpact,
    WhatIfAssessment,
)
from app.topology import load_topology


def default_lab_services(valid_routers: set[str] | None = None) -> list[NetworkService]:
    """Return illustrative five-router lab services (never real customer services)."""
    routers = valid_routers or {r["id"].upper() for r in load_topology()["routers"]}
    candidates = [
        NetworkService(
            service_id="SVC-ENT-APP",
            name="Enterprise Application (Illustrative Lab Service)",
            source_router="R1",
            destination_router="R5",
            criticality="high",
            illustrative_lab_service=True,
            description="Illustrative end-to-end lab service from edge R1 to edge R5.",
        ),
        NetworkService(
            service_id="SVC-NET-MON",
            name="Network Monitoring (Illustrative Lab Service)",
            source_router="R1",
            destination_router="R4",
            criticality="medium",
            illustrative_lab_service=True,
            description="Illustrative telemetry/monitoring path from R1 to core R4.",
        ),
        NetworkService(
            service_id="SVC-REG-CONN",
            name="Regional Connectivity (Illustrative Lab Service)",
            source_router="R2",
            destination_router="R5",
            criticality="high",
            illustrative_lab_service=True,
            description="Illustrative regional transit service from R2 to R5.",
        ),
    ]
    return [s for s in candidates if s.source_router in routers and s.destination_router in routers]


def validate_services(services: list[NetworkService], valid_routers: set[str]) -> list[NetworkService]:
    """Validate that all service endpoints exist in the configured topology."""
    for svc in services:
        src = svc.source_router.strip().upper()
        dst = svc.destination_router.strip().upper()
        if src not in valid_routers or dst not in valid_routers:
            raise ValueError(
                f"Service {svc.service_id!r} references unknown topology endpoint(s): {src} -> {dst}"
            )
        if src == dst:
            raise ValueError(f"Service {svc.service_id!r} source and destination must differ.")
    return services


def _link_endpoints(link: dict[str, Any]) -> tuple[str, str]:
    a = str(link.get("a") or link["id"].split("-")[0]).upper()
    b = str(link.get("b") or link["id"].split("-")[1]).upper()
    return a, b


def _link_key(a: str, b: str) -> frozenset[str]:
    return frozenset((a.upper(), b.upper()))


def _classify_links(context: InvestigationContext) -> tuple[set[str], set[str], dict[str, str]]:
    """Classify physically unavailable links, BGP/degraded links, and measurement states."""
    physically_down: set[str] = set()
    bgp_or_degraded: set[str] = set()
    probe_state: dict[str, str] = {}

    measurements_by_link = {
        m.get("link"): m.get("observations") or []
        for m in context.measurements
        if isinstance(m, dict) and m.get("link")
    }

    for link in context.topology_links:
        lid = str(link["id"])
        p_status = str(link.get("physical_status") or link.get("status") or "unknown").lower()
        b_status = str(link.get("bgp_status") or "").lower()
        if p_status in {"down", "probe_unreachable", "failed"}:
            physically_down.add(lid)
        if b_status == "down" or str(link.get("status", "")).lower() in {"degraded", "suspected"}:
            bgp_or_degraded.add(lid)

        probes = [p for p in measurements_by_link.get(lid, []) if p.get("available")]
        if probes:
            if any(p.get("packet_loss_percent") == 100 for p in probes):
                # Unsuccessful ICMP probes indicate probe unreachability, NOT proof of physical failure.
                probe_state[lid] = "probe_unreachable"
                bgp_or_degraded.add(lid)
            elif any((p.get("packet_loss_percent") or 0) > 0 or (p.get("rtt_avg_ms") or 0) >= 100 for p in probes):
                probe_state[lid] = "degraded"
                bgp_or_degraded.add(lid)
            else:
                probe_state[lid] = "link_probe_ok"
        elif p_status in {"up", "probe_reachable", "observed_healthy"}:
            has_probe_ev = any(
                ev.link == lid and ev.source == "active_probe" and ev.observation == "direct_link_reachable"
                for ev in context.evidence
            )
            probe_state[lid] = "link_probe_ok" if has_probe_ev else "unknown"
        elif p_status in {"down", "failed"}:
            probe_state[lid] = "unknown"
        else:
            probe_state[lid] = "unknown"

    for finding in context.findings:
        lid = finding.get("link")
        if not lid:
            continue
        ftype = str(finding.get("type", "")).lower()
        if "interface" in ftype:
            physically_down.add(str(lid))
        elif "bgp" in ftype or "prefix" in ftype or "probe" in ftype:
            bgp_or_degraded.add(str(lid))

    for ev in context.evidence:
        if not ev.link:
            continue
        if ev.source == "interface" and (ev.observation or "").lower() in {"down", "lowerlayerdown"}:
            physically_down.add(ev.link)
        elif ev.source in {"bgp", "bgp_config"} and (ev.observation or "").lower() in {"idle", "active", "down", "remote_as_mismatch"}:
            bgp_or_degraded.add(ev.link)

    return physically_down, bgp_or_degraded, probe_state


def _connected_components(routers: set[str], available_edges: dict[str, set[str]]) -> list[list[str]]:
    unseen = set(routers)
    components: list[list[str]] = []
    while unseen:
        start = sorted(unseen)[0]
        unseen.remove(start)
        comp = {start}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            for nxt in sorted(available_edges.get(cur, set())):
                if nxt in unseen:
                    unseen.remove(nxt)
                    comp.add(nxt)
                    queue.append(nxt)
        components.append(sorted(comp))
    components.sort(key=lambda c: (-len(c), c[0]))
    return components


def _simple_paths(
    src: str,
    dst: str,
    available_edges: dict[str, set[str]],
    *,
    max_paths: int = 8,
) -> list[list[str]]:
    """Find deterministic shortest-first simple paths between src and dst."""
    paths: list[list[str]] = []
    queue: deque[list[str]] = deque([[src]])
    while queue and len(paths) < max_paths:
        path = queue.popleft()
        node = path[-1]
        if node == dst:
            paths.append(path)
            continue
        for nxt in sorted(available_edges.get(node, set())):
            if nxt not in path:
                queue.append([*path, nxt])
    return paths


def _path_links(path: list[str], link_lookup: dict[frozenset[str], str]) -> list[str]:
    return [link_lookup[_link_key(path[i], path[i + 1])] for i in range(len(path) - 1)]


def analyze_service_impact(
    context: InvestigationContext,
    services: list[NetworkService] | None = None,
) -> dict[str, Any]:
    """Compute deterministic RFC 9417-inspired topology and service impact."""
    valid_routers = context.valid_router_ids()
    active_services = validate_services(
        services if services is not None else default_lab_services(valid_routers),
        valid_routers,
    )

    physically_down, bgp_or_degraded, probe_state = _classify_links(context)

    available_edges: dict[str, set[str]] = {r: set() for r in valid_routers}
    link_lookup: dict[frozenset[str], str] = {}
    for link in context.topology_links:
        lid = str(link["id"])
        a, b = _link_endpoints(link)
        link_lookup[_link_key(a, b)] = lid
        if lid not in physically_down:
            available_edges[a].add(b)
            available_edges[b].add(a)

    components = _connected_components(valid_routers, available_edges)
    largest_size = len(components[0]) if components else 0
    isolated_routers = sorted(
        r for comp in components if len(comp) < largest_size or len(comp) == 1 and len(valid_routers) > 1
        for r in comp
    )

    # Reuse existing topology impact baseline for backward compatibility.
    baseline_impact = analyze_impact(context.candidate_root_causes)

    dependencies: list[ServiceDependency] = []
    impacts: list[ServiceImpact] = []
    alternate_paths_map: dict[str, list[list[str]]] = {}
    redundant_count = 0

    for svc in active_services:
        paths = _simple_paths(svc.source_router.upper(), svc.destination_router.upper(), available_edges)
        primary = paths[0] if paths else []
        alternates = paths[1:] if len(paths) > 1 else []
        if alternates:
            redundant_count += 1
        alternate_paths_map[svc.service_id] = alternates

        dependencies.append(
            ServiceDependency(
                service_id=svc.service_id,
                required_routers=sorted({r for p in paths for r in p}),
                candidate_paths=paths,
                primary_path=primary,
                alternate_paths=alternates,
                redundant_paths_count=len(alternates),
            )
        )

        if not primary:
            impacts.append(
                ServiceImpact(
                    service_id=svc.service_id,
                    service_name=svc.name,
                    source_router=svc.source_router,
                    destination_router=svc.destination_router,
                    state="potentially_unreachable",
                    physical_path_available=False,
                    bgp_control_plane_healthy=False,
                    observed_reachability="unknown",
                    active_path=[],
                    alternate_paths=[],
                    reason=f"No physical path exists between {svc.source_router} and {svc.destination_router}.",
                )
            )
            continue

        # Check links along best path (and whether any path has healthy BGP & probes)
        links_on_primary = _path_links(primary, link_lookup)
        bgp_healthy_on_path = not any(lid in bgp_or_degraded for lid in links_on_primary)
        clean_path = next(
            (
                p for p in paths
                if not any(lid in bgp_or_degraded for lid in _path_links(p, link_lookup))
            ),
            None,
        )
        effective_path = clean_path or primary
        effective_links = _path_links(effective_path, link_lookup)
        effective_bgp_ok = not any(lid in bgp_or_degraded for lid in effective_links)

        # Individual link probes never establish verified end-to-end service reachability.
        link_probes = [probe_state.get(lid, "unknown") for lid in effective_links]
        if any(p in {"degraded", "probe_unreachable"} for p in link_probes):
            obs_reach = "degraded"
        else:
            obs_reach = "unknown"

        if not effective_bgp_ok or obs_reach == "degraded" or (bgp_or_degraded and not clean_path):
            svc_state = "degraded"
            reason = (
                f"Physical path {' -> '.join(effective_path)} is available, but BGP or probe degradation "
                f"affects the path."
            )
        elif bgp_or_degraded and clean_path:
            svc_state = "potentially_available"
            reason = (
                f"Primary/direct link degraded; alternate path {' -> '.join(effective_path)} is available "
                "(end-to-end reachability remains unknown until verified)."
            )
        else:
            svc_state = "potentially_available"
            reason = (
                f"Physical path {' -> '.join(effective_path)} is available; individual link probes do not "
                "establish end-to-end service reachability (status: unknown)."
            )

        impacts.append(
            ServiceImpact(
                service_id=svc.service_id,
                service_name=svc.name,
                source_router=svc.source_router,
                destination_router=svc.destination_router,
                state=svc_state,  # type: ignore[arg-type]
                physical_path_available=True,
                bgp_control_plane_healthy=effective_bgp_ok and bgp_healthy_on_path,
                observed_reachability=obs_reach,  # type: ignore[arg-type]
                active_path=effective_path,
                alternate_paths=[p for p in paths if p != effective_path],
                reason=reason,
            )
        )

    redundancy_score = round(redundant_count / len(active_services), 4) if active_services else 1.0
    affected_links = sorted(physically_down | bgp_or_degraded)

    return {
        "connected_components": components,
        "isolated_routers": isolated_routers,
        "affected_links": affected_links,
        "physically_down_links": sorted(physically_down),
        "bgp_or_degraded_links": sorted(bgp_or_degraded),
        "alternate_paths": alternate_paths_map,
        "redundancy_score": redundancy_score,
        "service_dependencies": dependencies,
        "service_impacts": impacts,
        "baseline_topology_impact": baseline_impact,
    }


def _simulate_post_remediation_copy(
    context: InvestigationContext,
    proposal: RemediationProposal,
) -> tuple[InvestigationContext, str | None, bool]:
    """Return a deep-copied hypothetical context simulating only the specific supported intervention."""
    hypothetical = copy.deepcopy(context)
    target_link = proposal.target_interface_or_peer
    valid_links = hypothetical.valid_link_ids()
    if target_link not in valid_links:
        return hypothetical, None, False

    cat = proposal.fault_category.lower()
    steps_text = " ".join(proposal.recommended_steps).lower()

    if proposal.status == "escalated_physical_inspection" or "interface" in cat or "physical" in cat:
        # Physical/interface restoration restores L1 path in the hypothetical copy, NOT BGP automatically.
        for link in hypothetical.topology_links:
            if link.get("id") == target_link:
                link["physical_status"] = "up"
                link["status"] = "degraded"
                link["bgp_status"] = "down"
        hypothetical.findings = [
            f for f in hypothetical.findings
            if not (f.get("link") == target_link and "interface" in str(f.get("type", "")).lower())
        ]
        hypothetical.evidence = [
            ev for ev in hypothetical.evidence
            if not (ev.link == target_link and ev.source == "interface")
        ]
        hypothetical.measurements = [
            m for m in hypothetical.measurements if m.get("link") != target_link
        ]
        return hypothetical, target_link, True

    if proposal.status == "proposed" and (
        "bgp" in cat or "remote_as" in cat or "prefix" in cat or "bgp" in steps_text
    ):
        # BGP correction clears BGP fault in hypothetical copy, WITHOUT fabricating live probes.
        for link in hypothetical.topology_links:
            if link.get("id") == target_link:
                link["bgp_status"] = "up"
                if link.get("status") == "degraded":
                    link["status"] = "potentially_available"
        hypothetical.findings = [
            f for f in hypothetical.findings
            if not (f.get("link") == target_link and ("bgp" in str(f.get("type", "")).lower() or "prefix" in str(f.get("type", "")).lower()))
        ]
        hypothetical.evidence = [
            ev for ev in hypothetical.evidence
            if not (ev.link == target_link and ev.source in {"bgp", "bgp_config"})
        ]
        return hypothetical, target_link, True

    return hypothetical, target_link, False


def run_what_if_assessment(
    context: InvestigationContext,
    proposal: RemediationProposal | None,
    *,
    services: list[NetworkService] | None = None,
) -> WhatIfAssessment:
    """Estimate hypothetical post-remediation state on a deep copy without mutating inputs."""
    current = analyze_service_impact(context, services=services)

    if proposal is None or proposal.status in {"abstained_no_fault", "abstained_insufficient_evidence"}:
        comparison = NetworkStateComparison(
            current_connected_components=current["connected_components"],
            predicted_connected_components=current["connected_components"],
            current_isolated_routers=current["isolated_routers"],
            predicted_isolated_routers=current["isolated_routers"],
            current_affected_links=current["affected_links"],
            predicted_affected_links=current["affected_links"],
            current_alternate_paths=current["alternate_paths"],
            predicted_alternate_paths=current["alternate_paths"],
            current_redundancy_score=current["redundancy_score"],
            predicted_redundancy_score=current["redundancy_score"],
            current_service_impacts=current["service_impacts"],
            predicted_service_impacts=current["service_impacts"],
        )
        return WhatIfAssessment(
            proposal_status=proposal.status if proposal else "abstained_insufficient_evidence",
            target_link=None,
            intervention_simulated=False,
            comparison=comparison,
            assumptions=["No intervention was simulated because no supported remediation proposal exists."],
            limitations="Read-only assessment; current network state is unchanged.",
            summary="No what-if intervention simulated; current topology and service impact remain unchanged.",
        )

    hypothetical_ctx, target_link, simulated = _simulate_post_remediation_copy(context, proposal)
    predicted = analyze_service_impact(hypothetical_ctx, services=services)

    assumptions = [
        "A proposed interface restoration does NOT automatically imply BGP session recovery.",
        "A proposed BGP correction does NOT automatically imply verified end-to-end service reachability.",
        "Fresh post-intervention telemetry is required to confirm any predicted improvement.",
    ]
    if proposal.status == "escalated_physical_inspection" and simulated:
        assumptions.insert(0, f"Assumes authorized operator restores physical/L1 connectivity on {target_link}.")
    elif proposal.status == "proposed" and simulated:
        assumptions.insert(0, f"Assumes authorized operator corrects control-plane/BGP state on {target_link}.")

    comparison = NetworkStateComparison(
        current_connected_components=current["connected_components"],
        predicted_connected_components=predicted["connected_components"],
        current_isolated_routers=current["isolated_routers"],
        predicted_isolated_routers=predicted["isolated_routers"],
        current_affected_links=current["affected_links"],
        predicted_affected_links=predicted["affected_links"],
        current_alternate_paths=current["alternate_paths"],
        predicted_alternate_paths=predicted["alternate_paths"],
        current_redundancy_score=current["redundancy_score"],
        predicted_redundancy_score=predicted["redundancy_score"],
        current_service_impacts=current["service_impacts"],
        predicted_service_impacts=predicted["service_impacts"],
    )
    summary = (
        f"Simulated what-if for {target_link} ({proposal.status}): "
        f"isolated routers {len(current['isolated_routers'])} -> {len(predicted['isolated_routers'])}, "
        f"redundancy score {current['redundancy_score']} -> {predicted['redundancy_score']}."
    )
    return WhatIfAssessment(
        proposal_status=proposal.status,
        target_link=target_link,
        intervention_simulated=simulated,
        comparison=comparison,
        assumptions=assumptions,
        limitations=(
            "SIMULATED WHAT-IF ESTIMATE ONLY: based on topology graph analysis over a copied snapshot; "
            "does not prove live forwarding, BGP convergence, or end-to-end reachability."
        ),
        summary=summary,
    )


def run_resolve_pipeline(
    *,
    raw_payload: dict[str, Any] | None = None,
    context: InvestigationContext | None = None,
    source_hint: str | None = None,
    provider: LLMProvider | None = None,
    budget: RequestBudget | None = None,
    services: list[NetworkService] | None = None,
) -> dict[str, Any]:
    """Execute Investigation -> Validated Remediation -> Deterministic Impact -> What-If Assessment."""
    if context is None:
        if raw_payload is None:
            raise ValueError("Either 'context' or 'raw_payload' must be provided.")
        context = normalize_snapshot_to_context(raw_payload, source_hint=source_hint)

    shared_budget = budget or RequestBudget(max_calls=2, max_total_tokens=12000)
    inv_state = run_investigation_graph(context=context, provider=provider, budget=shared_budget)
    investigation = inv_state["investigation_result"]

    rem_state = run_remediation_graph(
        context=context,
        investigation=investigation,
        provider=provider,
        budget=shared_budget,
    )
    proposal = rem_state.get("proposal")

    impact = analyze_service_impact(context, services=services)
    what_if = run_what_if_assessment(context, proposal, services=services)

    return {
        "context": context,
        "investigation": investigation,
        "proposal": proposal,
        "abstention_status": rem_state.get("abstention_status"),
        "abstention_reason": rem_state.get("abstention_reason"),
        "service_impact": impact,
        "what_if_assessment": what_if,
        "deterministic_baseline": inv_state.get("deterministic_baseline"),
        "provider_telemetry": {
            "investigation": inv_state.get("provider_telemetry"),
            "remediation": rem_state.get("provider_telemetry"),
            "budget": {
                "calls_used": shared_budget.calls_used,
                "max_calls": shared_budget.max_calls,
                "tokens_used": shared_budget.tokens_used,
                "max_total_tokens": shared_budget.max_total_tokens,
            },
        },
    }
