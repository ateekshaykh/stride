from flask import Flask, request, jsonify, render_template, Blueprint
# from flask_cors import CORS
import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

app = Flask(__name__)
# CORS(app)

site = Blueprint('site', __name__, template_folder='home/atikshaikh/templates')


@app.route('/', methods=['GET'])
def home():
    return render_template("index.html")

@app.route('/analyze', methods=['POST'])
def analyze():
    # url = request.get_json().get('param_name')
    # print(url)

    response = request.get_json().get('param_name') #requests.get(url)
    soup = BeautifulSoup(response.text, 'html.parser')
    
    load_time = response.elapsed.total_seconds()
    
    slow_resources = []
    for resource in tqdm(soup.find_all('img')):
        resource_url = resource.get('src')
        resource_response = requests.get(resource_url)
        resource_load_time = resource_response.elapsed.total_seconds()
        slow_resources.append({'url': resource_url, 'loadTime': resource_load_time})
    
    return {'loadTime': load_time, 'slowResources': slow_resources}

if __name__ == '__main__':
    app.run(debug=True, port=8000)