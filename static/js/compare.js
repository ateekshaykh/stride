import { icon, loadingBlock } from './icons.js';
import { renderMarkdown } from './markdown.js';
import { pollJob, printMeta, rememberReport, reportToolbar } from './reports.js';
import { scoreBadge } from './results.js';
import { announce, errorMessage, errorText, escapeHtml, focusHeading, setFormBusy, showStage } from './util.js';

const compareForm = document.getElementById('compareForm');
const compareResultDiv = document.getElementById('compareResult');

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
