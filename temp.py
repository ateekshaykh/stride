from flask import Flask, request, jsonify
from flask_cors import CORS
from performance_analyzer import analyze_website

app = Flask(__name__)
CORS(app)

@app.route('/analyze', methods=['POST'])
def analyze():
    url = request.get_json().get('param_name')
    print(url)
    return {}

if __name__ == '__main__':
    app.run(debug=True, port=8000)