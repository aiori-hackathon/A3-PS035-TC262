const ROUTERS = {
  R1: { x: 120, y: 112, ports: ["R2", "R3"] },
  R2: { x: 310, y: 72, ports: ["R1", "R4"] },
  R3: { x: 120, y: 244, ports: ["R1", "R4"] },
  R4: { x: 476, y: 142, ports: ["R2", "R3", "R5"] },
  R5: { x: 476, y: 264, ports: ["R4"] },
};

const LINKS = [
  ["R1", "R2"],
  ["R1", "R3"],
  ["R2", "R4"],
  ["R3", "R4"],
  ["R4", "R5"],
];

function getLinkState(a, b, scenario) {
  const isR2R4 = (a === "R2" && b === "R4") || (a === "R4" && b === "R2");
  if (!isR2R4) return "healthy";
  if (scenario === "link") return "failed";
  if (scenario === "bgp") return "bgp";
  return "healthy";
}

function getPortTone(routerId, peerId, scenario) {
  const state = getLinkState(routerId, peerId, scenario);
  // Physical link failure turns the R2-R4 ports red; BGP keeps port lights green!
  if (state === "failed") return "down";
  return "up";
}

function splitCableSegments(x1, y1, x2, y2, gapHalf = 36) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len;
  const uy = dy / len;
  const mx = (x1 + x2) / 2;
  const my = (y1 + y2) / 2;
  return {
    mx,
    my,
    seg1: { x1, y1, x2: mx - ux * gapHalf, y2: my - uy * gapHalf },
    seg2: { x1: mx + ux * gapHalf, y1: my + uy * gapHalf, x2, y2 },
  };
}

export default function IsometricNetworkPreview({ scenario }) {
  const ariaState =
    scenario === "link"
      ? "Physical link failure on R2 to R4: cable split with Link down label"
      : scenario === "bgp"
        ? "BGP configuration issue on R2 to R4: cable intact, port lights green, BGP session down badge"
        : "Healthy network: all five routers connected with intact links";

  return (
    <div className="landing-network iso-network" data-scenario={scenario}>
      <div className="landing-network-top">
        <div className="landing-live-indicator">
          <span className="landing-pulse" />
          ISOMETRIC TOPOLOGY · FIXED CAMERA
        </div>
        <span className="landing-network-count">05 ROUTERS / 05 LINKS</span>
      </div>

      <svg
        viewBox="0 0 600 340"
        className="landing-network-svg iso-svg"
        role="img"
        aria-label={`Simulated five-router isometric network: ${ariaState}`}
      >
        <defs>
          <linearGradient id="iso-top-healthy" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#4c6b57" />
            <stop offset="100%" stopColor="#354d3e" />
          </linearGradient>
          <linearGradient id="iso-top-fault" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#774b3d" />
            <stop offset="100%" stopColor="#58342a" />
          </linearGradient>
          <linearGradient id="iso-top-bgp" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#5b573b" />
            <stop offset="100%" stopColor="#423f2b" />
          </linearGradient>
          <filter id="iso-shadow" x="-20%" y="-20%" width="140%" height="150%">
            <feDropShadow dx="0" dy="8" stdDeviation="5" floodColor="#151813" floodOpacity="0.45" />
          </filter>
        </defs>

        {/* Subtle isometric floor plane */}
        <g className="iso-stage" aria-hidden="true">
          <polygon
            points="58,64 318,22 548,118 548,298 118,318 46,248"
            fill="#282c25"
            stroke="#4c5246"
            strokeWidth="1"
            strokeOpacity="0.55"
          />
          <line x1="70" y1="150" x2="530" y2="150" stroke="#4c5246" strokeOpacity="0.25" strokeDasharray="3 6" />
          <line x1="70" y1="225" x2="530" y2="225" stroke="#4c5246" strokeOpacity="0.25" strokeDasharray="3 6" />
          <line x1="215" y1="45" x2="215" y2="305" stroke="#4c5246" strokeOpacity="0.25" strokeDasharray="3 6" />
          <line x1="395" y1="45" x2="395" y2="305" stroke="#4c5246" strokeOpacity="0.25" strokeDasharray="3 6" />
        </g>

        {/* Cables */}
        {LINKS.map(([a, b]) => {
          const state = getLinkState(a, b, scenario);
          const { x: x1, y: y1 } = ROUTERS[a];
          const { x: x2, y: y2 } = ROUTERS[b];
          const { mx, my, seg1, seg2 } = splitCableSegments(x1, y1, x2, y2, 42);

          if (state === "failed") {
            return (
              <g key={`${a}-${b}`} className="iso-link is-failed">
                {/* Floor shadow */}
                <line x1={seg1.x1} y1={seg1.y1 + 12} x2={seg1.x2} y2={seg1.y2 + 12} className="iso-cable-shadow" />
                <line x1={seg2.x1} y1={seg2.y1 + 12} x2={seg2.x2} y2={seg2.y2 + 12} className="iso-cable-shadow" />
                {/* Split severed cable ends */}
                <line x1={seg1.x1} y1={seg1.y1} x2={seg1.x2} y2={seg1.y2} className="iso-cable failed" />
                <line x1={seg2.x1} y1={seg2.y1} x2={seg2.x2} y2={seg2.y2} className="iso-cable failed" />
                <circle cx={seg1.x2} cy={seg1.y2} r="4.5" className="iso-cable-cap" />
                <circle cx={seg2.x1} cy={seg2.y1} r="4.5" className="iso-cable-cap" />
                {/* Clear static + accessible Link down. badge */}
                <g transform={`translate(${mx}, ${my})`} className="iso-badge is-down">
                  <rect x="-42" y="-14" width="84" height="28" rx="14" />
                  <text textAnchor="middle" y="4">Link down.</text>
                </g>
              </g>
            );
          }

          return (
            <g key={`${a}-${b}`} className={`iso-link is-${state}`}>
              {/* Cable shadow on stage */}
              <line x1={x1} y1={y1 + 12} x2={x2} y2={y2 + 12} className="iso-cable-shadow" />
              {/* Intact physical cable sheath (stays green even during BGP issue) */}
              <line x1={x1} y1={y1} x2={x2} y2={y2} className="iso-cable intact" />
              {/* Green pulse on intact links */}
              <line
                x1={x1}
                y1={y1}
                x2={x2}
                y2={y2}
                className={`iso-cable-pulse ${state === "bgp" ? "is-bgp" : "is-healthy"}`}
                aria-hidden="true"
              />
              {state === "bgp" && (
                <g transform={`translate(${mx}, ${my - 14})`} className="iso-badge is-bgp">
                  <rect x="-66" y="-14" width="132" height="28" rx="14" />
                  <text textAnchor="middle" y="4">BGP session down</text>
                </g>
              )}
            </g>
          );
        })}

        {/* Raised 3D Isometric Routers */}
        {Object.entries(ROUTERS).map(([name, info]) => {
          const isR2OrR4 = name === "R2" || name === "R4";
          const isLinkFault = scenario === "link" && isR2OrR4;
          const isBgpFault = scenario === "bgp" && isR2OrR4;
          const topFill = isLinkFault
            ? "url(#iso-top-fault)"
            : isBgpFault
              ? "url(#iso-top-bgp)"
              : "url(#iso-top-healthy)";
          const topStroke = isLinkFault ? "#f0a17b" : isBgpFault ? "#e7c46b" : "#9fd0a9";

          return (
            <g
              key={name}
              className={`iso-router ${isLinkFault ? "is-fault" : isBgpFault ? "is-bgp" : "is-healthy"}`}
              transform={`translate(${info.x}, ${info.y})`}
              filter="url(#iso-shadow)"
            >
              {/* Soft ground shadow */}
              <ellipse cx="0" cy="24" rx="34" ry="12" fill="#141712" fillOpacity="0.45" />

              {/* Raised 3D extruded side walls (left & right bevels) */}
              <polygon
                points="-34,0 0,16 0,30 -34,14"
                fill={isLinkFault ? "#472921" : isBgpFault ? "#363322" : "#27392e"}
                stroke={topStroke}
                strokeOpacity="0.45"
                strokeWidth="1"
              />
              <polygon
                points="34,0 0,16 0,30 34,14"
                fill={isLinkFault ? "#392019" : isBgpFault ? "#2b291b" : "#1e2c23"}
                stroke={topStroke}
                strokeOpacity="0.45"
                strokeWidth="1"
              />

              {/* Raised isometric top chassis face */}
              <polygon
                points="0,-16 34,0 0,16 -34,0"
                fill={topFill}
                stroke={topStroke}
                strokeWidth="1.8"
              />

              {/* Visible port LEDs on front-left bevel */}
              <g transform="translate(-23, 11)" aria-hidden="true">
                {info.ports.map((peer, idx) => {
                  const tone = getPortTone(name, peer, scenario);
                  return (
                    <circle
                      key={peer}
                      cx={idx * 8}
                      cy={idx * 3.8}
                      r="2.6"
                      className={`iso-port-led is-${tone}`}
                    />
                  );
                })}
              </g>

              {/* Readable R1-R5 label */}
              <text
                x="0"
                y="2"
                textAnchor="middle"
                dominantBaseline="middle"
                className="iso-router-label"
              >
                {name}
              </text>
            </g>
          );
        })}
      </svg>

      <div className="landing-network-bottom">
        <span>
          <span className="landing-legend-dot green" />
          Intact link / Green port
        </span>
        <span>
          <span className="landing-legend-dot red" />
          Split cable (Link down)
        </span>
        <span>
          <span className="landing-legend-dot amber" />
          BGP session down
        </span>
      </div>
    </div>
  );
}
