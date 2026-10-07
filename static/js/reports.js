import { icon } from './icons.js';
import { announce, escapeHtml, formatDate } from './util.js';

// A job is given up on only when it stops making progress (its reported stage stops changing),
// not after a fixed total time: a Compare of four heavy sites legitimately runs for many minutes.
// maxMs is a backstop for a job that keeps reporting but never finishes.
export async function pollJob(jobId, { intervalMs = 2000, stallMs = 300000, maxMs = 1800000, onProgress = null, onDone = null } = {}) {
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

// A finished or running job lives at /r/<reportId>, so reloading the page, or sending someone the
// address, brings the same report back.
export function rememberReport(reportId) {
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
export function printMeta(reportId, analyzedAt) {
  const meta = document.createElement('p');
  meta.className = 'print-only';
  const parts = [`Printed ${formatDate(new Date().toISOString())}`];
  if (analyzedAt) parts.push(`analyzed ${formatDate(analyzedAt)}`);
  if (reportId) parts.push(`${window.location.origin}/r/${reportId}`);
  meta.textContent = parts.join(' \u00b7 ');
  return meta;
}

export function reportToolbar(reportId, { analyzedAt = null, reused = false, onRefresh = null, expiresAt = null } = {}) {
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
