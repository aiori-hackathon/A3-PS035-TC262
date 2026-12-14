# NETSCOPE Project Rules & Engineering Constraints

These rules apply to all work in this repository, including NETSCOPE Resolve.

## 1. Backward Compatibility & Modularity
- Preserve all existing NETSCOPE functionality (`app/collector/*`, `app/diagnosis/*`, `app/api/main.py`, `app/api/live.py`, `app/api/telemetry_store.py`, and existing React pages/services/fixtures).
- Keep new features modular (e.g., `app/resolve/`, `app/api/resolve.py`, `frontend/src/services/resolveApi.js`, `frontend/src/components/ResolveWorkflow.jsx`) and backward-compatible.
- Prefer existing services, schemas, and UI components (`faultInvestigation.js`, `liveApi.js`, `investigations.js`, `SaveInvestigation.jsx`, `ReportTools.jsx`) over duplication.
- Normalize recorded demo snapshots and live backend snapshots into one canonical schema before AI or workflow processing.

## 2. PS-035 Safety, AI Separation & Verification
- Maintain strict separation between AI reasoning (LangGraph + OpenRouter advisory) and deterministic validation (Pydantic schemas, `app/diagnosis/engine.py`, `app/api/security.py`).
- **No direct LLM access** to shell commands, Docker, Containerlab, SSH, or router configuration. **Never execute AI-generated router commands.**
- **No automatic real-network remediation** and no unrestricted autonomous agents. All remediation outputs must remain **advisory and read-only**.
- Keep OpenRouter model selection configurable (`OPENROUTER_MODEL`) and **strictly free** (`:free` suffix or `openrouter/free`); reject paid models, paid fallback routes, and nonzero-priced provider options. Verify current model and provider compatibility before selecting defaults, and provide deterministic structured fallbacks when OpenRouter is unavailable or rate-limited.
- Prevent benchmark ground-truth leakage through retrieved runbooks or fixtures (e.g., never inject `expected_link` labels or held-out answers into RAG context or prompts).
- Require **fresh post-intervention telemetry** for verified live recovery; never mark live recovery verified from stale or pre-intervention snapshots.
- Clearly distinguish and label **live**, **recorded**, **simulated**, and **deterministic fallback** results across API payloads, persisted records, and UI components. Label every simulated or recorded verification result accurately.

## 3. Security, Secrets & Git Discipline
- Never expose, log, or commit credentials, API keys (`OPENROUTER_API_KEY`), Firebase Admin service-account JSON, or ingest tokens.
- Keep `app/api/security.py` fail-closed: verify Firebase ID tokens (`check_revoked=True`), enforce `NETSCOPE_LIVE_UIDS`, enforce incident/run ownership per authenticated UID, and validate `NETSCOPE_ALLOWED_ORIGINS`.
- Scope any CORS and `OPTIONS` preflight changes strictly to the intended Resolve endpoints (`/api/resolve/*`), without loosening existing endpoints.
- Test each phase before declaring completion.
- Never reset, force-push, overwrite, or modify the upstream repository, and do not modify, commit, push, merge, or deploy unrelated functionality without explicit user approval.
