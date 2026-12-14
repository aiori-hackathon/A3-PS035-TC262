# NETSCOPE Resolve — Development Guide & Status

## Current Phase
- **Phase 9: Evaluation, Security Audit & Finale Hardening** *(Completed & Verified)*
- **Branch**: `feature/netscope-ai-resolve`
- **Base Commit**: `91ba078` (`main` tracking `origin/main` at `https://github.com/aiori-hackathon/A3-PS035-TC262.git`)

### Phase 9 Evaluation, Security Audit & Finale Readiness
- **Post-Verification Topology Fix** ([resolveApi.js](../frontend/src/services/resolveApi.js), [LiveTopology3D.jsx](../frontend/src/components/LiveTopology3D.jsx)): Only links in `verification_result.recovered_links` receive recovery status (`Simulated recovery` vs `Verified recovered`); unresolved/unknown checks stay unresolved/unknown; unaffected links retain observed states.
- **Benchmark Framework** ([tools/evaluate_resolve.py](../tools/evaluate_resolve.py), [resolve_benchmark_results.json](../frontend/public/demo/resolve_benchmark_results.json)):
  - Dataset: `4` precomputed demo scenarios + `1` synthetic `incomplete_evidence` abstention case; `0` held-out live lab observations. Independent bounded budgets (`max_calls=12`, `max_total_tokens=25000`) per LLM approach, with per-case outcomes, failed calls, and separated investigation vs. remediation fallback counts.
  - **Approach A (Deterministic Baseline)**: Top-1 `100% (3/3)`, Multi-fault `100% (2/2)`, Abstention `100% (2/2)`, Evidence IDs `100%`, Proposal Validity `Not Applicable`, Avg latency `0.44 ms`, `0` tokens.
  - **Approach B (Direct LLM — `nvidia/nemotron-3.5-super-vl:free`)**: Top-1 `0% (0/3)`, Multi-fault `0% (0/2)`, Abstention `100% (2/2)`, Evidence IDs `100%`, Fallback `0%`, `5/5` LLM calls succeeded, `14500` tokens, Avg latency `14324.77 ms`.
  - **Approach C (Hybrid Deterministic Fallback + RAG + Policy)**: Top-1 `100% (3/3)`, Multi-fault `100% (2/2)`, Abstention `100% (2/2)`, Proposal Validity `100% (3/3)`, Policy-rejected `0`, Avg latency `~16 ms`, `0` tokens.
  - **Approach C (NETSCOPE Hybrid Live OpenRouter — `nvidia/nemotron-3.5-super-vl:free`)**: Top-1 `100% (3/3)`, Multi-fault `100% (2/2)`, Abstention `100% (2/2)`, Evidence IDs `100%`, Runbook Citations `100%`, Proposal Validity `100% (3/3)`, Policy-rejected `0`, Investigation Fallback `0`, Remediation Fallback `2` (`demo_link_failure`, `demo_multiple_faults`), LLM-generated proposals `1` (`demo_bgp_failure`, citations `deterministically_attached`), `4/6` LLM calls succeeded (`2` failed), `15554` tokens, Avg latency `16490.09 ms`.
- **Security Audit Findings**:
  - Frontend source & production `dist/` bundle contain 0 secret matches (`OPENROUTER_API_KEY`, `BEGIN PRIVATE KEY`, `sk-or-v1-`, `NETSCOPE_INGEST_TOKEN`).
  - Firebase ID token verification (`check_revoked=True`), UID allowlists, proposal revision binding, optimistic concurrency, strict live freshness, and `READ_ONLY_ADVISORY` / `execution_permitted=False` remain enforced.
- **5-Minute Finale Demo Sequence (Offline Deterministic Fallback Supported)**:
  1. Open `/demo` -> **Benchmark** tab to show deterministic baseline & Resolve evaluation metrics (including explicit `Not evaluated` state when `OPENROUTER_API_KEY` is absent).
  2. Open `/dashboard/resolve` -> select **BGP Configuration Failure (Recorded)** -> **Start Resolve Investigation** -> inspect clickable evidence (`EV-104`), retrieved FRR runbook citations, Service Impact, and What-If comparison (`Current` vs `Predicted`).
  3. **Approve Advisory (Rev 1)** -> **Assign Operator** -> **Record Manual Intervention** (`AWAITING_VERIFICATION`).
  4. **Run Simulated Recovery Verification** (`bgp_recovery` -> `RECOVERY_CONFIRMED` -> `RESOLVED`), and contrast with `failed_recovery` / `incomplete_evidence` / `partial_recovery` + `Post-Verification` topology view.
- **Phase 9 Verification Results**:
  - **Backend (`.venv/bin/python -m unittest discover -s tests -q`)**: **99 / 99 passed** in `0.861s` (`OK`).
  - **Frontend Tests (`npm --prefix frontend test`)**: **80 / 80 passed**, **0 failed**.
  - **Frontend Lint (`npm --prefix frontend run lint`)**: **Passed** (`0` errors, `0` warnings).
  - **Frontend Build (`npm --prefix frontend run build`)**: **Passed** (`built in 457ms`).
  - **`git diff --check`**: Exited with code `0`.
  - **Integrated UI & Fresh OpenRouter Browser Verification (`http://127.0.0.1:5181/dashboard/investigate`)**: Restored `LiveTopology3D.jsx`, `BenchmarkDashboard.jsx`, and `UserDashboard.jsx` to `91ba078`; integrated `ResolveAnalysisPanel.jsx` into `FaultInvestigation.jsx` with per-analysis unique `idempotencyKey`, live snapshot identity validation (`409 SNAPSHOT_MISMATCH`), and `citations_source` provenance; verified fresh `bgp_failure` run (`RES-66bc1564a974`) end-to-end (`PROPOSAL_READY` -> `APPROVED` -> `AWAITING_OPERATOR` -> `AWAITING_VERIFICATION` -> `RESOLVED`).
- **Remaining Live Integration Requirements**:
  - Supply `OPENROUTER_API_KEY` on the Render backend to evaluate Approach B & Hybrid Live `:free` inference.
  - Run Ubuntu/Containerlab VM fault-injection + recovery sequence to collect held-out live telemetry for `LIVE_VERIFICATION`.

### Phase 8 Recovery Assurance & Incident Memory
- **Deterministic Verification Engine** ([verification.py](../app/resolve/verification.py)): Evaluates all incident-scoped links across explicit interface operational state (`interface_state`/`interface_ok`, never inferred from ping alone), explicit BGP Established observations (never inferred from absence of alerts), expected prefixes when required, bidirectional probes (both directions with non-null packet loss and RTT), coverage, and remaining faults (`PASS` / `FAIL` / `UNKNOWN` / `NOT_APPLICABLE`). Uses immutable `operator_intervention_recorded` audit timestamp.
- **Strict Live Telemetry Verification**: `LIVE_VERIFICATION` requires `source_mode == "live_snapshot"`, matching `topology_version`, non-stale/non-future UTC timestamp strictly newer than intervention time, and rejects simulated fixtures.
- **Simulated Recovery Fixtures** ([verification_fixtures.py](../app/resolve/verification_fixtures.py)): `bgp_recovery`, `interface_restored`, `partial_recovery`, `failed_recovery`, `incomplete_evidence` — explicitly labelled `SIMULATED_VERIFICATION` and isolated from live incidents.
- **Incident Memory** ([store.py](../app/resolve/store.py)): Persists outcomes with strict provenance (`live_verified`, `recorded_replay`, `synthetic_demo`); `list_trusted_memory()` returns only `live_verified` + `RECOVERY_CONFIRMED` outcomes by default.
- **API & UI**: Added `POST /api/resolve/runs/<run_id>/verify`, `GET /api/resolve/verification-fixtures`, `GET /api/resolve/memory` in [resolve.py](../app/api/resolve.py) + Recovery Assurance Panel and `Post-Verification` topology toggle in [ResolveWorkspace.jsx](../frontend/src/pages/ResolveWorkspace.jsx).
- **Phase 8 Verification Results**:
  - **Backend (`.venv/bin/python -m unittest discover -s tests -v`)**: **93 / 93 passed** in `0.688s` (`OK`).
  - **Frontend Tests (`npm --prefix frontend test`)**: **79 / 79 passed**.
  - **Frontend Lint (`npm --prefix frontend run lint`)**: **Passed** (0 errors, 0 warnings).
  - **Frontend Build (`npm --prefix frontend run build`)**: **Passed** (`built in 446ms`).
  - **Isolated Harness E2E (`http://127.0.0.1:5055` & `http://127.0.0.1:5181/dashboard/resolve`)**: Backend restarted with Phase 8 code preserving the SQLite DB; `OPTIONS /verify` (`204`), auth (`401`/`403`), and Scenarios A–D (`RECOVERY_CONFIRMED`, `RECOVERY_FAILED`, `INSUFFICIENT_EVIDENCE`, `PARTIAL_RECOVERY`) verified end-to-end.

### Phase 7 Frontend & Integration Architecture
- **Backend Corrections**: [workflow.py](../app/resolve/workflow.py), [store.py](../app/resolve/store.py), and [resolve.py](../app/api/resolve.py) persist immutable `context_snapshot` + `deterministic_baseline`, execute bounded reinvestigation on `request_investigation` (incrementing `proposal_revision` and transitioning immediately out of `INVESTIGATING`), enforce `APPROVED` state before assigning corrective intervention work orders, guard concurrent duplicate `idempotency_key` run creation, and support `?role=assigned` operator task discovery.
- **Frontend API Client**: [resolveApi.js](../frontend/src/services/resolveApi.js) — HTTPS/loopback validation, Firebase bearer auth, `AbortController` timeouts, `idempotency_key` support, `validateResolveRun()` (`execution_permitted === false`), and `buildTopologyStateFromRun()` (`current` vs `predicted`).
- **Topology & Workspace UI**: Extended [LiveTopology3D.jsx](../frontend/src/components/LiveTopology3D.jsx) (`highlightIds`, `servicePath`, `isPredicted`, defensive `(Array.isArray(router.ports) ? router.ports : [])` handling) and added [ResolveWorkspace.jsx](../frontend/src/pages/ResolveWorkspace.jsx) + [ResolveWorkspace.css](../frontend/src/styles/ResolveWorkspace.css) at `/dashboard/resolve` with a component-level `TopologyErrorBoundary` (linked from [UserDashboard.jsx](../frontend/src/pages/UserDashboard.jsx) and [FaultInvestigation.jsx](../frontend/src/pages/FaultInvestigation.jsx)). Fixed `buildTopologyStateFromRun()` in [resolveApi.js](../frontend/src/services/resolveApi.js) to populate `router.ports` from `ROUTER_LAYOUT`, preserve `'unknown'` port/link states, and preserve unaffected down links in predicted mode.
- **Phase 7 Automated Verification Results**:
  - **Backend (`.venv/bin/python -m unittest discover -s tests -v`)**: **86 / 86 passed** in `0.800s` (`OK`).
  - **Frontend Tests (`npm --prefix frontend test`)**: **78 / 78 passed** (including `resolveApi.test.mjs` covering `ports`, `'unknown'` state preservation, and predicted-view link preservation).
  - **Frontend Lint (`npm --prefix frontend run lint`)**: **Passed** (0 errors, 0 warnings).
  - **Frontend Build (`npm --prefix frontend run build`)**: **Passed** (`built in 502ms`).
  - **Browser Verification**: Harness running on `http://127.0.0.1:5055` & `http://127.0.0.1:5181/dashboard/resolve`; live browser screenshot capture blocked on Chrome `DevToolsActivePort` (`ENOENT`).

### Phase 6 Backend API, Lifecycle & Persistence
- **Phase 5 Reliability Fixes**: Unsuccessful ICMP probes no longer imply physical link failure; individual link probes do not claim verified end-to-end service reachability (`unknown` until end-to-end verified); predicted what-if states cannot be labelled verified; `run_resolve_pipeline()` shares one `RequestBudget` and preserves full `provider_telemetry`.
- **Incident State Machine** ([workflow.py](../app/resolve/workflow.py)): 11 states (`INVESTIGATING`, `NEEDS_EVIDENCE`, `NO_FAULT_DETECTED`, `PROPOSAL_READY`, `APPROVED`, `REJECTED`, `AWAITING_OPERATOR`, `AWAITING_VERIFICATION`, `RESOLVED`, `ESCALATED`, `FAILED`) with explicit `ALLOWED_TRANSITIONS`, proposal revision binding, structured `OperatorWorkOrder`, and append-only `AuditEvent` trail.
- **Persistence** ([store.py](../app/resolve/store.py)): `ResolveRepository` interface implemented by `SQLiteResolveRepository` (local/offline dev, `BEGIN IMMEDIATE` + optimistic `version` check) and `FirestoreResolveRepository` (`_netscope_private/resolve_runs/items/{run_id}` with `@firestore.transactional`).
- **Flask API & Security** ([resolve.py](../app/api/resolve.py), [security.py](../app/api/security.py)):
  - `GET /api/resolve/fixtures`
  - `POST /api/resolve/runs` (demo or authorized live snapshot, idempotency key support)
  - `GET /api/resolve/runs`, `GET /api/resolve/runs/<run_id>`
  - `POST /api/resolve/runs/<run_id>/decision` (revision-bound engineer approval/rejection/re-investigation)
  - `POST /api/resolve/runs/<run_id>/assign` (authorized operator work order -> `AWAITING_OPERATOR`)
  - `POST /api/resolve/runs/<run_id>/intervention` (manual completion -> `AWAITING_VERIFICATION`, never `RESOLVED`)
  - Firebase ID token + `NETSCOPE_LIVE_UIDS` enforced; verified `g.netscope_uid` exposed to handlers; `POST` and `OPTIONS` preflight scoped strictly to `/api/resolve/*`.
- **Phase 6 Test Results (`.venv/bin/python -m unittest discover -s tests -v`)**: **85 / 85 passed** in `0.530s` (`OK`).

### Phase 5 Service Dependency & What-If Architecture (RFC 9417-Inspired)
- **Service Registry**: Illustrative 5-router lab services (`SVC-ENT-APP: R1->R5`, `SVC-NET-MON: R1->R4`, `SVC-REG-CONN: R2->R5`) validated against `lab/topology.json` endpoints in [service_impact.py](../app/resolve/service_impact.py).
- **Graph Algorithms**: Deterministic BFS connected components, isolated router detection, shortest-first simple path enumeration (`primary_path`, `alternate_paths`), and redundancy scoring, strictly separating physical availability, BGP control-plane health, and observed probe reachability (`verified_reachable`, `verified_unreachable`, `degraded`, `potentially_available`, `potentially_unreachable`, `unknown`).
- **What-If Engine**: `run_what_if_assessment()` operates on a deep copy of `InvestigationContext`, never mutating inputs or assuming that L1 repair restores BGP or that BGP correction verifies end-to-end reachability.
- **Integrated Pipeline**: `run_resolve_pipeline()` chains `Investigation` → `Validated Remediation Proposal` → `Deterministic Impact Analysis` → `What-If Assessment`, operating deterministically without an OpenRouter API key.
- **Phase 5 Test Results (`.venv/bin/python -m unittest discover -s tests -v`)**: **78 / 78 passed** in `0.452s` (`OK`).

### Phase 4 RAG & Remediation Workflow
```mermaid
flowchart LR
  I["Validated Investigation"] --> G["Evidence Sufficiency Gate"]
  G --> R["Retrieve Relevant Runbooks (BM25)"]
  R --> A["Generate Structured Advisory (OpenRouter :free / Fallback)"]
  A --> P["Deterministic Policy Validation"]
  P --> O["Return Proposal or Abstain"]
```

- **Knowledge Base**: [frr_troubleshooting_kb.json](../app/resolve/runbooks/frr_troubleshooting_kb.json) (7 verified entries covering interface failures, BGP session failures, remote-AS mismatch, prefix withdrawal, packet loss/latency, telemetry collection failures, and physical connectivity escalation; zero scenario labels or benchmark answer keys).
- **Retrieval Methodology**: Pure-Python Okapi BM25 (`k1=1.5, b=0.75`) in [runbook_rag.py](../app/resolve/runbook_rag.py), bounded `top_k <= 5`, deterministic tie-breaking, and `min_score` cutoff.
- **Policy Validation**: `validate_remediation_policy()` in [remediation.py](../app/resolve/remediation.py) rejects nonexistent topology targets, fabricated citations, unsupported evidence IDs, missing `pre_checks`, automatic execution phrases, and software BGP edits on suspected physical faults.
- **Phase 4 Test Results (`.venv/bin/python -m unittest discover -s tests -v`)**: **69 / 69 passed** in `0.335s` (`OK`).

### Phase 3 LangGraph Workflow
```mermaid
flowchart LR
  N0["Normalize Context"] --> N1["Inspect Existing Diagnosis"]
  N1 --> N2["Evaluate Competing Hypotheses"]
  N2 --> N3["Inspect Supporting & Contradictory Evidence"]
  N3 --> N4["Check Evidence Sufficiency"]
  N4 --> N5["Request Available Read-Only Observations"]
  N5 --> N6["Validate Conclusions"]
  N6 --> N7["Return Investigation Result or Abstain"]
```

- **Phase 3 Test Results (`.venv/bin/python -m unittest discover -s tests -v`)**: **62 / 62 passed** in `0.198s` (`OK`), including 10 new Phase 3 tests in `tests/test_resolve_phase3.py` and all 52 prior backend tests.

---

## Architecture Decisions (Approved + Corrected)
1. **Incremental Extension over Existing Stack**:
   - Backend extends the existing Flask API ([app/api/main.py](../app/api/main.py)) with a dedicated `app/resolve/` package and `app/api/resolve.py` blueprint.
   - Frontend extends [FaultInvestigation.jsx](../frontend/src/pages/FaultInvestigation.jsx) and reuses [liveApi.js](../frontend/src/services/liveApi.js), [faultInvestigation.js](../frontend/src/services/faultInvestigation.js), and [investigations.js](../frontend/src/services/investigations.js).
2. **Canonical Pydantic Normalization**:
   - Recorded demo fixtures (`frontend/public/demo/scenarios/*.json`) and live backend snapshots (`build_diagnosis` / `build_live_response`) use different field names (`suspected_link` vs. `candidate_link`, `evidence_ids` vs. `observations`, `id` vs. `incident_id`).
   - A Pydantic v2 adapter normalizes both into a single canonical schema (`InvestigationContext`) before entering the LangGraph workflow, preserving snapshot identity, observation timestamp, source mode, topology version, and evidence identifiers.
3. **OpenRouter Free-Tier Provider Abstraction**:
   - `OPENROUTER_API_KEY` is read exclusively from server-side environment configuration.
   - `OPENROUTER_MODEL` is configurable and strictly constrained to verified free endpoints (`openrouter/free` and compatible `:free` variants); paid models, paid fallback routes, and nonzero-priced provider options are rejected.
   - Verify current model and provider compatibility before selecting defaults.
   - Structured JSON outputs + strict Pydantic validation + bounded retries/timeouts + deterministic fallback when unavailable (never misrepresenting fallback output as LLM-generated).
4. **Bounded LangGraph Orchestration & Ground-Truth Isolation**:
   - Fixed, bounded `StateGraph`: normalize context → retrieve runbooks → investigate evidence → analyze service impact → generate read-only advisory → human approval/escalation gate → recovery verification.
   - Telemetry logs and retrieved documents are treated as untrusted data.
   - Benchmark ground-truth leakage (`expected_link` labels, held-out answers) is prevented across retrieved runbooks and fixtures.
   - Zero shell, Docker, SSH, or router configuration access; AI-generated router commands are never executed.
5. **Security, Ownership & Scoped CORS**:
   - Preserve fail-closed Firebase ID token verification (`check_revoked=True`) and `NETSCOPE_LIVE_UIDS` in [app/api/security.py](../app/api/security.py).
   - Enforce incident/run ownership per authenticated UID.
   - Scope CORS and `OPTIONS` preflight updates strictly to the intended `/api/resolve/*` endpoints.
6. **Recovery Verification & Provenance Labelling**:
   - Live recovery verification requires **fresh post-intervention telemetry** (never stale/pre-intervention snapshots).
   - Every simulated, recorded, live, and deterministic fallback result is explicitly labelled across API payloads, persisted records, and UI components.

---

## Implementation Roadmap
- **Phase 1 — Development Foundation** *(Completed)*: Branch isolation (`feature/netscope-ai-resolve`), `.venv` + `frontend/node_modules` setup, baseline test verification, `AGENTS.md` rules, and `docs/RESOLVE_DEV.md`.
- **Phase 2 — AI Infrastructure & Structured Data Contracts**: `app/resolve/schemas.py`, `app/resolve/llm_client.py` (OpenRouter `:free` provider + injectable mock + deterministic fallback), `.env.example` placeholders, and unit tests.
- **Phase 3 — Normalization Fixtures, Lightweight Runbook RAG & LangGraph Workflow**: `app/resolve/fixtures.py`, `app/resolve/runbooks/frr_bgp_ops.md`, `app/resolve/runbook_rag.py`, `app/resolve/graph.py`, `app/resolve/store.py`, and workflow tests.
- **Phase 4 — Flask API & Scoped Security**: `app/api/resolve.py`, registration in `app/api/main.py`, scoped CORS/auth updates in `app/api/security.py`, and API tests.
- **Phase 5 — React Resolve UI & Integration**: `frontend/src/services/resolveApi.js`, `frontend/src/components/ResolveWorkflow.jsx`, integration in `FaultInvestigation.jsx`, plus frontend tests, lint, and build.

---

## Baseline Test Results (Verified Before New Application Dependencies)
Executed on `feature/netscope-ai-resolve` at commit `91ba078` (Python `3.12.13` in `.venv`, Node `v24.5.0`, npm `11.5.1`):

- **Backend (`.venv/bin/python -m unittest discover -s tests -v`)**:
  - **41 / 41 passed** in `0.056s` (`OK`).
- **Frontend Tests (`npm --prefix frontend test`)**:
  - **74 / 74 passed**, **0 failed** in `244.25ms`.
- **Frontend Lint (`npm --prefix frontend run lint`)**:
  - **Passed** (0 errors).
- **Frontend Build (`npm --prefix frontend run build`)**:
  - **Passed** (`built in 905ms`; Vite emitted a chunk-size warning for chunks > 500 kB such as `LiveMonitoring-vGUkrBoN.js` at 984.87 kB).

---

## Environment Setup
- **Python**: Isolated virtual environment at `.venv/` created with `python3 -m venv .venv` and installed from [requirements.txt](../requirements.txt) (`Flask 3.1.3`, `firebase-admin 7.8.0`, `gunicorn 23.0.0`).
- **Frontend**: Dependencies installed from `frontend/package-lock.json` via `npm --prefix frontend ci` (298 packages; note `npm warn EBADENGINE` for `@firebase/*` packages requesting Node `>=24.12.0` vs local `v24.5.0`, though all tests, lint, and build passed).

---

## Remaining Blockers / Operational Constraints
- **No Live Lab on Dev Machine**: Ubuntu, Docker, Containerlab, and FRRouting are absent on this machine; development and verification must rely on recorded fixtures (`frontend/public/demo/scenarios/*.json`) and unit/mock tests.
- **New AI Dependencies Not Yet Added**: `pydantic`, `langgraph`, etc. have not been added to `requirements.txt` yet (deferred to Phase 2+ as instructed).
- **OpenRouter API Key & Model Verification**: Live OpenRouter testing in Phase 2 will require a server-side `OPENROUTER_API_KEY` and verification of active `:free` model compatibility.
