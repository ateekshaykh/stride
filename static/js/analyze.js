import { icon, loadingBlock } from './icons.js';
import { renderNetwork } from './network.js';
import { pollJob, printMeta, rememberReport, reportToolbar } from './reports.js';
import { meterGroup, renderCheckSection, renderContentSection, renderGeoSection, renderRecommendations, renderResultSummary, statGroup, statTile, vitalMeter } from './results.js';
import { announce, errorMessage, errorText, escapeHtml, focusHeading, formatBytes, hostOf, setFormBusy, showStage } from './util.js';

const form = document.getElementById('myForm');
const resultDiv = document.getElementById('result');

// Example sites for a first visit, replaced by the user's own recent analyses once they have some.
// Said wherever the accessibility score is shown: a tool can only test part of it.
const ACCESSIBILITY_NOTE = 'Automated tests (axe-core) find only part of what makes a page hard to use for people with ' +
  'disabilities, so a high score is not proof that the page is accessible, and keyboard and screen-reader testing by a person is still needed.';
const EXAMPLE_URLS = ['https://example.com', 'https://www.python.org', 'https://www.wikipedia.org', 'https://github.com'];
const RECENT_URLS_KEY = 'wpa.recentUrls';
const MAX_RECENT_URLS = 4;
const quickPicksDiv = document.getElementById('quickPicks');

function loadRecentUrls() {
  try {
    const stored = JSON.parse(localStorage.getItem(RECENT_URLS_KEY));
    return Array.isArray(stored) ? stored.filter(u => typeof u === 'string').slice(0, MAX_RECENT_URLS) : [];
  } catch (error) {
    return [];  // storage unavailable (private window, blocked site data) or unreadable
  }
}

function rememberRecentUrl(url) {
  const recent = [url, ...loadRecentUrls().filter(u => u !== url)].slice(0, MAX_RECENT_URLS);
  try {
    localStorage.setItem(RECENT_URLS_KEY, JSON.stringify(recent));
  } catch (error) {
    // Not persisted; the picks just fall back to the examples next time.
  }
}

function renderQuickPicks() {
  const recent = loadRecentUrls();
  const urls = recent.length ? recent : EXAMPLE_URLS;
  quickPicksDiv.innerHTML = `<span class="quick-picks-label">${recent.length ? 'Recent' : 'Try an example'}</span>`;
  urls.forEach(url => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'quick-pick';
    button.textContent = url.replace(/^https?:\/\/(www\.)?/, '').replace(/\/$/, '');
    button.title = url;
    button.addEventListener('click', () => {
      if (form.querySelector('button[type="submit"]').disabled) return;  // an analysis is already running
      document.getElementById('param').value = url;
      form.requestSubmit();
    });
    quickPicksDiv.appendChild(button);
  });
}

renderQuickPicks();

// Set by "Run a fresh analysis" so the next submit skips the reused result.
let forceRefresh = false;

// Draws a finished analysis into the Analyze tab. `ref` is what the server told us about the job
// (its reportId for the share link, and whether it was an earlier analysis reused).
export function renderAnalysis(data, url, ref = {}, { moveFocus = false } = {}) {
  const headers = data.headers || {};
  const vitals = data.coreWebVitals || {};
  const pagespeed = data.pagespeed;
  const fieldMetrics = (pagespeed && pagespeed.fieldMetrics) || {};

  // A partial result (site blocked our scanner) leaves un-measured values null; show
  // only what exists instead of tiles full of "unavailable".
  const isPartial = Boolean(data.partial);
  const loadTiles = [];
  if (data.ttfb != null) loadTiles.push(statTile('Time to first byte', `${data.ttfb.toFixed(2)}s`));
  if (data.loadTime != null) loadTiles.push(statTile('Total load time', `${data.loadTime.toFixed(2)}s`));
  if (data.pageWeight != null) loadTiles.push(statTile('Page weight', formatBytes(data.pageWeight)));
  if (data.totalWeight != null) loadTiles.push(statTile('Total weight', formatBytes(data.totalWeight)));
  if (data.requestCount != null) loadTiles.push(statTile('Requests made', data.requestCount));
  if (!isPartial) {
    loadTiles.push(statTile('Cache-Control', headers.cacheControl || 'not set'));
    loadTiles.push(statTile('Content-Encoding', headers.contentEncoding || 'not set'));
  }
  const labMeters = [
    vitalMeter('lcp', 'Largest Contentful Paint', vitals.lcp, vitals.lcp != null ? vitals.lcp.toFixed(0) + 'ms' : 'unavailable'),
    vitalMeter('cls', 'Layout shift (CLS)', vitals.cls, vitals.cls != null ? vitals.cls.toFixed(3) : 'unavailable'),
    vitalMeter('inp', 'Interaction delay (INP)', vitals.inp, vitals.inp != null ? vitals.inp.toFixed(0) + 'ms' : 'unavailable', 'Simulated'),
  ];
  const hasLabVitals = vitals.lcp != null || vitals.cls != null || vitals.inp != null;
  const statGroups = [];
  if (loadTiles.length) statGroups.push(statGroup('Load & weight', loadTiles));
  if (!isPartial || hasLabVitals) statGroups.push(meterGroup('Core Web Vitals (lab)', labMeters));

  let pagespeedNote = '';
  if (pagespeed && pagespeed.error) {
    pagespeedNote = `<p class="stat-note">${icon('warning-circle', { size: 14 })}PageSpeed Insights: request failed (${escapeHtml(pagespeed.error)})</p>`;
  } else if (pagespeed) {
    statGroups.push(meterGroup('Real-user Core Web Vitals', [
      vitalMeter('lcp', 'Largest Contentful Paint', fieldMetrics.lcp, fieldMetrics.lcp != null ? fieldMetrics.lcp + 'ms' : 'no field data'),
      vitalMeter('cls', 'Layout shift (CLS)', fieldMetrics.cls, fieldMetrics.cls != null ? String(fieldMetrics.cls) : 'no field data'),
      vitalMeter('inp', 'Interaction delay (INP)', fieldMetrics.inp, fieldMetrics.inp != null ? fieldMetrics.inp + 'ms' : 'no field data'),
    ]));
  } else {
    pagespeedNote = `<p class="stat-note">${icon('warning-circle', { size: 14 })}PageSpeed Insights: not configured (no PAGESPEED_API_KEY set)</p>`;
  }

  resultDiv.innerHTML = '';
  resultDiv.dataset.reportUrl = url;  // Ask AI answers about this page when a question names no other
  if (isPartial) {
    const banner = document.createElement('div');
    banner.className = 'partial-banner';
    banner.setAttribute('role', 'status');
    banner.innerHTML = `${icon('warning-circle', { size: 16 })}<span>${escapeHtml(data.partial.message)}</span>`;
    resultDiv.appendChild(banner);
  }
  if (data.pageProblem) {  // it answered, but not with the page asked for
    const banner = document.createElement('div');
    banner.className = 'partial-banner';
    banner.setAttribute('role', 'status');
    banner.innerHTML = `${icon('warning-circle', { size: 16 })}<span>${escapeHtml(data.pageProblem.message)}</span>`;
    resultDiv.appendChild(banner);
  }
  resultDiv.appendChild(renderResultSummary(url, {
    seo: data.seo ? data.seo.score : null,
    geo: data.geo ? data.geo.score : null,
    pagespeed: pagespeed && !pagespeed.error ? pagespeed.performanceScore : null,
    a11y: data.a11y ? data.a11y.score : null,
  }, [data.seo, data.geo, data.a11y]));

  if (!isPartial) resultDiv.appendChild(renderRecommendations(data.recommendations, data.recommendationsStatus));

  const statsDiv = document.createElement('div');
  statsDiv.className = 'stat-columns';
  const vitalsNote = vitals.unavailableReason
    ? `<p class="stat-note">${icon('warning-circle', { size: 14 })}${escapeHtml(vitals.unavailableReason)}</p>`
    : '';
  statsDiv.innerHTML = `${statGroups.join('')}${vitalsNote}${pagespeedNote}`;
  resultDiv.appendChild(statsDiv);

  // What the page appears to be built with, so the advice below can be read in those terms.
  if (Array.isArray(data.technology) && data.technology.length) {
    const tech = document.createElement('p');
    tech.className = 'stat-note tech-note';
    tech.textContent = `Appears to be built with: ${data.technology.map(t => `${t.name} (${t.category})`).join(', ')}. ` +
      'Detected from public clues, so it can be wrong.';
    resultDiv.appendChild(tech);
  }

  // Slow-resource timing needs our own scanner, so a partial result has nothing to list.
  if (!isPartial) {
    const slowHeading = document.createElement('h3');
    slowHeading.className = 'stat-group-title stat-group-title-spaced';
    slowHeading.textContent = 'Slow resources';
    resultDiv.appendChild(slowHeading);
  }

  if (isPartial) {
    // nothing to show
  } else if (data.slowResources && data.slowResources.length > 0) {
    const list = document.createElement('div');
    list.className = 'resource-list';
    data.slowResources.forEach(resource => {
      const resourceContainer = document.createElement('div');
      resourceContainer.className = 'resource-container';
      resourceContainer.innerHTML = `<span class="resource-url" title="${escapeHtml(resource.url)}">${escapeHtml(resource.url)}</span><span class="resource-time">${resource.loadTime.toFixed(2)}s</span>`;
      list.appendChild(resourceContainer);
    });
    resultDiv.appendChild(list);
  } else {
    const noneFound = document.createElement('p');
    noneFound.className = 'empty-state';
    noneFound.textContent = 'No slow resources found.';
    resultDiv.appendChild(noneFound);
  }

  const network = renderNetwork(data.network);
  if (network) resultDiv.appendChild(network);

  if (data.seo && data.seo.checks.length) {
    resultDiv.appendChild(renderCheckSection('SEO checks', data.seo));
  }
  if (data.geo && data.geo.checks.length) {
    resultDiv.appendChild(renderGeoSection(data.geo));
  }
  if (data.content) resultDiv.appendChild(renderContentSection(data.content));
  if (data.a11y && data.a11y.checks.length) {
    resultDiv.appendChild(renderCheckSection('Accessibility checks', data.a11y, ACCESSIBILITY_NOTE));
  }
  resultDiv.prepend(printMeta(ref.reportId, data.analyzedAt));
  resultDiv.prepend(reportToolbar(ref.reportId, {
    analyzedAt: data.analyzedAt,
    reused: ref.cached,
    expiresAt: ref.expiresAt,
    onRefresh: () => { forceRefresh = true; form.requestSubmit(); },
  }));

  // Tell screen reader users the run is over and what it found; the page otherwise changes silently.
  const pill = resultDiv.querySelector('.overall-pill');
  const counts = [...resultDiv.querySelectorAll('.count-pill')].map(el => el.textContent.trim());
  announce(`Analysis complete${url ? ` for ${hostOf(url)}` : ''}.` +
    (pill ? ` Overall score ${pill.querySelector('strong').textContent} out of 100.` : '') +
    (counts.length ? ` ${counts.join(', ')}.` : ''));
  if (moveFocus) focusHeading(resultDiv.querySelector('.result-summary-url'));
}

// Analyzes a URL afresh from elsewhere in the app (the Dashboard), on the Analyze tab where its progress shows.
export function analyzeAgain(url) {
  window.location.hash = 'analyze';
  if (form.querySelector('button[type="submit"]').disabled) return;  // one is already running; it is on screen
  document.getElementById('param').value = url;
  forceRefresh = true;
  form.requestSubmit();
}

form.addEventListener('submit', async function (event) {
  event.preventDefault();

  const formData = new FormData(form);
  const url = formData.get('param_name');

  resultDiv.innerHTML = loadingBlock('Queued — waiting for a worker...');
  setFormBusy(form, true);
  announce(`Analyzing ${hostOf(url)}. This can take a minute or two.`);

  try {
    const queueResponse = await fetch('/analyze', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ param_name: url, refresh: forceRefresh })
    });
    forceRefresh = false;

    const queueData = await queueResponse.json();

    if (!queueResponse.ok) {
      resultDiv.innerHTML = errorMessage(queueData.error || `Error: ${queueResponse.status}`);
      return;
    }
    rememberReport(queueData.reportId);

    resultDiv.innerHTML = loadingBlock('Analyzing — this can take a minute or two...', 'Checking performance, SEO, and AI-search readiness.');
    const data = await pollJob(queueData.jobId, {
      onProgress: stage => showStage(resultDiv, stage),
      onDone: job => { queueData.expiresAt = job.expiresAt; },
    });
    rememberRecentUrl(url);
    renderQuickPicks();

    renderAnalysis(data, url, queueData, { moveFocus: true });
  } catch (error) {
    resultDiv.innerHTML = errorMessage(errorText(error));
  } finally {
    setFormBusy(form, false);
  }
});
