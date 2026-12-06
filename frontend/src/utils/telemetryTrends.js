export function filterTrendHistory(history, {minutes = 120, link = 'all'} = {}) {
  if (!Array.isArray(history) || !Number.isFinite(minutes) || minutes <= 0) return [];
  const timestamps = history.map(sample => Date.parse(sample?.observed_at)).filter(Number.isFinite);
  if (!timestamps.length) return [];
  const cutoff = Math.max(...timestamps) - minutes * 60_000;
  return history
    .filter(sample => {
      const timestamp = Date.parse(sample?.observed_at);
      return Number.isFinite(timestamp) && timestamp >= cutoff;
    })
    .map(sample => ({
      ...sample,
      links: link === 'all' ? sample.links : sample.links.filter(point => point.link === link),
    }));
}

export function summarizeTrendHistory(history) {
  const points = (Array.isArray(history) ? history : []).flatMap(sample => sample.links || []);
  const finite = field => points.map(point => point[field]).filter(value => Number.isFinite(value) && value >= 0);
  const average = values => values.length ? Math.round(values.reduce((sum, value) => sum + value, 0) / values.length * 100) / 100 : null;
  const rtts = finite('rtt_avg_ms');
  const losses = finite('packet_loss_percent');
  return {
    samples: Array.isArray(history) ? history.length : 0,
    probeReadings: points.reduce((sum, point) => sum + (Number.isInteger(point.probes_available) ? point.probes_available : 0), 0),
    probeDirections: points.length,
    averageRttMs: average(rtts),
    averageLossPercent: average(losses),
    peakLossPercent: losses.length ? Math.max(...losses) : null,
  };
}

export function buildTrendSeriesData(filteredHistory, { perLink = true } = {}) {
  const history = Array.isArray(filteredHistory) ? filteredHistory : [];
  const seriesSet = new Set();
  const rows = history.map(sample => {
    const timestamp = Date.parse(sample?.observed_at);
    const time = Number.isFinite(timestamp)
      ? new Date(timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      : 'Unknown';
    const row = { time };
    if (perLink) {
      const grouped = new Map();
      for (const point of sample?.links || []) {
        const key = point.link;
        if (!key) continue;
        seriesSet.add(key);
        if (!grouped.has(key)) grouped.set(key, { rtts: [], losses: [] });
        const bucket = grouped.get(key);
        if (Number.isFinite(point.rtt_avg_ms)) bucket.rtts.push(point.rtt_avg_ms);
        if (Number.isFinite(point.packet_loss_percent)) bucket.losses.push(point.packet_loss_percent);
      }
      for (const [key, bucket] of grouped.entries()) {
        row[`${key} rtt`] = bucket.rtts.length
          ? Math.round((bucket.rtts.reduce((s, v) => s + v, 0) / bucket.rtts.length) * 1000) / 1000
          : null;
        row[`${key} loss`] = bucket.losses.length ? Math.max(...bucket.losses) : null;
      }
    } else {
      for (const point of sample?.links || []) {
        const key = point.source_router && point.target_router
          ? `${point.source_router} → ${point.target_router}`
          : point.link;
        if (!key) continue;
        seriesSet.add(key);
        row[`${key} rtt`] = point.rtt_avg_ms;
        row[`${key} loss`] = point.packet_loss_percent;
      }
    }
    return row;
  });

  const series = [...seriesSet];
  const hasRttHistory = rows.some(row => series.some(name => Number.isFinite(row[`${name} rtt`])));
  const hasLossHistory = rows.some(row => series.some(name => Number.isFinite(row[`${name} loss`])));
  return { series, rows, hasRttHistory, hasLossHistory };
}

export function deriveTrendInsight(filteredHistory) {
  const history = Array.isArray(filteredHistory) ? filteredHistory : [];
  if (!history.length) {
    return { tone: 'neutral', headline: 'Waiting for probe history', detail: 'Samples will be summarized here once snapshots accumulate.' };
  }
  const latest = history[history.length - 1];
  const latestLossLinks = [...new Set((latest?.links || []).filter(p => (p.packet_loss_percent ?? 0) > 0).map(p => p.link))];
  const peakByLink = new Map();
  for (const sample of history) {
    const t = Date.parse(sample?.observed_at);
    const label = Number.isFinite(t) ? new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    for (const point of sample?.links || []) {
      const loss = point.packet_loss_percent;
      if (!Number.isFinite(loss) || loss <= 0) continue;
      const prev = peakByLink.get(point.link);
      if (!prev || loss > prev.loss) peakByLink.set(point.link, { loss, time: label });
    }
  }

  if (latestLossLinks.length) {
    const worst = [...peakByLink.entries()].sort((a, b) => b[1].loss - a[1].loss)[0];
    return {
      tone: 'warn',
      headline: `Active packet loss on ${latestLossLinks.join(', ')}`,
      detail: worst ? `Peak ${worst[1].loss}% loss observed on ${worst[0]}${worst[1].time ? ` at ${worst[1].time}` : ''}.` : 'Inspect the affected link above.',
    };
  }
  if (peakByLink.size) {
    const impacted = [...peakByLink.entries()].map(([link, info]) => `${link} (${info.loss}% at ${info.time})`).join(', ');
    return {
      tone: 'recovered',
      headline: 'All links currently healthy (0% loss in latest sample)',
      detail: `Historical loss spikes occurred on ${impacted}.`,
    };
  }
  const summary = summarizeTrendHistory(history);
  return {
    tone: 'ok',
    headline: 'Stable reachability across the selected window',
    detail: `0% packet loss recorded${summary.averageRttMs !== null ? ` · ${summary.averageRttMs} ms average RTT` : ''}.`,
  };
}
