import { loadDemoScenario } from './demoScenarios.js';
import { fetchLiveSnapshot, validateLiveSnapshot } from './liveApi.js';

export function liveInvestigation(data) {
  validateLiveSnapshot(data);
  return {
    scenario: { id: 'live_network', name: 'Live network investigation', mode: 'live', simulated: false },
    telemetry: { collected_at: data.observed_at, routers: data.routers.map(router => ({ router: router.id, healthy_collection: router.collection_ok, status: router.status, findings_count: router.findings_count })) },
    topology: data.topology,
    diagnosis: data.diagnosis,
    evidence: data.evidence.map(item => ({ ...item, source: item.evidence_source || 'stored_telemetry', timestamp: data.observed_at })),
    incidents: data.incidents,
    provenance: { source: 'live', kind: data.provenance, observed_at: data.observed_at, served_at: data.served_at, freshness: data.freshness, incidents_total: data.incidents_total },
  };
}
export async function runInvestigation({ source, scenarioId, endpoint, user, signal, currentUid, demoLoader = loadDemoScenario, liveLoader = fetchLiveSnapshot, now = () => new Date().toISOString() }) {
  const startedAt = now();
  let snapshot;
  if (source === 'demo') snapshot = await demoLoader(scenarioId, { signal });
  else if (source === 'live') snapshot = liveInvestigation(await liveLoader({ endpoint, user, signal, currentUid }));
  else throw new Error('Choose a supported investigation source.');
  signal?.throwIfAborted();
  if (currentUid && currentUid() !== user?.uid) throw new Error('Your session changed. Start a new investigation.');
  // Detach the result from subsequent loader/polling updates. Only this result is saved.
  const result = JSON.parse(JSON.stringify(snapshot));
  result.investigation = { started_at: startedAt, completed_at: now(), operation: source === 'demo' ? 'review_recorded_diagnosis' : 'diagnose_stored_telemetry', limitation: 'Suspected causes require verification. No new telemetry collection or fault control was performed.' };
  return result;
}

export function relatedContext(snapshot, selection) {
  const findings = snapshot.diagnosis.findings;
  const causes = snapshot.diagnosis.candidate_root_causes;
  const evidence = snapshot.evidence || [];
  if (!selection) return { findings, causes, evidence };
  const isRouter = selection.kind === 'router';
  const linkId = cause => cause.suspected_link || cause.candidate_link;
  const relatedCauses = causes.filter(cause => isRouter ? linkId(cause)?.split('-').includes(selection.id) : linkId(cause) === selection.id);
  const relatedFindings = findings.filter(item => isRouter ? item.router?.toUpperCase() === selection.id : item.link === selection.id || relatedCauses.some(cause => cause.observations?.some(observation => observation.router === item.router && observation.neighbor === item.neighbor)));
  const cited = new Set([...relatedFindings, ...relatedCauses].flatMap(item => item.evidence_ids || []));
  const relatedEvidence = evidence.filter(item => cited.has(item.id) || (isRouter ? item.router?.toUpperCase() === selection.id : item.link === selection.id || relatedFindings.some(finding => finding.router === item.router && finding.neighbor === item.neighbor && finding.type === item.type)));
  return { findings: relatedFindings, causes: relatedCauses, evidence: relatedEvidence };
}
export function investigativeSteps(snapshot, context) {
  const types = context.findings.map(item => String(item.type).toLowerCase());
  const steps = ['Compare the observation time with the incident window before drawing conclusions.'];
  if (types.some(type => type.includes('collection') || type.includes('parsed'))) steps.push('Ask an authorized operator to verify collection completeness before ruling out faults.');
  if (types.some(type => type.includes('interface') || type.includes('link'))) steps.push('Verify interface state at both endpoints and correlate it with the recorded routing symptoms.');
  if (types.some(type => type.includes('bgp') || type.includes('prefix'))) steps.push('Compare BGP peer state and intended peer configuration at both endpoints; a BGP symptom alone does not confirm a physical failure.');
  if (!context.findings.length) steps.push('No matching findings are recorded. Check coverage and independent reachability evidence; this does not establish network health.');
  if (snapshot.scenario.mode === 'live') steps.push('Request fresh telemetry through the authorized operator workflow if the stored snapshot is stale or incomplete.');
  steps.push('Confirm competing hypotheses with independent observations before making any network changes.');
  return steps;
}

export function evidenceCoverageAnalysis(snapshot, selection) {
  const context = relatedContext(snapshot, selection);
  const links = (snapshot.topology?.links || []).filter(link => !selection || (selection.kind === 'link' ? link.id === selection.id : [link.a, link.b].some(node => node?.toUpperCase() === selection.id)));
  const measurements = snapshot.diagnosis?.measurements || [];
  const measurementByLink = new Map(measurements.map(item => [item.link, item.observations || []]));
  const contradictions = [];

  for (const link of links) {
    const probes = measurementByLink.get(link.id) || [];
    const linkFindings = context.findings.filter(item => item.link === link.id);
    const linkCauses = context.causes.filter(cause => (cause.suspected_link || cause.candidate_link) === link.id);
    const linkEvidence = context.evidence.filter(item => item.link === link.id);
    const physicalOk = ['up', 'probe_reachable', 'observed_healthy'].includes(link.physical_status) || link.status === 'observed_healthy' || linkEvidence.some(item => item.observation === 'direct_link_reachable') || (probes.length > 0 && probes.every(probe => probe.available && probe.packet_loss_percent === 0));
    const hasRoutingFault = link.bgp_status === 'down' || linkFindings.some(item => String(item.type || '').toLowerCase().includes('bgp') || String(item.type || '').toLowerCase().includes('prefix')) || linkCauses.some(cause => String(cause.type || '').toLowerCase().includes('bgp'));

    if (physicalOk && hasRoutingFault) {
      contradictions.push({
        id: `${link.id}-l1-l3-split`,
        link: link.id,
        severity: 'high',
        title: `${link.id}: Physical path healthy while BGP fails`,
        summary: 'Direct interface/probe checks show physical reachability, contradicting the BGP session or configuration failure on the same link.',
        signals: ['Physical: reachable (0% loss)', 'Control plane: BGP / routing alert'],
      });
    }

    const availableProbes = probes.filter(probe => probe.available);
    if (availableProbes.length >= 2) {
      const zeroLoss = availableProbes.some(probe => probe.packet_loss_percent === 0);
      const hasLoss = availableProbes.some(probe => (probe.packet_loss_percent ?? 0) > 0);
      if (zeroLoss && hasLoss) {
        contradictions.push({
          id: `${link.id}-probe-asymmetry`,
          link: link.id,
          severity: 'medium',
          title: `${link.id}: Directional probe asymmetry`,
          summary: 'One probe direction succeeded with 0% loss while the reverse direction experienced packet loss.',
          signals: availableProbes.map(probe => `${String(probe.router).toUpperCase()}→${String(probe.target).toUpperCase()}: ${probe.packet_loss_percent ?? '—'}% loss`),
        });
      }
    }
  }

  const routers = snapshot.telemetry?.routers || [];
  const diagCoverage = snapshot.diagnosis?.coverage;
  const routersTotal = diagCoverage?.routers_total ?? routers.length;
  const routersCollected = diagCoverage?.routers_collected ?? routers.filter(router => router.healthy_collection === true).length;
  const incompleteRouters = routers.filter(router => router.healthy_collection !== true).map(router => router.router.toUpperCase());

  const allLinks = snapshot.topology?.links || [];
  const linksTotal = diagCoverage?.links_total ?? allLinks.length;
  const measuredLinksCount = diagCoverage?.links_measured ?? allLinks.filter(link => link.physical_status !== 'not_measured' && link.physical_status !== 'unknown').length;
  const unmeasuredLinks = allLinks.filter(link => link.physical_status === 'not_measured' || link.physical_status === 'unknown').map(link => link.id);

  const missingProbes = [];
  for (const item of measurements) {
    for (const probe of item.observations || []) {
      if (!probe.available) {
        missingProbes.push(`${item.link} (${String(probe.router).toUpperCase()}→${String(probe.target).toUpperCase()})`);
      }
    }
  }

  const syslogEvents = diagCoverage?.syslog_events ?? snapshot.diagnosis?.syslog_events?.length ?? 0;
  const gaps = [];
  if (incompleteRouters.length) gaps.push(`Incomplete router collection: ${incompleteRouters.join(', ')}`);
  if (unmeasuredLinks.length) gaps.push(`Links without usable physical probe status: ${unmeasuredLinks.join(', ')}`);
  if (missingProbes.length) gaps.push(`Unavailable probe directions (${missingProbes.length}): ${missingProbes.slice(0, 4).join(', ')}${missingProbes.length > 4 ? '…' : ''}`);
  if (!context.evidence.length) gaps.push('No supporting evidence items recorded in this context; missing evidence is not proof of health.');

  const totalChecks = routersTotal + linksTotal;
  const completedChecks = routersCollected + measuredLinksCount;
  const coveragePercent = totalChecks > 0 ? Math.round((completedChecks / totalChecks) * 100) : 0;

  return {
    contradictions,
    coverage: {
      routersCollected,
      routersTotal,
      linksMeasured: measuredLinksCount,
      linksTotal,
      syslogEvents,
      coveragePercent,
      gaps,
    },
  };
}
