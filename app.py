import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy

from performance_analyzer import analyze_website

load_dotenv()

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///analysis_results.db'
db = SQLAlchemy(app)


class Website(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    load_time = db.Column(db.Float, nullable=False)
    ttfb = db.Column(db.Float, nullable=False)
    page_weight = db.Column(db.Integer, nullable=False)
    total_weight = db.Column(db.Integer, nullable=False)
    request_count = db.Column(db.Integer, nullable=False)
    cache_control = db.Column(db.String(255))
    content_encoding = db.Column(db.String(50))
    etag = db.Column(db.String(255))
    lcp = db.Column(db.Float)
    cls = db.Column(db.Float)
    inp = db.Column(db.Float)
    pagespeed_score = db.Column(db.Integer)
    pagespeed_field_lcp = db.Column(db.Float)
    pagespeed_field_cls = db.Column(db.Float)
    pagespeed_field_inp = db.Column(db.Float)
    seo_score = db.Column(db.Integer)
    geo_score = db.Column(db.Integer)
    slow_resources = db.relationship('SlowResource', backref='website', lazy=True)
    checks = db.relationship('Check', backref='website', lazy=True)


class SlowResource(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(255), nullable=False)
    load_time = db.Column(db.Float, nullable=False)
    website_id = db.Column(db.Integer, db.ForeignKey('website.id'), nullable=False)


class Check(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(10), nullable=False)
    check_id = db.Column(db.String(50), nullable=False)
    label = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(10), nullable=False)
    detail = db.Column(db.Text)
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

    headers = result['headers']
    vitals = result['coreWebVitals']
    pagespeed = result['pagespeed'] or {}
    field_metrics = pagespeed.get('fieldMetrics', {})
    seo = result['seo']
    geo = result['geo']
    website = Website(
        url=url,
        load_time=result['loadTime'],
        ttfb=result['ttfb'],
        page_weight=result['pageWeight'],
        total_weight=result['totalWeight'],
        request_count=result['requestCount'],
        cache_control=headers.get('cacheControl'),
        content_encoding=headers.get('contentEncoding'),
        etag=headers.get('etag'),
        lcp=vitals.get('lcp'),
        cls=vitals.get('cls'),
        inp=vitals.get('inp'),
        pagespeed_score=pagespeed.get('performanceScore'),
        pagespeed_field_lcp=field_metrics.get('lcp'),
        pagespeed_field_cls=field_metrics.get('cls'),
        pagespeed_field_inp=field_metrics.get('inp'),
        seo_score=seo['score'],
        geo_score=geo['score'],
    )
    db.session.add(website)
    for resource in result['slowResources']:
        db.session.add(SlowResource(url=resource['url'], load_time=resource['loadTime'], website=website))
    for category, group in (('seo', seo), ('geo', geo)):
        for check in group['checks']:
            db.session.add(Check(
                category=category,
                check_id=check['id'],
                label=check['label'],
                status=check['status'],
                detail=check['detail'],
                website=website,
            ))
    db.session.commit()

    return jsonify(result)


if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    app.run(debug=True, port=8000)
