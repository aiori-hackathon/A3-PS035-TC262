import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, RefreshCw, ShieldCheck, Sparkles } from 'lucide-react';
import {
  assignResolveOperator,
  createResolveRun,
  getResolveRun,
  listVerificationFixtures,
  recordResolveIntervention,
  resolveConfiguration,
  submitResolveDecision,
  verifyResolveRecovery,
} from '../services/resolveApi';
import { auth } from '../services/firebase';
import '../styles/ResolveAnalysisPanel.css';

const text = (v) =>
  v == null ? 'Not recorded' : typeof v === 'object' ? JSON.stringify(v) : String(v).replaceAll('_', ' ');

const fmtDate = (v) =>
  v && Number.isFinite(Date.parse(v)) ? new Date(v).toLocaleString() : 'Not recorded';

export default function ResolveAnalysisPanel({
  user,
  source,
  scenarioId,
  snapshot = null,
  initialRunId = null,
}) {
  const [config] = useState(resolveConfiguration);
  const [expanded, setExpanded] = useState(Boolean(initialRunId));
  const [run, setRun] = useState(null);
  const [loading, setLoading] = useState(Boolean(initialRunId));
  const [busyAction, setBusyAction] = useState('');
  const [error, setError] = useState('');
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [selectedEvidenceId, setSelectedEvidenceId] = useState(null);
  const [decisionNotes, setDecisionNotes] = useState('');
  const [operatorUid, setOperatorUid] = useState(user?.uid || '');
  const [interventionNotes, setInterventionNotes] = useState('');
  const [verificationFixtures, setVerificationFixtures] = useState([]);
  const [selectedFixtureId, setSelectedFixtureId] = useState('bgp_recovery');
  const idempotencyKeyRef = useRef(null);
  const inFlightRef = useRef(false);

  useEffect(() => {
    if (!initialRunId || !config.baseUrl || !user) return;
    let active = true;
    const controller = new AbortController();
    getResolveRun({
      baseUrl: config.baseUrl,
      user,
      runId: initialRunId,
      signal: controller.signal,
      currentUid: () => auth.currentUser?.uid,
    })
      .then((loaded) => {
        if (active) {
          setRun(loaded);
          setExpanded(true);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (active && err.name !== 'AbortError') {
          setError(err.message || 'Could not load saved AI investigation.');
          setLoading(false);
        }
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [initialRunId, config.baseUrl, user]);

  useEffect(() => {
    if (!expanded || !config.baseUrl || !user || verificationFixtures.length) return;
    const controller = new AbortController();
    listVerificationFixtures({
      baseUrl: config.baseUrl,
      user,
      signal: controller.signal,
      currentUid: () => auth.currentUser?.uid,
    })
      .then((fixtures) => {
        setVerificationFixtures(fixtures);
        if (fixtures[0]?.id) setSelectedFixtureId(fixtures[0].id);
      })
      .catch(() => {});
    return () => controller.abort();
  }, [expanded, config.baseUrl, user, verificationFixtures.length]);

  const handleRunAnalysis = async () => {
    if (!config.baseUrl) {
      setExpanded(true);
      setError(config.error || 'Resolve API is not configured.');
      return;
    }
    if (!snapshot || inFlightRef.current) return;
    inFlightRef.current = true;
    setExpanded(true);
    setLoading(true);
    setError('');
    setNeedsRefresh(false);
    setSelectedEvidenceId(null);

    const expectedTimestamp = source === 'live' ? snapshot.telemetry?.collected_at || null : null;
    if (!idempotencyKeyRef.current) {
      const nonce =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
      idempotencyKeyRef.current = `investigate:${user.uid}:${source}:${scenarioId || 'live'}:${nonce}`;
    }

    try {
      const created = await createResolveRun({
        baseUrl: config.baseUrl,
        user,
        source,
        scenarioId: source === 'demo' ? scenarioId : null,
        idempotencyKey: idempotencyKeyRef.current,
        expectedObservationTimestamp: expectedTimestamp,
        currentUid: () => auth.currentUser?.uid,
      });

      if (source === 'live' && expectedTimestamp && created.observation_timestamp !== expectedTimestamp) {
        setNeedsRefresh(true);
        setError(
          'The captured live snapshot is no longer current. Refresh the investigation before running AI analysis.',
        );
        return;
      }
      idempotencyKeyRef.current = null;
      setRun(created);
    } catch (err) {
      if (err?.status === 409 || err?.status === 404) {
        setNeedsRefresh(true);
        idempotencyKeyRef.current = null;
      }
      setError(err.message || 'AI analysis could not be completed.');
    } finally {
      inFlightRef.current = false;
      setLoading(false);
    }
  };

  const runAction = async (actionName, fn) => {
    if (!run || !config.baseUrl) return;
    setBusyAction(actionName);
    setError('');
    try {
      const updated = await fn();
      setRun(updated);
    } catch (err) {
      setError(err.message || 'Action could not be completed.');
    } finally {
      setBusyAction('');
    }
  };

  const evidenceList = run?.context_snapshot?.evidence || [];
  const evidenceMap = new Map(
    evidenceList.map((item) => [item.evidence_id, item]),
  );
  const selectedEvidence = selectedEvidenceId ? evidenceMap.get(selectedEvidenceId) : null;
  const hypotheses = run?.investigation?.hypotheses || [];
  const proposal = run?.proposal || null;
  const impact = run?.service_impact || null;
  const whatIf = run?.what_if_assessment || null;
  const verification = run?.verification_result || null;
  const providerMeta = run?.provider_telemetry?.investigation || run?.provider_telemetry?.remediation || null;

  return (
    <section className="live-panel fault-step-panel resolve-ai-panel" aria-label="AI Investigation Layer">
      <div className="resolve-ai-header">
        <div>
          <p className="resolve-ai-eyebrow">ADVISORY AI LAYER · READ-ONLY</p>
          <h2>AI-assisted investigation &amp; recovery workflow</h2>
          <p className="resolve-ai-subtitle">
            Runs against this exact {source === 'demo' ? `recorded scenario (${text(scenarioId)})` : 'captured live snapshot'} without modifying router configurations.
          </p>
        </div>
        <div className="resolve-ai-actions">
          {!run ? (
            <button
              type="button"
              className="fault-run-button resolve-ai-trigger"
              disabled={loading || !snapshot}
              onClick={handleRunAnalysis}
            >
              <span><Sparkles size={17} /></span>
              {loading ? 'Running AI analysis…' : 'Run AI Analysis'}
              <ChevronRight size={17} />
            </button>
          ) : (
            <button
              type="button"
              className="resolve-ai-toggle"
              aria-expanded={expanded}
              onClick={() => setExpanded((prev) => !prev)}
            >
              {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
              {expanded ? 'Collapse AI Panel' : `Expand AI Panel (${text(run.state)})`}
            </button>
          )}
        </div>
      </div>

      {error && (
        <div role="alert" className="resolve-ai-alert">
          <p>{error}</p>
          {needsRefresh && (
            <span className="resolve-ai-refresh-hint">
              <RefreshCw size={14} /> Click &ldquo;Start a new investigation&rdquo; above to capture the latest snapshot first.
            </span>
          )}
        </div>
      )}

      {expanded && run && (
        <div className="resolve-ai-body">
          <div className="resolve-ai-meta-strip">
            <span className="resolve-ai-badge state">{text(run.state)}</span>
            <span className="resolve-ai-badge">{run.source_mode === 'recorded_demo' ? 'Recorded demo' : 'Live snapshot'}</span>
            <span className="resolve-ai-badge">
              {run.investigation?.generation_mode === 'llm_openrouter' ||
              (providerMeta?.provider === 'openrouter' && !providerMeta?.fallback_used)
                ? `LLM: ${providerMeta?.model_used || 'OpenRouter :free'}`
                : 'Deterministic fallback'}
            </span>
            <span className="resolve-ai-meta-id">Run {run.run_id} · Rev {run.proposal_revision} · Snapshot {fmtDate(run.observation_timestamp)}</span>
          </div>

          <details className="resolve-ai-section" open>
            <summary>AI investigation</summary>
            <div className="resolve-ai-section-body">
              <p className="resolve-ai-summary">{run.investigation?.summary || 'No summary generated.'}</p>
              {run.investigation?.abstained && (
                <p className="resolve-ai-note">
                  Abstained: {run.investigation.limitations || 'Insufficient supporting evidence.'}
                </p>
              )}
              {hypotheses.length > 0 && (
                <div className="resolve-ai-list">
                  {hypotheses.map((hyp, idx) => (
                    <article className="live-record" key={hyp.hypothesis_id || `hyp-${idx}`}>
                      <strong>
                        #{idx + 1} {hyp.candidate_link} · {text(hyp.fault_category)} · {text(hyp.confidence)} confidence
                      </strong>
                      <p>{hyp.summary}</p>
                      {Array.isArray(hyp.cited_evidence_ids) && hyp.cited_evidence_ids.length > 0 && (
                        <div className="resolve-ai-chips">
                          {hyp.cited_evidence_ids.map((evId) => (
                            <button
                              key={`${hyp.hypothesis_id || idx}-${evId}`}
                              type="button"
                              className={`resolve-ai-chip ${selectedEvidenceId === evId ? 'is-selected' : ''}`}
                              onClick={() => setSelectedEvidenceId(selectedEvidenceId === evId ? null : evId)}
                            >
                              {evId}
                            </button>
                          ))}
                        </div>
                      )}
                    </article>
                  ))}
                </div>
              )}
            </div>
          </details>

          <details className="resolve-ai-section">
            <summary>Evidence and runbook citations</summary>
            <div className="resolve-ai-section-body">
              {selectedEvidence && (
                <article className="live-record resolve-ai-highlight">
                  <strong>Selected Evidence: {selectedEvidence.evidence_id} · {text(selectedEvidence.source)}</strong>
                  <p>{selectedEvidence.message || selectedEvidence.observation}</p>
                  <small>{text(selectedEvidence.router)} {selectedEvidence.link ? `· ${selectedEvidence.link}` : ''} · {fmtDate(selectedEvidence.timestamp)}</small>
                </article>
              )}
              {evidenceList.length > 0 ? (
                <div className="resolve-ai-chips">
                  {evidenceList.map((ev, idx) => (
                    <button
                      key={ev.evidence_id || `ev-${idx}`}
                      type="button"
                      className={`resolve-ai-chip ${selectedEvidenceId === ev.evidence_id ? 'is-selected' : ''}`}
                      onClick={() => setSelectedEvidenceId(selectedEvidenceId === ev.evidence_id ? null : ev.evidence_id)}
                    >
                      {ev.evidence_id} ({text(ev.router || ev.source)})
                    </button>
                  ))}
                </div>
              ) : (
                <p className="resolve-ai-muted">No canonical evidence items recorded.</p>
              )}
              <h4>
                Verified FRR Runbook Citations ({proposal?.runbook_citations?.length || 0})
                {proposal && (
                  <>
                    {' · '}
                    <small>
                      {proposal.citations_source === 'llm_generated'
                        ? 'LLM-selected'
                        : proposal.citations_source === 'deterministically_attached'
                          ? 'Deterministically attached (BM25 RAG)'
                          : 'Deterministic fallback'}
                    </small>
                  </>
                )}
              </h4>
              {(proposal?.runbook_citations || []).length > 0 ? (
                <div className="resolve-ai-list">
                  {proposal.runbook_citations.map((cit, idx) => (
                    <article className="live-record" key={cit.chunk_id || `cit-${idx}`}>
                      <strong>{cit.source_title || cit.doc_id} · {cit.section}</strong>
                      <p>{cit.excerpt || cit.applicable_conditions}</p>
                      <small>{cit.chunk_id} {cit.source_url ? `· ${cit.source_url}` : ''}</small>
                    </article>
                  ))}
                </div>
              ) : (
                <p className="resolve-ai-muted">No runbook citations attached.</p>
              )}
            </div>
          </details>

          <details className="resolve-ai-section">
            <summary>Proposed solution</summary>
            <div className="resolve-ai-section-body">
              {proposal ? (
                <>
                  <div className="resolve-ai-advisory-banner">
                    <ShieldCheck size={15} />
                    <span>
                      Advisory only ({proposal.advisory_mode}) ·{' '}
                      {proposal.generation_mode === 'llm_openrouter' ? 'LLM-generated' : 'Deterministic fallback'} · Automated router execution disabled
                    </span>
                  </div>
                  <p>
                    <strong>Target:</strong> {proposal.target_router || '—'} ({proposal.target_interface_or_peer || '—'}) ·{' '}
                    <strong>Category:</strong> {text(proposal.fault_category)}
                  </p>
                  <p>{proposal.suspected_cause || proposal.incident_summary}</p>
                  {Array.isArray(proposal.pre_checks) && proposal.pre_checks.length > 0 && (
                    <>
                      <h4>Preconditions</h4>
                      <ul className="resolve-ai-bullets">
                        {proposal.pre_checks.map((item, i) => <li key={`pre-${i}`}>{item}</li>)}
                      </ul>
                    </>
                  )}
                  {Array.isArray(proposal.recommended_steps) && proposal.recommended_steps.length > 0 && (
                    <>
                      <h4>Operator-guided steps</h4>
                      <ol className="fault-checklist">
                        {proposal.recommended_steps.map((step, i) => (
                          <li key={`step-${i}`}><span>{String(i + 1).padStart(2, '0')}</span>{step}</li>
                        ))}
                      </ol>
                    </>
                  )}
                  {Array.isArray(proposal.rollback_steps) && proposal.rollback_steps.length > 0 && (
                    <>
                      <h4>Rollback guidance</h4>
                      <ul className="resolve-ai-bullets">
                        {proposal.rollback_steps.map((step, i) => <li key={`rb-${i}`}>{step}</li>)}
                      </ul>
                    </>
                  )}
                </>
              ) : (
                <p className="resolve-ai-muted">No remediation proposal generated for this scenario.</p>
              )}
            </div>
          </details>

          <details className="resolve-ai-section">
            <summary>Service impact and what-if comparison</summary>
            <div className="resolve-ai-section-body">
              {impact && (
                <div className="resolve-ai-two-col">
                  <article className="live-record">
                    <strong>Current Network Impact</strong>
                    <p>Affected links: {(impact.affected_links || []).join(', ') || 'None'}</p>
                    <p>Isolated routers: {(impact.isolated_routers || []).join(', ') || 'None'}</p>
                    <p>Services tracked: {(impact.service_impacts || []).length}</p>
                  </article>
                  {whatIf && (
                    <article className="live-record">
                      <strong>What-If Prediction (Simulated)</strong>
                      <p>Predicted affected links: {(whatIf.comparison?.predicted_affected_links || []).join(', ') || 'None'}</p>
                      <p>Predicted isolated routers: {(whatIf.comparison?.predicted_isolated_routers || []).join(', ') || 'None'}</p>
                      <small>{whatIf.limitations || 'Simulated graph comparison; not a live guarantee.'}</small>
                    </article>
                  )}
                </div>
              )}
            </div>
          </details>

          <details className="resolve-ai-section">
            <summary>Engineer decision</summary>
            <div className="resolve-ai-section-body">
              <label className="resolve-ai-field" htmlFor="resolve-decision-notes">
                Decision notes
                <input
                  id="resolve-decision-notes"
                  name="decisionNotes"
                  type="text"
                  value={decisionNotes}
                  onChange={(e) => setDecisionNotes(e.target.value)}
                  placeholder="Optional engineering review notes"
                />
              </label>
              <div className="resolve-ai-btn-row">
                <button
                  type="button"
                  className="resolve-ai-btn primary"
                  disabled={busyAction !== '' || run.state !== 'PROPOSAL_READY'}
                  onClick={() =>
                    runAction('approve', () =>
                      submitResolveDecision({
                        baseUrl: config.baseUrl,
                        user,
                        runId: run.run_id,
                        decision: 'approved',
                        proposalRevision: run.proposal_revision,
                        notes: decisionNotes,
                        currentUid: () => auth.currentUser?.uid,
                      }),
                    )
                  }
                >
                  Approve Advisory (Rev {run.proposal_revision})
                </button>
                <button
                  type="button"
                  className="resolve-ai-btn"
                  disabled={busyAction !== '' || run.state !== 'PROPOSAL_READY'}
                  onClick={() =>
                    runAction('reject', () =>
                      submitResolveDecision({
                        baseUrl: config.baseUrl,
                        user,
                        runId: run.run_id,
                        decision: 'rejected',
                        proposalRevision: run.proposal_revision,
                        notes: decisionNotes || 'Rejected during review',
                        currentUid: () => auth.currentUser?.uid,
                      }),
                    )
                  }
                >
                  Reject
                </button>
                <button
                  type="button"
                  className="resolve-ai-btn"
                  disabled={busyAction !== '' || !['PROPOSAL_READY', 'REJECTED', 'NEEDS_EVIDENCE'].includes(run.state)}
                  onClick={() =>
                    runAction('reinvestigate', () =>
                      submitResolveDecision({
                        baseUrl: config.baseUrl,
                        user,
                        runId: run.run_id,
                        decision: 'request_investigation',
                        proposalRevision: run.proposal_revision,
                        notes: decisionNotes || 'Request additional investigation',
                        currentUid: () => auth.currentUser?.uid,
                      }),
                    )
                  }
                >
                  Request Reinvestigation
                </button>
              </div>
            </div>
          </details>

          <details className="resolve-ai-section">
            <summary>Operator assignment</summary>
            <div className="resolve-ai-section-body">
              {run.work_order && (
                <article className="live-record">
                  <strong>Work Order {run.work_order.task_id} · {text(run.work_order.status)}</strong>
                  <p>Assigned operator: {run.work_order.assigned_operator_uid}</p>
                  <p>Target: {run.work_order.affected_target}</p>
                </article>
              )}
              <div className="resolve-ai-two-col">
                <div>
                  <label className="resolve-ai-field" htmlFor="resolve-operator-uid">
                    Authorized operator UID
                    <input
                      id="resolve-operator-uid"
                      name="operatorUid"
                      type="text"
                      value={operatorUid}
                      onChange={(e) => setOperatorUid(e.target.value)}
                      placeholder="Operator UID"
                    />
                  </label>
                  <button
                    type="button"
                    className="resolve-ai-btn"
                    disabled={busyAction !== '' || !['APPROVED', 'ESCALATED', 'NEEDS_EVIDENCE'].includes(run.state)}
                    onClick={() =>
                      runAction('assign', () =>
                        assignResolveOperator({
                          baseUrl: config.baseUrl,
                          user,
                          runId: run.run_id,
                          operatorUid: operatorUid.trim(),
                          currentUid: () => auth.currentUser?.uid,
                        }),
                      )
                    }
                  >
                    Assign Operator
                  </button>
                </div>
                <div>
                  <label className="resolve-ai-field" htmlFor="resolve-intervention-notes">
                    Manual intervention notes
                    <input
                      id="resolve-intervention-notes"
                      name="interventionNotes"
                      type="text"
                      value={interventionNotes}
                      onChange={(e) => setInterventionNotes(e.target.value)}
                      placeholder="Describe manual action performed"
                    />
                  </label>
                  <button
                    type="button"
                    className="resolve-ai-btn"
                    disabled={busyAction !== '' || run.state !== 'AWAITING_OPERATOR'}
                    onClick={() =>
                      runAction('intervention', () =>
                        recordResolveIntervention({
                          baseUrl: config.baseUrl,
                          user,
                          runId: run.run_id,
                          completionNotes: interventionNotes || 'Manual intervention recorded by operator',
                          currentUid: () => auth.currentUser?.uid,
                        }),
                      )
                    }
                  >
                    Record Manual Intervention
                  </button>
                </div>
              </div>
            </div>
          </details>

          <details className="resolve-ai-section">
            <summary>Recovery verification</summary>
            <div className="resolve-ai-section-body">
              {run.source_mode === 'recorded_demo' && verificationFixtures.length > 0 && (
                <label className="resolve-ai-field" htmlFor="resolve-verification-fixture">
                  Simulated verification fixture (Demo mode)
                  <select
                    id="resolve-verification-fixture"
                    name="verificationFixture"
                    value={selectedFixtureId}
                    onChange={(e) => setSelectedFixtureId(e.target.value)}
                  >
                    {verificationFixtures.map((f) => (
                      <option key={f.id} value={f.id}>
                        {f.label || text(f.id)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <button
                type="button"
                className="resolve-ai-btn primary"
                disabled={busyAction !== '' || !['AWAITING_VERIFICATION', 'RESOLVED', 'ESCALATED'].includes(run.state)}
                onClick={() =>
                  runAction('verify', () =>
                    verifyResolveRecovery({
                      baseUrl: config.baseUrl,
                      user,
                      runId: run.run_id,
                      mode: run.source_mode === 'recorded_demo' ? 'simulated' : 'live',
                      fixtureId: run.source_mode === 'recorded_demo' ? selectedFixtureId : null,
                      proposalRevision: run.proposal_revision,
                      currentUid: () => auth.currentUser?.uid,
                    }),
                  )
                }
              >
                {run.source_mode === 'recorded_demo' ? 'Run Simulated Recovery Verification' : 'Verify Live Recovery'}
              </button>
              {verification && (
                <div className="resolve-ai-list" style={{ marginTop: 12 }}>
                  <article className="live-record">
                    <strong>
                      Outcome: {text(verification.outcome)} ({verification.simulated ? 'SIMULATED' : 'LIVE'})
                    </strong>
                    <p>{verification.summary}</p>
                    <small>
                      Recovered: {(verification.recovered_links || []).join(', ') || 'None'} · Unresolved:{' '}
                      {(verification.unresolved_links || []).join(', ') || 'None'}
                    </small>
                  </article>
                  {(verification.checks || []).map((chk, idx) => (
                    <article className="live-record" key={chk.check_id || `chk-${idx}`}>
                      <strong>{chk.category} · {chk.target} · {chk.status}</strong>
                      <p>{chk.details}</p>
                      <small>Before: {chk.before_value} · After: {chk.after_value}</small>
                    </article>
                  ))}
                </div>
              )}
            </div>
          </details>
        </div>
      )}
    </section>
  );
}
