// AI visibility on the dashboard: set up a brand and its buyer questions, run a check, and read the answers behind the
// score. Everything that comes back (answers, names, page titles) is put on the page as text.
import { VIEWER } from './core.js';
import { loadingBlock } from './icons.js';
import { errorMessage, errorText, formatDate, hostOf } from './util.js';

const section = document.getElementById('visibilitySection');
const list = document.getElementById('visibilityList');
const setup = document.getElementById('visibilitySetup');
let limits = { maxBrands: 0, maxQuestions: 5, available: false };

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(text, onClick, { className = '', label = '' } = {}) {
  const node = el('button', className, text);
  node.type = 'button';
  if (label) node.setAttribute('aria-label', label);
  node.addEventListener('click', onClick);
  return node;
}

async function send(path, method, body) {
  const response = await fetch(path, {
    method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Error: ${response.status}`);
  return data;
}

// ---- the editor, for a new brand and for changing one

function field(labelText, input, id) {
  const wrap = el('div', 'vis-field');
  const label = el('label', '', labelText);
  input.id = id;
  label.htmlFor = id;
  wrap.append(label, input);
  return wrap;
}

function textInput(value = '') {
  const input = document.createElement('input');
  input.type = 'text';
  input.value = value;
  input.autocomplete = 'off';
  return input;
}

function editor(brand, onDone, note = '') {
  const form = el('form', 'vis-editor');
  const prefix = `vis-${brand.id || 'new'}`;
  if (note) form.appendChild(el('p', 'tracked-meta', note));
  const name = textInput(brand.name);
  const url = textInput(brand.url);
  const aliases = textInput((brand.aliases || []).join(', '));
  form.append(field('Brand name', name, `${prefix}-name`), field('Website', url, `${prefix}-url`),
    field('Other names it goes by (optional, separated by commas)', aliases, `${prefix}-aliases`));

  const questions = [];
  for (let i = 0; i < limits.maxQuestions; i += 1) {
    const input = textInput((brand.questions || [])[i] || '');
    questions.push(input);
    form.appendChild(field(`Question ${i + 1}${i ? ' (optional)' : ''}`, input, `${prefix}-q${i}`));
  }
  form.appendChild(el('p', 'tracked-meta',
    'Write them as a buyer who has never heard of you would. A question that names your brand is refused.'));

  const weekly = document.createElement('input');
  weekly.type = 'checkbox';
  weekly.checked = brand.enabled !== false;
  const check = el('label', 'vis-check');
  check.append(weekly, document.createTextNode(' Check every week (each question is a paid AI call)'));
  form.appendChild(check);

  const problem = el('div');
  problem.setAttribute('role', 'alert');
  const save = el('button', '', brand.id ? 'Save changes' : 'Start tracking');
  save.type = 'submit';
  const actions = el('div', 'tracked-actions');
  actions.append(save, button('Cancel', () => onDone(false), { className: 'btn-danger-ghost' }));
  form.append(problem, actions);

  form.addEventListener('submit', async event => {
    event.preventDefault();
    problem.textContent = '';
    save.disabled = true;
    const body = {
      name: name.value, url: url.value.trim(), enabled: weekly.checked,
      aliases: aliases.value.split(',').map(a => a.trim()).filter(Boolean),
      questions: questions.map(q => q.value.trim()).filter(Boolean)
    };
    try {
      await send(brand.id ? `/visibility/${brand.id}` : '/visibility', brand.id ? 'PUT' : 'POST', body);
      onDone(true);
    } catch (error) {
      problem.innerHTML = errorMessage(error.message);
      save.disabled = false;
    }
  });
  return form;
}

function renderSetup(brandCount) {
  setup.textContent = '';
  if (brandCount >= limits.maxBrands) return;
  const form = el('form', 'vis-setup');
  const url = textInput();
  url.placeholder = 'https://yourbrand.example.com';
  url.inputMode = 'url';
  url.id = 'visibility-new-url';
  const label = el('label', 'sr-only', 'Your brand’s website');
  label.htmlFor = url.id;
  const suggest = el('button', '', 'Suggest questions');
  suggest.type = 'submit';
  suggest.disabled = !limits.available;
  const problem = el('div');
  problem.setAttribute('role', 'alert');
  const own = button('Write my own', () => open({ url: url.value.trim() }), { className: 'btn-danger-ghost' });
  form.append(label, url, suggest, own, problem);
  setup.appendChild(form);

  function open(brand, note) {
    setup.textContent = '';
    setup.appendChild(editor(brand, saved => (saved ? load() : renderSetup(brandCount)), note));
    setup.querySelector('input').focus();
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    problem.textContent = '';
    suggest.disabled = true;
    suggest.textContent = 'Reading your page...';
    try {
      const draft = await send('/visibility/draft', 'POST', { url: url.value.trim() });
      open(draft, 'Suggested from your page. Check each question and change anything before you start.');
    } catch (error) {
      problem.innerHTML = errorMessage(error.message);
      suggest.disabled = false;
      suggest.textContent = 'Suggest questions';
    }
  });
}

// ---- a tracked brand

function counted(title, items, text) {
  if (!items.length) return null;
  const wrap = el('div');
  wrap.appendChild(el('h4', 'vis-heading', title));
  const ul = el('ul', 'vis-list');
  items.forEach(item => ul.appendChild(el('li', '', text(item))));
  wrap.appendChild(ul);
  return wrap;
}

// ---- whether the brand's own site answers the question (checked by TypeSafe's Jev on one likely page)

function pathOf(url) {
  try {
    const { pathname } = new URL(url);
    return pathname === '/' ? 'your home page' : pathname;
  } catch {
    return url;
  }
}

const PAGE_LINE = {
  yes: page => `Your site: answered on ${pathOf(page.url)}`,
  no: page => `Your site: not answered on ${pathOf(page.url)}, the page we checked`,
  unclear: page => `Your site: unclear whether ${pathOf(page.url)} answers this`,
  unreadable: page => `Your site: ${pathOf(page.url)} has too little text in its HTML to judge`
};

const PAGE_ADVICE = {
  no: 'If you offer this, answer the question outright on that page, or give it a page of its own.',
  unclear: 'The page touches on this. A sentence that answers it outright would settle it.',
  unreadable: 'The page was read as your server sends it. Text added later by JavaScript is not seen.'
};

const POINTS = { prices: 'prices', compares: 'a side-by-side comparison' };

const CITED_LINE = {
  yes: 'answers this',
  no: 'does not answer this itself',
  unclear: 'may or may not answer this'
};

// What the pages the AI cited do with a question the brand's own page leaves open. Their words are never shown.
function citedPages(page) {
  const ul = el('ul', 'vis-list');
  page.cited.filter(other => CITED_LINE[other.verdict] && /^https?:\/\//i.test(other.url)).forEach(other => {
    const li = el('li');
    const link = el('a', '', hostOf(other.url));
    link.href = other.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    li.append(link, document.createTextNode(` ${CITED_LINE[other.verdict]}.`));
    const gives = (other.gives || []).filter(point => POINTS[point]);
    if (gives.length) {
      const missing = gives.filter(point => (page.lacks || []).includes(point));
      const yours = missing.length
        ? ` Your page does not give ${missing.map(point => POINTS[point]).join(' or ')}.`
        : '';
      li.appendChild(document.createTextNode(` It gives ${gives.map(point => POINTS[point]).join(' and ')}.${yours}`));
    }
    ul.appendChild(li);
  });
  return ul;
}

function ownPage(page) {
  const box = el('div');
  box.appendChild(el('h4', 'vis-heading', 'Your own site'));
  if (/^https?:\/\//i.test(page.url)) {
    const link = el('a', '', page.url);
    link.href = page.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    const checked = el('p', 'tracked-meta', 'Page checked: ');
    checked.appendChild(link);
    box.appendChild(checked);
  }
  if (PAGE_ADVICE[page.verdict]) box.appendChild(el('p', 'tracked-meta', PAGE_ADVICE[page.verdict]));
  if (page.cited?.length) {
    box.append(el('p', 'tracked-meta', 'What the pages the AI cited do with this question, as judged by the same model:'),
      citedPages(page));
  }
  return box;
}

// ---- how an answer that names the brand treats it (judged by the same model)

const ROLES = {
  recommended: { label: 'Recommended', one: 'recommends you', many: 'recommend you' },
  mentioned: { label: 'Only mentioned', one: 'only mentions you', many: 'only mention you' },
  criticised: { label: 'Advised against', one: 'advises against you', many: 'advise against you' },
  different: { label: 'May be another company', one: 'may be about another company with your name',
    many: 'may be about another company with your name' },
  unclear: { label: 'Unclear', one: 'is unclear', many: 'are unclear' }
};

// "In the 3 answers that name you: 2 recommend you, 1 advises against you.", or "The answer that names you recommends
// you." Null when none was judged.
function namedAs(answers) {
  const judged = answers.filter(answer => ROLES[answer.role]);
  if (!judged.length) return null;
  if (judged.length === 1) return `The answer that names you ${ROLES[judged[0].role].one}.`;
  const parts = Object.entries(ROLES)
    .map(([role, words]) => [judged.filter(answer => answer.role === role).length, words])
    .filter(([count]) => count)
    .map(([count, words]) => `${count} ${count === 1 ? words.one : words.many}`);
  return `In the ${judged.length} answers that name you: ${parts.join(', ')}.`;
}

function receipt(answer) {
  const details = el('details', 'vis-answer');
  const verdict = answer.error ? 'No answer' : answer.mentioned ? 'Named' : 'Not named';
  const summary = el('summary');
  summary.appendChild(el('span', `vis-verdict${answer.mentioned ? ' vis-verdict-yes' : ''}`, verdict));
  if (ROLES[answer.role]) {
    summary.append(document.createTextNode(' '), el('span', `vis-verdict vis-role-${answer.role}`, ROLES[answer.role].label));
  }
  summary.appendChild(document.createTextNode(` ${answer.question}`));
  const page = answer.page && PAGE_LINE[answer.page.verdict] ? answer.page : null;
  if (page) {
    const elsewhere = page.cited?.some(other => other.verdict === 'yes') ? '. A page it cited does answer it' : '';
    summary.appendChild(el('span', 'vis-page', PAGE_LINE[page.verdict](page) + elsewhere));
  }
  details.appendChild(summary);
  if (page) details.appendChild(ownPage(page));
  if (answer.error) {
    details.appendChild(el('p', 'tracked-meta', answer.error));
    return details;
  }
  details.appendChild(el('p', 'vis-text', answer.answer));
  if (answer.sources.length) {
    const ul = el('ul', 'vis-list');
    answer.sources.forEach(source => {
      const li = el('li');
      if (/^https?:\/\//i.test(source.url)) {
        const link = el('a', '', source.title || hostOf(source.url));
        link.href = source.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        li.appendChild(link);
      } else {
        li.textContent = source.title || source.url;
      }
      ul.appendChild(li);
    });
    details.append(el('h4', 'vis-heading', 'Pages it cited'), ul);
  }
  details.appendChild(el('p', 'tracked-meta', `Model: ${answer.model}`));
  return details;
}

function results(brand) {
  const wrap = el('div');
  const latest = brand.latest;
  if (!latest) {
    wrap.appendChild(el('p', 'empty-state', brand.enabled
      ? 'Not checked yet. The first check runs within the hour, or use Run now.'
      : 'Not checked yet. Use Run now.'));
    return wrap;
  }
  if (latest.answered === 0) {
    wrap.appendChild(el('p', 'tracked-alert', 'The last check got no answers, so there is no score.'));
  } else {
    const partial = latest.answered < latest.asked ? ` (${latest.asked - latest.answered} of ${latest.asked} questions got no answer)` : '';
    wrap.appendChild(el('p', 'vis-score', `Named in ${latest.mentioned} of ${latest.answered} answers${partial}`));
    wrap.appendChild(el('p', 'tracked-meta', `Your website was cited in ${latest.cited} of them.`));
  }
  const roles = namedAs(latest.answers);
  if (roles) {
    wrap.appendChild(el('p', 'vis-pages', roles));
    wrap.appendChild(el('p', 'tracked-meta',
      'How you are named is judged by an AI model (TypeSafe\u2019s Jev), so it can be wrong. The count above includes every '
      + 'answer with your name in it.'));
  }
  if (latest.pagesJudged) {
    wrap.appendChild(el('p', 'vis-pages', `Your pages answer ${latest.pagesAnswering} of ${latest.pagesJudged} questions checked.`));
    wrap.appendChild(el('p', 'tracked-meta',
      'Judged by an AI model (TypeSafe\u2019s Jev) on one likely page per question, so it can be wrong.'));
  }
  const past = brand.history.filter(run => run.answered > 0);
  if (past.length > 1) {
    wrap.appendChild(el('p', 'tracked-meta', `History: ${past.map(r => `${r.mentioned}/${r.answered}`).join('  →  ')}`));
  }
  const named = r => `${r.name} (${r.count})`;
  [counted('Recommended in these answers', latest.recommended, named),
    counted('Advised against in these answers', latest.criticised, named),
    counted('Also named in these answers', latest.alsoNamed, named)]
    .filter(Boolean).forEach(node => wrap.appendChild(node));
  if (latest.recommended.length || latest.criticised.length) {
    wrap.appendChild(el('p', 'tracked-meta',
      'Who is recommended or advised against is judged by an AI model (TypeSafe\u2019s Jev), so it can be wrong.'));
  }
  const cited = counted('Cited when you were not named', latest.citedInstead, s => `${s.domain} (${s.count})`);
  if (cited) wrap.appendChild(cited);
  if (latest.answered && !latest.namesChecked) {
    wrap.appendChild(el('p', 'tracked-meta', 'Who else was named could not be worked out this time.'));
  }
  wrap.appendChild(el('h4', 'vis-heading', 'Questions and answers'));
  latest.answers.forEach(answer => wrap.appendChild(receipt(answer)));
  return wrap;
}

function card(brand) {
  const box = el('div', 'tracked-row vis-card');
  const head = el('div', 'tracked-head');
  head.append(el('span', 'tracked-url', brand.name), el('span', 'tracked-freq', brand.enabled ? 'weekly' : 'manual'));
  box.appendChild(head);
  box.appendChild(el('p', 'tracked-meta', `${brand.domain} · Last checked: ${formatDate(brand.latest && brand.latest.createdAt) || 'never'}`));
  if (brand.failed && !brand.running) box.appendChild(el('p', 'tracked-alert', 'The last check did not finish properly.'));
  box.appendChild(results(brand));

  const status = el('p', 'tracked-status', brand.running ? 'Checking now. This usually takes a minute or two.' : '');
  status.setAttribute('role', 'status');
  const runNow = button(brand.running ? 'Running...' : 'Run now', async () => {
    runNow.disabled = true;
    status.className = 'tracked-status';
    try {
      await send(`/visibility/${brand.id}/run`, 'POST');
      load();
    } catch (error) {
      status.className = 'tracked-status tracked-status-error';
      status.textContent = error.message;
      runNow.disabled = false;
    }
  }, { label: `Run now: ${brand.name}` });
  runNow.disabled = brand.running || !limits.available;
  const actions = el('div', 'tracked-actions');
  actions.append(runNow,
    button('Edit', () => {
      box.textContent = '';
      box.appendChild(editor(brand, () => load()));
    }, { label: `Edit ${brand.name}` }),
    button('Delete', async () => {
      await send(`/visibility/${brand.id}`, 'DELETE').catch(() => {});
      load();
    }, { className: 'btn-danger-ghost', label: `Delete ${brand.name} and its answers` }));
  box.append(actions, status);
  return box;
}

// While a check is running, ask again until it is done (for up to about ten minutes).
let timer = null;
function watch(brands, attempt) {
  clearTimeout(timer);
  if (brands.some(b => b.running) && attempt < 120) timer = setTimeout(() => load(attempt + 1), 5000);
}

async function load(attempt = 0) {
  if (!list.childElementCount) list.innerHTML = loadingBlock('Loading AI visibility...');
  try {
    const data = await send('/visibility', 'GET');
    section.hidden = !data.enabled;
    document.getElementById('tab-visibility').hidden = !data.enabled;  // the feature is off: no tab for it
    if (!data.enabled) return;
    limits = data;
    list.textContent = '';
    if (!data.available) {
      list.appendChild(el('p', 'tracked-alert', 'Checks need an OpenAI API key on this server (OPENAI_API_KEY).'));
    }
    data.brands.forEach(brand => list.appendChild(card(brand)));
    if (!data.brands.length) list.appendChild(el('p', 'empty-state', 'No brand tracked yet.'));
    renderSetup(data.brands.length);
    watch(data.brands, attempt);
  } catch (error) {
    list.innerHTML = errorMessage(errorText(error));
  }
}

if (!VIEWER && section) load();
