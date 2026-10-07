from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests

REQUEST_TIMEOUT = 5
REQUEST_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (compatible; WebsitePerformanceAnalyzer/1.0)',
}
MAX_LINKS_CHECKED = 25
# Only these statuses reliably mean "gone". Other 4xx codes (401/403/429, LinkedIn's 999,
# Hacker News's 419, ...) are how sites turn bots away; the link works for real users.
BROKEN_STATUSES = (404, 410)
TITLE_LENGTH = (30, 60)
DESCRIPTION_LENGTH = (70, 160)

PASS, WARN, FAIL = 'pass', 'warn', 'fail'


def _check(check_id, label, status, detail):
    return {'id': check_id, 'label': label, 'status': status, 'detail': detail}


def _check_https(final_url):
    if urlparse(final_url).scheme == 'https':
        return _check('https', 'HTTPS', PASS, 'Page is served over HTTPS.')
    return _check('https', 'HTTPS', FAIL, 'Page is served over plain HTTP.')


def _check_title(soup):
    title = soup.title.get_text(strip=True) if soup.title else ''
    if not title:
        return _check('title', 'Title tag', FAIL, 'Missing <title>.')
    low, high = TITLE_LENGTH
    if low <= len(title) <= high:
        return _check('title', 'Title tag', PASS, f'{len(title)} characters.')
    return _check('title', 'Title tag', WARN, f'{len(title)} characters (aim for {low}-{high}).')


def _check_meta_description(soup):
    tag = soup.find('meta', attrs={'name': 'description'})
    content = (tag.get('content') or '').strip() if tag else ''
    if not content:
        return _check('meta_description', 'Meta description', FAIL, 'Missing meta description.')
    low, high = DESCRIPTION_LENGTH
    if low <= len(content) <= high:
        return _check('meta_description', 'Meta description', PASS, f'{len(content)} characters.')
    return _check('meta_description', 'Meta description', WARN,
                  f'{len(content)} characters (aim for {low}-{high}).')


def _check_canonical(soup, final_url):
    tag = soup.find('link', rel='canonical')
    href = (tag.get('href') or '').strip() if tag else ''
    if not href:
        return _check('canonical', 'Canonical tag', WARN, 'No canonical link found.')
    canonical = urljoin(final_url, href)
    if canonical.rstrip('/') == final_url.rstrip('/'):
        return _check('canonical', 'Canonical tag', PASS, 'Self-referencing canonical.')
    return _check('canonical', 'Canonical tag', WARN, f'Points to a different URL: {canonical}')


def _check_headings(soup):
    h1_count = len(soup.find_all('h1'))
    if h1_count == 0:
        return _check('headings', 'Heading hierarchy', FAIL, 'No <h1> found.')
    if h1_count > 1:
        return _check('headings', 'Heading hierarchy', WARN, f'{h1_count} <h1> tags (expected 1).')

    levels = [int(tag.name[1]) for tag in soup.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6'])]
    for previous, current in zip(levels, levels[1:], strict=False):
        if current > previous + 1:
            return _check('headings', 'Heading hierarchy', WARN,
                          f'Heading level skips from h{previous} to h{current}.')
    return _check('headings', 'Heading hierarchy', PASS, 'Single <h1> and no skipped levels.')


def _check_image_alts(soup):
    images = soup.find_all('img')
    if not images:
        return _check('image_alt', 'Image alt text', PASS, 'No images on the page.')
    missing = sum(1 for img in images if img.get('alt') is None)
    coverage = (len(images) - missing) / len(images)
    detail = f'{len(images) - missing}/{len(images)} images have an alt attribute.'
    if missing == 0:
        return _check('image_alt', 'Image alt text', PASS, detail)
    return _check('image_alt', 'Image alt text', WARN if coverage >= 0.8 else FAIL, detail)


def _check_viewport(soup):
    tag = soup.find('meta', attrs={'name': 'viewport'})
    content = (tag.get('content') or '') if tag else ''
    if 'width=device-width' in content:
        return _check('viewport', 'Mobile viewport', PASS, content)
    return _check('viewport', 'Mobile viewport', FAIL, 'Missing width=device-width viewport meta tag.')


def _fetch_text(url):
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS)
    except requests.RequestException:
        return None
    return response.text if response.status_code == 200 else None


def _blocks_all_crawlers(robots_text):
    # Consecutive User-agent lines form one group that shares the rules after them, so the
    # wildcard can be anywhere in the group, not just on the last line before the rule.
    group_agents = []
    group_has_rules = False
    for raw_line in robots_text.splitlines():
        line = raw_line.split('#', 1)[0].strip().lower()
        if not line:
            continue
        if line.startswith('user-agent:'):
            if group_has_rules:
                group_agents, group_has_rules = [], False
            group_agents.append(line.split(':', 1)[1].strip())
        else:
            group_has_rules = True
            if '*' in group_agents and line.replace(' ', '') == 'disallow:/':
                return True
    return False


def _check_robots_and_sitemap(final_url):
    origin = f'{urlparse(final_url).scheme}://{urlparse(final_url).netloc}'
    robots_text = _fetch_text(f'{origin}/robots.txt')

    if robots_text is None:
        robots = _check('robots', 'robots.txt', WARN, 'robots.txt not found.')
    elif _blocks_all_crawlers(robots_text):
        robots = _check('robots', 'robots.txt', FAIL, 'robots.txt disallows all crawlers (Disallow: /).')
    else:
        robots = _check('robots', 'robots.txt', PASS, 'robots.txt found.')

    sitemap_urls = []
    if robots_text:
        for line in robots_text.splitlines():
            if line.lower().startswith('sitemap:'):
                sitemap_urls.append(line.split(':', 1)[1].strip())
    sitemap_urls = sitemap_urls or [f'{origin}/sitemap.xml']

    sitemap = _check('sitemap', 'sitemap.xml', WARN, 'No valid sitemap found.')
    for sitemap_url in sitemap_urls:
        text = _fetch_text(sitemap_url)
        if text and ('<urlset' in text or '<sitemapindex' in text):
            sitemap = _check('sitemap', 'sitemap.xml', PASS, f'Valid sitemap at {sitemap_url}')
            break

    return [robots, sitemap]


def _link_is_broken(url):
    try:
        response = requests.head(url, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS, allow_redirects=True)
        if response.status_code in (403, 405, 501):
            response = requests.get(url, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS, stream=True)
        # 5xx only: some bot walls answer with made-up codes above 599 (LinkedIn's 999).
        return response.status_code in BROKEN_STATUSES or 500 <= response.status_code <= 599
    except requests.RequestException:
        return True


def _check_links(soup, final_url):
    links = []
    for anchor in soup.find_all('a', href=True):
        href = anchor['href'].strip()
        if not href or href.startswith(('#', 'mailto:', 'tel:', 'javascript:')):
            continue
        absolute = urljoin(final_url, href)
        if urlparse(absolute).scheme in ('http', 'https') and absolute not in links:
            links.append(absolute)

    if not links:
        return _check('links', 'Link health', PASS, 'No links to check.')

    sampled = links[:MAX_LINKS_CHECKED]
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_link_is_broken, sampled))
    broken = [link for link, is_broken in zip(sampled, results, strict=True) if is_broken]

    scope = f'{len(sampled)} of {len(links)} links checked'
    if not broken:
        return _check('links', 'Link health', PASS, f'{scope}; none broken.')
    listed = ', '.join(broken[:5])
    return _check('links', 'Link health', FAIL, f'{scope}; {len(broken)} broken: {listed}')


def run_seo_checks(soup, final_url):
    checks = [
        _check_https(final_url),
        _check_title(soup),
        _check_meta_description(soup),
        _check_canonical(soup, final_url),
        _check_headings(soup),
        _check_image_alts(soup),
        _check_viewport(soup),
        *_check_robots_and_sitemap(final_url),
        _check_links(soup, final_url),
    ]

    points = {PASS: 1, WARN: 0.5, FAIL: 0}
    score = round(100 * sum(points[c['status']] for c in checks) / len(checks))
    return {'score': score, 'checks': checks}
