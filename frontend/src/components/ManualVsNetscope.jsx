import { useState } from "react";
import {
  Activity,
  ArrowRight,
  CheckCircle2,
  Clock3,
  Cpu,
  GitBranch,
  Layers,
  ShieldAlert,
  Terminal,
  Zap,
} from "lucide-react";

const SCENARIO_PROFILES = {
  healthy: {
    label: "Healthy baseline verification",
    manualTime: "8–12 min",
    netscopeTime: "~5 sec",
    manualCommands: 15,
    speedup: "96× faster",
    trap: "Must manually verify all 5 routers and 10 probe directions before signing off.",
    cliSteps: [
      { cmd: "ssh r1 'vtysh -c \"show bgp summary\"'", note: "Check R1 peers one by one" },
      { cmd: "ssh r2 'ip -br link && ping -c 5 10.0.24.2'", note: "Repeat across R2, R3, R4, R5" },
      { cmd: "ssh r4 'docker logs --since 5m clab-ps035-r4'", note: "Scan raw logs for silent drops" },
    ],
    stages: [
      {
        title: "1. Collect state",
        manual: "SSH into each router sequentially (R1 → R5) and run 15+ CLI checks.",
        netscope: "Parallel ThreadPool collection across all 5 routers + 10 directional probes in ~2s.",
      },
      {
        title: "2. Verify health",
        manual: "Cross-check IP addresses, interface flags, and BGP Established counts by hand.",
        netscope: "Deterministic validator confirms 5/5 routers healthy, 0% loss, 0 findings.",
      },
      {
        title: "3. Topology context",
        manual: "Mentally map which interfaces belong to which /30 subnet.",
        netscope: "Live topology graph immediately marks all 5 links observed_healthy.",
      },
      {
        title: "4. Audit trail",
        manual: "Copy-paste terminal output into notes or screenshots.",
        netscope: "One-click Save Investigation stores full snapshot & evidence in Firestore.",
      },
    ],
  },
  link_failure: {
    label: "Physical link failure (R2–R4)",
    manualTime: "15–22 min",
    netscopeTime: "~6 sec",
    manualCommands: 18,
    speedup: "150× faster",
    trap: "BGP alarms fire on both R2 and R4 simultaneously—operators often debug BGP before noticing eth2 is down.",
    cliSteps: [
      { cmd: "vtysh -c 'show bgp summary'  # on R1, R2, R4", note: "Sees 10.0.24.2 Active/Idle — unclear if BGP or L1" },
      { cmd: "ip -br link show dev eth2  # on R2", note: "Finally spots LOWER_UP missing on eth2" },
      { cmd: "ping -I 10.0.24.1 -c 5 10.0.24.2", note: "100% packet loss confirms physical break" },
    ],
    stages: [
      {
        title: "1. Triage alarms",
        manual: "Multiple BGP neighbor-down alerts appear; unclear which router is the root cause.",
        netscope: "Separates physical interface_down + 100% probe loss from downstream BGP symptoms.",
      },
      {
        title: "2. Isolate link",
        manual: "Check interface counters and ping across R1–R2, R2–R4, R3–R4 manually.",
        netscope: "Ranks R2–R4 #1 with high confidence and cites exact R2 eth2 + R4 eth1 evidence.",
      },
      {
        title: "3. Blast radius",
        manual: "Manually trace alternate paths (R1 → R3 → R4) to check if traffic is partitioned.",
        netscope: "Automatically computes redundant path availability and affected prefixes.",
      },
      {
        title: "4. Recovery check",
        manual: "Re-run pings and show bgp summary repeatedly until sessions converge.",
        netscope: "Auto-polls every 5s and marks the incident RESOLVED once probes & BGP recover.",
      },
    ],
  },
  bgp_failure: {
    label: "BGP configuration mismatch",
    manualTime: "20–30 min",
    netscopeTime: "~6 sec",
    manualCommands: 22,
    speedup: "200× faster",
    trap: "Physical pings succeed (0% loss), misleading operators into thinking the link is fine while routes are blackholed.",
    cliSteps: [
      { cmd: "ping 10.0.12.2  # 0% loss, 0.2ms RTT", note: "Physical layer looks healthy — false sense of security" },
      { cmd: "vtysh -c 'show bgp neighbors 10.0.12.2'", note: "Must read verbose neighbor output for ASN/notification" },
      { cmd: "grep -i 'bad peer as' /var/log/frr/*", note: "Correlate syslog notification across both peers" },
    ],
    stages: [
      {
        title: "1. Avoid false healthy",
        manual: "Ping succeeds, so first-line checks may dismiss the link as healthy.",
        netscope: "Explicitly flags: physical link reachable, but BGP session down / ASN mismatch.",
      },
      {
        title: "2. Correlate logs",
        manual: "Search FRR logs on both ends to find remote_as_mismatch / NOTIFICATION.",
        netscope: "Parses syslog_events automatically and links them to the exact BGP peer.",
      },
      {
        title: "3. Pinpoint root cause",
        manual: "Compare running-config on R1 vs R2 line by line.",
        netscope: "Surfaces bgp_configuration_mismatch as top-ranked hypothesis with evidence.",
      },
      {
        title: "4. Guided fix",
        manual: "Draft post-incident summary manually from terminal scrollback.",
        netscope: "Exports structured root-cause report with operator notes.",
      },
    ],
  },
  multiple_faults: {
    label: "Simultaneous multi-fault incident",
    manualTime: "30–45 min",
    netscopeTime: "~7 sec",
    manualCommands: 28,
    speedup: "250× faster",
    trap: "Two unrelated faults overlap in the same window; manual triage easily merges them into one wrong hypothesis.",
    cliSteps: [
      { cmd: "ssh r1..r5 'vtysh -c \"show bgp summary\"'", note: "Flood of alerts across multiple links at once" },
      { cmd: "ssh r2 'ip -br link' && ssh r3 'tc qdisc show'", note: "Must check L1 down AND netem degradation separately" },
      { cmd: "traceroute / mtr across R1 -> R4 -> R5", note: "Hard to tell which failure causes which symptom" },
    ],
    stages: [
      {
        title: "1. De-duplicate chaos",
        manual: "Dozens of raw syslog & BGP alerts overwhelm the operator.",
        netscope: "Groups findings per link so independent faults stay cleanly separated.",
      },
      {
        title: "2. Separate fault types",
        manual: "Easy to miss packet loss/degradation on one link while fixing a hard down on another.",
        netscope: "Ranks each candidate root cause independently with its own supporting evidence.",
      },
      {
        title: "3. Partition awareness",
        manual: "Calculating combined topology impact across two broken links is error-prone.",
        netscope: "Graph impact analysis evaluates remaining paths under combined failures.",
      },
      {
        title: "4. Incident tracking",
        manual: "Hard to track which of the two faults recovered first.",
        netscope: "Tracks each link's incident lifecycle independently (ACTIVE vs RESOLVED).",
      },
    ],
  },
};

export default function ManualVsNetscope({ scenarioId = "healthy", snapshot }) {
  const [activeStage, setActiveStage] = useState(0);
  const [showCli, setShowCli] = useState(true);

  const profile = SCENARIO_PROFILES[scenarioId] || SCENARIO_PROFILES.healthy;
  const findingsCount = snapshot?.diagnosis?.findings?.length ?? 0;
  const causesCount = snapshot?.diagnosis?.candidate_root_causes?.length ?? 0;
  const evidenceCount = snapshot?.evidence?.length ?? 0;
  const stage = profile.stages[activeStage] || profile.stages[0];

  return (
    <div className="mvn-wrapper">
      <div className="mvn-kpi-strip" role="region" aria-label="Comparison summary metrics">
        <div className="mvn-kpi-card is-manual">
          <span className="mvn-kpi-label">
            <Terminal size={14} /> MANUAL CLI WORKFLOW
          </span>
          <strong>{profile.manualTime}</strong>
          <small>{profile.manualCommands}+ sequential SSH / vtysh / ping commands</small>
        </div>

        <div className="mvn-kpi-card is-netscope">
          <span className="mvn-kpi-label">
            <Cpu size={14} /> NETSCOPE ENGINE
          </span>
          <strong>{profile.netscopeTime}</strong>
          <small>
            1 parallel sweep · {findingsCount} findings → {causesCount} ranked cause
            {causesCount === 1 ? "" : "s"}
          </small>
        </div>

        <div className="mvn-kpi-card is-gain">
          <span className="mvn-kpi-label">
            <Zap size={14} /> TIME-TO-DIAGNOSIS GAIN
          </span>
          <strong>{profile.speedup}</strong>
          <small>{evidenceCount} evidence items correlated automatically</small>
        </div>
      </div>

      <div className="mvn-trap-banner">
        <ShieldAlert size={17} />
        <div>
          <strong>Common manual triage trap ({profile.label}):</strong>{" "}
          <span>{profile.trap}</span>
        </div>
      </div>

      <div className="mvn-stage-bar" role="tablist" aria-label="Investigation workflow stages">
        {profile.stages.map((item, index) => (
          <button
            key={item.title}
            type="button"
            role="tab"
            aria-selected={activeStage === index}
            className={`mvn-stage-pill ${activeStage === index ? "is-active" : ""}`}
            onClick={() => setActiveStage(index)}
          >
            {item.title}
          </button>
        ))}
        <button
          type="button"
          className="mvn-next-btn"
          onClick={() => setActiveStage((prev) => (prev + 1) % profile.stages.length)}
        >
          Next stage <ArrowRight size={14} />
        </button>
      </div>

      <div className="mvn-compare-grid">
        <article className="mvn-side-card is-manual-panel">
          <header>
            <div>
              <span className="mvn-badge is-warn">TRADITIONAL OPERATOR</span>
              <h3>Manual CLI Troubleshooting</h3>
            </div>
            <Clock3 size={18} />
          </header>
          <p className="mvn-stage-copy">{stage.manual}</p>

          <div className="mvn-cli-toggle">
            <button type="button" onClick={() => setShowCli((prev) => !prev)}>
              <Terminal size={13} />
              {showCli ? "Hide replaced CLI commands" : "Show replaced CLI commands"}
            </button>
          </div>

          {showCli && (
            <div className="mvn-terminal" aria-label="Sample manual CLI commands">
              {profile.cliSteps.map((step) => (
                <div key={step.cmd} className="mvn-terminal-row">
                  <code>$ {step.cmd}</code>
                  <span># {step.note}</span>
                </div>
              ))}
            </div>
          )}
        </article>

        <article className="mvn-side-card is-netscope-panel">
          <header>
            <div>
              <span className="mvn-badge is-ok">EVIDENCE-LED PIPELINE</span>
              <h3>NETSCOPE Automated Correlation</h3>
            </div>
            <CheckCircle2 size={18} />
          </header>
          <p className="mvn-stage-copy">{stage.netscope}</p>

          <ul className="mvn-checklist">
            <li>
              <Activity size={15} />
              <span>
                <strong>Parallel telemetry:</strong> Collects BGP, link state, syslog, and 10
                directional probes together.
              </span>
            </li>
            <li>
              <GitBranch size={15} />
              <span>
                <strong>Root-cause separation:</strong> Distinguishes L1 link breaks from BGP ASN
                mismatches without guesswork.
              </span>
            </li>
            <li>
              <Layers size={15} />
              <span>
                <strong>Scenario snapshot live:</strong> {findingsCount} signals, {causesCount}{" "}
                ranked root cause{causesCount === 1 ? "" : "s"}, {evidenceCount} evidence records.
              </span>
            </li>
          </ul>
        </article>
      </div>
    </div>
  );
}
