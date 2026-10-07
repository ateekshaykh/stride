import { icon, spinnerHTML } from './icons.js';

// Says something to screen reader users through the page's always-present live region. The text is
// cleared first so the same message can be announced twice in a row.
export function announce(message) {
  const region = document.getElementById('announcer');
  if (!region) return;
  region.textContent = '';
  window.setTimeout(() => { region.textContent = message; }, 50);
}

export function hostOf(url) {
  try {
    return new URL(url).hostname;
  } catch (error) {
    return url;
  }
}

// Moves keyboard focus to a result's heading so a screen reader starts reading the new content,
// instead of leaving focus on a button that has just been replaced.
export function focusHeading(heading) {
  if (!heading) return;
  heading.tabIndex = -1;
  heading.focus();
}

// Safe in element text and in quoted attribute values. (Setting innerHTML from text only escapes
// & < >, so quotes are escaped separately; otherwise a value like `x" onmouseover="...` could
// break out of an attribute such as title="...".)
export function escapeHtml(value) {
  const div = document.createElement('div');
  div.textContent = value;
  return div.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Disables a form's submit button and swaps its icon for a spinner while a
// request is in flight, so a slow analysis can't be started twice.
export function setFormBusy(formEl, busy) {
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

export function shortDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function shortTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

// "Error: x" for a caught exception, without doubling the prefix an Error's own string form already has.
export function errorText(error) {
  return `Error: ${error && error.message ? error.message : error}`;
}

export function errorMessage(text) {
  return `<p class="error" role="alert">${icon('warning-circle')}${escapeHtml(text)}</p>`;
}

export function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

// Shows what a running job is doing in the loading block's second line. textContent, because a
// stage can contain a hostname that came from the user.
export function showStage(container, stage) {
  const hint = container.querySelector('.loading-hint');
  if (hint && stage && hint.textContent !== `${stage}…`) hint.textContent = `${stage}…`;
}

export function scoreOrNa(value) {
  return value == null ? 'n/a' : value;
}

export function formatDate(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' });
}
