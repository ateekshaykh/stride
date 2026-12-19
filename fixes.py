"""Copy-ready fixes: the actual meta tags, JSON-LD, robots.txt, sitemap.xml and llms.txt for checks that did not pass.

Plain code, no AI: everything is built from what the check already looked at (the page's own title, headings,
description and links), so it costs nothing, works offline of any API key, and gives the same answer every time.
Each snippet is a starting point drawn from the page's own words; the owner should read it before publishing.

A snippet is {'title': what it is, 'where': where it goes, 'language': 'html' | 'json' | 'text' | 'xml', 'code': the text}.
Anything taken from the analyzed page is escaped for the place it will be pasted into (HTML attributes, JSON inside a
script tag, XML text), so a hostile page cannot smuggle markup into what someone copies.
"""
import html
import json
import re
from urllib.parse import urljoin, urlparse
from xml.sax.saxutils import escape as xml_escape

TITLE_MAX = 60
TITLE_MIN = 30
DESCRIPTION_MAX = 155
MAX_LLMS_LINKS = 8
AI_BLOCKED = re.compile(r'^Blocked by robots\.txt: ([^.]+)\.')  # the first sentence; a training-crawler note may follow


def _clean(text):
    return re.sub(r'\s+', ' ', text or '').strip()


def _shorten(text, limit):
    """At most `limit` characters, cut at a word boundary (and at a sentence end if one is near)."""
    text = _clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    sentence = max(cut.rfind('. '), cut.rfind('! '), cut.rfind('? '))
    if sentence >= limit * 0.6:
        return cut[:sentence + 1]
    return cut[:limit].rsplit(' ', 1)[0].rstrip(' ,;:-')


def _meta(soup, **attrs):
    tag = soup.find('meta', attrs=attrs)
    return _clean(tag.get('content')) if tag else ''


def _origin(url):
    parsed = urlparse(url)
    return f'{parsed.scheme}://{parsed.netloc}'


def _site_name(soup, url):
    name = _meta(soup, property='og:site_name')
    if name:
        return name
    host = urlparse(url).netloc.lower().removeprefix('www.')
    return host.split(':')[0]


def _heading(soup):
    h1 = soup.find('h1')
    return _clean(h1.get_text(' ')) if h1 else ''


def _current_title(soup):
    return _clean(soup.title.get_text(' ')) if soup.title and soup.title.string is not None else ''


def _intro_text(soup):
    """The page's own summary: its description if it has a usable one, else the first real paragraph."""
    for candidate in (_meta(soup, name='description'), _meta(soup, property='og:description')):
        if len(candidate.split()) >= 6:
            return candidate
    root = soup.find('main') or soup.find('article') or soup.body or soup
    for paragraph in root.find_all('p'):
        text = _clean(paragraph.get_text(' '))
        if len(text.split()) >= 8:
            return text
    return ''


def _tag(title, where, language, code):
    return {'title': title, 'where': where, 'language': language, 'code': code}


def _title_tag(soup, url):
    base = _current_title(soup) or _heading(soup) or _meta(soup, property='og:title')
    site = _site_name(soup, url)
    if not base:
        base = site
    title = _shorten(base, TITLE_MAX)
    if len(title) < TITLE_MIN and site.lower() not in title.lower() and len(title) + 3 + len(site) <= TITLE_MAX:
        title = f'{title} | {site}'
    return _tag('A title tag', 'Inside <head>', 'html', f'<title>{html.escape(title, quote=False)}</title>')


def _description_tag(soup, url):
    text = _shorten(_intro_text(soup), DESCRIPTION_MAX)
    if not text:
        return None
    return _tag('A meta description', 'Inside <head>', 'html',
                f'<meta name="description" content="{html.escape(text, quote=True)}">')


def _canonical_tag(url):
    return _tag('A canonical link', 'Inside <head>', 'html', f'<link rel="canonical" href="{html.escape(url, quote=True)}">')


def _viewport_tag():
    return _tag('A mobile viewport', 'Inside <head>', 'html',
                '<meta name="viewport" content="width=device-width, initial-scale=1">')


def _robots_txt(url, blocked=None):
    origin = _origin(url)
    if blocked:
        groups = '\n\n'.join(f'User-agent: {bot}\nAllow: /' for bot in blocked)
        code = (f'# Put these in {origin}/robots.txt, and remove any "Disallow" rule that applies to these crawlers.\n'
                f'{groups}\n\nSitemap: {origin}/sitemap.xml')
        return _tag('robots.txt rules that let these AI crawlers in', f'Your robots.txt at {origin}/robots.txt', 'text', code)
    code = f'User-agent: *\nAllow: /\n\nSitemap: {origin}/sitemap.xml'
    return _tag('A robots.txt that allows crawlers', f'Save as {origin}/robots.txt (replacing any "Disallow: /")', 'text', code)


def _sitemap_xml(url):
    code = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f'  <url>\n    <loc>{xml_escape(url)}</loc>\n  </url>\n'
            '</urlset>')
    return _tag('A starter sitemap', f'Save as {_origin(url)}/sitemap.xml and add your other pages', 'xml', code)


def _internal_links(soup, url):
    host = urlparse(url).netloc
    seen, links = {urlparse(url)._replace(fragment='').geturl()}, []
    for anchor in soup.find_all('a', href=True):
        target = urlparse(urljoin(url, anchor['href']))
        label = _clean(anchor.get_text(' '))
        if target.scheme not in ('http', 'https') or target.netloc != host or len(label) < 2 or len(label) > 60:
            continue
        address = target._replace(fragment='').geturl()
        if address in seen:
            continue
        seen.add(address)
        links.append((label, address))
        if len(links) == MAX_LLMS_LINKS:
            break
    return links


def _llms_txt(soup, url):
    lines = [f'# {_site_name(soup, url)}', '']
    summary = _shorten(_intro_text(soup), 300)
    if summary:
        lines += [f'> {summary}', '']
    links = _internal_links(soup, url)
    if links:
        lines += ['## Pages', ''] + [f'- [{label}]({address})' for label, address in links] + ['']
    return _tag('An llms.txt for AI assistants', f'Save as {_origin(url)}/llms.txt', 'text', '\n'.join(lines).rstrip() + '\n')


def _json_ld(data):
    # "</" would end the script element early, so it is written as the equivalent "<\/".
    return json.dumps(data, indent=2, ensure_ascii=False).replace('</', '<\\/')


def _structured_data(soup, url, page_type=None):
    """JSON-LD to match the kind of page, when it is known; without it the page's own tags decide about an Article."""
    origin = _origin(url)
    name = _site_name(soup, url)
    organization = {'@context': 'https://schema.org', '@type': 'Organization', 'name': name, 'url': origin}
    image = _meta(soup, property='og:image')
    if image:
        organization['logo'] = urljoin(url, image)
    scripts = [organization]
    where = 'Inside <head> (fill in anything that is missing)'
    if page_type == 'local_business':
        organization['@type'] = 'LocalBusiness'
        where = 'Inside <head> (add the address, phone number and opening hours)'
    elif page_type == 'product':
        product = {'@context': 'https://schema.org', '@type': 'Product',
                   'name': _shorten(_heading(soup) or _current_title(soup) or name, 110)}
        description = _shorten(_intro_text(soup), DESCRIPTION_MAX)
        if description:
            product['description'] = description
        if image:
            product['image'] = urljoin(url, image)
        scripts.append(product)
    looks_like_article = _meta(soup, property='og:type') == 'article' or soup.find('article')
    # A shop's or a home page's cards are often <article> elements, so a known kind of page overrules the tags.
    if page_type == 'article' or (page_type in (None, 'documentation') and looks_like_article):
        article = {'@context': 'https://schema.org', '@type': 'Article',
                   'headline': _shorten(_heading(soup) or _current_title(soup) or name, 110),
                   'mainEntityOfPage': url}
        description = _shorten(_intro_text(soup), DESCRIPTION_MAX)
        if description:
            article['description'] = description
        if image:
            article['image'] = urljoin(url, image)
        author = _meta(soup, name='author') or _meta(soup, property='article:author')
        if author:
            article['author'] = {'@type': 'Person', 'name': author}
        published = _meta(soup, property='article:published_time')
        if published:
            article['datePublished'] = published
        scripts.append(article)
    code = '\n'.join(f'<script type="application/ld+json">\n{_json_ld(data)}\n</script>' for data in scripts)
    return _tag('JSON-LD structured data', where, 'html', code)


def snippet_for(check, soup, url, page_type=None):
    """The copy-ready fix for one check dict, or None when it passed or there is nothing sensible to offer."""
    status, check_id, detail = check['status'], check['id'], check.get('detail') or ''
    if status == 'pass':
        return None
    if check_id == 'title':
        return _title_tag(soup, url)
    if check_id == 'meta_description':
        return _description_tag(soup, url)
    if check_id == 'canonical':
        return _canonical_tag(url) if detail.startswith('No canonical') else None  # a different target may be on purpose
    if check_id == 'viewport':
        return _viewport_tag()
    if check_id == 'robots':
        return _robots_txt(url)
    if check_id == 'sitemap':
        return _sitemap_xml(url)
    if check_id == 'llms_txt':
        return _llms_txt(soup, url)
    if check_id == 'ai_crawlers':
        match = AI_BLOCKED.match(detail)
        return _robots_txt(url, [bot.strip() for bot in match.group(1).split(',')]) if match else None
    if check_id == 'structured_data':
        return _structured_data(soup, url, page_type)
    return None


# Where a tag in the page's <head> goes, in the tools of the platforms people most often use without editing code. Only
# for platforms where the way is well established; anything else keeps the plain "Inside <head>".
HEAD_TIPS = {
    'WordPress': 'In WordPress, set the title, description and canonical in your SEO plugin, or add the tag with a header-snippet '
                 'plugin, instead of editing theme files that an update can overwrite.',
    'Shopify': 'In Shopify, the title and description are in the page\u2019s "Search engine listing" settings; other tags go in '
               'the theme\u2019s theme.liquid file.',
    'Wix': 'In Wix, use the page\u2019s SEO settings; other tags can be added with Custom Code in your site settings.',
    'Squarespace': 'In Squarespace, use the page\u2019s SEO settings; other tags go in Code Injection in your site settings.',
    'Webflow': 'In Webflow, use the page\u2019s SEO settings; other tags go in the page\u2019s Custom Code (inside the head tag).',
    'Next.js': 'In Next.js, set these with the Metadata API (the metadata export in the App Router) or next/head in the Pages Router.',
}


def _tailor(snippet, technologies):
    """Adds a note on where the snippet goes for the first platform we recognize, for tags that belong in the <head>."""
    if snippet['language'] != 'html' or not snippet['where'].startswith('Inside <head>'):
        return snippet
    for name in technologies:
        if name in HEAD_TIPS:
            return {**snippet, 'where': f'{snippet["where"]}. {HEAD_TIPS[name]}'}
    return snippet


def attach_snippets(checks, soup, url, technologies=(), page_type=None):
    """Adds a 'snippet' to each check that has a fix to offer. A bug here must never lose an analysis, so a
    failure for one check just leaves that check without one."""
    for check in checks:
        try:
            snippet = snippet_for(check, soup, url, page_type)
            snippet = _tailor(snippet, technologies) if snippet else None
        except Exception:  # noqa: BLE001
            snippet = None
        if snippet:
            check['snippet'] = snippet
    return checks
