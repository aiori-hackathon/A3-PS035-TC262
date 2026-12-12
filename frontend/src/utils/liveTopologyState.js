import { freshness } from '../services/liveApi.js';

export const ROUTER_LAYOUT = {
  R1: { pos3d: [-2.4, 0, -1.1], pos2d: [120, 112], ports: ['R2', 'R3'] },
  R2: { pos3d: [0.0, 0, -1.85], pos2d: [310, 72], ports: ['R1', 'R4'] },
  R3: { pos3d: [-2.4, 0, 1.35], pos2d: [120, 244], ports: ['R1', 'R4'] },
  R4: { pos3d: [2.25, 0, -0.35], pos2d: [476, 142], ports: ['R2', 'R3', 'R5'] },
  R5: { pos3d: [2.25, 0, 1.75], pos2d: [476, 264], ports: ['R4'] },
};

function findingMatchesLink(finding, link) {
  const endpoints = new Set([link.a?.toUpperCase(), link.b?.toUpperCase()]);
  const router = finding.router?.toUpperCase();
  if (finding.link === link.id) return true;
  if (router && endpoints.has(router)) {
    const msg = `${finding.message || ''} ${finding.neighbor || ''}`.toUpperCase();
    const other = router === link.a?.toUpperCase() ? link.b?.toUpperCase() : link.a?.toUpperCase();
    if (other && msg.includes(other)) return true;
    if (link.subnet && msg.includes(link.subnet.split('.').slice(0, 3).join('.'))) return true;
  }
  return false;
}

export function deriveLiveTopologyState(snapshot, previous = null, now = Date.now()) {
  if (!snapshot || !Array.isArray(snapshot.routers) || !Array.isArray(snapshot.topology?.links)) {
    return null;
  }
  const findings = snapshot.diagnosis?.findings || [];
  const causes = snapshot.diagnosis?.candidate_root_causes || [];
  const measurements = snapshot.diagnosis?.measurements || [];
  const measurementByLink = new Map(measurements.map(m => [m.link, m.observations || []]));

  const linkStates = {};
  for (const link of snapshot.topology.links) {
    const linkFindings = findings.filter(f => findingMatchesLink(f, link));
    const linkCauses = causes.filter(c => (c.candidate_link || c.suspected_link) === link.id);
    const probes = measurementByLink.get(link.id) || [];

    const hasInterfaceFailure =
      link.physical_status === 'probe_unreachable' ||
      linkFindings.some(f => /interface_down|link_down/i.test(String(f.type || ''))) ||
      (probes.some(p => p.available && p.packet_loss_percent === 100));

    const hasBgpIssue =
      linkFindings.some(f => /bgp|prefix/i.test(String(f.type || ''))) ||
      linkCauses.some(c => /bgp/i.test(String(c.assessment || c.type || '')));

    const hasPacketLoss =
      link.physical_status === 'probe_packet_loss' ||
      probes.some(p => p.available && (p.packet_loss_percent ?? 0) > 0 && (p.packet_loss_percent ?? 0) < 100);

    const hasMissingPhysical =
      link.physical_status === 'not_measured' || link.physical_status === 'unknown';

    let state = 'healthy';
    let label = 'Healthy';
    if (hasInterfaceFailure) {
      state = 'broken';
      label = 'Link down.';
    } else if (hasBgpIssue && !hasMissingPhysical) {
      state = 'bgp_amber';
      label = 'BGP session down';
    } else if (hasPacketLoss) {
      state = 'bgp_amber';
      label = 'Packet loss';
    } else if (hasMissingPhysical) {
      state = hasBgpIssue ? 'bgp_amber' : 'unknown';
      label = hasBgpIssue ? 'BGP session down' : 'Unknown';
    }

    linkStates[link.id] = {
      id: link.id,
      a: link.a?.toUpperCase(),
      b: link.b?.toUpperCase(),
      state,
      label,
      physicalStatus: link.physical_status,
      findingsCount: linkFindings.length,
    };
  }

  const routerStates = {};
  for (const router of snapshot.routers) {
    const id = router.id?.toUpperCase();
    const connected = Object.values(linkStates).filter(l => l.a === id || l.b === id);
    let state = 'healthy';
    if (router.collection_ok === false || router.status === 'unknown') {
      state = 'unknown';
    } else if (connected.some(l => l.state === 'broken')) {
      state = 'broken';
    } else if (connected.some(l => l.state === 'bgp_amber') || router.findings_count > 0) {
      state = 'bgp_amber';
    } else if (connected.length > 0 && connected.every(l => l.state === 'unknown')) {
      state = 'unknown';
    }

    const ports = (ROUTER_LAYOUT[id]?.ports || []).map(peer => {
      const link = connected.find(l => l.a === peer || l.b === peer);
      const portTone = !link || link.state === 'unknown' ? 'unknown' : link.state === 'broken' ? 'down' : 'up';
      return { peer, tone: portTone };
    });

    routerStates[id] = {
      id,
      state,
      collectionOk: router.collection_ok === true,
      findingsCount: router.findings_count ?? 0,
      ports,
    };
  }

  const freshLabel = freshness(snapshot, now);
  const isStale = freshLabel !== 'Recent recorded telemetry';
  const isFreshSnapshot = Boolean(previous && snapshot.observed_at && previous.observedAt !== snapshot.observed_at);
  const changedIds = [];
  if (isFreshSnapshot) {
    for (const [id, info] of Object.entries(linkStates)) {
      if (previous.linkStates?.[id]?.state && previous.linkStates[id].state !== info.state) {
        changedIds.push(id);
      }
    }
    for (const [id, info] of Object.entries(routerStates)) {
      if (previous.routerStates?.[id]?.state && previous.routerStates[id].state !== info.state) {
        changedIds.push(id);
      }
    }
  }

  return {
    observedAt: snapshot.observed_at || null,
    freshnessLabel: freshLabel,
    isStale,
    linkStates,
    routerStates,
    changedIds,
  };
}

export function getSelectionEvidence(snapshot, selection) {
  if (!snapshot || !selection) return null;
  const findings = snapshot.diagnosis?.findings || [];
  const causes = snapshot.diagnosis?.candidate_root_causes || [];
  const measurements = snapshot.diagnosis?.measurements || [];
  const linkInfo = (snapshot.topology?.links || []).find(l => l.id === selection);

  if (linkInfo) {
    const linkFindings = findings.filter(f => findingMatchesLink(f, linkInfo));
    const linkCauses = causes.filter(c => (c.candidate_link || c.suspected_link) === linkInfo.id);
    const linkProbes = measurements.find(m => m.link === linkInfo.id)?.observations || [];
    return { kind: 'link', id: linkInfo.id, findings: linkFindings, causes: linkCauses, probes: linkProbes };
  }

  const routerId = selection.toUpperCase();
  const routerFindings = findings.filter(f => f.router?.toUpperCase() === routerId);
  const routerCauses = causes.filter(c => (c.candidate_link || c.suspected_link || '').split('-').includes(routerId));
  const routerProbes = measurements.flatMap(m => (m.observations || []).filter(p => p.router?.toUpperCase() === routerId));
  return { kind: 'router', id: routerId, findings: routerFindings, causes: routerCauses, probes: routerProbes };
}
