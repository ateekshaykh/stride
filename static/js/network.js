// What a real browser downloaded for a page: its weight by type, and a waterfall of the requests.
import { escapeHtml, formatBytes, hostOf } from './util.js';

const TYPES = {
  image: 'Images', script: 'Scripts', stylesheet: 'Stylesheets', font: 'Fonts', document: 'HTML', data: 'Data calls',
  media: 'Video and audio', other: 'Other',
};
const FIRST_ROWS = 25;

const typeName = type => TYPES[type] || TYPES.other;
const duration = ms => (ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms} ms`);

// The file's name, or the host for an address that ends in a slash. The full address is in the title.
function shortName(url) {
  const path = url.split(/[?#]/)[0].replace(/\/+$/, '');
  const name = path.slice(path.lastIndexOf('/') + 1);
  return name && path.indexOf('//') + 1 !== path.lastIndexOf('/') ? name : hostOf(url);
}

function weightByType(network) {
  const total = network.totalBytes || 1;
  const heaviest = Math.max(...network.byType.map(t => t.bytes), 1);
  const rows = network.byType.map(t => `<tr>
      <th scope="row">${escapeHtml(typeName(t.type))}</th>
      <td>${t.count}</td><td>${formatBytes(t.bytes)}</td>
      <td class="weight-share" aria-hidden="true"><span style="width:${((t.bytes / heaviest) * 100).toFixed(1)}%"></span></td>
      <td>${Math.round((t.bytes / total) * 100)}%</td></tr>`).join('');
  return `<h3 class="stat-group-title stat-group-title-spaced">Page weight by type</h3>
    <p class="network-note">As loaded by a real browser, which also runs the page's scripts: ${network.totalRequests} requests,
      ${formatBytes(network.totalBytes)} transferred${network.failedRequests ? `, ${network.failedRequests} failed or blocked` : ''}.</p>
    <div class="table-scroll"><table class="site-table weight-table">
      <thead><tr><th scope="col">Type</th><th scope="col">Requests</th><th scope="col">Size</th><th scope="col" class="weight-share"><span class="sr-only">Compared with the heaviest type</span></th><th scope="col">Share</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

function waterfallRow(request, end) {
  const left = (request.start / end) * 100;
  const width = Math.max((request.duration / end) * 100, 0.4);
  const isFailed = request.status >= 400;
  const failed = request.status >= 400 ? ` <span class="request-error">HTTP ${request.status}</span>`
    : request.status >= 300 && request.status !== 304 ? ' <span class="network-note">redirect</span>' : '';
  return `<tr${isFailed ? ' class="request-failed"' : ''}>
    <th scope="row" title="${escapeHtml(request.url)}"><span class="request-name">${escapeHtml(shortName(request.url))}</span>${failed}</th>
    <td data-label="Type">${escapeHtml(typeName(request.type))}</td>
    <td class="request-timeline" aria-hidden="true"><span style="margin-left:${Math.min(left, 99.6).toFixed(2)}%;width:${Math.min(width, 100 - left).toFixed(2)}%;"></span></td>
    <td data-label="Starts">${duration(request.start)}</td><td data-label="Takes">${duration(request.duration)}</td><td data-label="Size">${formatBytes(request.bytes)}</td></tr>`;
}

// Returns the section's element, or null when the run did not record its requests.
export function renderNetwork(network) {
  if (!network || !network.requests || !network.requests.length) return null;
  const section = document.createElement('div');
  section.className = 'network';
  const end = Math.max(...network.requests.map(r => r.start + r.duration), 1);
  const listed = network.requests.length;
  const rows = shown => network.requests.slice(0, shown).map(r => waterfallRow(r, end)).join('');

  section.innerHTML = `${weightByType(network)}
    <h3 class="stat-group-title stat-group-title-spaced">Request waterfall</h3>
    <p class="network-note">In the order they started, over ${duration(end)}.${network.totalRequests > listed ? ` The first ${listed} of ${network.totalRequests} are listed.` : ''}</p>
    <div class="table-scroll" role="region" aria-label="Request waterfall" tabindex="0"><table class="site-table waterfall">
      <thead><tr><th scope="col">Request</th><th scope="col">Type</th><th scope="col" class="request-timeline">Timeline</th><th scope="col">Starts</th><th scope="col">Takes</th><th scope="col">Size</th></tr></thead>
      <tbody>${rows(FIRST_ROWS)}</tbody></table></div>`;

  if (listed > FIRST_ROWS) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'toolbar-btn network-more';
    button.textContent = `Show all ${listed} requests`;
    button.addEventListener('click', () => {
      section.querySelector('.waterfall tbody').innerHTML = rows(listed);
      button.remove();
    });
    section.appendChild(button);
  }
  return section;
}
