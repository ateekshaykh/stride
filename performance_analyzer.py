from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

REQUEST_TIMEOUT = 10
SLOW_RESOURCE_THRESHOLD = 2.0
RESOURCE_TAGS = {
    'img': 'src',
    'script': 'src',
    'link': 'href',
    'iframe': 'src',
}


def _resource_urls(soup, base_url):
    for tag_name, attr in RESOURCE_TAGS.items():
        for tag in soup.find_all(tag_name):
            if tag_name == 'link' and tag.get('rel') != ['stylesheet']:
                continue
            value = tag.get(attr)
            if value:
                yield urljoin(base_url, value)


def analyze_website(url):
    response = requests.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, 'html.parser')

    load_time = response.elapsed.total_seconds()

    slow_resources = []
    for resource_url in _resource_urls(soup, url):
        try:
            resource_response = requests.get(resource_url, timeout=REQUEST_TIMEOUT)
            resource_load_time = resource_response.elapsed.total_seconds()
        except requests.RequestException:
            continue
        if resource_load_time > SLOW_RESOURCE_THRESHOLD:
            slow_resources.append({'url': resource_url, 'loadTime': resource_load_time})

    return {'loadTime': load_time, 'slowResources': slow_resources}
