import { escapeHtml, formatDate, shortDate, shortTime } from './util.js';

// Colors are CSS variables so a light/dark switch recolors charts that are already on screen.
export const HISTORY_CHART_SERIES = [
  { key: 'seoScore', label: 'SEO', color: 'var(--series-seo)' },
  { key: 'geoScore', label: 'GEO', color: 'var(--series-geo)' },
  { key: 'pagespeedScore', label: 'PageSpeed', color: 'var(--series-pagespeed)' },
];

// "Score history chart: 2 runs, 4 Mar to 5 Mar. Latest: SEO 82, GEO 61." The chart is a picture, so this is
// what a screen reader gets; every value is also listed in the rows below it.
function chartSummary(rows) {
  const latest = rows[rows.length - 1] || {};
  const scores = HISTORY_CHART_SERIES
    .filter(series => latest[series.key] != null)
    .map(series => `${series.label} ${latest[series.key]}`);
  const range = rows.length > 1 && shortDate(rows[0].analyzedAt) && shortDate(latest.analyzedAt)
    ? `, ${shortDate(rows[0].analyzedAt)} to ${shortDate(latest.analyzedAt)}` : '';
  return `Score history chart: ${rows.length} ${rows.length === 1 ? 'run' : 'runs'}${range}.` +
    (scores.length ? ` Latest: ${scores.join(', ')}.` : '') + ' All values are listed below.';
}

export function renderHistoryChart(rows) {
  const width = 360;
  const height = 200;
  const padding = { top: 10, right: 10, bottom: 26, left: 30 };
  const innerWidth = width - padding.left - padding.right;
  const innerHeight = height - padding.top - padding.bottom;
  const n = rows.length;

  const xFor = i => padding.left + (n === 1 ? innerWidth / 2 : (i / (n - 1)) * innerWidth);
  const yFor = score => padding.top + innerHeight - (score / 100) * innerHeight;

  const gridLines = [0, 25, 50, 75, 100].map(value => {
    const y = yFor(value);
    return `<line x1="${padding.left}" y1="${y}" x2="${width - padding.right}" y2="${y}" class="chart-grid-line" stroke-width="1" />` +
      `<text x="${padding.left - 6}" y="${y + 3}" font-size="11" class="chart-axis-text" text-anchor="end">${value}</text>`;
  }).join('');

  const maxLabels = 5;
  let labelIndices;
  if (n <= maxLabels) {
    labelIndices = rows.map((_, i) => i);
  } else {
    const step = (n - 1) / (maxLabels - 1);
    labelIndices = [...new Set(Array.from({ length: maxLabels }, (_, i) => Math.round(i * step)))];
  }
  // When every run is on the same day, dates would all read the same, so label with times instead.
  const sameDay = n > 1 && new Set(rows.map(r => shortDate(r.analyzedAt))).size === 1;
  const labelFor = row => (sameDay ? shortTime(row.analyzedAt) : shortDate(row.analyzedAt));
  let lastLabelText = null;
  const xLabels = labelIndices.map(i => {
    const label = labelFor(rows[i]);
    if (!label || label === lastLabelText) return '';  // never print the same label twice in a row
    lastLabelText = label;
    const anchor = n === 1 ? 'middle' : i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle';
    const x = n === 1 ? xFor(i) : i === 0 ? padding.left : i === n - 1 ? width - padding.right : xFor(i);
    return `<text x="${x.toFixed(1)}" y="${height - padding.bottom + 16}" font-size="11" class="chart-axis-text" text-anchor="${anchor}">${escapeHtml(label)}</text>`;
  }).join('');

  const seriesSvg = HISTORY_CHART_SERIES.map(series => {
    const points = rows
      .map((row, i) => ({ i, value: row[series.key] }))
      .filter(p => p.value != null);

    if (points.length === 0) return '';

    let pathData = '';
    points.forEach((p, idx) => {
      const command = idx > 0 && points[idx - 1].i === p.i - 1 ? 'L' : 'M';
      pathData += `${command} ${xFor(p.i).toFixed(1)} ${yFor(p.value).toFixed(1)} `;
    });

    const circles = points.map(p => {
      const row = rows[p.i];
      const label = `${series.label}: ${p.value} (${formatDate(row.analyzedAt) || 'unknown date'})`;
      return `<circle cx="${xFor(p.i).toFixed(1)}" cy="${yFor(p.value).toFixed(1)}" r="3.5" style="fill:${series.color}">` +
        `<title>${escapeHtml(label)}</title></circle>`;
    }).join('');

    return `<path d="${pathData.trim()}" fill="none" style="stroke:${series.color}" stroke-width="2" />${circles}`;
  }).join('');

  const wrapper = document.createElement('div');
  wrapper.className = 'history-chart-panel';
  wrapper.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" class="history-chart" role="img" aria-label="${escapeHtml(chartSummary(rows))}">
      ${gridLines}
      ${xLabels}
      ${seriesSvg}
    </svg>
    <div class="history-legend">
      ${HISTORY_CHART_SERIES.map(series =>
        `<span class="history-legend-item"><span class="history-legend-dot" style="background:${series.color}"></span>${series.label}</span>`
      ).join('')}
    </div>
  `;
  return wrapper;
}
