import { ROUTER_LAYOUT } from '../utils/liveTopologyState.js';

export function resolveBaseUrl(base, origin = globalThis.location?.origin || 'http://localhost') {
  if (!base?.trim()) return null;
  if (base !== '/api' && !/^https?:\/\//.test(base)) {
    throw new Error('Use /api or an absolute HTTPS API URL.');
  }
  const url = new URL(base, origin);
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if (
    (url.protocol !== 'https:' && !(local && url.protocol === 'http:')) ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    (base.startsWith('/') && base !== '/api')
  ) {
    throw new Error('Resolve API must use HTTPS (or loopback HTTP) with no credentials, query or fragment.');
  }
  return url.href.replace(/\/$/, '');
}

export function resolveConfiguration() {
  try {
    return { baseUrl: resolveBaseUrl(import.meta.env.VITE_LIVE_API_BASE_URL), error: '' };
  } catch (error) {
    return { baseUrl: null, error: error.message };
  }
}

export function validateResolveRun(data) {
  if (
    !data ||
    typeof data !== 'object' ||
    typeof data.run_id !== 'string' ||
    typeof data.owner_uid !== 'string' ||
    typeof data.state !== 'string' ||
    typeof data.snapshot_id !== 'string' ||
    !['recorded_demo', 'live_snapshot'].includes(data.source_mode) ||
    !Number.isInteger(data.proposal_revision) ||
    data.proposal_revision < 1 ||
    !data.investigation ||
    typeof data.investigation !== 'object' ||
    !data.service_impact ||
    typeof data.service_impact !== 'object' ||
    !data.what_if_assessment ||
    typeof data.what_if_assessment !== 'object' ||
    !Array.isArray(data.audit_trail)
  ) {
    throw new Error('The backend returned an unsupported Resolve run payload.');
  }
  if (data.proposal != null && data.proposal.execution_permitted !== false) {
    throw new Error('Unsafe proposal payload rejected: execution_permitted must be false.');
  }
  return data;
}

async function authenticatedResolveFetch({
  url,
  method = 'GET',
  body = null,
  user,
  signal,
  fetcher = fetch,
  timeoutMs = 45000,
  currentUid = () => user?.uid,
}) {
  if (!url) throw new Error('Resolve API is not configured.');
  if (!user?.uid) throw Object.assign(new Error('Sign in to access NETSCOPE Resolve.'), { status: 401 });

  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  if (signal?.aborted) controller.abort();
  const timer = setTimeout(abort, timeoutMs);

  let rejectAbort;
  const aborted = new Promise((_, reject) => {
    rejectAbort = () =>
      reject(
        Object.assign(
          new Error(signal?.aborted ? 'Request cancelled.' : 'Resolve API request timed out.'),
          { name: 'AbortError' },
        ),
      );
    controller.signal.addEventListener('abort', rejectAbort, { once: true });
    if (controller.signal.aborted) rejectAbort();
  });

  try {
    const operation = async () => {
      const token = await user.getIdToken();
      controller.signal.throwIfAborted();
      if (currentUid() !== user.uid) {
        throw new Error('Your session changed. Sign in again.');
      }
      const headers = { Authorization: `Bearer ${token}` };
      const init = {
        method,
        signal: controller.signal,
        headers,
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
      };
      if (body !== null) {
        headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(body);
      }
      const response = await fetcher(url, init);
      const parsed = await response.json().catch(() => null);
      if (!response.ok) {
        const defaultMessages = {
          400: 'Invalid Resolve request parameters.',
          401: 'Session expired or invalid. Sign in again.',
          403: 'Your account is not authorized for this Resolve action.',
          404: 'Resolve resource or telemetry snapshot was not found.',
          409: 'Stale proposal revision or invalid workflow transition. Reload and retry.',
          413: 'Resolve payload exceeds storage limit.',
          503: 'Resolve backend or storage service is unavailable.',
        };
        const safeMessage =
          typeof parsed?.error === 'string' && parsed.error.length <= 200
            ? parsed.error
            : defaultMessages[response.status] || 'Resolve request failed.';
        throw Object.assign(new Error(safeMessage), { status: response.status });
      }
      if (currentUid() !== user.uid) {
        throw new Error('Your session changed. Sign in again.');
      }
      return parsed;
    };
    return await Promise.race([operation(), aborted]);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
    controller.signal.removeEventListener('abort', rejectAbort);
  }
}

export async function listResolveFixtures({ baseUrl, user, signal, fetcher, currentUid }) {
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/fixtures`,
    method: 'GET',
    user,
    signal,
    fetcher,
    currentUid,
  });
  if (!Array.isArray(data?.fixtures)) throw new Error('Invalid fixtures response.');
  return data.fixtures;
}

export async function listResolveRuns({ baseUrl, user, role = null, signal, fetcher, currentUid }) {
  const query = role ? `?role=${encodeURIComponent(role)}` : '';
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs${query}`,
    method: 'GET',
    user,
    signal,
    fetcher,
    currentUid,
  });
  if (!Array.isArray(data?.runs)) throw new Error('Invalid Resolve runs response.');
  return data.runs.map(validateResolveRun);
}

export async function getResolveRun({ baseUrl, user, runId, signal, fetcher, currentUid }) {
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs/${encodeURIComponent(runId)}`,
    method: 'GET',
    user,
    signal,
    fetcher,
    currentUid,
  });
  return validateResolveRun(data);
}

export async function createResolveRun({
  baseUrl,
  user,
  source,
  scenarioId = null,
  idempotencyKey = null,
  expectedObservationTimestamp = null,
  signal,
  fetcher,
  currentUid,
}) {
  const body = { source };
  if (scenarioId) body.scenario_id = scenarioId;
  if (idempotencyKey) body.idempotency_key = idempotencyKey;
  if (expectedObservationTimestamp) body.expected_observation_timestamp = expectedObservationTimestamp;
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs`,
    method: 'POST',
    body,
    user,
    signal,
    fetcher,
    currentUid,
  });
  return validateResolveRun(data);
}

export async function submitResolveDecision({
  baseUrl,
  user,
  runId,
  decision,
  proposalRevision,
  notes = '',
  signal,
  fetcher,
  currentUid,
}) {
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs/${encodeURIComponent(runId)}/decision`,
    method: 'POST',
    body: { decision, proposal_revision: proposalRevision, notes },
    user,
    signal,
    fetcher,
    currentUid,
  });
  return validateResolveRun(data);
}

export async function assignResolveOperator({
  baseUrl,
  user,
  runId,
  operatorUid,
  signal,
  fetcher,
  currentUid,
}) {
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs/${encodeURIComponent(runId)}/assign`,
    method: 'POST',
    body: { operator_uid: operatorUid },
    user,
    signal,
    fetcher,
    currentUid,
  });
  return validateResolveRun(data);
}

export async function recordResolveIntervention({
  baseUrl,
  user,
  runId,
  completionNotes,
  signal,
  fetcher,
  currentUid,
}) {
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs/${encodeURIComponent(runId)}/intervention`,
    method: 'POST',
    body: { completion_notes: completionNotes },
    user,
    signal,
    fetcher,
    currentUid,
  });
  return validateResolveRun(data);
}

export async function listVerificationFixtures({ baseUrl, user, signal, fetcher, currentUid }) {
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/verification-fixtures`,
    method: 'GET',
    user,
    signal,
    fetcher,
    currentUid,
  });
  if (!Array.isArray(data?.fixtures)) throw new Error('Invalid verification fixtures response.');
  return data.fixtures;
}

export async function verifyResolveRecovery({
  baseUrl,
  user,
  runId,
  mode,
  fixtureId = null,
  proposalRevision = null,
  signal,
  fetcher,
  currentUid,
}) {
  const body = { mode };
  if (fixtureId) body.fixture_id = fixtureId;
  if (proposalRevision !== null) body.proposal_revision = proposalRevision;
  const data = await authenticatedResolveFetch({
    url: `${baseUrl}/resolve/runs/${encodeURIComponent(runId)}/verify`,
    method: 'POST',
    body,
    user,
    signal,
    fetcher,
    currentUid,
  });
  return validateResolveRun(data);
}

export function buildTopologyStateFromRun(run, { mode = 'current' } = {}) {
  const links = run?.context_snapshot?.topology_links || [];
  const routers = run?.context_snapshot?.routers || [];
  const findings = run?.context_snapshot?.findings || [];
  const comparison = run?.what_if_assessment?.comparison || {};
  const verification = run?.verification_result || null;
  const isPredicted = mode === 'predicted';
  const isVerified = mode === 'verified' && verification !== null;
  const simulatedTarget = run?.what_if_assessment?.intervention_simulated
    ? run?.what_if_assessment?.target_link
    : null;

  const afterImpact = verification?.after_service_impact || {};
  const affectedLinks = new Set(
    isVerified
      ? afterImpact.affected_links || []
      : isPredicted
        ? comparison.predicted_affected_links || []
        : comparison.current_affected_links || run?.service_impact?.affected_links || [],
  );
  const isolatedRouters = new Set(
    isVerified
      ? afterImpact.isolated_routers || []
      : isPredicted
        ? comparison.predicted_isolated_routers || []
        : comparison.current_isolated_routers || run?.service_impact?.isolated_routers || [],
  );
  const rawDownLinks = new Set(
    isVerified
      ? afterImpact.physically_down_links || []
      : run?.service_impact?.physically_down_links || [],
  );
  const downLinks = new Set(
    isPredicted
      ? [...rawDownLinks].filter((id) => affectedLinks.has(id) && id !== simulatedTarget)
      : rawDownLinks,
  );
  const recoveredLinks = new Set(isVerified ? verification?.recovered_links || [] : []);
  const unresolvedLinks = new Set(isVerified ? verification?.unresolved_links || [] : []);
  const checks = Array.isArray(verification?.checks) ? verification.checks : [];
  const isSimulatedVerification = Boolean(verification?.simulated);

  const linkStates = {};
  for (const link of links) {
    const id = link.id;
    const a = String(link.a || id.split('-')[0] || '').toUpperCase();
    const b = String(link.b || id.split('-')[1] || '').toUpperCase();
    const physicalStatus = String(link.physical_status || 'unknown').toLowerCase();
    const isUnknownPhysical = physicalStatus === 'unknown' || physicalStatus === 'not_measured';
    const linkFindingsCount = findings.filter((f) => f?.link === id).length;

    let state = 'healthy';
    let label = isPredicted ? 'Predicted available' : 'Healthy';
    if (isVerified) {
      const linkChecks = checks.filter((c) => c.target === id);
      const hasFailCheck = linkChecks.some((c) => c.status === 'FAIL');
      const hasUnknownCheck = linkChecks.some((c) => c.status === 'UNKNOWN');

      if (downLinks.has(id)) {
        state = 'broken';
        label = 'Link down.';
      } else if (unresolvedLinks.has(id) || affectedLinks.has(id)) {
        if (!hasFailCheck && hasUnknownCheck) {
          state = 'unknown';
          label = 'Verification unknown';
        } else {
          state = 'bgp_amber';
          label = 'Unresolved fault';
        }
      } else if (recoveredLinks.has(id)) {
        state = 'healthy';
        label = isSimulatedVerification ? 'Simulated recovery' : 'Verified recovered';
      } else if (isUnknownPhysical) {
        state = 'unknown';
        label = 'Unknown';
      } else {
        state = 'healthy';
        label = 'Unaffected (observed)';
      }
    } else if (downLinks.has(id)) {
      state = 'broken';
      label = 'Link down.';
    } else if (affectedLinks.has(id)) {
      state = 'bgp_amber';
      label = isPredicted ? 'Predicted degraded' : 'BGP / degraded';
    } else if (isUnknownPhysical && !(isPredicted && id === simulatedTarget)) {
      state = 'unknown';
      label = 'Unknown';
    }
    linkStates[id] = {
      id,
      a,
      b,
      state,
      label,
      physicalStatus: link.physical_status || 'unknown',
      findingsCount: linkFindingsCount,
    };
  }

  const routerStates = {};
  const routerIds = routers.length
    ? routers.map((r) => String(r.id || r.router || '').toUpperCase())
    : Object.keys(ROUTER_LAYOUT);
  for (const id of routerIds) {
    if (!id) continue;
    const rawRouter = routers.find((r) => String(r.id || r.router || '').toUpperCase() === id);
    const connectedLinks = Object.values(linkStates).filter((l) => l.a === id || l.b === id);
    const routerFindingsCount = findings.filter((f) => String(f?.router || '').toUpperCase() === id).length;
    const collectionOk = rawRouter ? rawRouter.healthy_collection !== false && rawRouter.collection_ok !== false : false;

    let state = 'healthy';
    if (isolatedRouters.has(id) || connectedLinks.some((l) => l.state === 'broken')) {
      state = 'broken';
    } else if (connectedLinks.some((l) => l.state === 'bgp_amber') || routerFindingsCount > 0) {
      state = 'bgp_amber';
    } else if (connectedLinks.length > 0 && connectedLinks.every((l) => l.state === 'unknown')) {
      state = 'unknown';
    }

    const ports = (ROUTER_LAYOUT[id]?.ports || []).map((peer) => {
      const link = connectedLinks.find((l) => l.a === peer || l.b === peer);
      const tone = !link || link.state === 'unknown' ? 'unknown' : link.state === 'broken' ? 'down' : 'up';
      return { peer, tone };
    });

    routerStates[id] = {
      id,
      state,
      collectionOk,
      findingsCount: routerFindingsCount,
      ports,
    };
  }

  return {
    observedAt: run?.observation_timestamp || null,
    isStale: false,
    routerStates,
    linkStates,
    changedIds: [],
    isPredicted,
    isVerified,
    isSimulatedVerification,
  };
}
