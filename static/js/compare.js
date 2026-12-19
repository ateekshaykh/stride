import { icon, loadingBlock } from './icons.js';
import { renderMarkdown } from './markdown.js';
import { pollJob, printMeta, rememberReport, reportToolbar } from './reports.js';
import { scoreBadge } from './results.js';
import { announce, errorMessage, errorText, escapeHtml, focusHeading, formatBytes, hostOf, setFormBusy, showStage } from './util.js';

const compareForm = document.getElementById('compareForm');
const compareResultDiv = document.getElementById('compareResult');

// label, the figure in a site's result, how to show it. Lower is better for every one.
const COMPARED = [
  ['Largest Contentful Paint', r => r.coreWebVitals && r.coreWebVitals.lcp, v => `${Math.round(v)} ms`],
  ['Layout shift (CLS)', r => r.coreWebVitals && r.coreWebVitals.cls, v => v.toFixed(3)],
  ['Load time', r => r.loadTime, v => `${v.toFixed(2)} s`],
  ['Time to first byte', r => r.ttfb, v => `${v.toFixed(2)} s`],
  ['Total weight', r => r.totalWeight, v => formatBytes(v)],
  ['Requests', r => r.requestCount, v => String(v)],
];

function measurementsTable(results) {
  const sites = results.filter(r => r.result);
  if (sites.length < 2) return null;
  const rows = COMPARED.map(([label, read, show]) => {
    const values = sites.map(r => read(r.result));
    const known = values.filter(v => v != null);
    if (!known.length) return '';
    const best = new Set(known).size > 1 ? Math.min(...known) : null;  // a tie all round is not a win
    return `<tr><th scope="row">${label}</th>${values.map(v => (v == null ? '<td>n/a</td>'
      : `<td${v === best ? ' class="best"' : ''}>${escapeHtml(show(v))}${v === best ? ' <span class="best-note">lowest</span>' : ''}</td>`)).join('')}</tr>`;
  }).join('');
  if (!rows) return null;
  const wrap = document.createElement('div');
  wrap.className = 'table-scroll compare-measures';
  wrap.tabIndex = 0;
  wrap.setAttribute('role', 'region');
  wrap.setAttribute('aria-label', 'Measurements side by side');
  wrap.innerHTML = `<table class="site-table"><thead><tr><th scope="col">Measurement</th>${
    sites.map(r => `<th scope="col">${escapeHtml(hostOf(r.url))}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;
  return wrap;
}

export function renderCompare(data, ref = {}, { moveFocus = false } = {}) {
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
  const maxA11y = maxOf(data.results.map(r => scoreOf(r, 'a11y')));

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
    const a11yScore = scoreOf(r, 'a11y');
    card.className = 'compare-card';
    card.innerHTML = `
      <h3 class="compare-card-url">${escapeHtml(r.url)}</h3>
      <div class="score-badges">
        ${scoreBadge('SEO', seoScore, seoScore != null && seoScore === maxSeo)}
        ${scoreBadge('GEO', geoScore, geoScore != null && geoScore === maxGeo)}
        ${scoreBadge('PageSpeed', pagespeedScore, pagespeedScore != null && pagespeedScore === maxPagespeed)}
        ${maxA11y == null ? '' : scoreBadge('Accessibility', a11yScore, a11yScore != null && a11yScore === maxA11y)}
      </div>
      ${r.result.partial ? '<p class="compare-card-note">Partial data: this site blocked our scanner.</p>' : ''}
      ${r.result.pageProblem ? `<p class="compare-card-note">${escapeHtml(r.result.pageProblem.message)}</p>` : ''}
    `;
    grid.appendChild(card);
  });

  compareResultDiv.innerHTML = '';
  compareResultDiv.appendChild(grid);
  const measures = measurementsTable(data.results);
  if (measures) compareResultDiv.appendChild(measures);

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
  if (!data.summary && data.summaryStatus && data.results.filter(r => r.result).length >= 2) {
    const note = document.createElement('p');
    note.className = 'tracked-alert';
    note.setAttribute('role', 'status');
    note.textContent = data.summaryStatus === 'not_configured'
      ? 'The AI comparison is turned off on this server (no OpenAI API key is set). The scores above are not affected.'
      : data.summaryStatus === 'spend_cap'
        ? 'The AI comparison is paused for now: this server\u2019s limit on AI use has been reached. The scores above are not affected.'
        : 'The AI service is unavailable right now, so there is no written comparison. The scores above are not affected. Run the comparison again later.';
    compareResultDiv.appendChild(note);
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

// The example buttons on the empty Compare page fill the field and leave the person to press Compare.
document.querySelectorAll('[data-compare-fill]').forEach(button => button.addEventListener('click', () => {
  const field = document.getElementById('compareUrls');
  field.value = button.dataset.compareFill;
  field.focus();
}));
