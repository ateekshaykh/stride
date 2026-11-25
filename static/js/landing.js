// The landing page's behaviour: a replica of the analyzer that plays through a sample run, a sticky header
// that gains a border when it scrolls, and a soft light that follows the pointer over the feature cards.
// Every part is optional: the page is complete and readable without any of it.

document.documentElement.dataset.landing = 'ready';

const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// ---- header
const header = document.querySelector('.site-header');
if (header) {
  const update = () => header.classList.toggle('is-stuck', window.scrollY > 8);
  addEventListener('scroll', update, { passive: true });
  update();
}

// ---- pointer light on the cards
if (!reducedMotion && matchMedia('(hover: hover)').matches) {
  for (const cell of document.querySelectorAll('.cell')) {
    let frame = 0;
    cell.addEventListener('pointermove', (event) => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = cell.getBoundingClientRect();
        cell.style.setProperty('--mx', `${event.clientX - box.left}px`);
        cell.style.setProperty('--my', `${event.clientY - box.top}px`);
      });
    });
  }
}

// ---- the demo
const demo = document.querySelector('.demo-window');
if (demo) {
  const url = demo.querySelector('#demo-url');
  const stage = demo.querySelector('#demo-stage');
  const meter = demo.querySelector('.meter i');
  const replay = demo.querySelector('.replay');
  const finalUrl = url.textContent.trim();
  // The same messages the real analyzer shows while it works.
  const stages = [
    'Fetching the page',
    'Downloading 38 page resources',
    'Measuring Core Web Vitals in a headless browser',
    'Running SEO and AI-readiness checks, including link health',
    'Waiting for Google PageSpeed Insights',
    'Writing recommendations',
  // the page leaves the recommendation panel out when the server has no AI key, and then so does the demo
  ].filter((message) => message !== 'Writing recommendations' || demo.querySelector('.reco'));
  let run = 0;

  const setState = (state) => { demo.dataset.demo = state; };

  function countUp(element, token) {
    const target = Number(element.dataset.count);
    const decimals = Number(element.dataset.decimals || 0);
    const start = performance.now();
    const duration = 1100;
    const tick = (now) => {
      if (token !== run) return;
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - (1 - t) ** 3;
      element.textContent = (target * eased).toFixed(decimals);
      if (t < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  async function play() {
    const token = ++run;
    const stillCurrent = () => token === run;
    setState('typing');
    url.textContent = '';
    meter.style.width = '0%';
    for (const character of finalUrl) {
      url.textContent += character;
      await sleep(46);
      if (!stillCurrent()) return;
    }
    await sleep(350);
    if (!stillCurrent()) return;
    setState('running');
    for (const [index, message] of stages.entries()) {
      stage.textContent = message;
      meter.style.width = `${((index + 1) / stages.length) * 100}%`;
      await sleep(820);
      if (!stillCurrent()) return;
    }
    setState('ready'); // results shown with the rings and bars empty...
    await sleep(60);
    if (!stillCurrent()) return;
    setState('done'); // ...then filled in, which the CSS animates
    for (const element of demo.querySelectorAll('[data-count]')) countUp(element, token);
  }

  function showFinished() {
    run += 1;
    url.textContent = finalUrl;
    setState('done');
  }

  replay?.addEventListener('click', () => (reducedMotion ? showFinished() : play()));

  if (reducedMotion || !('IntersectionObserver' in window)) {
    showFinished();
  } else {
    setState('idle');
    const watcher = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        watcher.disconnect();
        play();
      }
    }, { threshold: 0.3 });
    watcher.observe(demo);
  }
}
