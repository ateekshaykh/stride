import { icon } from './icons.js';
import { escapeHtml } from './util.js';

// Status colors are tokens (theme.css), so they follow the light and dark themes.
function scoreRingColor(score) {
  if (score == null) return 'var(--score-none)';
  if (score >= 80) return 'var(--st-good)';
  if (score >= 50) return 'var(--st-ok)';
  return 'var(--st-poor)';
}

export function scoreBadge(label, score, isWinner) {
  const color = scoreRingColor(score);
  const value = score == null ? 'N/A' : String(score);
  const winnerClass = isWinner ? ' score-badge-winner' : '';
  const labelContent = isWinner
    ? `${icon('check-circle', { size: 10 })}${escapeHtml(label)}<span class="sr-only"> (highest)</span>`
    : escapeHtml(label);
  return `<div class="score-badge${winnerClass}"><div class="score-badge-value" style="color:${color}">${escapeHtml(value)}</div><div class="score-badge-label">${labelContent}</div></div>`;
}

const STATE_WORDS = { good: 'Good', ok: 'Needs work', poor: 'Poor' };
const STATE_ICONS = { good: 'check-circle', ok: 'warning-circle', poor: 'x-circle' };

function scoreState(score) {
  if (score == null) return null;
  return score >= 80 ? 'good' : score >= 50 ? 'ok' : 'poor';
}

// "Good" with its icon: the state is always said in words as well as colour.
function statusHtml(state, noDataWord = 'Not measured') {
  if (!state) return `<span class="status">${escapeHtml(noDataWord)}</span>`;
  return `<span class="status status-${state}">${icon(STATE_ICONS[state], { size: 14 })}${STATE_WORDS[state]}</span>`;
}

// One measurement on a bar split into zones (poor, needs work, good), with a marker where the value sits.
// zones: [['poor', 50], ['ok', 30], ['good', 20]] (the widths are relative). position: 0 to 100, or null for no value.
export function meterRow({ label, note = '', value, position, zones, state, noDataWord }) {
  const bar = zones.map(([zone, width]) => `<span class="zone-${zone}" style="flex:${width}"></span>`).join('');
  const marker = position == null ? '' : `<span class="meter-marker" style="left:${Math.max(0, Math.min(100, position)).toFixed(1)}%"></span>`;
  return `<div class="meter-row">
    <div class="meter-label">${escapeHtml(label)}${note ? `<span class="meter-note">${escapeHtml(note)}</span>` : ''}</div>
    <div class="meter-value">${escapeHtml(String(value))}</div>
    <div class="meter" aria-hidden="true"><div class="meter-zones">${bar}</div>${marker}</div>
    ${statusHtml(state, noDataWord)}</div>`;
}

const SCORE_ZONES = [['poor', 50], ['ok', 30], ['good', 20]];

function scoreMeter(label, score, note = '') {
  return meterRow({
    label, note, value: score == null ? 'N/A' : score, position: score, zones: SCORE_ZONES, state: scoreState(score),
    noDataWord: 'Not available',
  });
}

function renderScoreMeters(scores) {
  const group = document.createElement('div');
  group.className = 'score-meters';
  group.setAttribute('role', 'group');
  group.setAttribute('aria-label', 'Scores');
  // The accessibility row is shown only when the audit ran (older reports, and pages the browser could not audit, have none).
  group.innerHTML = scoreMeter('SEO', scores.seo) + scoreMeter('GEO/AEO', scores.geo, 'AI-search readiness') +
    scoreMeter('PageSpeed', scores.pagespeed) +
    (scores.a11y != null ? scoreMeter('Accessibility', scores.a11y, 'Not in the overall score') : '');
  return group;
}

// Summary card at the top of the Analyze results: URL, an overall average of
// whichever of SEO, GEO and PageSpeed are available (the accessibility score is shown beside them but is not part of that
// average, so the headline number means what it always did), check counts, and the score rings.
export function renderResultSummary(url, scores, checkGroups) {
  const present = [scores.seo, scores.geo, scores.pagespeed].filter(s => s != null);
  const overall = present.length ? Math.round(present.reduce((a, b) => a + b, 0) / present.length) : null;

  const counts = { fail: 0, warn: 0, pass: 0 };
  checkGroups.filter(Boolean).forEach(group => {
    group.checks.forEach(check => { counts[check.status in counts ? check.status : 'warn']++; });
  });

  const card = document.createElement('div');
  card.className = 'result-summary';

  const overallHtml = overall == null ? '' :
    `<span class="overall-pill"><span class="overall-label">Overall</span><span class="sr-only"> score </span><strong>${overall}</strong><span class="sr-only"> out of 100: </span>${statusHtml(scoreState(overall))}</span>`;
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
  if (present.length) card.appendChild(renderScoreMeters(scores));
  return card;
}

const CHECK_STATUS_META = {
  fail: { label: 'Needs attention', icon: 'x-circle', openByDefault: true },
  warn: { label: 'Warnings', icon: 'warning-circle', openByDefault: true },
  pass: { label: 'Passing', icon: 'check-circle', openByDefault: false },
};
const CHECK_STATUS_ORDER = ['fail', 'warn', 'pass'];

// A fix generated from the page itself (meta tags, JSON-LD, robots.txt, ...): shown collapsed, as text only, with a
// button that copies it.
function buildFixSnippet(snippet) {
  const details = document.createElement('details');
  details.className = 'fix-snippet';
  const summary = document.createElement('summary');
  summary.textContent = `Copy-ready fix: ${snippet.title}`;
  details.appendChild(summary);

  if (snippet.where) {
    const where = document.createElement('p');
    where.className = 'fix-where';
    where.textContent = snippet.where;
    details.appendChild(where);
  }
  const pre = document.createElement('pre');
  pre.className = 'fix-code';
  pre.tabIndex = 0;
  const code = document.createElement('code');
  code.textContent = snippet.code;  // text, never markup: the content came from the analyzed page
  pre.appendChild(code);
  details.appendChild(pre);

  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'toolbar-btn fix-copy';
  button.textContent = 'Copy';
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(snippet.code);
      button.textContent = 'Copied';
    } catch (error) {
      const range = document.createRange();  // no clipboard access: select it so Ctrl+C works
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      button.textContent = 'Press Ctrl+C';
    }
    setTimeout(() => { button.textContent = 'Copy'; }, 2000);
  });
  details.appendChild(button);
  return details;
}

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
  if (check.snippet && check.snippet.code) {
    body.appendChild(buildFixSnippet(check.snippet));
    card.classList.add('check-card-has-fix');
  }
  card.appendChild(iconEl);
  card.appendChild(body);
  return card;
}

export function renderCheckSection(title, group, note = '') {
  const section = document.createElement('div');
  section.className = 'seo-section';

  const heading = document.createElement('h3');
  heading.textContent = title;
  section.appendChild(heading);
  if (note) {
    const text = document.createElement('p');
    text.className = 'stat-note';
    text.textContent = note;
    section.appendChild(text);
  }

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

const PAGE_TYPE_WORDS = {
  article: 'an article', product: 'a product page', service: 'a service page', homepage: 'a homepage',
  listing: 'a list page', documentation: 'documentation', local_business: 'a local business page',
};
const JUDGED_NOTE = 'Items marked \u201cAI judgment\u201d were judged by an AI model (TypeSafe\u2019s Jev) from the words and images ' +
  'of the page as the server sent it, and can be wrong; questions it was unsure about are left out. The other items are ' +
  'counted by code. All of it is advice: these checks change no score.';
const COUNTED_NOTE = 'Advice counted by code from the page\u2019s links and alt text: these checks change no score.';

// The AI-search checks, saying which ones were not scored because of the kind of page this was taken to be.
export function renderGeoSection(geo) {
  const skipped = geo.notScored;
  const kind = skipped && PAGE_TYPE_WORDS[skipped.pageType];
  const note = kind ? `An AI model (TypeSafe\u2019s Jev) read this page as ${kind}, and can be wrong. These are not expected ` +
    `there, so they are left out of the score: ${skipped.labels.join(', ')}.` : '';
  return renderCheckSection('GEO/AEO checks (AI search readiness)', geo, note);
}

// Advice on the page's wording, links and alt text. Kept apart from the measured checks: it is not in the summary's counts.
export function renderContentSection(content) {
  const kind = PAGE_TYPE_WORDS[content.pageType];
  const judged = kind || content.checks.some(check => String(check.detail).startsWith('AI judgment'));
  const note = judged ? JUDGED_NOTE : COUNTED_NOTE;
  return renderCheckSection('Content quality', content, kind ? `${note} The model reads this page as ${kind}.` : note);
}

// What a run saw instead of the page, as a short tag for lists of runs (see page_problem.py).
const PROBLEM_TAGS = { not_found: 'Not found page', barrier: 'Sign-in or bot check', placeholder: 'Placeholder' };
export function problemTag(kind) {
  return PROBLEM_TAGS[kind] ? ` <span class="rec-tag run-flag">${PROBLEM_TAGS[kind]}</span>` : '';
}

const LEVEL_WORDS = { high: 'High', medium: 'Medium', low: 'Low' };

// "Impact: High · Effort: Low", and a Quick win tag when it is worth a lot for little work. Nothing is shown for a
// recommendation that carries no levels (an older report).
function recommendationTags(rec) {
  const impact = LEVEL_WORDS[rec.impactLevel];
  const effort = LEVEL_WORDS[rec.effort];
  if (!impact && !effort) return null;
  const row = document.createElement('p');
  row.className = 'rec-tags';
  const add = (text, className = '') => {
    const tag = document.createElement('span');
    tag.className = `rec-tag ${className}`.trim();
    tag.textContent = text;
    row.appendChild(tag);
  };
  if (impact) add(`Impact: ${impact}`);
  if (effort) add(`Effort: ${effort}`);
  if (rec.effort === 'low' && (rec.impactLevel === 'high' || rec.impactLevel === 'medium')) add('Quick win', 'rec-tag-win');
  return row;
}

// The measured findings the recommendation rests on, named in plain text.
function recommendationEvidence(rec) {
  if (!Array.isArray(rec.evidence) || rec.evidence.length === 0) return null;
  const line = document.createElement('p');
  line.className = 'rec-evidence';
  const label = document.createElement('span');
  label.className = 'rec-evidence-label';
  label.textContent = 'Based on';
  line.appendChild(label);
  line.appendChild(document.createTextNode(` ${rec.evidence.map(item => String(item.label || item.id)).join(', ')}`));
  return line;
}

// Said when there are no recommendations, by reason. `status` is undefined for a report made before the reason was kept, null
// when the AI was asked and answered, and otherwise says why it could not.
const NO_RECOMMENDATIONS = {
  page_problem: 'No AI recommendations were written, because this does not look like the page itself.',
  not_configured: 'AI recommendations are turned off on this server (no OpenAI API key is set). The scores and checks above are not affected.',
  spend_cap: 'AI recommendations are paused for now: this server\u2019s limit on AI use has been reached. The scores and checks above are not affected. ' +
    'Run a new analysis later to try again.',
  unavailable: 'The AI service is unavailable right now, so this report has no AI recommendations. The scores and checks above are not affected. ' +
    'Run a new analysis later to try again.',
};
const LEGACY_EMPTY = 'No recommendations (either everything passed, or the AI service was not available).';
const ASKED_AND_NONE = 'No recommendations: the AI found nothing that needs fixing.';

export function renderRecommendations(recommendations, status) {
  const section = document.createElement('div');
  section.className = 'recommendations';

  const heading = document.createElement('h3');
  heading.textContent = 'AI recommendations';
  section.appendChild(heading);

  if (!recommendations || recommendations.length === 0) {
    const empty = document.createElement('p');
    empty.className = status ? 'tracked-alert' : 'empty-state';
    if (status) empty.setAttribute('role', 'status');
    empty.textContent = status ? (NO_RECOMMENDATIONS[status] || NO_RECOMMENDATIONS.unavailable)
      : status === null ? ASKED_AND_NONE : LEGACY_EMPTY;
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

      const tags = recommendationTags(rec);
      if (tags) body.insertBefore(tags, body.firstChild.nextSibling);
      const evidence = recommendationEvidence(rec);
      if (evidence) body.appendChild(evidence);

      item.appendChild(badge);
      item.appendChild(body);
      section.appendChild(item);
    });

  return section;
}

// Google's published Core Web Vitals thresholds: [good up to, needs-improvement up to].
const VITAL_THRESHOLDS = { lcp: [2500, 4000], cls: [0.1, 0.25], inp: [200, 500] };

export function vitalStatus(kind, value) {
  if (value == null) return '';
  const [good, ok] = VITAL_THRESHOLDS[kind];
  return value <= good ? 'good' : value <= ok ? 'ok' : 'poor';
}

const VITAL_GOOD_NOTES = { lcp: 'Good up to 2.5 s', cls: 'Good up to 0.1', inp: 'Good up to 200 ms' };

// A Core Web Vital on its Google thresholds: the bar runs from zero to one and a half times the "poor" line.
// `shown` is the value as text ("1800ms"), or the words to show when there is none ("no field data").
export function vitalMeter(kind, label, value, shown, extraNote = '') {
  const [good, ok] = VITAL_THRESHOLDS[kind];
  const max = ok * 1.5;
  const note = [VITAL_GOOD_NOTES[kind], extraNote].filter(Boolean).join('. ');
  return meterRow({
    label, note, value: shown, position: value == null ? null : (value / max) * 100,
    zones: [['good', good], ['ok', ok - good], ['poor', max - ok]], state: vitalStatus(kind, value) || null,
    noDataWord: 'No data',
  });
}

export function meterGroup(title, rows) {
  return `<div class="stat-group"><h3 class="stat-group-title">${escapeHtml(title)}</h3><div class="meter-group">${rows.join('')}</div></div>`;
}

// Values longer than this (e.g. a long Cache-Control header) get a full-width tile.
const STAT_TILE_WIDE_THRESHOLD = 20;

export function statTile(label, value, status = '') {
  const statusClass = (status ? ` stat-tile-${status}` : '') +
    (String(value).length > STAT_TILE_WIDE_THRESHOLD ? ' stat-tile-wide' : '');
  return `<div class="stat-tile${statusClass}"><div class="stat-tile-label">${escapeHtml(label)}</div><div class="stat-tile-value">${escapeHtml(String(value))}</div></div>`;
}

export function statGroup(title, tiles) {
  return `<div class="stat-group"><h3 class="stat-group-title">${escapeHtml(title)}</h3><div class="stat-grid">${tiles.join('')}</div></div>`;
}
