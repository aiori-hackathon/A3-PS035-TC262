import { useEffect, useState } from "react";
import { CheckCircle2, Info, Target, XCircle } from "lucide-react";

function pct(value) {
  return typeof value === "number" ? `${Math.round(value * 100)}%` : "—";
}

function prettyScenario(id) {
  return String(id || "")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

export default function BenchmarkDashboard({ activeScenarioId, onSelectScenario }) {
  const [state, setState] = useState({ data: null, loading: true, error: "" });
  const [filter, setFilter] = useState("all");

  useEffect(() => {
    const controller = new AbortController();
    fetch("/demo/benchmark_results.json", { signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then((data) => setState({ data, loading: false, error: "" }))
      .catch((err) => {
        if (err.name !== "AbortError") {
          setState({ data: null, loading: false, error: "Could not load benchmark results." });
        }
      });
    return () => controller.abort();
  }, []);

  if (state.loading) {
    return <div className="demo-loading">Loading benchmark evaluation metrics…</div>;
  }

  if (state.error || !state.data?.summary) {
    return <div className="demo-loading">{state.error || "Benchmark data unavailable."}</div>;
  }

  const { summary, cases = [] } = state.data;
  const visibleCases = cases.filter((item) => {
    if (filter === "fault") return item.expected !== null;
    if (filter === "baseline") return item.expected === null;
    return true;
  });

  const metrics = [
    {
      label: "TOP-1 ACCURACY",
      value: pct(summary.top1_accuracy),
      sub: `${summary.fault_cases} fault cases evaluated`,
      ratio: summary.top1_accuracy ?? 0,
      tone: "ok",
    },
    {
      label: "TOP-3 ACCURACY",
      value: pct(summary.top3_accuracy),
      sub: "Expected link within top 3 ranked causes",
      ratio: summary.top3_accuracy ?? 0,
      tone: "ok",
    },
    {
      label: "ABSTENTION ACCURACY",
      value: pct(summary.unsupported_abstention_accuracy),
      sub: `${pct(summary.unsupported_conclusion_rate)} false conclusion rate`,
      ratio: summary.unsupported_abstention_accuracy ?? 0,
      tone: "accent",
    },
    {
      label: "LABELED SCENARIOS",
      value: String(summary.labeled_records ?? cases.length),
      sub: `${summary.fault_cases} fault · ${summary.unsupported_cases} baseline`,
      ratio: 1,
      tone: "neutral",
    },
  ];

  return (
    <div className="bench-wrapper">
      <div className="bench-kpi-grid" role="region" aria-label="Benchmark accuracy summary">
        {metrics.map((metric) => (
          <div key={metric.label} className={`bench-kpi-card is-${metric.tone}`}>
            <span className="bench-kpi-label">{metric.label}</span>
            <strong>{metric.value}</strong>
            <div className="bench-bar-track" aria-hidden="true">
              <div
                className="bench-bar-fill"
                style={{ width: `${Math.round(metric.ratio * 100)}%` }}
              />
            </div>
            <small>{metric.sub}</small>
          </div>
        ))}
      </div>

      <div className="bench-toolbar">
        <div className="bench-filters" role="group" aria-label="Filter benchmark cases">
          {[
            ["all", `All cases (${cases.length})`],
            ["fault", `Fault cases (${cases.filter((c) => c.expected !== null).length})`],
            ["baseline", `Baseline / Abstention (${cases.filter((c) => c.expected === null).length})`],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`bench-filter-pill ${filter === key ? "is-active" : ""}`}
              onClick={() => setFilter(key)}
            >
              {label}
            </button>
          ))}
        </div>
        <span className="bench-source-tag">
          <Target size={13} /> Evaluated via <code>tools/evaluate_runs.py</code>
        </span>
      </div>

      <div className="bench-table-card">
        <table className="bench-table">
          <thead>
            <tr>
              <th>Scenario</th>
              <th>Expected link</th>
              <th>Predicted rank</th>
              <th>Signals</th>
              <th>Confidence</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {visibleCases.map((item) => {
              const isActive = item.id === activeScenarioId;
              return (
                <tr key={item.id} className={isActive ? "is-selected-row" : ""}>
                  <td>
                    <button
                      type="button"
                      className="bench-scenario-btn"
                      onClick={() => onSelectScenario?.(item.id)}
                      title="Load this scenario in the interactive demo"
                    >
                      <strong>{prettyScenario(item.id)}</strong>
                      {isActive && <span className="bench-active-chip">ACTIVE</span>}
                    </button>
                  </td>
                  <td>
                    {item.expected ? (
                      <code className="bench-link-code">{item.expected}</code>
                    ) : (
                      <span className="bench-muted">Abstain (healthy)</span>
                    )}
                  </td>
                  <td>
                    {item.ranked_links?.length ? (
                      <div className="bench-rank-list">
                        {item.ranked_links.map((link, idx) => (
                          <span key={link} className="bench-rank-chip">
                            #{idx + 1} {link}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <span className="bench-muted">No fault asserted</span>
                    )}
                  </td>
                  <td>
                    <span className="bench-counts">
                      {item.findings_count} findings · {item.evidence_count} evidence
                    </span>
                  </td>
                  <td>
                    {item.confidence ? (
                      <span className={`bench-conf is-${item.confidence}`}>
                        {prettyScenario(item.confidence)}
                      </span>
                    ) : (
                      <span className="bench-muted">—</span>
                    )}
                  </td>
                  <td>
                    {item.passed ? (
                      <span className="bench-pass">
                        <CheckCircle2 size={14} /> Pass
                      </span>
                    ) : (
                      <span className="bench-fail">
                        <XCircle size={14} /> Miss
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="bench-note">
        <Info size={15} />
        <span>{summary.note}</span>
      </div>
    </div>
  );
}
