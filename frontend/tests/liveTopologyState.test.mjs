import test from 'node:test';
import assert from 'node:assert/strict';
import { deriveLiveTopologyState, getSelectionEvidence } from '../src/utils/liveTopologyState.js';

function makeSnapshot(overrides = {}) {
  return {
    observed_at: '2026-12-11T10:00:00Z',
    routers: [
      { id: 'R1', collection_ok: true, status: 'no_findings', findings_count: 0 },
      { id: 'R2', collection_ok: true, status: 'no_findings', findings_count: 0 },
      { id: 'R3', collection_ok: true, status: 'no_findings', findings_count: 0 },
      { id: 'R4', collection_ok: true, status: 'no_findings', findings_count: 0 },
      { id: 'R5', collection_ok: true, status: 'no_findings', findings_count: 0 },
    ],
    topology: {
      links: [
        { id: 'R1-R2', a: 'R1', b: 'R2', physical_status: 'probe_reachable', status: 'observed_healthy' },
        { id: 'R2-R4', a: 'R2', b: 'R4', physical_status: 'probe_reachable', status: 'observed_healthy' },
      ],
    },
    diagnosis: { findings: [], candidate_root_causes: [], measurements: [] },
    ...overrides,
  };
}

test('broken cable on interface failure and intact amber peers on BGP-only failure', () => {
  const brokenSnap = makeSnapshot({
    topology: {
      links: [
        { id: 'R1-R2', a: 'R1', b: 'R2', physical_status: 'probe_reachable', status: 'observed_healthy' },
        { id: 'R2-R4', a: 'R2', b: 'R4', physical_status: 'probe_unreachable', status: 'suspected' },
      ],
    },
    diagnosis: {
      findings: [{ router: 'R2', neighbor: 'R4', type: 'interface_down', severity: 'CRITICAL', message: 'eth2 down to R4' }],
      candidate_root_causes: [{ candidate_link: 'R2-R4', assessment: 'R2-R4 physical failure' }],
      measurements: [],
    },
  });
  const brokenState = deriveLiveTopologyState(brokenSnap, null, Date.parse('2026-12-11T10:01:00Z'));
  assert.equal(brokenState.linkStates['R2-R4'].state, 'broken');
  assert.equal(brokenState.routerStates.R2.ports.find(p => p.peer === 'R4').tone, 'down');
  assert.equal(brokenState.isStale, false);

  const bgpSnap = makeSnapshot({
    observed_at: '2026-12-11T10:02:00Z',
    diagnosis: {
      findings: [{ router: 'R2', neighbor: '10.0.24.2', type: 'BGP_SESSION_FAILURE', severity: 'CRITICAL', message: 'BGP to R4 Idle' }],
      candidate_root_causes: [{ candidate_link: 'R2-R4', assessment: 'BGP session failure' }],
      measurements: [],
    },
  });
  const bgpState = deriveLiveTopologyState(bgpSnap, brokenState, Date.parse('2026-12-11T10:02:30Z'));
  assert.equal(bgpState.linkStates['R2-R4'].state, 'bgp_amber');
  assert.equal(bgpState.routerStates.R2.ports.find(p => p.peer === 'R4').tone, 'up');
  assert.ok(bgpState.changedIds.includes('R2-R4'));

  // Same snapshot again -> no pulse!
  const repeatState = deriveLiveTopologyState(bgpSnap, bgpState, Date.parse('2026-12-11T10:02:40Z'));
  assert.deepEqual(repeatState.changedIds, []);
});

test('missing evidence is marked unknown, stale snapshots are flagged, and evidence extraction works', () => {
  const unknownSnap = makeSnapshot({
    observed_at: '2026-12-11T09:00:00Z',
    routers: [{ id: 'R1', collection_ok: false, status: 'unknown', findings_count: 0 }],
    topology: { links: [{ id: 'R1-R2', a: 'R1', b: 'R2', physical_status: 'not_measured', status: 'unknown' }] },
  });
  const state = deriveLiveTopologyState(unknownSnap, null, Date.parse('2026-12-11T10:00:00Z'));
  assert.equal(state.linkStates['R1-R2'].state, 'unknown');
  assert.equal(state.routerStates.R1.state, 'unknown');
  assert.equal(state.isStale, true);

  const ev = getSelectionEvidence(unknownSnap, 'R1-R2');
  assert.equal(ev.kind, 'link');
  assert.equal(ev.id, 'R1-R2');
});
