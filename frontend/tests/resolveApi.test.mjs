import test from 'node:test';
import assert from 'node:assert/strict';

import {
  assignResolveOperator,
  buildTopologyStateFromRun,
  createResolveRun,
  recordResolveIntervention,
  resolveBaseUrl,
  submitResolveDecision,
  validateResolveRun,
  verifyResolveRecovery,
} from '../src/services/resolveApi.js';

function sampleRun(overrides = {}) {
  return {
    run_id: 'RES-123456',
    owner_uid: 'uid-1',
    state: 'PROPOSAL_READY',
    snapshot_id: 'demo:bgp_failure:2026-10-24T11:00:15Z',
    observation_timestamp: '2026-10-24T11:00:15Z',
    topology_version: '1',
    source_mode: 'recorded_demo',
    scenario_id: 'bgp_failure',
    proposal_revision: 1,
    context_snapshot: {
      topology_links: [
        { id: 'R1-R2', a: 'R1', b: 'R2', physical_status: 'up' },
        { id: 'R2-R4', a: 'R2', b: 'R4', physical_status: 'up' },
      ],
      routers: [{ id: 'R1' }, { id: 'R2' }, { id: 'R4' }],
    },
    investigation: { summary: 'BGP remote AS mismatch', hypotheses: [] },
    proposal: {
      advisory_mode: 'READ_ONLY_ADVISORY',
      execution_permitted: false,
      status: 'proposed',
      target_router: 'R2',
      target_interface_or_peer: 'R2-R4',
    },
    service_impact: {
      affected_links: ['R2-R4'],
      physically_down_links: [],
      isolated_routers: [],
      service_impacts: [],
    },
    what_if_assessment: {
      intervention_simulated: true,
      comparison: {
        current_affected_links: ['R2-R4'],
        predicted_affected_links: [],
        current_isolated_routers: [],
        predicted_isolated_routers: [],
      },
    },
    audit_trail: [],
    ...overrides,
  };
}

test('resolveBaseUrl enforces HTTPS or loopback HTTP and rejects credentials', () => {
  assert.equal(resolveBaseUrl('/api', 'https://app.example'), 'https://app.example/api');
  assert.equal(resolveBaseUrl('http://127.0.0.1:5000/api'), 'http://127.0.0.1:5000/api');
  assert.throws(() => resolveBaseUrl('http://api.example.com/api'));
  assert.throws(() => resolveBaseUrl('https://user:pass@api.example.com/api'));
});

test('validateResolveRun rejects unsafe execution_permitted=true proposals', () => {
  const valid = validateResolveRun(sampleRun());
  assert.equal(valid.run_id, 'RES-123456');

  assert.throws(() =>
    validateResolveRun(
      sampleRun({
        proposal: {
          advisory_mode: 'READ_ONLY_ADVISORY',
          execution_permitted: true,
        },
      }),
    ),
  );
});

test('createResolveRun sends bearer token, idempotency_key, and rejects session change', async () => {
  const calls = [];
  const user = { uid: 'uid-1', async getIdToken() { return 'tok-123'; } };
  const fetcher = async (url, init) => {
    calls.push({ url, init });
    return {
      ok: true,
      status: 201,
      async json() {
        return sampleRun();
      },
    };
  };

  const run = await createResolveRun({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    source: 'demo',
    scenarioId: 'bgp_failure',
    idempotencyKey: 'idem-abc',
    fetcher,
  });
  assert.equal(run.run_id, 'RES-123456');
  assert.equal(calls[0].init.headers.Authorization, 'Bearer tok-123');
  assert.equal(JSON.parse(calls[0].init.body).idempotency_key, 'idem-abc');

  await assert.rejects(
    submitResolveDecision({
      baseUrl: 'http://127.0.0.1:5000/api',
      user,
      runId: 'RES-123456',
      decision: 'approved',
      proposalRevision: 1,
      fetcher,
      currentUid: () => 'uid-other',
    }),
    /session changed/i,
  );
});

test('buildTopologyStateFromRun supplies ports, preserves unknown/unaffected links, and matches LiveTopology3D contract', () => {
  const run = sampleRun({
    context_snapshot: {
      topology_links: [
        { id: 'R1-R2', a: 'R1', b: 'R2', physical_status: 'down' },
        { id: 'R1-R3', a: 'R1', b: 'R3', physical_status: 'unknown' },
        { id: 'R2-R4', a: 'R2', b: 'R4', physical_status: 'up' },
      ],
      routers: [{ id: 'R1' }, { id: 'R2' }, { id: 'R3' }, { id: 'R4' }],
      findings: [{ router: 'R2', link: 'R2-R4', type: 'bgp_session_down' }],
    },
    service_impact: {
      affected_links: ['R1-R2', 'R2-R4'],
      physically_down_links: ['R1-R2'],
      isolated_routers: [],
      service_impacts: [],
    },
    what_if_assessment: {
      intervention_simulated: true,
      target_link: 'R2-R4',
      comparison: {
        current_affected_links: ['R1-R2', 'R2-R4'],
        predicted_affected_links: ['R1-R2'],
        current_isolated_routers: [],
        predicted_isolated_routers: [],
      },
    },
  });

  const current = buildTopologyStateFromRun(run, { mode: 'current' });
  const predicted = buildTopologyStateFromRun(run, { mode: 'predicted' });

  // LiveTopology3D contract checks
  assert.equal(current.isStale, false);
  assert.ok(Array.isArray(current.changedIds));
  assert.ok(Array.isArray(current.routerStates.R1.ports));
  assert.equal(current.routerStates.R1.ports.length, 2);
  assert.deepEqual(
    current.routerStates.R1.ports.find((p) => p.peer === 'R2'),
    { peer: 'R2', tone: 'down' },
  );
  // Unknown physical_status must remain unknown, never invented as 'up'
  assert.equal(current.linkStates['R1-R3'].state, 'unknown');
  assert.deepEqual(
    current.routerStates.R1.ports.find((p) => p.peer === 'R3'),
    { peer: 'R3', tone: 'unknown' },
  );

  // Predicted view clears target R2-R4, preserves unaffected down link R1-R2, and keeps R1-R3 unknown
  assert.equal(current.linkStates['R2-R4'].state, 'bgp_amber');
  assert.equal(predicted.linkStates['R2-R4'].state, 'healthy');
  assert.equal(predicted.linkStates['R1-R2'].state, 'broken');
  assert.equal(predicted.linkStates['R1-R3'].state, 'unknown');
  assert.equal(predicted.isPredicted, true);

  const verifiedRun = sampleRun({
    context_snapshot: run.context_snapshot,
    verification_result: {
      outcome: 'RECOVERY_CONFIRMED',
      simulated: true,
      recovered_links: ['R2-R4'],
      unresolved_links: [],
      checks: [{ target: 'R2-R4', status: 'PASS' }],
      after_service_impact: {
        affected_links: [],
        physically_down_links: [],
        isolated_routers: [],
      },
    },
  });
  const verified = buildTopologyStateFromRun(verifiedRun, { mode: 'verified' });
  assert.equal(verified.linkStates['R2-R4'].state, 'healthy');
  assert.equal(verified.linkStates['R2-R4'].label, 'Simulated recovery');
  assert.equal(verified.linkStates['R1-R2'].label, 'Unaffected (observed)');
  assert.equal(verified.linkStates['R1-R3'].state, 'unknown');
  assert.equal(verified.isSimulatedVerification, true);

  // INSUFFICIENT_EVIDENCE must NOT label links as Verified healthy
  const insufficientRun = sampleRun({
    context_snapshot: run.context_snapshot,
    verification_result: {
      outcome: 'INSUFFICIENT_EVIDENCE',
      simulated: true,
      recovered_links: [],
      unresolved_links: ['R2-R4'],
      checks: [{ target: 'R2-R4', status: 'UNKNOWN' }],
      after_service_impact: {
        affected_links: ['R2-R4'],
        physically_down_links: [],
        isolated_routers: [],
      },
    },
  });
  const insufficientTopo = buildTopologyStateFromRun(insufficientRun, { mode: 'verified' });
  assert.equal(insufficientTopo.linkStates['R2-R4'].state, 'unknown');
  assert.equal(insufficientTopo.linkStates['R2-R4'].label, 'Verification unknown');
  assert.notEqual(insufficientTopo.linkStates['R1-R2'].label, 'Verified healthy');
});

test('verifyResolveRecovery posts verification mode and fixtureId', async () => {
  const calls = [];
  const user = { uid: 'uid-1', async getIdToken() { return 'tok-123'; } };
  const fetcher = async (url, init) => {
    calls.push({ url, init });
    return {
      ok: true,
      status: 200,
      async json() {
        return sampleRun({ state: 'RESOLVED' });
      },
    };
  };
  const updated = await verifyResolveRecovery({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    runId: 'RES-123456',
    mode: 'simulated',
    fixtureId: 'bgp_recovery',
    proposalRevision: 1,
    fetcher,
  });
  assert.equal(updated.state, 'RESOLVED');
  assert.match(calls[0].url, /\/resolve\/runs\/RES-123456\/verify$/);
  assert.equal(JSON.parse(calls[0].init.body).fixture_id, 'bgp_recovery');
});

test('complete integrated Resolve workflow sends expected payloads from creation through verification', async () => {
  const requests = [];
  const user = { uid: 'uid-1', async getIdToken() { return 'tok-123'; } };
  const states = ['PROPOSAL_READY', 'APPROVED', 'AWAITING_OPERATOR', 'AWAITING_VERIFICATION', 'RESOLVED'];
  let step = 0;

  const fetcher = async (url, init) => {
    requests.push({ url, body: JSON.parse(init.body) });
    const state = states[step];
    step += 1;
    return {
      ok: true,
      status: step === 1 ? 201 : 200,
      async json() {
        return sampleRun({ state });
      },
    };
  };

  const created = await createResolveRun({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    source: 'demo',
    scenarioId: 'bgp_failure',
    idempotencyKey: 'idem-flow-1',
    fetcher,
  });
  assert.equal(created.state, 'PROPOSAL_READY');

  const approved = await submitResolveDecision({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    runId: created.run_id,
    decision: 'approved',
    proposalRevision: created.proposal_revision,
    notes: 'Approved advisory',
    fetcher,
  });
  assert.equal(approved.state, 'APPROVED');

  const assigned = await assignResolveOperator({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    runId: created.run_id,
    operatorUid: 'uid-1',
    fetcher,
  });
  assert.equal(assigned.state, 'AWAITING_OPERATOR');

  const intervened = await recordResolveIntervention({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    runId: created.run_id,
    completionNotes: 'Fixed BGP remote-as',
    fetcher,
  });
  assert.equal(intervened.state, 'AWAITING_VERIFICATION');

  const verified = await verifyResolveRecovery({
    baseUrl: 'http://127.0.0.1:5000/api',
    user,
    runId: created.run_id,
    mode: 'simulated',
    fixtureId: 'bgp_recovery',
    proposalRevision: created.proposal_revision,
    fetcher,
  });
  assert.equal(verified.state, 'RESOLVED');

  assert.equal(requests[0].body.scenario_id, 'bgp_failure');
  assert.equal(requests[1].body.decision, 'approved');
  assert.equal(requests[2].body.operator_uid, 'uid-1');
  assert.equal(requests[3].body.completion_notes, 'Fixed BGP remote-as');
  assert.equal(requests[4].body.mode, 'simulated');
  assert.equal(requests[4].body.fixture_id, 'bgp_recovery');
});
