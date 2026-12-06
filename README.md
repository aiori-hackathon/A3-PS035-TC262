# NETSCOPE — Evidence-Led Network Fault Localization & Live Telemetry

NETSCOPE is an evidence-first network operations and fault localization platform built for **PS-035**. It collects telemetry from a 5-router Containerlab FRRouting topology (`R1`–`R5`), correlates interface state, active ICMP probes, BGP session health, and router logs into ranked root-cause hypotheses, and streams snapshots to a Firebase-authenticated React operations console.

- **Live Frontend (Vercel):** https://netscope-tech.vercel.app/
- **Live Backend API (Render):** https://netscope-api.onrender.com

---

## Table of Contents

1. [System Architecture](#1-system-architecture)
2. [Key Features](#2-key-features)
3. [Network Topology (`PS-035`)](#3-network-topology-ps-035)
4. [Repository Structure](#4-repository-structure)
5. [Local Development Setup](#5-local-development-setup)
6. [Ubuntu Lab Collector & Live Fault Injection](#6-ubuntu-lab-collector--live-fault-injection)
7. [Testing & Verification](#7-testing--verification)
8. [Backend API Reference](#8-backend-api-reference)
9. [Documentation Index](#9-documentation-index)

---

## 1. System Architecture

```text
+-----------------------------------+        HTTPS POST (/api/telemetry/ingest)
|  Ubuntu VM (Containerlab PS-035)  | -------------------------------------------+
|  • 5 FRR 10.7.1 Routers (R1–R5)   |                                            v
|  • Parallel Collector + Probes    |                            +-------------------------------+
|  • systemd Uploader (~5s cycle)   |                            |  Flask API (Render)           |
+-----------------------------------+                            |  • Diagnosis & Impact Engine  |
                                                                 |  • Incident Lifecycle Tracker |
+-----------------------------------+        HTTPS GET           |  • Firebase Token Auth        |
|  React 19 Web App (Vercel)        | <------------------------> +---------------+---------------+
|  • /demo (Tabbed Walkthrough)     |     (/api/live/snapshot)                   |
|  • /dashboard/live (5s Auto-Poll) |                                            v
|  • /dashboard/investigate         |                            +-------------------------------+
|  • /dashboard/investigations      |                            |  Firebase Auth & Firestore    |
|  • /dashboard/settings            |                            +-------------------------------+
+-----------------------------------+
```

- **Read-Only Cloud Boundary:** The Vercel frontend and Render API never invoke Docker or SSH into routers. Only the hardened [netscope-telemetry.service](deploy/systemd/netscope-telemetry.service) on the lab VM reads router state and uploads bounded snapshots.

---

## 2. Key Features

### Interactive Demo Lab (`/demo`)
Organized into a **5-tab focused workspace** with a pinned scenario switcher (`Healthy`, `Link failure`, `BGP mismatch`, `Multiple faults`) and an `All sections` toggle:
- **Overview & Topology:** Live device/health KPIs, interactive 5-router SVG map, link/router inspector, and router inventory.
- **Diagnostics & Impact:** Directly observed symptoms separated from ranked root-cause hypotheses and graph-theoretic blast-radius impact (`app/diagnosis/impact_analysis.py`).
- **Evidence & Incidents:** Chronological evidence timeline and incident lifecycle records.
- **Manual vs NETSCOPE:** Interactive 4-stage side-by-side comparison showing replaced CLI commands, triage traps, and time-to-diagnosis gains (`frontend/src/components/ManualVsNetscope.jsx`).
- **Benchmark Evaluation:** Held-out Top-1, Top-3, and Abstention accuracy metrics generated from `tools/evaluate_runs.py` (`frontend/public/demo/benchmark_results.json`).

### Live Monitoring Control Room (`/dashboard/live`)
- **5-Second End-to-End Pipeline:** Parallel `ThreadPoolExecutor` router/probe collection (`app/collector/telemetry.py`, `app/collector/measurements.py`), 5s uploader cycle (`app/collector/upload.py`), and 5s UI auto-check polling.
- **Link Performance Over Time:** Auto-generated plain-English insight banner, clickable link filter pills, `Per-link (5)` vs `Directional (10)` chart toggle, and RTT/packet-loss trends (`frontend/src/utils/telemetryTrends.js`).
- **Link Reachability Matrix:** Clean 5-row adjacency matrix displaying bidirectional reply counts, packet loss, and un-truncated RTT values.
- **Incident History:** Structured `ACTIVE` / `RESOLVED` cards with severity, duration span, status filters, and expand/collapse toggle.

### Guided Fault Investigation (`/dashboard/investigate`)
- Supports both **Simulated lab** scenarios and **Live telemetry** (`?source=live`).
- **Contradictory Evidence Analysis:** Automatically flags cross-layer contradictions (e.g., physical link reachable with 0% loss while BGP fails) and directional probe asymmetry.
- **Missing Evidence & Coverage:** Tracks router collection completeness, probed links, parsed syslog events, and explicit coverage gaps (`frontend/src/services/faultInvestigation.js`).
- **Save & Export (`/dashboard/investigations`):** Persist investigations to Firestore, add operator notes, filter/search history, and export structured reports.

### Account & Preferences (`/dashboard/settings`)
- Profile management, email verification, password change/reset, and guarded account deletion (`frontend/src/pages/AccountSettings.jsx`).
- Saved **Live Monitoring preferences** (`localStorage`: default polling interval and chart granularity) and an inline **Live API health check** (`/api/health`).

---

## 3. Network Topology (`PS-035`)

```text
         10.0.12.0/30                    10.0.24.0/30
  ( R1 )==============( R2 )====================================\\
    ||                                                           \\
    || 10.0.13.0/30                                              ( R4 )===========( R5 )
    ||                                                           //  10.0.45.0/30
  ( R3 )========================================================//
                         10.0.34.0/30
```

| Link ID | Subnet | Endpoint A | Endpoint B |
| :--- | :--- | :--- | :--- |
| `R1-R2` | `10.0.12.0/30` | `r1:eth1` (`10.0.12.1`) | `r2:eth1` (`10.0.12.2`) |
| `R1-R3` | `10.0.13.0/30` | `r1:eth2` (`10.0.13.1`) | `r3:eth1` (`10.0.13.2`) |
| `R2-R4` | `10.0.24.0/30` | `r2:eth2` (`10.0.24.1`) | `r4:eth1` (`10.0.24.2`) |
| `R3-R4` | `10.0.34.0/30` | `r3:eth2` (`10.0.34.1`) | `r4:eth2` (`10.0.34.2`) |
| `R4-R5` | `10.0.45.0/30` | `r4:eth3` (`10.0.45.1`) | `r5:eth1` (`10.0.45.2`) |

---

## 4. Repository Structure

```text
.
├── app/
│   ├── api/            # Flask REST API, Firebase auth security, Firestore telemetry store
│   ├── collector/      # Parallel Docker/FRR telemetry collector, ICMP probes, uploader, fault_lab CLI
│   ├── diagnosis/      # BGP parser, root-cause correlator, BFS impact analysis, incident tracker
│   └── topology.py     # Shared PS-035 topology loader
├── deploy/systemd/     # Hardened Ubuntu systemd unit for read-only telemetry upload
├── docs/               # Deployment, runbook, live-mode, and PS-035 alignment guides
├── frontend/           # React 19 + Vite workspace, demo fixtures, and unit tests
├── lab/                # Containerlab definition (ps035.clab.yml), FRR configs, 16 fault scenarios
├── tests/              # Python backend, collector, and benchmark unit tests
└── tools/              # Benchmark runner, labeler, held-out evaluator, optional ML trainer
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
   Using `VITE_LIVE_API_BASE_URL=/api` routes local `/api/*` calls through Vite's proxy (`frontend/vite.config.js`) to Render without CORS errors, or to `http://127.0.0.1:5000` if running Flask locally.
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

1. **Deploy the 5-router lab:**
   ```bash
   sudo containerlab deploy -t lab/ps035.clab.yml --reconfigure
   ```
2. **Verify containers & telemetry uploader:**
   ```bash
   sudo python3 -m app.collector.fault_lab check
   sudo systemctl status netscope-telemetry.service
   ```
3. **Inject or restore any of the 16 guarded fault scenarios across all 5 links:**
   ```bash
   # List all 16 scenarios (interface_down, bgp_peer_shutdown, delay_and_loss, prefix_withdrawal)
   sudo python3 -m app.collector.fault_lab list

   # Apply & restore example (R1-R2 link down)
   sudo python3 -m app.collector.fault_lab apply link_r1_r2_down --confirm-lab ps035
   sudo python3 -m app.collector.fault_lab restore link_r1_r2_down --confirm-lab ps035
   ```
   Changes appear on `/dashboard/live` within ~5–10 seconds when the uploader service is running.

---

## 7. Testing & Verification

### Backend & Collector Tests (Python — 41 tests)
```bash
python3 -m unittest discover -s tests -q
```

### Frontend Tests, Lint & Build (Node/Vite — 69 tests)
```bash
cd frontend
npm test
npm run lint
npm run build
```

---

## 8. Backend API Reference

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Service health check (`{"service":"NETSCOPE Network Diagnosis API","status":"ok"}`). |
| `GET` | `/api/live/snapshot` | Authenticated read-only live snapshot, diagnosis, incidents, and probe history. |
| `POST` | `/api/telemetry/ingest` | Bearer-token-authenticated snapshot ingestion from the Ubuntu lab collector. |
| `GET` | `/api/telemetry` | Latest local telemetry snapshot (local directory mode). |
| `GET` | `/api/diagnosis` | Diagnostic engine output for latest local snapshot. |
| `GET` | `/api/incidents` | Stored incident history records. |
| `POST` | `/api/refresh` | Optional admin-gated local collection trigger (disabled by default). |

---

## 9. Documentation Index

- [Deployment Guide](docs/DEPLOYMENT.md)
- [Live Mode Architecture](docs/LIVE_MODE.md)
- [Live Telemetry Service (systemd)](docs/LIVE_TELEMETRY_SERVICE.md)
- [Fault Lab Runbook](docs/FAULT_LAB_RUNBOOK.md)
- [Account Settings Spec](docs/ACCOUNT_SETTINGS.md)
- [PS-035 Alignment](docs/PS035_ALIGNMENT.md)
