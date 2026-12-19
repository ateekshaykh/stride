"""Result-shaped data shared by several test modules."""
import requests


class FakeJevReply:
    """What `requests.post` would hand back from TypeSafe."""

    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError('refused', response=self)

    def json(self):
        return self.body


def full_result(seo=80, geo=70, pagespeed=90):
    return {
        'loadTime': 1.2, 'ttfb': 0.3, 'pageWeight': 1000, 'totalWeight': 5000, 'requestCount': 4,
        'headers': {'cacheControl': 'max-age=60', 'contentEncoding': 'gzip', 'etag': None},
        'slowResources': [{'url': 'https://example.com/big.js', 'loadTime': 2.5}],
        'coreWebVitals': {'lcp': 2000, 'cls': 0.01, 'inp': 50, 'renderedWordCount': 100},
        'pagespeed': {'performanceScore': pagespeed, 'fieldMetrics': {'lcp': 1500}},
        'seo': {'score': seo, 'checks': [{'id': 'title', 'label': 'Title tag', 'status': 'pass', 'detail': 'ok'}]},
        'geo': {'score': geo, 'checks': [{'id': 'llms', 'label': 'llms.txt', 'status': 'warn', 'detail': 'none'}]},
    }


def partial_result():
    result = full_result()
    result.update({
        'partial': {'reason': 'the site refused automated access (HTTP 403)', 'message': 'Partial.'},
        'loadTime': None, 'ttfb': None, 'pageWeight': None, 'totalWeight': None, 'requestCount': None,
        'slowResources': [], 'recommendations': [],
        'seo': {'score': None, 'checks': []}, 'geo': {'score': None, 'checks': []},
    })
    return result
