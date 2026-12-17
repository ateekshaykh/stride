import { escapeHtml, formatDate, shortDate, shortTime } from './util.js';

// Colors are CSS variables so a light/dark switch recolors charts that are already on screen.
export const HISTORY_CHART_SERIES = [
  { key: 'seoScore', label: 'SEO', color: 'var(--series-seo)' },
  { key: 'geoScore', label: 'GEO', color: 'var(--series-geo)' },
  { key: 'pagespeedScore', label: 'PageSpeed', color: 'var(--series-pagespeed)' },
  { key: 'a11yScore', label: 'Accessibility', color: 'var(--series-a11y)' },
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

// width is in the drawing's own units: pass the space it will fill, so the text stays its normal size.
export function renderHistoryChart(rows, { width = 360 } = {}) {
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
      `<text x="${padding.left - 6}" y="${y + 3}" font-size="12" class="chart-axis-text" text-anchor="end">${value}</text>`;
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
    return `<text x="${x.toFixed(1)}" y="${height - padding.bottom + 16}" font-size="12" class="chart-axis-text" text-anchor="${anchor}">${escapeHtml(label)}</text>`;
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

// The path through the points that have a value; a missing run leaves a gap rather than a made-up line.
function linePath(values, xFor, yFor) {
  return values.map((value, i) => (value == null ? '' :
    `${values[i - 1] == null ? 'M' : 'L'} ${xFor(i).toFixed(1)} ${yFor(value).toFixed(1)}`)).filter(Boolean).join(' ');
}

// A tiny trend line for a stat tile. Decorative: the tile's own text says the value and what changed.
export function sparkline(values, color) {
  const known = values.filter(v => v != null);
  if (known.length < 2) return '';
  const low = Math.min(...known);
  const span = Math.max(...known) - low;
  const xFor = i => 2 + (i / (values.length - 1)) * 96;
  const yFor = v => (span ? 22 - ((v - low) / span) * 20 : 12);
  return `<svg class="sparkline" viewBox="0 0 100 24" preserveAspectRatio="none" aria-hidden="true">` +
    `<path d="${linePath(values, xFor, yFor)}" fill="none" stroke-width="2" vector-effect="non-scaling-stroke" style="stroke:${color}" /></svg>`;
}

// The value three runs in four were at or under, the figure Google judges Core Web Vitals by.
export function p75(values) {
  const known = values.filter(v => v != null).sort((a, b) => a - b);
  return known.length ? known[Math.ceil(known.length * 0.75) - 1] : null;
}

// One measurement over time, with a dashed line for the target when there is one. Zero-based, so a small
// wobble does not look like a cliff.
// width is in the drawing's own units, as for the history chart: pass the space it will fill.
export function renderMetricChart(rows, { key, label, show, target = null, targetName = 'target', width = 420 }) {
  const values = rows.map(row => row[key]);
  const known = values.filter(v => v != null);
  if (!known.length) return '';
  const height = 130;
  const left = 62;
  const top = 10;
  const bottom = 22;
  const max = Math.max(...known, target || 0) * 1.15 || 1;
  const xFor = i => (rows.length === 1 ? (left + width) / 2 : left + 4 + (i / (rows.length - 1)) * (width - left - 10));
  const yFor = v => top + (height - top - bottom) * (1 - v / max);

  const grid = [0, max / 2, max].map(v =>
    `<line x1="${left}" y1="${yFor(v)}" x2="${width}" y2="${yFor(v)}" class="chart-grid-line" />` +
    `<text x="${left - 6}" y="${yFor(v) + 4}" font-size="12" class="chart-axis-text" text-anchor="end">${escapeHtml(show(v))}</text>`).join('');
  const targetLine = target == null ? '' :
    `<line x1="${left}" y1="${yFor(target)}" x2="${width}" y2="${yFor(target)}" class="chart-target" />`;
  const dots = values.map((v, i) => (v == null ? '' :
    `<circle cx="${xFor(i).toFixed(1)}" cy="${yFor(v).toFixed(1)}" r="3.5" style="fill:${target != null && v > target ? 'var(--fail)' : 'var(--chart-main)'}">` +
    `<title>${escapeHtml(`${show(v)} (${formatDate(rows[i].analyzedAt) || 'unknown date'})`)}</title></circle>`)).join('');
  const first = shortDate(rows[0].analyzedAt);
  const last = shortDate(rows[rows.length - 1].analyzedAt);
  const dates = `<text x="${left}" y="${height - 6}" font-size="12" class="chart-axis-text">${escapeHtml(first)}</text>` +
    (rows.length > 1 && last !== first ? `<text x="${width}" y="${height - 6}" font-size="12" class="chart-axis-text" text-anchor="end">${escapeHtml(last)}</text>` : '');

  const latest = known[known.length - 1];
  const note = `typical (p75) ${show(p75(values))}` + (target == null ? '' : ` · ${targetName} ${show(target)}`);
  const summary = `${label} over ${known.length} ${known.length === 1 ? 'run' : 'runs'}: latest ${show(latest)}, ${note}.`;
  return `<figure class="metric-chart"><figcaption>${escapeHtml(label)}<span>${escapeHtml(note)}</span></figcaption>` +
    `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(summary)}">${grid}${targetLine}` +
    `<path d="${linePath(values, xFor, yFor)}" fill="none" stroke-width="2" style="stroke:var(--chart-main)" />${dots}${dates}</svg></figure>`;
}
