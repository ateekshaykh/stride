// Runs before the page is painted. It marks the page as "scripted" so the demo can start from an empty state,
// but only in browsers that run modules, and it backs out if landing.js has not started within four seconds,
// so a failed download can never leave the demo hidden.
if ('noModule' in document.createElement('script')) {
  document.documentElement.classList.add('js');
  setTimeout(() => {
    if (document.documentElement.dataset.landing !== 'ready') document.documentElement.classList.remove('js');
  }, 4000);
}
