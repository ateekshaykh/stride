// Applies the saved theme before the page paints (this script is loaded in the head, not as a module, so there
// is no flash of the wrong colours) and wires every dark-mode switch on the page. Ink on white is the default;
// Midnight slate is the optional dark theme and is remembered in this browser.
(function () {
  const KEY = 'wpa.theme';
  const root = document.documentElement;
  try {
    if (localStorage.getItem(KEY) === 'dark') root.setAttribute('data-theme', 'dark');
  } catch (error) {
    // Storage is blocked: the page stays on the default theme for this visit.
  }

  function sync() {
    const dark = root.getAttribute('data-theme') === 'dark';
    document.querySelectorAll('[data-theme-toggle]').forEach(function (button) {
      button.setAttribute('aria-checked', dark ? 'true' : 'false');
    });
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', dark ? '#0d1420' : '#ffffff');
  }

  document.addEventListener('click', function (event) {
    const button = event.target.closest && event.target.closest('[data-theme-toggle]');
    if (!button) return;
    const dark = root.getAttribute('data-theme') !== 'dark';
    if (dark) root.setAttribute('data-theme', 'dark'); else root.removeAttribute('data-theme');
    try {
      localStorage.setItem(KEY, dark ? 'dark' : 'light');
    } catch (error) {
      // Not remembered, but it still switches for this visit.
    }
    sync();
  });

  document.addEventListener('DOMContentLoaded', sync);
})();
