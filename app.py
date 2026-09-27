import requests
from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy

from performance_analyzer import analyze_website

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///analysis_results.db'
db = SQLAlchemy(app)


class Website(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    load_time = db.Column(db.Float, nullable=False)
    slow_resources = db.relationship('SlowResource', backref='website', lazy=True)


class SlowResource(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    load_time = db.Column(db.Float, nullable=False)
    website_id = db.Column(db.Integer, db.ForeignKey('website.id'), nullable=False)


@app.route('/', methods=['GET'])
def home():
    return render_template('index.html')


@app.route('/analyze', methods=['POST'])
def analyze():
    url = request.get_json(silent=True) and request.get_json().get('param_name')
    if not url or not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400

    try:
        result = analyze_website(url)
    except requests.RequestException as exc:
        return jsonify({'error': f'Could not fetch URL: {exc}'}), 400

    website = Website(url=url, load_time=result['loadTime'])
    db.session.add(website)
    for resource in result['slowResources']:
        db.session.add(SlowResource(url=resource['url'], load_time=resource['loadTime'], website=website))
    db.session.commit()

    return jsonify(result)


if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    app.run(debug=True, port=8000)
