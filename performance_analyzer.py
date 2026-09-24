import requests
from bs4 import BeautifulSoup
import time

def analyze_website(url):
    response = requests.get(url)
    soup = BeautifulSoup(response.text, 'html.parser')
    
    load_time = response.elapsed.total_seconds()
    
    slow_resources = []
    for resource in soup.find_all('img'):
        resource_url = resource.get('src')
        resource_response = requests.get(resource_url)
        resource_load_time = resource_response.elapsed.total_seconds()
        if resource_load_time > 2:
            slow_resources.append({'url': resource_url, 'loadTime': resource_load_time})
    
    return {'loadTime': load_time, 'slowResources': slow_resources}