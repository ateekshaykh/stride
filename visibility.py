"""AI-visibility tracking: does an AI assistant name your brand when a buyer asks about what you offer?

The rules that make the number mean something:
- Questions are blind. One that mentions the brand (its name, an alias or its domain) is refused, because naming it in
  the question guarantees it shows up in the answer.
- Receipts are kept. Every answer is stored with the exact question, the model's full answer and the pages it cited.
- Gaps are shown, not hidden. A question that could not be answered is listed with the reason, the score is counted only
  over the answered ones and always shown as "named in N of M answers", and a run with no answers has no score at all.
- What counts as "named" is plain text matching on the brand's name, aliases and domain in the answer's words (its
  citation links are left out; being cited is counted separately), not the model's opinion.

Each weekly run costs one searched answer per question plus one call that picks out who else was named, all against
the shared OpenAI spending cap. With a TYPESAFE_API_KEY, each run also checks whether the brand's own site answers
each question (page_answers.py) and, where it does not, whether the pages the
answer cited do, how each answer that names the brand treats it, and which of the other names each
answer recommends or advises against (brand_role.py).
"""
import json
import re
from collections import Counter
from datetime import timedelta
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from flask import Blueprint, jsonify, request
from sqlalchemy import or_

import agent
import brand_role
import config
import jev
import limits
import page_answers
import url_safety
import visibility_ai
from accounts import _current_user_id
from core import app, db
from jobs import executor
from models import VisibilityAnswer, VisibilityBrand, VisibilityQuestion, VisibilityRun, _utcnow

visibility = Blueprint('visibility', __name__)

PERIOD = timedelta(weeks=1)
STALE_RUN = timedelta(minutes=20)  # a run older than this that still says "running" died with its process
HISTORY = 12
TOP = 8
MIN_QUESTION, MAX_QUESTION = 10, 300
CAP_REACHED = 'The shared OpenAI spending cap (OPENAI_CALLS_PER_DAY/_MONTH) is used up for now.'


# ---- matching

def domain_of(url):
    host = (urlsplit(url).hostname or '').lower()
    return host.removeprefix('www.')


def _terms(brand_name, aliases, domain):
    return [t for t in dict.fromkeys([brand_name, *aliases, domain]) if t and len(t) >= 2]


def mentions(text, terms):
    """Whether any term appears in `text` as a whole word, ignoring case ("Acme" is not found in "Acmeville")."""
    return any(re.search(rf'(?<!\w){re.escape(term)}(?!\w)', text, re.IGNORECASE) for term in terms)


MARKDOWN_LINK = r'\[([^\]]*)\]\(https?://[^\s)]+\)'


def prose(answer):
    """The words of an answer without its links. A searched answer carries its citations inline, as
    "([site.com](https://site.com/page))"; counting those would call a brand "named" when its page was only cited (that
    is measured separately), or when its name merely sits inside some other site's address."""
    text = re.sub(rf'\(\s*{MARKDOWN_LINK}\s*\)', ' ', answer)   # a citation in brackets goes entirely
    text = re.sub(MARKDOWN_LINK, r'\1', text)                  # an ordinary link keeps the words it is on
    return re.sub(r'https?://\S+', ' ', text)                   # and a bare address goes


def cites(sources, domain):
    if not domain:
        return False
    hosts = (domain_of(s.get('url', '')) for s in sources)
    return any(host == domain or host.endswith('.' + domain) for host in hosts)


def _aliases(brand):
    return [a for a in (brand.aliases or '').split('\n') if a]


def terms_of(brand):
    return _terms(brand.name, _aliases(brand), brand.domain)


def _loads(text):
    try:
        value = json.loads(text or '[]')
    except ValueError:
        return []
    return value if isinstance(value, list) else []


# ---- a run

def _claim(brand_id, now, due_only):
    """Marks a brand as running, only if it is not running already (and, for the schedule, still due): one statement,
    so exactly one process wins."""
    free = or_(VisibilityBrand.last_status.is_(None), VisibilityBrand.last_status != 'running',
               VisibilityBrand.last_run_at <= now - STALE_RUN)
    query = VisibilityBrand.query.filter(VisibilityBrand.id == brand_id, free)
    if due_only:
        query = query.filter(or_(VisibilityBrand.last_run_at.is_(None), VisibilityBrand.last_run_at <= now - PERIOD))
    claimed = query.update({'last_run_at': now, 'last_status': 'running'}, synchronize_session=False)
    db.session.commit()
    return claimed == 1


def _answer_one(question):
    """(result, None) or (None, why it could not be answered)."""
    try:
        return visibility_ai.ask(question), None
    except visibility_ai.NotConfigured:
        return None, 'No OpenAI API key is set on this server.'
    except visibility_ai.OverBudget:
        return None, CAP_REACHED
    except Exception:
        app.logger.warning('An AI visibility question could not be answered', exc_info=True)
        return None, 'The AI service did not answer this question.'


def _others(answered, terms):
    """Who each answer names as an option besides the brand. Only names that really appear in that answer are kept."""
    if not answered:
        return []
    try:
        found = visibility_ai.names_recommended([result['answer'] for _, result in answered])
    except Exception:
        app.logger.warning('Could not pick out the other names from the answers', exc_info=True)
        return None
    kept = []
    for (_, result), names in zip(answered, found, strict=True):
        kept.append([n for n in dict.fromkeys(names)
                     if len(n) <= 80 and mentions(prose(result['answer']), [n]) and not mentions(n, terms)])
    return kept


def _other_roles(answered, others):
    """{question: how its answer treats each of the other names in it}. Never fails the run."""
    if not others or not jev.is_configured():
        return {}
    judged = {}
    try:
        for (question, result), names in zip(answered, others, strict=True):
            roles = brand_role.judge_names(result['answer'], names)
            if roles:
                judged[question] = roles
    except Exception:
        app.logger.warning('Could not judge how the answers treat the other names', exc_info=True)
    return judged


def _own_pages(site, questions):
    """What the brand's own site says to each question; {} when that could not be worked out. Never fails the run."""
    try:
        return page_answers.check_site(site, questions)
    except Exception:
        app.logger.warning('Could not check the brand\u2019s own pages', exc_info=True)
        return {}


def _cited_pages(domain, pages, answered):
    """Where the brand's own page does not answer a question, adds what the pages the answer cited say to it. Never fails
    the run."""
    cited = {question: [source['url'] for source in result['sources']] for question, result in answered
             if pages.get(question, {}).get('verdict') == page_answers.NOT_ANSWERED}
    if not cited:
        return
    try:
        # the brand's site may have moved: where its pages were found is its own too
        domains = {domain, *(domain_of(pages[question]['url']) for question in cited)}
        for question, found in page_answers.check_cited(domains, cited).items():
            pages[question]['cited'] = found
    except Exception:
        app.logger.warning('Could not check the pages the answers cited', exc_info=True)


def _about(site):
    """What the brand's home page says it does, or '' when it could not be read."""
    try:
        _name, facts = _site_facts(site)
    except requests.RequestException:
        return ''
    return facts['description'] or facts['title'] or facts['text']


def _roles(name, site, domain, aliases, terms, answered):
    """{question: how its answer treats the brand}, for the answers that name it. Never fails the run."""
    named = [(question, result['answer']) for question, result in answered if mentions(prose(result['answer']), terms)]
    if not named or not jev.is_configured():
        return {}
    roles = {}
    try:
        about = _about(site)
        for question, answer in named:
            role = brand_role.judge(name, domain, about, aliases, answer)
            if role:
                roles[question] = role
    except Exception:
        app.logger.warning('Could not judge how the answers treat the brand', exc_info=True)
    return roles


def _execute(brand_id):
    """Asks every question of a claimed brand and stores the run. The brand may be deleted while this is running."""
    brand = db.session.get(VisibilityBrand, brand_id)
    if brand is None:
        return None
    user_id, site, domain, terms = brand.user_id, brand.url, brand.domain, terms_of(brand)
    name, aliases = brand.name, _aliases(brand)
    questions = [q.text for q in VisibilityQuestion.query.filter_by(brand_id=brand_id).order_by(VisibilityQuestion.id)]
    db.session.commit()  # hold no database transaction while waiting on the network

    outcomes = [(question, *_answer_one(question)) for question in questions]
    answered = [(question, result) for question, result, _ in outcomes if result]
    others = _others(answered, terms)
    other_roles = _other_roles(answered, others)
    pages = _own_pages(site, questions)
    _cited_pages(domain, pages, answered)
    roles = _roles(name, site, domain, aliases, terms, answered)

    brand = db.session.get(VisibilityBrand, brand_id)
    if brand is None:
        return None  # deleted (or its account was) while we asked: keep nothing
    run = VisibilityRun(brand_id=brand_id, user_id=user_id, asked=len(questions), answered=len(answered),
                        mentioned=0, cited=0, names_ok=others is not None)
    db.session.add(run)
    db.session.flush()
    position = 0
    for question, result, error in outcomes:
        row = VisibilityAnswer(run_id=run.id, brand_id=brand_id, user_id=user_id, question=question,
                               model=config.VISIBILITY_MODEL, error=error, mentioned=False, cited=False,
                               sources_json='[]', others_json='[]',
                               others_roles_json=json.dumps(other_roles[question]) if question in other_roles else None,
                               page_json=json.dumps(pages[question]) if question in pages else None,
                               role_json=json.dumps(roles[question]) if question in roles else None)
        if result:
            row.answer = result['answer']
            row.sources_json = json.dumps(result['sources'])
            row.mentioned = mentions(prose(result['answer']), terms)
            row.cited = cites(result['sources'], domain)
            row.others_json = json.dumps(others[position] if others else [])
            position += 1
            run.mentioned += row.mentioned
            run.cited += row.cited
        db.session.add(row)
    brand.last_status = 'ok' if answered else 'failed'
    db.session.commit()
    return run.id


def run_brand(brand_id):
    """Background work for one claimed brand. A crash frees the brand and is logged, never raised."""
    with app.app_context():
        try:
            return _execute(brand_id)
        except Exception:
            db.session.rollback()
            app.logger.exception('The AI visibility run for brand %s failed', brand_id)
            brand = db.session.get(VisibilityBrand, brand_id)
            if brand is not None:
                brand.last_status = 'failed'
                db.session.commit()
            return None


def run_due_visibility(now=None):
    """The scheduled job: each enabled brand with questions, about once a week."""
    with app.app_context():
        if not agent.is_configured():
            return
        now = now or _utcnow()
        ids = [b.id for b in VisibilityBrand.query.filter(VisibilityBrand.enabled.is_(True)).order_by(VisibilityBrand.id)]
        for brand_id in ids:
            if VisibilityQuestion.query.filter_by(brand_id=brand_id).first() is None:
                continue
            if _claim(brand_id, now, due_only=True):
                run_brand(brand_id)


# ---- what the page shows

def _run_summary(run):
    return {'id': run.id, 'createdAt': run.created_at.isoformat() if run.created_at else None, 'asked': run.asked,
            'answered': run.answered, 'mentioned': run.mentioned, 'cited': run.cited}


def _stored(text, *needed):
    """A result Jev gave, as stored, or None when there is none or it lacks a part it needs."""
    try:
        value = json.loads(text or 'null')
    except ValueError:
        return None
    return value if isinstance(value, dict) and all(value.get(key) for key in needed) else None


def _top(counts):
    return [{'name': n, 'count': c} for n, c in counts.most_common(TOP)]


def _run_detail(run, domain):
    rows = VisibilityAnswer.query.filter_by(run_id=run.id).order_by(VisibilityAnswer.id).all()
    recommended, criticised, also_named, gap_sources = Counter(), Counter(), Counter(), Counter()
    answers = []
    for row in rows:
        sources = _loads(row.sources_json)
        names = _loads(row.others_json)
        answers.append({'question': row.question, 'answer': row.answer, 'error': row.error, 'model': row.model,
                        'mentioned': row.mentioned, 'cited': row.cited, 'sources': sources, 'others': names,
                        'page': _stored(row.page_json, 'url', 'verdict'),
                        'role': (_stored(row.role_json, 'role') or {}).get('role')})
        roles = (_stored(row.others_roles_json, 'roles') or {}).get('roles', {})
        for name in names:
            # A name counts as recommended only when it was judged so: unsure, unjudged and older runs do not.
            role = roles.get(name)
            counts = (recommended if role == brand_role.RECOMMENDED
                      else criticised if role == brand_role.CRITICISED else also_named)
            counts[name] += 1
        if row.answer and not row.mentioned:  # the questions you lost: where did the assistant look instead?
            gap_sources.update({h for h in (domain_of(s.get('url', '')) for s in sources) if h and h != domain})
    judged = [a['page']['verdict'] for a in answers if a['page'] and a['page']['verdict'] != page_answers.UNREADABLE]
    return {**_run_summary(run), 'namesChecked': run.names_ok, 'answers': answers,
            'pagesJudged': len(judged), 'pagesAnswering': judged.count(page_answers.ANSWERED),
            'recommended': _top(recommended), 'criticised': _top(criticised), 'alsoNamed': _top(also_named),
            'citedInstead': [{'domain': d, 'count': c} for d, c in gap_sources.most_common(TOP)]}


def _view(brand, now):
    runs = VisibilityRun.query.filter_by(brand_id=brand.id).order_by(VisibilityRun.id.desc()).limit(HISTORY).all()
    running = brand.last_status == 'running' and brand.last_run_at and now - brand.last_run_at < STALE_RUN
    return {
        'id': brand.id, 'name': brand.name, 'url': brand.url, 'domain': brand.domain, 'aliases': _aliases(brand),
        'enabled': brand.enabled, 'running': bool(running),
        'failed': brand.last_status == 'failed' or (brand.last_status == 'running' and not running),
        'lastRunAt': brand.last_run_at.isoformat() if brand.last_run_at else None,
        'questions': [q.text for q in VisibilityQuestion.query.filter_by(brand_id=brand.id).order_by(VisibilityQuestion.id)],
        'latest': _run_detail(runs[0], brand.domain) if runs else None,
        'history': [_run_summary(r) for r in reversed(runs)],
    }


# ---- reading the form

def _clean_input(data):
    """(fields, None) or (None, message)."""
    name = ' '.join(str(data.get('name') or '').split())
    url = str(data.get('url') or '').strip()
    raw_aliases, raw_questions = data.get('aliases') or [], data.get('questions') or []
    if not isinstance(raw_aliases, list) or not isinstance(raw_questions, list):
        return None, 'Aliases and questions must be lists.'
    if not 2 <= len(name) <= 100:
        return None, 'Give the brand a name of 2 to 100 characters.'
    if not url.startswith(('http://', 'https://')) or len(url) > 500:
        return None, 'Please provide the brand’s website, starting with http:// or https://'
    problem = url_safety.validate_public_url(url)
    if problem:
        return None, problem
    aliases = list(dict.fromkeys(' '.join(str(a).split()) for a in raw_aliases if str(a).strip()))
    if len(aliases) > 10 or any(not 2 <= len(a) <= 100 for a in aliases):
        return None, 'Use up to 10 other names, each 2 to 100 characters.'
    questions = list(dict.fromkeys(' '.join(str(q).split()) for q in raw_questions if str(q).strip()))
    if not 1 <= len(questions) <= config.VISIBILITY_QUESTIONS:
        return None, f'Give between 1 and {config.VISIBILITY_QUESTIONS} questions.'
    domain = domain_of(url)
    terms = _terms(name, aliases, domain)
    for question in questions:
        if not MIN_QUESTION <= len(question) <= MAX_QUESTION:
            return None, f'Each question needs {MIN_QUESTION} to {MAX_QUESTION} characters.'
        if mentions(question, terms):
            return None, (f'The question “{question}” mentions your brand. Ask it the way someone who has never heard '
                          'of you would, or the answer is bound to include you.')
    return {'name': name, 'url': url, 'domain': domain, 'aliases': '\n'.join(aliases), 'questions': questions,
            'enabled': data.get('enabled', True) is not False}, None


def _error(message, status=400):
    return jsonify({'error': message}), status


def _disabled():
    if config.VISIBILITY_MAX_BRANDS <= 0:
        return _error('AI visibility tracking is turned off on this server.', 404)
    return None


def _owned(brand_id):
    brand = db.session.get(VisibilityBrand, brand_id)
    return brand if brand and brand.user_id == _current_user_id() else None


def _save_questions(brand, questions):
    VisibilityQuestion.query.filter_by(brand_id=brand.id).delete(synchronize_session=False)
    db.session.add_all([VisibilityQuestion(brand_id=brand.id, user_id=brand.user_id, text=q) for q in questions])


def delete_brand_rows(brand_id):
    for model in (VisibilityAnswer, VisibilityRun, VisibilityQuestion):
        model.query.filter(model.brand_id == brand_id).delete(synchronize_session=False)
    VisibilityBrand.query.filter(VisibilityBrand.id == brand_id).delete(synchronize_session=False)


# ---- the routes

@visibility.route('/visibility', methods=['GET'])
def list_brands():
    now = _utcnow()
    mine = VisibilityBrand.query.filter_by(user_id=_current_user_id()).order_by(VisibilityBrand.id).all()
    return jsonify({'enabled': config.VISIBILITY_MAX_BRANDS > 0, 'available': agent.is_configured(),
                    'maxBrands': config.VISIBILITY_MAX_BRANDS, 'maxQuestions': config.VISIBILITY_QUESTIONS,
                    'brands': [_view(b, now) for b in mine]})


def _site_facts(url):
    """What the page says about itself, for drafting questions."""
    response = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0 (compatible; Stride/1.0)'})
    response.raise_for_status()
    soup = BeautifulSoup(response.content[:600_000], 'html.parser')
    meta = soup.find('meta', attrs={'name': 'description'})
    site = soup.find('meta', attrs={'property': 'og:site_name'})
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    headings = [h.get_text(' ', strip=True) for h in soup.find_all(['h1', 'h2'])][:10]
    paragraphs = [p.get_text(' ', strip=True) for p in soup.find_all('p')]
    text = ' '.join(p for p in paragraphs if len(p.split()) >= 8)[:1200]
    name = (site.get('content') or '').strip() if site else ''
    if not name:
        name = domain_of(url).split('.')[0].replace('-', ' ').title()
    return name[:100], {'title': title[:200], 'description': ((meta.get('content') or '') if meta else '')[:400],
                        'headings': [h[:150] for h in headings], 'text': text}


@visibility.route('/visibility/draft', methods=['POST'])
def draft():
    off = _disabled()
    if off:
        return off
    url = str((request.get_json(silent=True) or {}).get('url') or '').strip()
    if not url.startswith(('http://', 'https://')):
        return _error('Please provide a valid URL starting with http:// or https://')
    problem = url_safety.validate_public_url(url)
    if problem:
        return _error(problem)
    if not agent.is_configured():
        return _error('Suggestions need an OpenAI API key on this server. You can still type your own questions.', 503)
    limited = limits._rate_limited('visibility-draft', 10, 1, 'question suggestions')
    if limited:
        return limited
    try:
        name, facts = _site_facts(url)
    except requests.RequestException:
        return _error('That page could not be fetched. You can still type your own questions.', 502)
    try:
        questions = visibility_ai.draft_questions({'website': name, **facts}, config.VISIBILITY_QUESTIONS)
    except visibility_ai.OverBudget:
        return _error(CAP_REACHED, 503)
    except Exception:
        app.logger.warning('Drafting AI visibility questions failed', exc_info=True)
        return _error('Could not draft questions just now. You can still type your own.', 502)
    terms = _terms(name, [], domain_of(url))
    blind = [q[:MAX_QUESTION] for q in questions if len(q) >= MIN_QUESTION and not mentions(q, terms)]
    return jsonify({'name': name, 'url': url, 'questions': blind[:config.VISIBILITY_QUESTIONS]})


@visibility.route('/visibility', methods=['POST'])
def add_brand():
    off = _disabled()
    if off:
        return off
    fields, problem = _clean_input(request.get_json(silent=True) or {})
    if problem:
        return _error(problem)
    if VisibilityBrand.query.filter_by(user_id=_current_user_id()).count() >= config.VISIBILITY_MAX_BRANDS:
        return _error(f'You can track up to {config.VISIBILITY_MAX_BRANDS} brands. Remove one first.')
    limited = limits._rate_limited('visibility-add', 10, 1, 'brands added')
    if limited:
        return limited
    questions = fields.pop('questions')
    brand = VisibilityBrand(user_id=_current_user_id(), **fields)
    db.session.add(brand)
    db.session.flush()
    _save_questions(brand, questions)
    db.session.commit()
    return jsonify({'id': brand.id}), 201


@visibility.route('/visibility/<int:brand_id>', methods=['PUT'])
def update_brand(brand_id):
    off = _disabled()
    if off:
        return off
    brand = _owned(brand_id)
    if not brand:
        return _error('Not found.', 404)
    fields, problem = _clean_input(request.get_json(silent=True) or {})
    if problem:
        return _error(problem)
    questions = fields.pop('questions')
    for key, value in fields.items():
        setattr(brand, key, value)
    _save_questions(brand, questions)
    db.session.commit()
    return jsonify({'id': brand.id})


@visibility.route('/visibility/<int:brand_id>', methods=['DELETE'])
def remove_brand(brand_id):
    if not _owned(brand_id):
        return _error('Not found.', 404)
    delete_brand_rows(brand_id)
    db.session.commit()
    return jsonify({'deleted': True})


@visibility.route('/visibility/<int:brand_id>/run', methods=['POST'])
def run_now(brand_id):
    off = _disabled()
    if off:
        return off
    if not _owned(brand_id):
        return _error('Not found.', 404)
    if not agent.is_configured():
        return _error('Checking needs an OpenAI API key on this server.', 503)
    blocked = limits._too_busy() or limits._rate_limited('visibility-run', 3, 1, 'visibility checks')
    if blocked:
        return blocked
    if not _claim(brand_id, _utcnow(), due_only=False):
        return _error('A check for this brand is already running.', 409)
    executor.submit(run_brand, brand_id)
    return jsonify({'started': True}), 202
