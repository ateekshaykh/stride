// A shared report opened without logging in: the page only shows that report.
const VIEWER = document.body.dataset.viewer === '1';

// An expired or missing login on any request sends the user to the sign-in page.
const nativeFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const response = await nativeFetch(...args);
  if (response.status === 401 && !VIEWER) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.hash)}`;
  }
  return response;
};

const tabButtons = document.querySelectorAll('.tab-btn');
const tabPanels = document.querySelectorAll('.tab-panel');

function activateTab(name) {
  let matched = false;
  tabButtons.forEach(btn => {
    const isMatch = btn.dataset.tab === name;
    btn.classList.toggle('active', isMatch);
    btn.setAttribute('aria-selected', isMatch ? 'true' : 'false');
    btn.tabIndex = isMatch ? 0 : -1;  // only the selected tab is in the Tab order; arrows move between tabs
    if (isMatch) matched = true;
  });
  if (!matched) return activateTab(tabButtons[0].dataset.tab);

  tabPanels.forEach(panel => {
    panel.classList.toggle('active', panel.dataset.panel === name);
  });
}

tabButtons.forEach(btn => {
  btn.addEventListener('click', () => {
    window.location.hash = btn.dataset.tab;
  });
});

// Arrow keys, Home and End move between tabs (the ARIA tablist pattern), activating as they go.
document.querySelector('.tabs').addEventListener('keydown', event => {
  const tabs = [...tabButtons];
  const current = tabs.indexOf(document.activeElement);
  if (current === -1) return;
  const target = {
    ArrowRight: (current + 1) % tabs.length,
    ArrowLeft: (current - 1 + tabs.length) % tabs.length,
    Home: 0,
    End: tabs.length - 1,
  }[event.key];
  if (target === undefined) return;
  event.preventDefault();
  tabs[target].focus();
  window.location.hash = tabs[target].dataset.tab;
});

window.addEventListener('hashchange', () => activateTab(window.location.hash.slice(1)));
activateTab(window.location.hash.slice(1));

const form = document.getElementById('myForm');
const resultDiv = document.getElementById('result');

// Says something to screen reader users through the page's always-present live region. The text is
// cleared first so the same message can be announced twice in a row.
function announce(message) {
  const region = document.getElementById('announcer');
  if (!region) return;
  region.textContent = '';
  window.setTimeout(() => { region.textContent = message; }, 50);
}

function hostOf(url) {
  try {
    return new URL(url).hostname;
  } catch (error) {
    return url;
  }
}

// Moves keyboard focus to a result's heading so a screen reader starts reading the new content,
// instead of leaving focus on a button that has just been replaced.
function focusHeading(heading) {
  if (!heading) return;
  heading.tabIndex = -1;
  heading.focus();
}

// Safe in element text and in quoted attribute values. (Setting innerHTML from text only escapes
// & < >, so quotes are escaped separately; otherwise a value like `x" onmouseover="...` could
// break out of an attribute such as title="...".)
function escapeHtml(value) {
  const div = document.createElement('div');
  div.textContent = value;
  return div.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Renders the small markdown subset the AI writes in (headings, bold, italics, code, links,
// bullet and numbered lists, paragraphs). The text is escaped before any markup is added and
// only http(s) links are kept, so nothing the model or a scanned page says can inject HTML.
function renderMarkdown(text) {
  const inline = raw => escapeHtml(raw)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/gi, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');

  const html = [];
  let listTag = null;
  let paragraph = [];
  const flushParagraph = () => {
    if (paragraph.length) html.push(`<p>${paragraph.join('<br>')}</p>`);
    paragraph = [];
  };
  const closeList = () => {
    if (listTag) html.push(`</${listTag}>`);
    listTag = null;
  };

  String(text).split('\n').forEach(line => {
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (heading) {
      flushParagraph();
      closeList();
      html.push(`<h4>${inline(heading[1])}</h4>`);
    } else if (bullet || numbered) {
      flushParagraph();
      const tag = bullet ? 'ul' : 'ol';
      if (listTag !== tag) {
        closeList();
        html.push(`<${tag}>`);
        listTag = tag;
      }
      html.push(`<li>${inline((bullet || numbered)[1])}</li>`);
    } else if (!line.trim()) {
      flushParagraph();
      closeList();
    } else {
      closeList();
      paragraph.push(inline(line.trim()));
    }
  });
  flushParagraph();
  closeList();
  return html.join('');
}

// Disables a form's submit button and swaps its icon for a spinner while a
// request is in flight, so a slow analysis can't be started twice.
function setFormBusy(formEl, busy) {
  const btn = formEl.querySelector('button[type="submit"]');
  if (!btn) return;
  if (busy) {
    btn.dataset.idleHtml = btn.innerHTML;
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
    const iconEl = btn.querySelector('.icon');
    if (iconEl) iconEl.outerHTML = spinnerHTML(16);
  } else if (btn.dataset.idleHtml != null) {
    btn.innerHTML = btn.dataset.idleHtml;
    btn.disabled = false;
    btn.removeAttribute('aria-busy');
    delete btn.dataset.idleHtml;
  }
}

// Colors are CSS variables so a light/dark switch recolors charts that are already on screen.
const HISTORY_CHART_SERIES = [
  { key: 'seoScore', label: 'SEO', color: 'var(--series-seo)' },
  { key: 'geoScore', label: 'GEO', color: 'var(--series-geo)' },
  { key: 'pagespeedScore', label: 'PageSpeed', color: 'var(--series-pagespeed)' },
];

function shortDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function shortTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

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

function renderHistoryChart(rows) {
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

// Bright status colors; they are only ever drawn on dark "ink" surfaces.
function scoreRingColor(score) {
  if (score == null) return 'var(--score-none)';
  if (score >= 80) return 'var(--st-good)';
  if (score >= 50) return 'var(--st-ok)';
  return 'var(--st-poor)';
}

function scoreBadge(label, score, isWinner) {
  const color = scoreRingColor(score);
  const value = score == null ? 'N/A' : String(score);
  const winnerClass = isWinner ? ' score-badge-winner' : '';
  const labelContent = isWinner
    ? `${icon('check-circle', { size: 10 })}${escapeHtml(label)}<span class="sr-only"> (highest)</span>`
    : escapeHtml(label);
  return `<div class="score-badge${winnerClass}"><div class="score-badge-value" style="color:${color}">${escapeHtml(value)}</div><div class="score-badge-label">${labelContent}</div></div>`;
}

// "Error: x" for a caught exception, without doubling the prefix an Error's own string form already has.
function errorText(error) {
  return `Error: ${error && error.message ? error.message : error}`;
}

function errorMessage(text) {
  return `<p class="error" role="alert">${icon('warning-circle')}${escapeHtml(text)}</p>`;
}

function buildScoreRing(label, score) {
  const radius = 42;
  const circumference = 2 * Math.PI * radius;
  const pct = score == null ? 0 : Math.max(0, Math.min(100, score));
  const offset = circumference * (1 - pct / 100);
  const color = scoreRingColor(score);
  const displayValue = score == null ? 'N/A' : String(score);

  const wrap = document.createElement('div');
  wrap.className = 'score-ring-wrap';
  wrap.innerHTML = `
    <svg viewBox="0 0 100 100" class="score-ring" role="img" aria-label="${escapeHtml(label)} score: ${escapeHtml(displayValue)}">
      <circle cx="50" cy="50" r="${radius}" fill="none" class="ring-track" stroke-width="10" />
      <circle cx="50" cy="50" r="${radius}" fill="none" style="stroke:${color}" stroke-width="10"
        stroke-dasharray="${circumference.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"
        stroke-linecap="round" transform="rotate(-90 50 50)" />
      <text x="50" y="57" text-anchor="middle" font-size="24" font-weight="700" class="ring-value">${escapeHtml(displayValue)}</text>
    </svg>
    <div class="score-ring-label">${escapeHtml(label)}</div>
  `;
  return wrap;
}

function renderScoreRings(scores) {
  const row = document.createElement('div');
  row.className = 'score-rings';
  row.appendChild(buildScoreRing('SEO', scores.seo));
  row.appendChild(buildScoreRing('GEO/AEO', scores.geo));
  row.appendChild(buildScoreRing('PageSpeed', scores.pagespeed));
  return row;
}

// Summary card at the top of the Analyze results: URL, an overall average of
// whichever scores are available, check counts, and the score rings.
function renderResultSummary(url, scores, checkGroups) {
  const present = [scores.seo, scores.geo, scores.pagespeed].filter(s => s != null);
  const overall = present.length ? Math.round(present.reduce((a, b) => a + b, 0) / present.length) : null;
  const verdict = overall == null ? '' : overall >= 80 ? 'Good' : overall >= 50 ? 'Needs work' : 'Poor';

  const counts = { fail: 0, warn: 0, pass: 0 };
  checkGroups.filter(Boolean).forEach(group => {
    group.checks.forEach(check => { counts[check.status in counts ? check.status : 'warn']++; });
  });

  const card = document.createElement('div');
  card.className = 'result-summary';

  const overallHtml = overall == null ? '' :
    `<span class="overall-pill" style="--overall-color:${scoreRingColor(overall)}"><span class="sr-only">Overall score </span><strong>${overall}</strong><span class="sr-only"> out of 100: </span>${escapeHtml(verdict)}</span>`;
  const totalChecks = counts.fail + counts.warn + counts.pass;
  const countsHtml = totalChecks === 0 ? '' : CHECK_STATUS_ORDER.map(status =>
    `<span class="count-pill count-pill-${status}">${icon(CHECK_STATUS_META[status].icon, { size: 14 })}${counts[status]} ${status === 'fail' ? 'failing' : status === 'warn' ? 'warnings' : 'passing'}</span>`
  ).join('');

  card.innerHTML = `
    <div class="result-summary-head">
      <h2 class="result-summary-url">${escapeHtml(url || 'Results')}</h2>
      ${overallHtml}
    </div>
    ${countsHtml ? `<div class="result-summary-counts">${countsHtml}</div>` : ''}`;
  // With no score at all (a blocked site with only field data) the rings would be three "N/A"s.
  if (present.length) card.appendChild(renderScoreRings(scores));
  return card;
}

const CHECK_STATUS_META = {
  fail: { label: 'Needs attention', icon: 'x-circle', openByDefault: true },
  warn: { label: 'Warnings', icon: 'warning-circle', openByDefault: true },
  pass: { label: 'Passing', icon: 'check-circle', openByDefault: false },
};
const CHECK_STATUS_ORDER = ['fail', 'warn', 'pass'];

function buildCheckCard(check) {
  const card = document.createElement('div');
  card.className = `check-card check-card-${check.status}`;

  const iconEl = document.createElement('span');
  iconEl.className = 'check-icon';
  iconEl.innerHTML = icon((CHECK_STATUS_META[check.status] || CHECK_STATUS_META.warn).icon, { size: 16 });

  const body = document.createElement('div');
  body.className = 'check-card-body';

  const label = document.createElement('div');
  label.className = 'check-card-label';
  label.textContent = check.label;

  const detail = document.createElement('div');
  detail.className = 'check-card-detail';
  detail.textContent = check.detail;

  body.appendChild(label);
  body.appendChild(detail);
  card.appendChild(iconEl);
  card.appendChild(body);
  return card;
}

function renderCheckSection(title, group) {
  const section = document.createElement('div');
  section.className = 'seo-section';

  const heading = document.createElement('h3');
  heading.textContent = title;
  section.appendChild(heading);

  const byStatus = { fail: [], warn: [], pass: [] };
  group.checks.forEach(check => {
    (byStatus[check.status] || byStatus.warn).push(check);
  });

  CHECK_STATUS_ORDER.forEach(status => {
    const checks = byStatus[status];
    if (checks.length === 0) return;

    const meta = CHECK_STATUS_META[status];
    const details = document.createElement('details');
    details.className = `check-group check-group-${status}`;
    details.open = meta.openByDefault;

    const summary = document.createElement('summary');
    summary.innerHTML = `${icon(meta.icon, { size: 15 })}${escapeHtml(meta.label)}<span class="check-count">${checks.length}<span class="sr-only"> ${checks.length === 1 ? 'check' : 'checks'}</span></span>`;
    details.appendChild(summary);

    const cardsWrap = document.createElement('div');
    cardsWrap.className = 'check-cards';
    checks.forEach(check => cardsWrap.appendChild(buildCheckCard(check)));
    details.appendChild(cardsWrap);

    section.appendChild(details);
  });

  return section;
}

function renderRecommendations(recommendations) {
  const section = document.createElement('div');
  section.className = 'recommendations';

  const heading = document.createElement('h3');
  heading.textContent = 'AI recommendations';
  section.appendChild(heading);

  if (!recommendations || recommendations.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = 'No recommendations (either everything passed, or the AI agent is not configured — set OPENAI_API_KEY).';
    section.appendChild(empty);
    return section;
  }

  recommendations
    .slice()
    .sort((a, b) => (a.priority || 0) - (b.priority || 0))
    .forEach(rec => {
      const item = document.createElement('div');
      item.className = 'recommendation';

      const badge = document.createElement('span');
      badge.className = 'rec-priority';
      badge.innerHTML = `<span class="sr-only">Priority </span>${escapeHtml(String(rec.priority))}`;

      const body = document.createElement('div');
      body.className = 'rec-body';
      body.innerHTML = `
        <p class="rec-issue">${escapeHtml(rec.issue || '')}</p>
        <p class="rec-impact">${escapeHtml(rec.impact || '')}</p>
        <p class="fix"><span class="fix-label">Fix</span><span class="sr-only">: </span>${escapeHtml(rec.fix || '')}</p>`;

      item.appendChild(badge);
      item.appendChild(body);
      section.appendChild(item);
    });

  return section;
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

// Google's published Core Web Vitals thresholds: [good up to, needs-improvement up to].
const VITAL_THRESHOLDS = { lcp: [2500, 4000], cls: [0.1, 0.25], inp: [200, 500] };

function vitalStatus(kind, value) {
  if (value == null) return '';
  const [good, ok] = VITAL_THRESHOLDS[kind];
  return value <= good ? 'good' : value <= ok ? 'ok' : 'poor';
}

// Values longer than this (e.g. a long Cache-Control header) get a full-width tile.
const STAT_TILE_WIDE_THRESHOLD = 20;

function statTile(label, value, status = '') {
  const statusClass = (status ? ` stat-tile-${status}` : '') +
    (String(value).length > STAT_TILE_WIDE_THRESHOLD ? ' stat-tile-wide' : '');
  return `<div class="stat-tile${statusClass}"><div class="stat-tile-label">${escapeHtml(label)}</div><div class="stat-tile-value">${escapeHtml(String(value))}</div></div>`;
}

function statGroup(title, tiles) {
  return `<div class="stat-group"><h3 class="stat-group-title">${escapeHtml(title)}</h3><div class="stat-grid">${tiles.join('')}</div></div>`;
}

// Shows what a running job is doing in the loading block's second line. textContent, because a
// stage can contain a hostname that came from the user.
function showStage(container, stage) {
  const hint = container.querySelector('.loading-hint');
  if (hint && stage && hint.textContent !== `${stage}…`) hint.textContent = `${stage}…`;
}

// A job is given up on only when it stops making progress (its reported stage stops changing),
// not after a fixed total time: a Compare of four heavy sites legitimately runs for many minutes.
// maxMs is a backstop for a job that keeps reporting but never finishes.
async function pollJob(jobId, { intervalMs = 2000, stallMs = 300000, maxMs = 1800000, onProgress = null, onDone = null } = {}) {
  const start = Date.now();
  let lastStage = null;
  let lastProgressAt = start;
  while (Date.now() - start < maxMs) {
    const response = await fetch(`/jobs/${jobId}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `Error: ${response.status}`);
    if (data.status === 'done') {
      if (onDone) onDone(data);  // the whole job, for what the result alone does not carry (expiresAt)
      return data.result;
    }
    if (data.status === 'error') throw new Error(data.error || 'Analysis failed.');
    if (data.stage && data.stage !== lastStage) {
      lastStage = data.stage;
      lastProgressAt = Date.now();
    }
    if (onProgress && data.stage) onProgress(data.stage);
    if (Date.now() - lastProgressAt > stallMs) break;
    await new Promise(resolve => setTimeout(resolve, intervalMs));
  }
  throw new Error('The analysis stopped making progress. Please try again.');
}

// Example sites for a first visit, replaced by the user's own recent analyses once they have some.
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

// A finished or running job lives at /r/<reportId>, so reloading the page, or sending someone the
// address, brings the same report back.
let forceRefresh = false;

function rememberReport(reportId) {
  if (!reportId) return;
  try {
    history.replaceState(null, '', `/r/${reportId}${window.location.hash}`);
  } catch (error) {
    // history API unavailable; the report still shows, it just can't be reloaded
  }
}

function toolbarButton(label, iconName, onClick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'toolbar-btn';
  button.innerHTML = `${icon(iconName, { size: 15 })}<span>${escapeHtml(label)}</span>`;
  button.addEventListener('click', () => onClick(button));
  return button;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (error) {
    return false;  // no clipboard access (insecure origin or denied); the caller falls back
  }
}

// Shown only on paper: when it was printed and where the live version is.
function printMeta(reportId, analyzedAt) {
  const meta = document.createElement('p');
  meta.className = 'print-only';
  const parts = [`Printed ${formatDate(new Date().toISOString())}`];
  if (analyzedAt) parts.push(`analyzed ${formatDate(analyzedAt)}`);
  if (reportId) parts.push(`${window.location.origin}/r/${reportId}`);
  meta.textContent = parts.join(' \u00b7 ');
  return meta;
}

function reportToolbar(reportId, { analyzedAt = null, reused = false, onRefresh = null, expiresAt = null } = {}) {
  const bar = document.createElement('div');
  bar.className = 'report-toolbar';
  if (reportId) {
    const link = `${window.location.origin}/r/${reportId}`;
    bar.appendChild(toolbarButton('Copy link', 'link', async button => {
      const label = button.querySelector('span');
      if (await copyText(link)) {
        label.textContent = 'Link copied';
        announce('Link copied to the clipboard');
      } else {
        window.prompt('Copy this link:', link);
      }
      setTimeout(() => { label.textContent = 'Copy link'; }, 2000);
    }));
    const download = document.createElement('a');
    download.className = 'toolbar-btn';
    download.href = `/reports/${encodeURIComponent(reportId)}?download=1`;
    download.innerHTML = `${icon('download-simple', { size: 15 })}<span>Download JSON</span>`;
    bar.appendChild(download);
  }
  bar.appendChild(toolbarButton('Save as PDF', 'printer', () => window.print()));
  if (analyzedAt) {
    const note = document.createElement('span');
    note.className = 'report-toolbar-note';
    note.textContent = reused
      ? `Analyzed ${formatDate(analyzedAt)} (reused, no new scan)`
      : `Analyzed ${formatDate(analyzedAt)}`;
    bar.appendChild(note);
  }
  if (reportId && expiresAt) {
    const keeps = document.createElement('span');
    keeps.className = 'report-toolbar-note';
    keeps.textContent = `This link works until ${formatDate(expiresAt)}.`;
    bar.appendChild(keeps);
  }
  if (reused && onRefresh) bar.appendChild(toolbarButton('Run a fresh analysis', 'arrow-clockwise', onRefresh));
  return bar;
}

// Collapsed check groups would be missing from a printed report, so open them while printing.
let reopenAfterPrint = [];
window.addEventListener('beforeprint', () => {
  reopenAfterPrint = [...document.querySelectorAll('details:not([open])')];
  reopenAfterPrint.forEach(d => { d.open = true; });
});
window.addEventListener('afterprint', () => {
  reopenAfterPrint.forEach(d => { d.open = false; });
  reopenAfterPrint = [];
});

// Draws a finished analysis into the Analyze tab. `ref` is what the server told us about the job
// (its reportId for the share link, and whether it was an earlier analysis reused).
function renderAnalysis(data, url, ref = {}, { moveFocus = false } = {}) {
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
  const labTiles = [
    statTile('LCP', vitals.lcp != null ? vitals.lcp.toFixed(0) + 'ms' : 'unavailable', vitalStatus('lcp', vitals.lcp)),
    statTile('CLS', vitals.cls != null ? vitals.cls.toFixed(3) : 'unavailable', vitalStatus('cls', vitals.cls)),
    statTile('INP (simulated)', vitals.inp != null ? vitals.inp.toFixed(0) + 'ms' : 'unavailable', vitalStatus('inp', vitals.inp)),
  ];
  const hasLabVitals = vitals.lcp != null || vitals.cls != null || vitals.inp != null;
  const statGroups = [];
  if (loadTiles.length) statGroups.push(statGroup('Load & weight', loadTiles));
  if (!isPartial || hasLabVitals) statGroups.push(statGroup('Core Web Vitals (lab)', labTiles));

  let pagespeedNote = '';
  if (pagespeed && pagespeed.error) {
    pagespeedNote = `<p class="stat-note">${icon('warning-circle', { size: 14 })}PageSpeed Insights: request failed (${escapeHtml(pagespeed.error)})</p>`;
  } else if (pagespeed) {
    statGroups.push(statGroup('Real-user Core Web Vitals', [
      statTile('LCP', fieldMetrics.lcp != null ? fieldMetrics.lcp + 'ms' : 'no field data', vitalStatus('lcp', fieldMetrics.lcp)),
      statTile('CLS', fieldMetrics.cls != null ? fieldMetrics.cls : 'no field data', vitalStatus('cls', fieldMetrics.cls)),
      statTile('INP', fieldMetrics.inp != null ? fieldMetrics.inp + 'ms' : 'no field data', vitalStatus('inp', fieldMetrics.inp)),
    ]));
  } else {
    pagespeedNote = `<p class="stat-note">${icon('warning-circle', { size: 14 })}PageSpeed Insights: not configured (no PAGESPEED_API_KEY set)</p>`;
  }

  resultDiv.innerHTML = '';
  if (isPartial) {
    const banner = document.createElement('div');
    banner.className = 'partial-banner';
    banner.setAttribute('role', 'status');
    banner.innerHTML = `${icon('warning-circle', { size: 16 })}<span>${escapeHtml(data.partial.message)}</span>`;
    resultDiv.appendChild(banner);
  }
  resultDiv.appendChild(renderResultSummary(url, {
    seo: data.seo ? data.seo.score : null,
    geo: data.geo ? data.geo.score : null,
    pagespeed: pagespeed && !pagespeed.error ? pagespeed.performanceScore : null,
  }, [data.seo, data.geo]));

  const statsDiv = document.createElement('div');
  const vitalsNote = vitals.unavailableReason
    ? `<p class="stat-note">${icon('warning-circle', { size: 14 })}${escapeHtml(vitals.unavailableReason)}</p>`
    : '';
  statsDiv.innerHTML = `${statGroups.join('')}${vitalsNote}${pagespeedNote}`;
  resultDiv.appendChild(statsDiv);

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

  if (data.seo && data.seo.checks.length) {
    resultDiv.appendChild(renderCheckSection('SEO checks', data.seo));
  }
  if (data.geo && data.geo.checks.length) {
    resultDiv.appendChild(renderCheckSection('GEO/AEO checks (AI search readiness)', data.geo));
  }
  if (!isPartial) resultDiv.appendChild(renderRecommendations(data.recommendations));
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

const chatForm = document.getElementById('chatForm');
const chatMessagesDiv = document.getElementById('chatMessages');
const chatHistory = [];

function appendChatBubble(role, text) {
  const empty = chatMessagesDiv.querySelector('.chat-empty');
  if (empty) empty.remove();

  const bubble = document.createElement('div');
  bubble.className = `chat-bubble chat-bubble-${role}`;
  bubble.textContent = text;
  chatMessagesDiv.appendChild(bubble);
  chatMessagesDiv.scrollTop = chatMessagesDiv.scrollHeight;
  return bubble;
}

chatForm.addEventListener('submit', async function (event) {
  event.preventDefault();
  const questionInput = document.getElementById('chatQuestion');
  const question = questionInput.value.trim();
  if (!question) return;

  appendChatBubble('user', question);
  questionInput.value = '';
  const pendingBubble = appendChatBubble('assistant', '');
  pendingBubble.classList.add('chat-bubble-pending');
  pendingBubble.innerHTML = `${spinnerHTML(14)}<span>Thinking...</span>`;
  setFormBusy(chatForm, true);

  try {
    const response = await fetch('/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, history: chatHistory })
    });
    const data = await response.json();

    if (!response.ok) {
      pendingBubble.className = 'chat-bubble chat-bubble-error';
      pendingBubble.innerHTML = `${icon('warning-circle')}<span>${escapeHtml(data.error || `Error: ${response.status}`)}</span>`;
      return;
    }

    pendingBubble.className = 'chat-bubble chat-bubble-assistant markdown';
    pendingBubble.innerHTML = renderMarkdown(data.answer);
    chatHistory.push({ role: 'user', content: question });
    chatHistory.push({ role: 'assistant', content: data.answer });
  } catch (error) {
    pendingBubble.className = 'chat-bubble chat-bubble-error';
    pendingBubble.innerHTML = `${icon('warning-circle')}<span>${escapeHtml(errorText(error))}</span>`;
  } finally {
    setFormBusy(chatForm, false);
  }
});

const compareForm = document.getElementById('compareForm');
const compareResultDiv = document.getElementById('compareResult');

function renderCompare(data, ref = {}, { moveFocus = false } = {}) {
  // A site can come back as a full result, a partial one (it blocked our scanner), or only an error.
  const scoreOf = (r, kind) => (r.result && r.result[kind]) ? r.result[kind].score : null;
  const pagespeedScoreOf = r => (r.result && r.result.pagespeed && !r.result.pagespeed.error) ? r.result.pagespeed.performanceScore : null;
  const maxOf = scores => {
    const present = scores.filter(s => s != null);
    return present.length ? Math.max(...present) : null;
  };
  const maxSeo = maxOf(data.results.map(r => scoreOf(r, 'seo')));
  const maxGeo = maxOf(data.results.map(r => scoreOf(r, 'geo')));
  const maxPagespeed = maxOf(data.results.map(pagespeedScoreOf));

  const grid = document.createElement('div');
  grid.className = 'compare-grid';
  data.results.forEach(r => {
    const card = document.createElement('div');
    if (!r.result) {
      card.className = 'compare-card compare-card-failed';
      card.innerHTML = `
        <h3 class="compare-card-url">${escapeHtml(r.url)}</h3>
        <p class="compare-card-error">${icon('warning-circle', { size: 16 })}<span>Could not analyze this site. ${escapeHtml(r.error || '')}</span></p>`;
      grid.appendChild(card);
      return;
    }
    const seoScore = scoreOf(r, 'seo');
    const geoScore = scoreOf(r, 'geo');
    const pagespeedScore = pagespeedScoreOf(r);
    card.className = 'compare-card';
    card.innerHTML = `
      <h3 class="compare-card-url">${escapeHtml(r.url)}</h3>
      <div class="score-badges">
        ${scoreBadge('SEO', seoScore, seoScore != null && seoScore === maxSeo)}
        ${scoreBadge('GEO', geoScore, geoScore != null && geoScore === maxGeo)}
        ${scoreBadge('PageSpeed', pagespeedScore, pagespeedScore != null && pagespeedScore === maxPagespeed)}
      </div>
      ${r.result.partial ? '<p class="compare-card-note">Partial data: this site blocked our scanner.</p>' : ''}
    `;
    grid.appendChild(card);
  });

  compareResultDiv.innerHTML = '';
  compareResultDiv.appendChild(grid);

  if (data.results.filter(r => r.result).length < 2) {
    const note = document.createElement('p');
    note.className = 'stat-note';
    note.innerHTML = `${icon('warning-circle', { size: 14 })}Only one site could be analyzed, so there is nothing to compare it with.`;
    compareResultDiv.appendChild(note);
  }

  if (data.summary) {
    const summary = document.createElement('div');
    summary.className = 'compare-summary';
    summary.innerHTML = `<h3>${icon('chats-circle')}AI comparison</h3><div class="markdown">${renderMarkdown(data.summary)}</div>`;
    compareResultDiv.appendChild(summary);
  }
  compareResultDiv.prepend(printMeta(ref.reportId, null));
  compareResultDiv.prepend(reportToolbar(ref.reportId, { expiresAt: ref.expiresAt }));

  const heading = document.createElement('h2');
  heading.className = 'sr-only sr-heading';
  heading.textContent = 'Comparison results';
  compareResultDiv.prepend(heading);
  const analyzed = data.results.filter(r => r.result).length;
  announce(`Comparison complete. ${analyzed} of ${data.results.length} sites analyzed.`);
  if (moveFocus) focusHeading(heading);
}

compareForm.addEventListener('submit', async function (event) {
  event.preventDefault();
  const urls = document.getElementById('compareUrls').value.split(',').map(u => u.trim()).filter(Boolean);

  compareResultDiv.innerHTML = loadingBlock('Queued — waiting for a worker...');
  setFormBusy(compareForm, true);
  announce(`Comparing ${urls.length} sites. This can take a few minutes.`);
  try {
    const queueResponse = await fetch('/compare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ urls })
    });
    const queueData = await queueResponse.json();
    if (!queueResponse.ok) {
      compareResultDiv.innerHTML = errorMessage(queueData.error || `Error: ${queueResponse.status}`);
      return;
    }

    rememberReport(queueData.reportId);
    compareResultDiv.innerHTML = loadingBlock('Analyzing all sites — this can take a few minutes...', 'Each site gets a full analysis before the AI comparison is written.');
    const data = await pollJob(queueData.jobId, {
      onProgress: stage => showStage(compareResultDiv, stage),
      onDone: job => { queueData.expiresAt = job.expiresAt; },
    });

    renderCompare(data, queueData, { moveFocus: true });
  } catch (error) {
    compareResultDiv.innerHTML = errorMessage(errorText(error));
  } finally {
    setFormBusy(compareForm, false);
  }
});

const trackForm = document.getElementById('trackForm');
const trackedListDiv = document.getElementById('trackedList');
const historyForm = document.getElementById('historyForm');
const historyResultDiv = document.getElementById('historyResult');

function scoreOrNa(value) {
  return value == null ? 'n/a' : value;
}

function formatDate(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' });
}

function historyRow(r) {
  const scores = HISTORY_CHART_SERIES.map(series =>
    `<span class="history-row-score"><span class="history-legend-dot" style="background:${series.color}"></span>${scoreOrNa(r[series.key])}</span>`
  ).join('');
  return `<div class="history-row"><span class="history-row-date">${escapeHtml(formatDate(r.analyzedAt) || '?')}</span><span class="history-row-scores">${scores}</span><span class="history-row-load">${r.loadTime.toFixed(2)}s</span>${r.reportId ? `<a class="history-row-link" href="/r/${encodeURIComponent(r.reportId)}">Full report</a>` : ''}</div>`;
}

// Polls /tracked until this URL's lastRunAt changes. Resolves false if it never does.
async function waitForTrackedRun(trackedId, previousLastRunAt, { intervalMs = 5000, timeoutMs = 300000 } = {}) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    await new Promise(resolve => setTimeout(resolve, intervalMs));
    try {
      const response = await fetch('/tracked');
      if (!response.ok) continue;
      const tracked = (await response.json()).find(item => item.id === trackedId);
      if (!tracked) return true;  // untracked in the meantime; nothing left to wait for
      if (tracked.lastRunAt !== previousLastRunAt) return true;
    } catch (error) {
      // transient network error; keep polling until the timeout
    }
  }
  return false;
}

async function loadTrackedUrls() {
  trackedListDiv.innerHTML = loadingBlock('Loading tracked URLs...');
  try {
    const response = await fetch('/tracked');
    const tracked = await response.json();
    if (!response.ok) {
      trackedListDiv.innerHTML = errorMessage(tracked.error || `Error: ${response.status}`);
      return;
    }
    if (tracked.length === 0) {
      trackedListDiv.innerHTML = '<p class="empty-state">No URLs tracked yet.</p>';
      return;
    }

    trackedListDiv.innerHTML = '';
    tracked.forEach(t => {
      const row = document.createElement('div');
      row.className = 'tracked-row';

      const latest = t.scoreHistory[t.scoreHistory.length - 1];
      const historyText = t.scoreHistory
        .map(h => `${scoreOrNa(h.seoScore)}/${scoreOrNa(h.geoScore)}/${scoreOrNa(h.pagespeedScore)}`)
        .join('  →  ');

      const header = document.createElement('div');
      header.className = 'tracked-head';
      header.innerHTML = `<span class="tracked-url">${escapeHtml(t.url)}</span><span class="tracked-freq">${escapeHtml(t.frequency)}</span>`;
      row.appendChild(header);

      const meta = document.createElement('p');
      meta.className = 'tracked-meta';
      meta.textContent = `Last run: ${formatDate(t.lastRunAt) || 'never'}`;
      row.appendChild(meta);

      if (t.lastStatus && t.lastStatus !== 'ok') {
        const failure = document.createElement('p');
        failure.className = 'tracked-alert';
        failure.setAttribute('role', 'status');
        failure.innerHTML = `${icon('warning-circle', { size: 16 })}<span>Last run failed. ${escapeHtml(t.lastError || '')}</span>`;
        row.appendChild(failure);
      }

      if (latest) {
        const badges = document.createElement('div');
        badges.className = 'score-badges';
        badges.innerHTML = scoreBadge('SEO', latest.seoScore) + scoreBadge('GEO', latest.geoScore) + scoreBadge('PageSpeed', latest.pagespeedScore);
        row.appendChild(badges);
      }

      if (t.scoreHistory.length > 1) {
        const historyP = document.createElement('p');
        historyP.className = 'tracked-meta';
        historyP.textContent = `History: ${historyText}`;
        row.appendChild(historyP);
      }

      const actions = document.createElement('div');
      actions.className = 'tracked-actions';

      const status = document.createElement('p');
      status.className = 'tracked-status';
      status.setAttribute('role', 'status');

      const runNowBtn = document.createElement('button');
      runNowBtn.type = 'button';
      runNowBtn.innerHTML = `${icon('play')}Run now`;
      runNowBtn.setAttribute('aria-label', `Run ${t.url} now`);
      runNowBtn.addEventListener('click', async () => {
        const resetButton = () => {
          runNowBtn.disabled = false;
          runNowBtn.innerHTML = `${icon('play')}Run now`;
        };
        status.className = 'tracked-status';
        runNowBtn.disabled = true;
        runNowBtn.innerHTML = `${spinnerHTML(14)}Running...`;
        status.textContent = 'Started. A full analysis usually takes 1-2 minutes; this row updates when it finishes.';
        try {
          const response = await fetch(`/tracked/${t.id}/run-now`, { method: 'POST' });
          if (!response.ok) {
            const body = await response.json().catch(() => ({}));
            throw new Error(body.error || `Error: ${response.status}`);
          }
          // The run records last_run_at when it ends (even if the site could not be fetched),
          // so a changed timestamp is the signal that it is done.
          const finished = await waitForTrackedRun(t.id, t.lastRunAt);
          if (finished) {
            loadTrackedUrls();
            return;
          }
          status.textContent = 'Still running after several minutes. Reload this list later to see the result.';
        } catch (error) {
          status.className = 'tracked-status tracked-status-error';
          status.textContent = `Could not start the run (${error.message}).`;
        }
        resetButton();
      });

      const untrackBtn = document.createElement('button');
      untrackBtn.type = 'button';
      untrackBtn.className = 'btn-danger-ghost';
      untrackBtn.innerHTML = `${icon('trash')}Untrack`;
      untrackBtn.setAttribute('aria-label', `Stop tracking ${t.url}`);
      untrackBtn.addEventListener('click', async () => {
        await fetch(`/tracked/${t.id}`, { method: 'DELETE' });
        loadTrackedUrls();
      });

      actions.appendChild(runNowBtn);
      actions.appendChild(untrackBtn);
      row.appendChild(actions);
      row.appendChild(status);
      trackedListDiv.appendChild(row);
    });
  } catch (error) {
    trackedListDiv.innerHTML = errorMessage(errorText(error));
  }
}

trackForm.addEventListener('submit', async function (event) {
  event.preventDefault();
  const url = document.getElementById('trackUrl').value.trim();
  const frequency = document.getElementById('trackFrequency').value;
  const webhookUrl = document.getElementById('trackWebhook').value.trim();
  const trackErrorDiv = document.getElementById('trackError');
  trackErrorDiv.innerHTML = '';
  setFormBusy(trackForm, true);

  try {
    const response = await fetch('/tracked', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, frequency, webhookUrl })
    });
    const data = await response.json();
    if (!response.ok) {
      trackErrorDiv.innerHTML = errorMessage(data.error || `Error: ${response.status}`);
      return;
    }
    document.getElementById('trackUrl').value = '';
    document.getElementById('trackWebhook').value = '';
    loadTrackedUrls();
  } catch (error) {
    trackErrorDiv.innerHTML = errorMessage(errorText(error));
  } finally {
    setFormBusy(trackForm, false);
  }
});

historyForm.addEventListener('submit', async function (event) {
  event.preventDefault();
  const url = document.getElementById('historyUrl').value.trim();

  historyResultDiv.innerHTML = loadingBlock('Loading history...');
  setFormBusy(historyForm, true);
  try {
    const response = await fetch(`/history?url=${encodeURIComponent(url)}`);
    const rows = await response.json();
    if (!response.ok) {
      historyResultDiv.innerHTML = errorMessage(rows.error || `Error: ${response.status}`);
      return;
    }
    if (rows.length === 0) {
      historyResultDiv.innerHTML = '<p class="empty-state">No analyses stored for this URL yet.</p>';
      return;
    }

    historyResultDiv.innerHTML = '';
    historyResultDiv.appendChild(renderHistoryChart(rows));

    const list = document.createElement('div');
    list.className = 'history-list';
    list.innerHTML = rows.map(historyRow).join('');
    historyResultDiv.appendChild(list);
  } catch (error) {
    historyResultDiv.innerHTML = errorMessage(errorText(error));
  } finally {
    setFormBusy(historyForm, false);
  }
});

if (!VIEWER) loadTrackedUrls();

// Opening /r/<reportId> (a reload, or a link someone sent) shows that job: still running, finished or failed.
async function loadSharedReport() {
  const match = window.location.pathname.match(/^\/r\/([\w-]+)\/?$/);
  if (!match) return;
  const reportId = match[1];
  let container = resultDiv;
  try {
    const response = await fetch(`/reports/${encodeURIComponent(reportId)}`);
    const report = await response.json();
    if (!response.ok) {
      resultDiv.innerHTML = errorMessage(report.error || `Error: ${response.status}`);
      return;
    }
    const isCompare = report.type === 'compare';
    container = isCompare ? compareResultDiv : resultDiv;
    if (!window.location.hash) activateTab(isCompare ? 'compare' : 'analyze');

    let result = report.result;
    if (report.status === 'queued' || report.status === 'running') {
      container.innerHTML = loadingBlock('Analyzing — this can take a minute or two...', report.stage ? `${escapeHtml(report.stage)}…` : '');
      result = await pollJob(report.jobId, { onProgress: stage => showStage(container, stage) });
    } else if (report.status === 'error') {
      container.innerHTML = errorMessage(report.error || 'This analysis failed.');
      return;
    }
    if (isCompare) {
      renderCompare(result, report);
    } else {
      if (result.url) document.getElementById('param').value = result.url;
      renderAnalysis(result, result.url || '', report);
    }
  } catch (error) {
    container.innerHTML = errorMessage(errorText(error));
  }
}

loadSharedReport();
