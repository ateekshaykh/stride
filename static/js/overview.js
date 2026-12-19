// The Dashboard's overview: every site analyzed, and for the chosen one its scores and load measurements over time.
import { analyzeAgain } from './analyze.js';
import { p75, renderHistoryChart, renderMetricChart, sparkline, HISTORY_CHART_SERIES } from './charts.js';
import { VIEWER } from './core.js';
import { loadingBlock } from './icons.js';
import { renderNetwork } from './network.js';
import { problemTag } from './results.js';
import { errorMessage, errorText, escapeHtml, formatBytes, formatDate, scoreOrNa } from './util.js';

const container = document.getElementById('overview');
const RUNS_SHOWN = 30;

let selectedUrl = null;
let latestRequest = 0;  // only the newest request may draw, so a slow old one cannot overwrite it

const milliseconds = v => `${Math.round(v)} ms`;
const seconds = v => `${v.toFixed(2)} s`;

// key, label, how to show it, the budget that limits it (and how many of the run's units one of the budget's is),
// and the target to draw when no budget is set (Google's "good" threshold for a Core Web Vital).
const MEASURES = [
  { key: 'lcp', label: 'Largest Contentful Paint', show: milliseconds, budget: 'lcp', scale: 1, fallback: 2500 },
  { key: 'loadTime', label: 'Load time', show: seconds, budget: 'loadTime', scale: 1 },
  { key: 'totalWeight', label: 'Page weight', show: v => formatBytes(Math.round(v)), budget: 'totalWeightKb', scale: 1000 },
  { key: 'requestCount', label: 'Requests', show: v => String(Math.round(v)), budget: 'requests', scale: 1 },
];

// "up 3 since the run before", in words as well as colour. higherIsBetter decides which way is good.
function delta(now, before, higherIsBetter = true, show = String) {
  if (now == null || before == null) return '<span class="delta">no earlier run to compare</span>';
  if (now === before) return '<span class="delta">no change</span>';
  const better = (now > before) === higherIsBetter;
  return `<span class="delta delta-${better ? 'better' : 'worse'}">${now > before ? 'up' : 'down'} ${escapeHtml(show(Math.abs(now - before)))}, ${better ? 'better' : 'worse'}</span>`;
}

function siteRow(site) {
  const cell = key => scoreOrNa(site.latest[key]);
  const lcp = site.latest.lcp;
  return `<tr data-url="${escapeHtml(site.url)}" aria-selected="${site.url === selectedUrl}">
    <td><button type="button" class="site-pick" aria-pressed="${site.url === selectedUrl}">${escapeHtml(site.url)}</button>${problemTag(site.problem)}</td>
    <td data-label="SEO">${cell('seoScore')}</td><td data-label="GEO">${cell('geoScore')}</td><td data-label="PageSpeed">${cell('pagespeedScore')}</td><td data-label="Accessibility">${cell('a11yScore')}</td>
    <td data-label="LCP">${lcp == null ? 'n/a' : milliseconds(lcp)}</td><td data-label="Failing">${site.failingChecks}</td><td data-label="Runs">${site.runs}</td>
    <td data-label="Tracked">${site.tracked ? 'Yes' : 'No'}</td></tr>`;
}

function historyRow(r) {
  const scores = HISTORY_CHART_SERIES.map(series =>
    `<span class="history-row-score"><span class="history-legend-dot" style="background:${series.color}"></span>${scoreOrNa(r[series.key])}</span>`
  ).join('');
  return `<div class="history-row"><span class="history-row-date">${escapeHtml(formatDate(r.analyzedAt) || '?')}${problemTag(r.problem)}</span><span class="history-row-scores">${scores}</span><span class="history-row-load">${r.loadTime.toFixed(2)}s</span>${r.reportId ? `<a class="history-row-link" href="/r/${encodeURIComponent(r.reportId)}">Full report</a>` : ''}</div>`;
}

// A trend needs two runs. With one, say what it measured and how that stands against the target.
function measureTile(measure, value, target, targetName) {
  if (value == null) return '';
  let standing = '<span class="delta">no target set</span>';
  if (target != null) {
    const over = value > target;
    standing = `<span class="delta delta-${over ? 'worse' : 'better'}">${over ? 'over' : 'within'} ${escapeHtml(targetName)} ${escapeHtml(measure.show(target))}</span>`;
  }
  return `<div class="kpi"><div class="kpi-label">${escapeHtml(measure.label)}</div><div class="kpi-value">${escapeHtml(measure.show(value))}</div>${standing}</div>`;
}

async function showSite(site, request) {
  const detail = container.querySelector('.site-detail');
  detail.innerHTML = loadingBlock('Loading history...');
  const [response, networkResponse] = await Promise.all([
    fetch(`/history?url=${encodeURIComponent(site.url)}&limit=${RUNS_SHOWN}`),
    fetch(`/network?url=${encodeURIComponent(site.url)}`),
  ]);
  const rows = await response.json();
  const network = renderNetwork(networkResponse.ok ? await networkResponse.json() : null);
  if (request !== latestRequest) return;
  if (!response.ok) {
    detail.innerHTML = errorMessage(rows.error || `Error: ${response.status}`);
    return;
  }

  const tiles = HISTORY_CHART_SERIES.map(series => `<div class="kpi">
      <div class="kpi-label">${series.label}</div>
      <div class="kpi-value">${scoreOrNa(site.latest[series.key])}</div>
      ${site.previous ? delta(site.latest[series.key], site.previous[series.key]) : ''}
      ${sparkline(rows.map(r => r[series.key]), series.color)}
    </div>`).join('');

  const single = rows.length < 2;
  // The charts are drawn in the space they will fill (two across on a wide screen), so their text keeps its size.
  const across = detail.clientWidth >= 720 ? 2 : 1;
  const chartWidth = Math.max(260, Math.min(520, Math.round((detail.clientWidth - (across - 1) * 10) / across - 30)));
  const measured = MEASURES.map(measure => {
    const limit = site.budget[measure.budget];
    const target = limit != null ? limit * measure.scale : measure.fallback ?? null;
    const targetName = limit != null ? 'your budget' : 'Google "good"';
    return single ? measureTile(measure, rows.length ? rows[0][measure.key] : null, target, targetName)
      : renderMetricChart(rows, { ...measure, target, targetName, width: chartWidth });
  }).join('');
  const body = single
    ? `<div class="kpi-grid kpi-grid-spaced">${measured}</div>
       <div class="one-run"><p>One run so far. A second run shows what moved and draws the trend charts.</p>
       <button type="button" class="run-again">Run it again</button></div>`
    : `<div class="score-chart"></div><div class="chart-grid">${measured}</div>`;

  const report = site.reportId ? `<a href="/r/${encodeURIComponent(site.reportId)}">Open latest report</a>` : '';
  const typicalLcp = p75(rows.map(r => r.lcp));
  detail.innerHTML = `<h3>${escapeHtml(site.url)}${report}</h3>
    <div class="kpi-grid">${tiles}</div>
    ${body}
    ${typicalLcp == null ? '<p class="tracked-meta">Core Web Vitals were not measured for these runs.</p>' : ''}
    <div class="history-list" role="region" aria-label="Past runs, newest first" tabindex="0">${[...rows].reverse().map(historyRow).join('')}</div>`;
  if (network) detail.insertBefore(network, detail.querySelector('.history-list'));
  if (single) {
    detail.querySelector('.run-again').addEventListener('click', () => analyzeAgain(site.url));
    return;
  }
  const scores = detail.querySelector('.score-chart');
  scores.appendChild(renderHistoryChart(rows, { width: Math.max(270, scores.clientWidth - 26) }));
}

export async function loadOverview() {
  if (VIEWER) return;
  const request = ++latestRequest;
  if (!container.querySelector('.site-table')) container.innerHTML = loadingBlock('Loading your sites...');
  try {
    const response = await fetch('/overview');
    const sites = await response.json();
    if (request !== latestRequest) return;
    if (!response.ok) {
      container.innerHTML = errorMessage(sites.error || `Error: ${response.status}`);
      return;
    }
    if (!sites.length) {
      container.innerHTML = `<div class="sites-empty">
        <p class="empty-state">No analyses yet. <a href="#analyze">Analyze a URL</a> and it appears here.</p>
        <a class="btn-link" href="#analyze">Run your first audit</a>
        <ul class="intro-points">
          <li><strong>Every site in one list</strong><span>Each page you analyze is kept, with its latest scores, failing checks and number of runs.</span></li>
          <li><strong>See what moved</strong><span>Run a site again and the trend charts show whether your changes helped.</span></li>
          <li><strong>Track and get alerted</strong><span>Re-check a page daily or weekly below, set budgets, and get an alert when a score slips.</span></li>
        </ul></div>`;
      return;
    }
    if (!sites.some(site => site.url === selectedUrl)) selectedUrl = sites[0].url;
    container.innerHTML = `<div class="table-scroll" role="region" aria-label="Your sites" tabindex="0"><table class="site-table sites-overview">
        <thead><tr><th scope="col">Site</th><th scope="col">SEO</th><th scope="col">GEO</th><th scope="col">PageSpeed</th><th scope="col">Accessibility</th><th scope="col">LCP</th><th scope="col">Failing</th><th scope="col">Runs</th><th scope="col">Tracked</th></tr></thead>
        <tbody>${sites.map(siteRow).join('')}</tbody></table></div><div class="site-detail"></div>`;

    container.querySelectorAll('.site-table tbody tr').forEach((row, index) => {
      row.querySelector('.site-pick').addEventListener('click', async () => {
        selectedUrl = sites[index].url;
        container.querySelectorAll('.site-table tbody tr').forEach(other => {
          other.setAttribute('aria-selected', String(other === row));
          other.querySelector('.site-pick').setAttribute('aria-pressed', String(other === row));
        });
        try {
          await showSite(sites[index], ++latestRequest);
        } catch (error) {
          container.querySelector('.site-detail').innerHTML = errorMessage(errorText(error));
        }
      });
    });
    await showSite(sites.find(site => site.url === selectedUrl), request);
  } catch (error) {
    container.innerHTML = errorMessage(errorText(error));
  }
}

// Coming back to the Dashboard after an analysis should show it.
window.addEventListener('hashchange', () => { if (window.location.hash === '#dashboard') loadOverview(); });
loadOverview();
