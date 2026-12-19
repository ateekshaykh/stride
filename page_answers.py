"""Whether the user's own site answers the buyer questions that AI visibility tracks (visibility.py).

One likely page per question. Code lists the site's pages from its home page links and sitemap, Jev picks a page for each
question in one request, then one request per picked page asks whether that page's own text answers. Only the page's
address and the verdict are kept. It is judged from the HTML as the server sends it, and "not answered" speaks for the
page that was checked, never for the whole site."""
import html
import logging
import re
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

import content_checks
import jev
import url_safety  # noqa: F401  (installs the connection guard before any fetch)

logger = logging.getLogger(__name__)

HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; Stride/1.0)'}
TIMEOUT_SECONDS = 10.0
MAX_BYTES = 1_000_000
MAX_TEXT_CHARS = 20_000  # read further than the content checks do: an answer is often well down the page
MAX_OPTIONS = 40
LINKED_OPTIONS = 30  # of those, kept for pages the home page links to: the site's own choice of what matters
MAX_SITEMAPS = 4
MIN_WORDS = 50
ANSWERED, NOT_ANSWERED, UNCLEAR, UNREADABLE = 'yes', 'no', 'unclear', 'unreadable'
SURE_YES, SURE_NO = 0.7, 0.3
NONE = 'none'
NOT_A_PAGE = ('.pdf', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.zip', '.xml', '.json', '.txt', '.mp4')


def _host(url: str) -> str:
    return (urlsplit(url).hostname or '').lower().removeprefix('www.')


def _on_site(url: str, domain: str) -> bool:
    parts = urlsplit(url)
    host = _host(url)
    return (parts.scheme in ('http', 'https') and (host == domain or host.endswith('.' + domain))
            and not parts.path.lower().endswith(NOT_A_PAGE))


def _fetch(url: str) -> tuple[str, bytes] | None:
    """(address after redirects, the first MAX_BYTES of the body), or None when it could not be had."""
    try:
        with requests.get(url, timeout=TIMEOUT_SECONDS, headers=HEADERS, stream=True) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_content(65536):
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return response.url, bytes(body[:MAX_BYTES])
    except (requests.RequestException, ValueError):
        return None


def _links(soup: Any, address: str, domain: str) -> dict[str, str]:
    """The pages the home page links to, with the words of each link."""
    found: dict[str, str] = {}
    for anchor in soup.find_all('a', href=True):
        try:
            target = urldefrag(urljoin(address, anchor['href'])).url.split('?')[0]
            if _on_site(target, domain) and not found.get(target):
                found[target] = ' '.join(anchor.get_text(' ', strip=True).split())[:80]
        except ValueError:  # an address too malformed to read
            continue
    return found


def _sitemap(address: str, domain: str) -> list[str]:
    """The pages listed in /sitemap.xml, following an index into a few of its parts. Read with a pattern rather than an XML
    parser: the file is the site's to write, and nothing but the addresses is wanted."""
    queue, pages, fetched = [urljoin(address, '/sitemap.xml')], [], 0
    while queue and fetched < MAX_SITEMAPS:
        got = _fetch(queue.pop(0))
        fetched += 1
        if got is None:
            continue
        text = got[1].decode('utf-8', 'replace')
        found = [html.unescape(loc.removeprefix('<![CDATA[').removesuffix(']]>').strip())
                 for loc in re.findall(r'<loc>(.*?)</loc>', text, re.DOTALL)]
        if '<sitemapindex' in text:
            queue.extend(url for url in found if _host(url) == _host(address))
        else:
            pages.extend(found)
    listed = []
    for url in pages:
        try:
            if _on_site(url, domain):
                listed.append(urldefrag(url).url.split('?')[0])
        except ValueError:
            continue
    return listed


def _shortlist(home: str, linked: dict[str, str], listed: list[str], questions: list[str]) -> dict[str, tuple[str, str]]:
    """The pages to choose among, as {name: (address, link text)}: the home page, then mostly pages it links to, those
    sharing words with a question first. A sitemap can list thousands of blog posts, which must not crowd out the pricing
    page in the menu."""
    words = {word[:5] for question in questions for word in re.findall(r'[a-z0-9]{4,}', question.lower())}
    pages: dict[str, tuple[str, str]] = {}  # by address without its trailing slash, so /pricing and /pricing/ are one
    for url in [*linked, *listed]:
        if url.rstrip('/') != home.rstrip('/'):
            pages.setdefault(url.rstrip('/'), (url, linked.get(url, '')))

    def shared(key: str) -> int:
        url, label = pages[key]
        haystack = f'{urlsplit(url).path} {label}'.lower()
        return sum(word in haystack for word in words)

    def best_first(keys: list[str]) -> list[str]:
        return sorted(keys, key=lambda key: (-shared(key), len(key)))

    from_home = best_first([key for key in pages if pages[key][0] in linked])
    others = best_first([key for key in pages if pages[key][0] not in linked])
    order = [*from_home[:LINKED_OPTIONS], *(key for key in others if shared(key)), *from_home[LINKED_OPTIONS:],
             *(key for key in others if not shared(key))]

    chosen = {'/': (home, 'Home page')}
    for key in order:
        if len(chosen) == MAX_OPTIONS:
            break
        url, label = pages[key]
        name = urlsplit(url).path or '/'
        if name in chosen:  # the same path on a subdomain
            name = _host(url) + name
        chosen.setdefault(name[:200], (url, label))
    return chosen


def _pick(domain: str, questions: list[str], pages: dict[str, tuple[str, str]]) -> list[str] | None:
    """The address to check for each question, the home page where Jev finds no likelier one. None when it did not answer."""
    options = {name: f'Link text: {label or name}' for name, (_url, label) in pages.items()}
    options[NONE] = 'None of these pages would answer it'
    answers = jev.ask({'website': domain}, {
        f'q{i}': jev.choice(f'Which page of this website would most likely answer this question from a buyer: "{question}"',
                            options)
        for i, question in enumerate(questions)})
    if answers is None:
        return None
    picked = []
    for i in range(len(questions)):
        choice = jev.picked(answers, f'q{i}')
        picked.append(pages.get(choice[0] if choice else '', pages['/'])[0])
    return picked


def _wording(question: str) -> str:
    return (f'Does `text` itself answer this question from a buyer: "{question}" Mentioning the subject, or linking to '
            'somewhere else for the answer, does not count.')


def _verdict(chance: float) -> str:
    return ANSWERED if chance >= SURE_YES else NOT_ANSWERED if chance <= SURE_NO else UNCLEAR


def _check_page(address: str, body: bytes, questions: list[str]) -> dict[str, dict[str, str]]:
    """{question: result} for the questions this page was picked for."""
    soup = BeautifulSoup(body, 'html.parser')
    text = content_checks.body_text(soup)
    if len(text.split()) < MIN_WORDS:
        return {question: {'url': address, 'verdict': UNREADABLE} for question in questions}
    answers = jev.ask({'title': content_checks.page_title(soup), 'text': text[:MAX_TEXT_CHARS]},
                      {f'q{i}': jev.noul(_wording(question)) for i, question in enumerate(questions)})
    results = {}
    for i, question in enumerate(questions):
        chance = jev.probability(answers, f'q{i}')
        if chance is not None:
            results[question] = {'url': address, 'verdict': _verdict(chance), 'model': jev.label()}
    return results


def check_site(url: str, questions: list[str]) -> dict[str, dict[str, str]]:
    """{question: {'url', 'verdict'}} for the site at `url`. A question that could not be checked is left out; without a
    TypeSafe key nothing is fetched at all."""
    if not questions or not jev.is_configured():
        return {}
    home = _fetch(url)
    if home is None:
        return {}
    address, body = home
    domain = _host(address)  # where the site lives now, if its home page redirects
    soup = BeautifulSoup(body, 'html.parser')
    pages = _shortlist(address, _links(soup, address, domain), _sitemap(address, domain), questions)
    picked = _pick(domain, questions, pages)
    if picked is None:
        return {}
    results: dict[str, dict[str, str]] = {}
    for target in dict.fromkeys(picked):
        got = home if target == address else _fetch(target)
        if got is None or not _on_site(got[0], domain):  # gone, or it sends visitors to someone else's site
            continue
        results.update(_check_page(got[0], got[1], [q for q, p in zip(questions, picked, strict=True) if p == target]))
    return results
