import { buildBudgetPanel } from './budgets.js';
import { buildCompetitorsPanel } from './competitors.js';
import { VIEWER } from './core.js';
import { icon, loadingBlock, spinnerHTML } from './icons.js';
import { loadOverview } from './overview.js';
import { errorMessage, errorText, escapeHtml, formatDate, setFormBusy } from './util.js';

const trackForm = document.getElementById('trackForm');
const trackedListDiv = document.getElementById('trackedList');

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

let budgetCatalogue = null;  // the list of limits, fetched once

async function loadTrackedUrls() {
  trackedListDiv.innerHTML = loadingBlock('Loading tracked URLs...');
  try {
    if (!budgetCatalogue) {
      const reply = await fetch('/budget-metrics');
      if (reply.ok) budgetCatalogue = await reply.json();
    }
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

      const actions = document.createElement('div');
      actions.className = 'tracked-actions';

      const status = document.createElement('p');
      status.className = 'tracked-status';
      status.setAttribute('role', 'status');

      const runNowBtn = document.createElement('button');
      runNowBtn.type = 'button';
      runNowBtn.innerHTML = `${icon('play')}Run now`;
      runNowBtn.setAttribute('aria-label', `Run now: ${t.url}`);  // starts with the visible text, so voice control can say it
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
            loadOverview();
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
      untrackBtn.setAttribute('aria-label', `Untrack ${t.url}`);  // starts with the visible text, so voice control can say it
      untrackBtn.addEventListener('click', async () => {
        await fetch(`/tracked/${t.id}`, { method: 'DELETE' });
        loadTrackedUrls();
        loadOverview();
      });

      actions.appendChild(runNowBtn);
      actions.appendChild(untrackBtn);
      row.appendChild(actions);
      row.appendChild(status);
      if (budgetCatalogue) row.appendChild(buildBudgetPanel(t, budgetCatalogue, loadTrackedUrls));
      row.appendChild(buildCompetitorsPanel(t));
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
    loadOverview();
  } catch (error) {
    trackErrorDiv.innerHTML = errorMessage(errorText(error));
  } finally {
    setFormBusy(trackForm, false);
  }
});

if (!VIEWER) loadTrackedUrls();
