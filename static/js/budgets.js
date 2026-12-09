// The "Performance budget" panel under a tracked URL: the limits you set, where the latest run stands against each, and the
// form to change them. Everything is put on the page as text.
import { errorMessage, errorText } from './util.js';

const openPanels = new Set();  // keeps a panel open across the list being redrawn after a save

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

// In words, so the result does not depend on colour.
function verdict(item) {
  if (item.over === null) return 'Not measured';
  return item.over ? (item.kind === 'max' ? 'Over' : 'Under') : 'Within';
}

function statusTable(status) {
  const table = el('table', 'competitor-table');
  const caption = el('caption', 'sr-only', 'Performance budget status');
  const head = el('tr');
  ['Limit', 'Allowed', 'Latest run', 'Status'].forEach(text => {
    const th = el('th', '', text);
    th.scope = 'col';
    head.appendChild(th);
  });
  const thead = el('thead');
  thead.appendChild(head);
  const body = el('tbody');
  status.forEach(item => {
    const row = el('tr');
    [item.label, item.limitText, item.actualText || 'n/a', verdict(item)].forEach(text => row.appendChild(el('td', '', text)));
    body.appendChild(row);
  });
  table.append(caption, thead, body);
  return table;
}

export function buildBudgetPanel(tracked, catalogue, onSaved) {
  const status = tracked.budgetStatus || [];
  const broken = status.filter(item => item.over).length;

  const details = el('details', 'budget');
  details.open = openPanels.has(tracked.id);
  details.appendChild(el('summary', '', `Performance budget${broken ? ` (${broken} over)` : status.length ? ' (all within)' : ''}`));
  const body = el('div', 'budget-body');
  details.appendChild(body);

  function build() {
    body.appendChild(el('p', 'tracked-meta',
      'Set limits and you are alerted when a run first goes past one (not on every run while it stays past). Leave a box empty for no limit.'));
    if (status.length) body.appendChild(statusTable(status));

    const form = el('form', 'budget-form');
    const inputs = {};
    catalogue.metrics.forEach(metric => {
      const wrap = el('div', 'vis-field');
      const label = el('label', '', `${metric.label}: ${metric.kind === 'max' ? 'at most' : 'at least'}${metric.unit ? `, in ${metric.unit}` : ''}`);
      const input = document.createElement('input');
      input.type = 'text';
      input.inputMode = 'decimal';
      input.autocomplete = 'off';
      input.id = `budget-${tracked.id}-${metric.key}`;
      input.value = tracked.budget && tracked.budget[metric.key] != null ? String(tracked.budget[metric.key]) : '';
      label.htmlFor = input.id;
      inputs[metric.key] = input;
      wrap.append(label, input);
      form.appendChild(wrap);
    });

    const problem = el('div');
    problem.setAttribute('role', 'alert');
    const actions = el('div', 'tracked-actions');
    const save = el('button', '', 'Save budget');
    save.type = 'submit';
    const google = el('button', 'btn-danger-ghost', 'Use Google’s “good” limits');
    google.type = 'button';
    google.setAttribute('aria-label', 'Use Google’s “good” limits for LCP, CLS and INP');
    google.addEventListener('click', () => Object.entries(catalogue.googleGood).forEach(([key, value]) => { inputs[key].value = String(value); }));
    const clear = el('button', 'btn-danger-ghost', 'Clear all');
    clear.type = 'button';
    clear.addEventListener('click', () => Object.values(inputs).forEach(input => { input.value = ''; }));
    actions.append(save, google, clear);
    form.append(problem, actions);

    form.addEventListener('submit', async event => {
      event.preventDefault();
      problem.textContent = '';
      save.disabled = true;
      const limits = {};
      Object.entries(inputs).forEach(([key, input]) => { limits[key] = input.value.trim(); });
      try {
        const response = await fetch(`/tracked/${tracked.id}/budget`, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ limits })
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `Error: ${response.status}`);
        openPanels.add(tracked.id);
        onSaved();
      } catch (error) {
        problem.innerHTML = errorMessage(errorText(error).replace(/^Error: /, ''));
        save.disabled = false;
      }
    });
    body.appendChild(form);
  }

  // The form is built the first time the panel is opened, so a closed one adds nothing to the page.
  let filled = false;
  function fill() {
    if (filled) return;
    filled = true;
    build();
  }
  details.addEventListener('toggle', () => {
    if (details.open) {
      openPanels.add(tracked.id);
      fill();
    } else {
      openPanels.delete(tracked.id);
    }
  });
  if (details.open) fill();
  return details;
}
