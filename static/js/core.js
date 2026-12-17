// A shared report opened without logging in: the page only shows that report.
export const VIEWER = document.body.dataset.viewer === '1';

// An expired or missing login on any request sends the user to the sign-in page.
const nativeFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const response = await nativeFetch(...args);
  if (response.status === 401 && !VIEWER) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.hash)}`;
  }
  return response;
};

const tabButtons = document.querySelectorAll('.tab-btn');
const tabPanels = document.querySelectorAll('.tab-panel');

export function activateTab(name) {
  let matched = false;
  tabButtons.forEach(btn => {
    const isMatch = btn.dataset.tab === name && !btn.hidden;  // a hidden tab (a feature that is off) cannot be opened
    btn.classList.toggle('active', isMatch);
    btn.setAttribute('aria-selected', isMatch ? 'true' : 'false');
    btn.tabIndex = isMatch ? 0 : -1;  // only the selected tab is in the Tab order; arrows move between tabs
    if (isMatch) matched = true;
  });
  if (!matched) return activateTab(tabButtons[0].dataset.tab);

  tabPanels.forEach(panel => {
    panel.classList.toggle('active', panel.dataset.panel === name);
  });
}

tabButtons.forEach(btn => {
  btn.addEventListener('click', () => {
    window.location.hash = btn.dataset.tab;
  });
});

// The sections are always a vertical list: the sidebar on wide screens, the slide-in menu on narrow ones.
document.querySelector('.tabs').setAttribute('aria-orientation', 'vertical');

// Arrow keys, Home and End move between tabs (the ARIA tablist pattern), activating as they go.
document.querySelector('.tabs').addEventListener('keydown', event => {
  const tabs = [...tabButtons].filter(btn => !btn.hidden);
  const current = tabs.indexOf(document.activeElement);
  if (current === -1) return;
  const target = {
    ArrowRight: (current + 1) % tabs.length,
    ArrowLeft: (current - 1 + tabs.length) % tabs.length,
    ArrowDown: (current + 1) % tabs.length,
    ArrowUp: (current - 1 + tabs.length) % tabs.length,
    Home: 0,
    End: tabs.length - 1,
  }[event.key];
  if (target === undefined) return;
  event.preventDefault();
  tabs[target].focus();
  window.location.hash = tabs[target].dataset.tab;
});

window.addEventListener('hashchange', () => activateTab(window.location.hash.slice(1)));
activateTab(window.location.hash.slice(1));

// The menu on narrow screens: opens the sidebar panel, closes on Escape, a tap outside, or choosing a section.
const shell = document.querySelector('.sidebar');
const navToggle = document.querySelector('.nav-toggle');
function setMenu(open) {
  shell.toggleAttribute('data-open', open);
  navToggle.setAttribute('aria-expanded', String(open));
}
navToggle.addEventListener('click', () => setMenu(!shell.hasAttribute('data-open')));
document.querySelector('[data-nav-close]').addEventListener('click', () => setMenu(false));
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && shell.hasAttribute('data-open')) {
    setMenu(false);
    navToggle.focus();
  }
});
tabButtons.forEach(btn => btn.addEventListener('click', () => setMenu(false)));
