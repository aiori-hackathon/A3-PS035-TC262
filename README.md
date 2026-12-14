<div align="center">

<a href="https://netscope-tech.vercel.app/">
  <img src="docs/assets/netscope-banner.svg" alt="NETSCOPE Resolve — Evidence-Led Network Fault Localization & Live Telemetry Control Room" width="100%" />
</a>

<br /><br />

[![Live Frontend](https://img.shields.io/badge/Live_App-Vercel-191715?style=for-the-badge&logo=vercel&logoColor=white)](https://netscope-tech.vercel.app/)
[![Interactive Demo](https://img.shields.io/badge/Interactive_Demo-5_Tabs-EA7850?style=for-the-badge)](https://netscope-tech.vercel.app/demo)
[![Backend API](https://img.shields.io/badge/API-Render_Live-46E3B7?style=for-the-badge&logo=render&logoColor=000000)](https://netscope-api.onrender.com/api/health)
[![PR #16](https://img.shields.io/badge/AI_Resolve-PR_%2316_Merged-578866?style=for-the-badge&logo=github&logoColor=white)](https://github.com/aiori-hackathon/A3-PS035-TC262/pull/16)
[![OpenRouter Free](https://img.shields.io/badge/AI-OpenRouter_:free_+_RAG-7C3AED?style=for-the-badge)](app/resolve/llm_client.py)
[![Tests](https://img.shields.io/badge/Tests-179_Passing_(99_Py_%7C_80_JS)-2563EB?style=for-the-badge)](#7-testing--verification)

**Problem Statement PS-035** · Collects live telemetry from a 5-router Containerlab network (`R1`–`R5`), separates physical link breaks from BGP/routing failures, streams real-time root-cause diagnosis to an interactive 3D/2D React console in **~5–10 seconds**, and adds **NETSCOPE Resolve** — an evidence-grounded AI advisory, impact, and human-in-the-loop recovery verification workflow.

[🚀 Open Live App](https://netscope-tech.vercel.app/) · [🧪 Interactive Demo](https://netscope-tech.vercel.app/demo) · [🤖 Resolve Workflow](#2-key-features) · [📡 Architecture](#1-system-architecture) · [⚡ Fault Lab](#6-ubuntu-lab-collector--live-fault-injection)

</div>

---

> [!IMPORTANT]
> **Read-Only Cloud Boundary:** Neither the Vercel frontend nor the Render API ever invokes Docker or SSHs into routers. Only the hardened [netscope-telemetry.service](deploy/systemd/netscope-telemetry.service) on the Ubuntu lab VM reads router state and pushes bounded snapshots over HTTPS. All AI remediation proposals are strictly `READ_ONLY_ADVISORY` (`execution_permitted = false`).

### Verified Live & Recorded Results (`65d2bc3`)

| Experiment | Mode | AI Model & Guardrails | Verification Outcome |
| :--- | :--- | :--- | :--- |
| **Live Physical Fault (`RES-7416e4e2d042`)** | `live_snapshot` | `nvidia/nemotron-3.5-super-vl:free` + grounded physical fallback | `R1-R2` restored (`<= 6s` lab convergence) → `LIVE_VERIFICATION` `5/5 PASS` (`24.7s` to `RESOLVED`) |
| **Recorded BGP Fault (`RES-6cd0dd96bd9c`)** | `recorded_demo` | `nvidia/nemotron-3.5-super-vl:free` (`llm_openrouter`) + BM25 RAG | Diagnosed `R2-R4` (`EV-101`–`EV-106`) → `TSK-870822d71f96` → `RECOVERY_CONFIRMED` |
| **Healthy Live Abstention (`RES-ab859ecbd9ab`)** | `live_snapshot` | Deterministic abstention gate | `NO_FAULT_DETECTED` (zero false positives or invented targets) |

---

## 1. System Architecture

```mermaid
flowchart LR
  subgraph VM["Ubuntu Lab VM (Containerlab PS-035)"]
    R["5 FRR Routers<br/>(R1 - R5)"] --> C["Parallel Collector + ICMP Probes<br/>(~2s ThreadPool sweep)"]
    C --> U["systemd Uploader<br/>(5s interval)"]
  end

  subgraph CLOUD["Cloud Control Plane"]
    API["Flask API on Render<br/>Diagnosis · Resolve AI · Impact"]
    OR["OpenRouter :free<br/>+ BM25 FRR Runbooks"]
    FB[("Firebase Auth &<br/>Firestore")]
    API <--> OR
    API <--> FB
  end

  subgraph UI["Vercel React 19 Console"]
    LIVE["/dashboard/live<br/>(3D WebGL + 5s Poll)"]
    DEMO["/demo<br/>(5-Tab + Resolve Eval)"]
    INV["/dashboard/investigate<br/>(Evidence + AI Resolve)"]
  end

  U -->|"HTTPS POST<br/>/api/telemetry/ingest"| API
  API -->|"HTTPS GET<br/>/api/live/snapshot"| LIVE
  FB -->|"Auth + Saved Reports"| UI
```

---

## 2. Key Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🧪 5-Tab Interactive Demo (<code>/demo</code>)</h3>
      <ul>
        <li><b>Overview &amp; Topology:</b> Interactive 5-router SVG map, live link/router inspector, and device inventory.</li>
        <li><b>Diagnostics &amp; Impact:</b> Separates raw symptoms from ranked hypotheses + BFS blast-radius impact.</li>
        <li><b>Evidence &amp; Incidents:</b> Chronological evidence timeline and incident lifecycle ledger.</li>
        <li><b>Manual vs NETSCOPE:</b> 4-stage side-by-side comparison showing replaced CLI commands and 96×–250× speedup.</li>
        <li><b>Benchmark Evaluation:</b> Held-out Top-1, Top-3, Abstention, and Resolve AI evaluation metrics from <code>tools/evaluate_runs.py</code> &amp; <code>tools/evaluate_resolve.py</code>.</li>
        <li><b>Investigate with AI:</b> Deep-links any demo scenario directly into the authenticated Resolve workflow.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>📡 Live Control Room (<code>/dashboard/live</code>)</h3>
      <ul>
        <li><b>Interactive 3D &amp; 2D Topology:</b> Three.js / React Three Fiber 3D network map with broken-cable L1 faults, amber BGP states, evidence drawers, and automatic 2D fallback.</li>
        <li><b>~5s End-to-End Updates:</b> Parallel collector + 5s uploader + 5s UI auto-check polling.</li>
        <li><b>Insightful Trend Charts:</b> Auto-generated plain-English insight banner, clickable link pills, and <code>Per-link (5)</code> vs <code>Directional (10)</code> toggle.</li>
        <li><b>Link Reachability &amp; Incidents:</b> Bidirectional reply/loss/RTT matrix plus expandable <code>ACTIVE</code> / <code>RESOLVED</code> incident history cards.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🤖 AI Investigation &amp; Recovery (<code>/dashboard/investigate</code>)</h3>
      <ul>
        <li>Works on both <b>Simulated</b> fixtures and <b>Live</b> stored snapshots (with <code>409 SNAPSHOT_MISMATCH</code> freshness guard).</li>
        <li><b>NETSCOPE Resolve (Read-Only Advisory):</b> Bounded LangGraph workflow + OpenRouter <code>:free</code> inference + BM25 FRR runbook RAG + deterministic fallbacks (<code>execution_permitted = false</code>).</li>
        <li><b>Impact, What-If &amp; Human Gate:</b> Service impact &amp; simulated what-if comparison, engineer approval, work-order assignment, manual intervention tracking, and strict post-intervention <code>LIVE_VERIFICATION</code>.</li>
        <li><b>Evidence &amp; Coverage:</b> Cross-layer contradiction checks, router/probe coverage gaps, and Firestore persistence.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>⚙️ Account &amp; Preferences (<code>/dashboard/settings</code>)</h3>
      <ul>
        <li>Account overview strip (verification badge, provider, saved report count, last sign-in).</li>
        <li>Profile editing, email verification, password management, and guarded account deletion.</li>
        <li><b>Live Monitoring Preferences:</b> Custom default polling interval and chart granularity saved locally.</li>
        <li><b>Inline API Health Check:</b> One-click <code>/api/health</code> latency check against Render.</li>
      </ul>
    </td>
  </tr>
</table>

---

## 3. Network Topology (`PS-035`)

```mermaid
flowchart LR
  R1(("R1<br/>AS 65001<br/>192.168.1.1/32")) ---|"10.0.12.0/30<br/>eth1 ↔ eth1"| R2(("R2<br/>AS 65002<br/>192.168.2.1/32"))
  R1 ---|"10.0.13.0/30<br/>eth2 ↔ eth1"| R3(("R3<br/>AS 65003<br/>192.168.3.1/32"))
  R2 ---|"10.0.24.0/30<br/>eth2 ↔ eth1"| R4(("R4<br/>AS 65004<br/>192.168.4.1/32"))
  R3 ---|"10.0.34.0/30<br/>eth2 ↔ eth2"| R4
  R4 ---|"10.0.45.0/30<br/>eth3 ↔ eth1"| R5(("R5<br/>AS 65005<br/>192.168.5.1/32"))
```

### Diagnostic Correlation Pipeline

```mermaid
flowchart LR
  A["1. Collect<br/>BGP · Links · Probes · Logs"] --> B["2. Detect<br/>Interface & Session Anomalies"]
  B --> C["3. Correlate<br/>Rank Candidate Root Links"]
  C --> D["4. Assess Impact<br/>BFS Partition & Redundancy"]
  D --> E["5. Track Incidents<br/>ACTIVE ⇄ RESOLVED"]
```

---

## 4. Repository Structure

```text
.
├── app/
│   ├── api/            # Flask REST API, Resolve blueprint, Firebase auth security, Firestore stores
│   ├── collector/      # Parallel Docker/FRR telemetry collector, ICMP probes, uploader, fault_lab CLI
│   ├── diagnosis/      # BGP parser, root-cause correlator, BFS impact analysis, incident tracker
│   ├── resolve/        # LangGraph workflows, OpenRouter :free client, BM25 RAG, What-If, verification
│   └── topology.py     # Shared PS-035 topology loader
├── deploy/systemd/     # Hardened Ubuntu systemd unit for read-only telemetry upload
├── docs/               # Deployment, Resolve dev, runbook, live-mode, and PS-035 alignment guides
├── frontend/           # React 19 + Vite + Three.js workspace, Resolve panel, demo fixtures, and tests
├── lab/                # Containerlab definition (ps035.clab.yml), FRR configs, 16 fault scenarios
├── tests/              # Python backend, collector, benchmark, and Resolve phase unit tests
└── tools/              # Benchmark runner, labeler, Resolve evaluator, held-out evaluator, ML trainer
```

---

## 5. Local Development Setup

### Frontend (`frontend/`)
1. Install dependencies:
   ```bash
   cd frontend
   npm install
   ```
2. Create `frontend/.env.local` (ignored by git):
   ```env
   VITE_LIVE_API_BASE_URL=/api
   VITE_API_PROXY_TARGET=https://netscope-api.onrender.com

   VITE_FIREBASE_API_KEY=...
   VITE_FIREBASE_AUTH_DOMAIN=...
   VITE_FIREBASE_PROJECT_ID=...
   VITE_FIREBASE_STORAGE_BUCKET=...
   VITE_FIREBASE_MESSAGING_SENDER_ID=...
   VITE_FIREBASE_APP_ID=...
   ```
   > [!TIP]
   > Setting `VITE_LIVE_API_BASE_URL=/api` routes local `/api/*` requests through Vite's proxy ([vite.config.js](frontend/vite.config.js)) to Render with zero CORS issues (or set `VITE_API_PROXY_TARGET=http://127.0.0.1:5000` for a local Flask backend).
3. Start the dev server:
   ```bash
   npm run dev -- --port 5173
   ```

### Backend (Optional Local Flask Server)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
flask --app app.api.main run --port 5000
```

---

## 6. Ubuntu Lab Collector & Live Fault Injection

On the Ubuntu lab VM (with Docker and Containerlab installed):

```bash
# 1. Deploy the 5-router Containerlab topology
sudo containerlab deploy -t lab/ps035.clab.yml --reconfigure

# 2. Verify all 5 containers and the telemetry uploader service
sudo python3 -m app.collector.fault_lab check
sudo systemctl status netscope-telemetry.service

# 3. Inject & restore a fault (updates /dashboard/live in ~5–10s)
sudo python3 -m app.collector.fault_lab apply link_r1_r2_down --confirm-lab ps035
sudo python3 -m app.collector.fault_lab restore link_r1_r2_down --confirm-lab ps035
```

<details>
<summary><b>📋 View all 16 guarded fault scenarios across R1–R5</b></summary>

| Link | Physical Link Down | BGP Peer Shutdown | 200ms Delay + 20% Loss | Prefix Withdrawal |
| :--- | :--- | :--- | :--- | :--- |
| **R1–R2** | `link_r1_r2_down` | `bgp_r1_r2_shutdown` | `degraded_r1_r2` | — |
| **R1–R3** | `link_r1_r3_down` | `bgp_r1_r3_shutdown` | `degraded_r1_r3` | — |
| **R2–R4** | `link_r2_r4_down` | `bgp_r2_r4_shutdown` | `degraded_r2_r4` | — |
| **R3–R4** | `link_r3_r4_down` | `bgp_r3_r4_shutdown` | `degraded_r3_r4` | — |
| **R4–R5** | `link_r4_r5_down` | `bgp_r4_r5_shutdown` | `degraded_r4_r5` | `route_r5_withdrawal` |

Run `sudo python3 -m app.collector.fault_lab list` on the lab VM to inspect all scenarios.

</details>

---

## 7. Testing & Verification

| Suite | Command | Coverage |
| :--- | :--- | :--- |
| **Backend, Collector & Resolve** | `python3 -m unittest discover -s tests -q` | **99 tests** (diagnosis, collector, ingest, history, benchmark, Resolve phases 2–9) |
| **Frontend Unit Tests** | `cd frontend && npm test` | **80 tests** (demo scenarios, navigation, trends, investigation, Resolve API, auth) |
| **Frontend Lint & Build** | `cd frontend && npm run lint && npm run build` | ESLint + Vite production bundle |

---

## 8. Backend API Reference

<details>
<summary><b>🔌 Expand REST API Endpoints (Flask / Render)</b></summary>

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Service health check (`{"service":"NETSCOPE Network Diagnosis API","status":"ok"}`). |
| `GET` | `/api/live/snapshot` | Authenticated read-only live snapshot, diagnosis, incidents, and probe history. |
| `POST` | `/api/telemetry/ingest` | Bearer-token-authenticated snapshot ingestion from the Ubuntu lab collector. |
| `GET` | `/api/resolve/fixtures` | Lists supported recorded demo scenarios for Resolve. |
| `GET` | `/api/resolve/verification-fixtures` | Lists simulated post-intervention recovery fixtures. |
| `POST` | `/api/resolve/runs` | Creates an idempotent Resolve AI investigation run (demo or fresh live snapshot). |
| `GET` | `/api/resolve/runs` | Lists persisted Resolve runs for owner or assigned operator (`?role=assigned`). |
| `GET` | `/api/resolve/runs/<run_id>` | Retrieves a persisted Resolve run, proposal, impact, and audit trail. |
| `POST` | `/api/resolve/runs/<run_id>/decision` | Revision-bound engineer approval, rejection, or re-investigation. |
| `POST` | `/api/resolve/runs/<run_id>/assign` | Assigns an authorized operator work order (`AWAITING_OPERATOR`). |
| `POST` | `/api/resolve/runs/<run_id>/intervention` | Records manual intervention completion (`AWAITING_VERIFICATION`). |
| `POST` | `/api/resolve/runs/<run_id>/verify` | Runs deterministic `LIVE_VERIFICATION` or `SIMULATED_VERIFICATION`. |
| `GET` | `/api/resolve/memory` | Lists trusted incident recovery memory (`live_verified` by default). |
| `GET` | `/api/telemetry` | Latest local telemetry snapshot (local directory mode). |
| `GET` | `/api/diagnosis` | Diagnostic engine output for latest local snapshot. |
| `GET` | `/api/incidents` | Stored incident history records. |
| `POST` | `/api/refresh` | Optional admin-gated local collection trigger (disabled by default). |

</details>

---

## 9. Documentation Index

- [Resolve Development & Evaluation Guide](docs/RESOLVE_DEV.md)
- [Deployment Guide](docs/DEPLOYMENT.md)
- [Live Mode Architecture](docs/LIVE_MODE.md)
- [Live Telemetry Service (systemd)](docs/LIVE_TELEMETRY_SERVICE.md)
- [Fault Lab Runbook](docs/FAULT_LAB_RUNBOOK.md)
- [Account Settings Spec](docs/ACCOUNT_SETTINGS.md)
- [PS-035 Alignment](docs/PS035_ALIGNMENT.md)

---

## 10. Repository Activity

<div align="center">
  <a href="https://github.com/aiori-hackathon/A3-PS035-TC262">
    <img src="https://gitbanners.com/aiori-hackathon/A3-PS035-TC262.svg" alt="NETSCOPE Repository Activity Banner" width="100%" />
  </a>
</div>
