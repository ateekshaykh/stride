import { renderAnalysis } from './analyze.js';
import { renderCompare } from './compare.js';
import { activateTab } from './core.js';
import { loadingBlock } from './icons.js';
import { pollJob } from './reports.js';
import { errorMessage, errorText, escapeHtml, showStage } from './util.js';

const resultDiv = document.getElementById('result');
const compareResultDiv = document.getElementById('compareResult');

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
