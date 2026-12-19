// The "Competitors" panel under a tracked URL: its scores beside up to a few other sites, the checks they pass where it
// does not, and the form to add or remove one. Everything from the server is put on the page as text.
import { errorMessage, errorText, hostOf, scoreOrNa } from './util.js';

const COLUMNS = [['seo', 'SEO'], ['geo', 'AI search'], ['pagespeed', 'PageSpeed']];

function cell(text, className = '') {
  const td = document.createElement('td');
  td.textContent = text;
  if (className) td.className = className;
  return td;
}

// "72 (12 ahead)": in words, so the comparison does not depend on colour.
function rivalScore(score, lead) {
  if (score == null) return 'n/a';
  if (lead == null) return String(score);
  if (lead === 0) return `${score} (level)`;
  return `${score} (${Math.abs(lead)} ${lead > 0 ? 'ahead' : 'behind'})`;
}

function scoreTable(data, onRemove) {
  const table = document.createElement('table');
  table.className = 'competitor-table';
  const caption = document.createElement('caption');
  caption.className = 'sr-only';
  caption.textContent = 'Scores compared with competitors';
  table.appendChild(caption);

  const head = document.createElement('tr');
  ['Site', ...COLUMNS.map(([, label]) => label), ''].forEach(text => {
    const th = document.createElement('th');
    th.scope = 'col';
    th.textContent = text;
    if (!text) th.className = 'sr-only';
    head.appendChild(th);
  });
  const thead = document.createElement('thead');
  thead.appendChild(head);
  table.appendChild(thead);

  const body = document.createElement('tbody');
  const you = document.createElement('tr');
  you.appendChild(cell('You', 'competitor-you'));
  COLUMNS.forEach(([key]) => you.appendChild(cell(data.you ? scoreOrNa(data.you[key]) : 'not analyzed yet')));
  you.appendChild(cell(''));
  body.appendChild(you);

  data.competitors.forEach(rival => {
    const row = document.createElement('tr');
    const name = cell(hostOf(rival.url) || rival.url);
    if (rival.scores && rival.status === 'ok' && rival.error) {  // read, but not the page asked for
      const note = document.createElement('p');
      note.className = 'competitor-note';
      note.textContent = rival.error;
      name.appendChild(note);
    }
    row.appendChild(name);
    if (rival.scores) {
      COLUMNS.forEach(([key]) => row.appendChild(cell(rivalScore(rival.scores[key], rival.lead ? rival.lead[key] : null))));
    } else {
      const note = cell(rival.status && rival.status !== 'ok'
        ? `Could not analyze it: ${rival.error || rival.status}`
        : 'Not analyzed yet. Its numbers arrive with the next run of this URL.', 'competitor-note');
      note.colSpan = COLUMNS.length;
      row.appendChild(note);
    }
    const action = document.createElement('td');
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'btn-danger-ghost';
    remove.textContent = 'Remove';
    remove.setAttribute('aria-label', `Remove ${hostOf(rival.url) || rival.url} from the comparison`);
    remove.addEventListener('click', () => onRemove(rival));
    action.appendChild(remove);
    row.appendChild(action);
    body.appendChild(row);
  });
  table.appendChild(body);
  return table;
}

function aheadNotes(data) {
  const wrap = document.createElement('div');
  data.competitors.filter(rival => rival.aheadOn && rival.aheadOn.length).forEach(rival => {
    const p = document.createElement('p');
    p.className = 'competitor-ahead';
    p.textContent = `${hostOf(rival.url) || rival.url} passes where you do not: ${rival.aheadOn.map(g => g.label).join(', ')}.`;
    wrap.appendChild(p);
  });
  return wrap;
}

export function buildCompetitorsPanel(tracked) {
  const details = document.createElement('details');
  details.className = 'competitors';
  const summary = document.createElement('summary');
  summary.textContent = 'Compare with competitors';
  details.appendChild(summary);
  const body = document.createElement('div');
  body.className = 'competitors-body';
  details.appendChild(body);

  const base = `/tracked/${tracked.id}/competitors`;
  let loaded = false;

  async function load(message = '') {
    body.textContent = 'Loading...';
    try {
      const response = await fetch(base);
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `Error: ${response.status}`);
      render(data, message);
    } catch (error) {
      body.innerHTML = errorMessage(errorText(error));
    }
  }

  async function remove(rival) {
    await fetch(`${base}/${rival.id}`, { method: 'DELETE' });
    load('Removed.');
  }

  function render(data, message) {
    body.textContent = '';
    if (data.competitors.length > 0) {
      body.appendChild(scoreTable(data, remove));
      body.appendChild(aheadNotes(data));
    } else {
      const empty = document.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = 'No competitors yet. Add a site to see where this URL stands beside it.';
      body.appendChild(empty);
    }

    if (data.competitors.length < data.max) {
      const form = document.createElement('form');
      form.className = 'competitor-form';
      const label = document.createElement('label');
      label.className = 'sr-only';
      label.textContent = `Competitor URL for ${tracked.url}`;
      const input = document.createElement('input');
      input.type = 'text';
      input.placeholder = 'https://competitor.example.com';
      input.inputMode = 'url';
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.id = `competitor-url-${tracked.id}`;
      label.htmlFor = input.id;
      const add = document.createElement('button');
      add.type = 'submit';
      add.textContent = 'Add competitor';
      const problem = document.createElement('div');
      problem.setAttribute('role', 'alert');
      form.append(label, input, add, problem);
      form.addEventListener('submit', async event => {
        event.preventDefault();
        problem.textContent = '';
        add.disabled = true;
        try {
          const response = await fetch(base, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url: input.value.trim() })
          });
          const reply = await response.json();
          if (!response.ok) {
            problem.innerHTML = errorMessage(reply.error || `Error: ${response.status}`);
            return;
          }
          load('Added. Its numbers arrive with the next run of this URL; use Run now to fetch them sooner.');
        } catch (error) {
          problem.innerHTML = errorMessage(errorText(error));
        } finally {
          add.disabled = false;
        }
      });
      body.appendChild(form);
    }

    const status = document.createElement('p');
    status.className = 'tracked-status';
    status.setAttribute('role', 'status');
    status.textContent = message;
    body.appendChild(status);
  }

  details.addEventListener('toggle', () => {
    if (details.open && !loaded) {
      loaded = true;
      load();
    }
  });
  return details;
}
