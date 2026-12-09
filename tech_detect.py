"""What a page appears to be built with, read from clues anyone can see: the generator tag, file paths in the page's HTML and
the response headers.

Used to tailor advice: a fix for a WordPress site is a plugin setting, for a Next.js site a framework feature, and a model that
knows which one can say so. It is a short list of well-known technologies with one or two strong clues each, written for this
project (not copied from a fingerprint database). A match records which clue triggered it, a clue can be missing or misleading
(a CDN can hide the server, a theme can rename its folders), so the result is "appears to use", never a certainty, and a
technology with no clear signal is simply not listed. Versions are not reported.
"""
import re
from typing import Any

MAX_HTML = 500_000
MAX_RESULTS = 15

CATEGORY_ORDER = ['CMS', 'E-commerce', 'Site builder', 'Static site generator', 'JavaScript framework', 'Hosting / CDN',
                  'Web server', 'Language', 'Analytics / tags']

# html: (regex on the lowercased page source, the clue's description). generator: regex on the <meta name="generator"> text.
# header: (header name, regex on its lowercased value or None for "present", the clue's description).
RULES: list[dict[str, Any]] = [
    {'name': 'WordPress', 'category': 'CMS', 'generator': r'^wordpress',
     'html': [(r'/wp-(?:content|includes)/', 'wp-content paths'), (r'rel=["\']https://api\.w\.org/', 'WordPress REST API link')]},
    {'name': 'Drupal', 'category': 'CMS', 'generator': r'^drupal', 'header': [('x-generator', r'^drupal', 'X-Generator header')],
     'html': [(r'/sites/default/files/', 'sites/default/files paths')]},
    {'name': 'Joomla', 'category': 'CMS', 'generator': r'^joomla'},
    {'name': 'Ghost', 'category': 'CMS', 'generator': r'^ghost'},
    {'name': 'WooCommerce', 'category': 'E-commerce', 'generator': r'^woocommerce',
     'html': [(r'/wp-content/plugins/woocommerce', 'WooCommerce plugin paths'), (r'class=["\'][^"\']*\bwoocommerce\b', 'WooCommerce page classes')]},
    {'name': 'Shopify', 'category': 'E-commerce', 'html': [(r'cdn\.shopify\.com', 'cdn.shopify.com files'), (r'shopify\.theme', 'Shopify theme script')]},
    {'name': 'Magento', 'category': 'E-commerce', 'html': [(r'/static/version\d+/(?:frontend|adminhtml)/', 'Magento static paths')]},
    {'name': 'PrestaShop', 'category': 'E-commerce', 'generator': r'^prestashop'},
    {'name': 'Wix', 'category': 'Site builder', 'generator': r'^wix\.com',
     'html': [(r'static\.(?:parastorage|wixstatic)\.com', 'Wix static files')]},
    {'name': 'Squarespace', 'category': 'Site builder', 'generator': r'^squarespace',
     'html': [(r'static1\.squarespace\.com', 'Squarespace static files')]},
    {'name': 'Webflow', 'category': 'Site builder', 'generator': r'^webflow', 'html': [(r'data-wf-(?:page|site)=', 'Webflow page attributes')]},
    {'name': 'Framer', 'category': 'Site builder', 'generator': r'^framer', 'html': [(r'framerusercontent\.com', 'Framer files')]},
    {'name': 'Hugo', 'category': 'Static site generator', 'generator': r'^hugo'},
    {'name': 'Jekyll', 'category': 'Static site generator', 'generator': r'^jekyll'},
    {'name': 'Gatsby', 'category': 'Static site generator', 'generator': r'^gatsby'},
    {'name': 'Astro', 'category': 'Static site generator', 'generator': r'^astro', 'html': [(r'<astro-island', 'Astro island elements')]},
    {'name': 'Next.js', 'category': 'JavaScript framework', 'header': [('x-powered-by', r'^next\.js', 'X-Powered-By header')],
     'html': [(r'/_next/static/', '/_next/static files'), (r'id=["\']__next_data__', '__NEXT_DATA__ script')]},
    {'name': 'Nuxt', 'category': 'JavaScript framework', 'html': [(r'/_nuxt/', '/_nuxt files'), (r'window\.__nuxt__', '__NUXT__ data')]},
    {'name': 'Angular', 'category': 'JavaScript framework', 'html': [(r'\bng-version=', 'ng-version attribute')]},
    {'name': 'Vue', 'category': 'JavaScript framework', 'html': [(r'\bdata-v-[0-9a-f]{8}\b', 'scoped-style attributes'), (r'data-server-rendered=["\']true', 'server-rendered marker')]},
    {'name': 'React', 'category': 'JavaScript framework', 'html': [(r'\bdata-reactroot\b', 'data-reactroot attribute')]},
    {'name': 'Cloudflare', 'category': 'Hosting / CDN',
     'header': [('server', r'^cloudflare', 'Server header'), ('cf-ray', None, 'CF-Ray header')]},
    {'name': 'Vercel', 'category': 'Hosting / CDN', 'header': [('server', r'^vercel', 'Server header'), ('x-vercel-id', None, 'X-Vercel-Id header')]},
    {'name': 'Netlify', 'category': 'Hosting / CDN', 'header': [('server', r'^netlify', 'Server header'), ('x-nf-request-id', None, 'X-Nf-Request-Id header')]},
    {'name': 'Amazon CloudFront', 'category': 'Hosting / CDN', 'header': [('x-amz-cf-id', None, 'X-Amz-Cf-Id header'), ('via', r'cloudfront', 'Via header')]},
    {'name': 'GitHub Pages', 'category': 'Hosting / CDN', 'header': [('server', r'^github\.com$', 'Server header')]},
    {'name': 'nginx', 'category': 'Web server', 'header': [('server', r'^nginx', 'Server header')]},
    {'name': 'Apache', 'category': 'Web server', 'header': [('server', r'^apache', 'Server header')]},
    {'name': 'LiteSpeed', 'category': 'Web server', 'header': [('server', r'^litespeed', 'Server header')]},
    {'name': 'Microsoft IIS', 'category': 'Web server', 'header': [('server', r'^microsoft-iis', 'Server header')]},
    {'name': 'PHP', 'category': 'Language', 'header': [('x-powered-by', r'^php', 'X-Powered-By header')]},
    {'name': 'ASP.NET', 'category': 'Language', 'header': [('x-powered-by', r'^asp\.net', 'X-Powered-By header'), ('x-aspnet-version', None, 'X-AspNet-Version header')]},
    {'name': 'Express', 'category': 'Language', 'header': [('x-powered-by', r'^express', 'X-Powered-By header')]},
    {'name': 'Google Tag Manager', 'category': 'Analytics / tags', 'html': [(r'googletagmanager\.com/gtm\.js', 'GTM script')]},
    {'name': 'Google Analytics', 'category': 'Analytics / tags',
     'html': [(r'googletagmanager\.com/gtag/js', 'gtag.js script'), (r'google-analytics\.com/analytics\.js', 'analytics.js script')]},
]


def _generator(soup):
    tag = soup.find('meta', attrs={'name': re.compile('^generator$', re.I)})
    return ' '.join(str(tag.get('content') or '').split()).lower()[:200] if tag else ''


def _headers(headers):
    return {str(k).lower(): str(v).lower() for k, v in dict(headers or {}).items()}


def _clue(rule, generator, html, headers):
    """The description of the first clue that matches this technology, or None."""
    if rule.get('generator') and re.search(rule['generator'], generator):
        return 'generator tag'
    for name, pattern, label in rule.get('header', []):
        value = headers.get(name)
        if value is not None and (pattern is None or re.search(pattern, value)):
            return label
    for pattern, label in rule.get('html', []):
        if re.search(pattern, html):
            return label
    return None


def detect_technologies(soup, content, headers):
    """[{'name', 'category', 'evidence'}] for what the page appears to use, grouped by category and then by name."""
    if isinstance(content, bytes):
        content = content[:MAX_HTML].decode('utf-8', 'ignore')
    html = str(content or '')[:MAX_HTML].lower()
    generator, lowered = _generator(soup), _headers(headers)
    found = []
    for rule in RULES:
        clue = _clue(rule, generator, html, lowered)
        if clue:
            found.append({'name': rule['name'], 'category': rule['category'], 'evidence': clue})
    found.sort(key=lambda t: (CATEGORY_ORDER.index(t['category']), t['name']))
    return found[:MAX_RESULTS]
