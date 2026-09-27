import os

import requests

API_URL = 'https://www.googleapis.com/pagespeedonline/v5/runPagespeed'
REQUEST_TIMEOUT = 30

FIELD_METRIC_KEYS = {
    'LARGEST_CONTENTFUL_PAINT_MS': 'lcp',
    'CUMULATIVE_LAYOUT_SHIFT_SCORE': 'cls',
    'INTERACTION_TO_NEXT_PAINT': 'inp',
}


def get_pagespeed_report(url, strategy='mobile'):
    """Calls Google PageSpeed Insights for a standardized performance score and
    real-user (CrUX) field data. Returns None if no API key is configured."""
    api_key = os.environ.get('PAGESPEED_API_KEY')
    if not api_key:
        return None

    params = {
        'url': url,
        'key': api_key,
        'strategy': strategy,
        'category': 'performance',
    }
    response = requests.get(API_URL, params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    data = response.json()

    score = data.get('lighthouseResult', {}).get('categories', {}).get('performance', {}).get('score')

    field_metrics = {}
    experience_metrics = data.get('loadingExperience', {}).get('metrics', {})
    for api_key_name, out_key in FIELD_METRIC_KEYS.items():
        metric = experience_metrics.get(api_key_name)
        if metric and 'percentile' in metric:
            field_metrics[out_key] = metric['percentile']

    return {
        'performanceScore': round(score * 100) if score is not None else None,
        'fieldMetrics': field_metrics,
    }
