import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy

import agent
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
    recommendations = db.relationship('Recommendation', backref='website', lazy=True)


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


class Recommendation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    priority = db.Column(db.Integer, nullable=False)
    issue = db.Column(db.String(255), nullable=False)
    impact = db.Column(db.Text)
    fix = db.Column(db.Text)
    website_id = db.Column(db.Integer, db.ForeignKey('website.id'), nullable=False)


@app.route('/', methods=['GET'])
def home():
    return render_template('index.html')


def _persist_analysis(url, result):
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

    recommendations = agent.generate_recommendations(url, result) or []
    for rec in recommendations:
        db.session.add(Recommendation(
            priority=rec.get('priority', 0),
            issue=str(rec.get('issue', ''))[:255],
            impact=rec.get('impact'),
            fix=rec.get('fix'),
            website=website,
        ))

    db.session.commit()
    return website, recommendations


@app.route('/analyze', methods=['POST'])
def analyze():
    url = request.get_json(silent=True) and request.get_json().get('param_name')
    if not url or not url.startswith(('http://', 'https://')):
        return jsonify({'error': 'Please provide a valid URL starting with http:// or https://'}), 400

    try:
        result = analyze_website(url)
    except requests.RequestException as exc:
        return jsonify({'error': f'Could not fetch URL: {exc}'}), 400

    _website, recommendations = _persist_analysis(url, result)
    result['recommendations'] = recommendations

    return jsonify(result)


def _get_latest_analysis(url):
    website = Website.query.filter_by(url=url).order_by(Website.id.desc()).first()
    if not website:
        return {'found': False, 'message': f'No stored analysis for {url}.'}

    return {
        'found': True,
        'url': website.url,
        'loadTime': website.load_time,
        'ttfb': website.ttfb,
        'lcp': website.lcp,
        'cls': website.cls,
        'inp': website.inp,
        'pagespeedScore': website.pagespeed_score,
        'seoScore': website.seo_score,
        'geoScore': website.geo_score,
        'checks': [
            {'category': c.category, 'id': c.check_id, 'label': c.label, 'status': c.status, 'detail': c.detail}
            for c in website.checks
        ],
        'recommendations': [
            {'priority': r.priority, 'issue': r.issue, 'impact': r.impact, 'fix': r.fix}
            for r in website.recommendations
        ],
    }


def _list_recent_analyses(limit=10):
    limit = max(1, min(int(limit or 10), 25))
    rows = Website.query.order_by(Website.id.desc()).limit(limit).all()
    return [
        {'url': w.url, 'seoScore': w.seo_score, 'geoScore': w.geo_score, 'pagespeedScore': w.pagespeed_score}
        for w in rows
    ]


@app.route('/ask', methods=['POST'])
def ask():
    question = (request.get_json(silent=True) or {}).get('question', '').strip()
    if not question:
        return jsonify({'error': 'Please provide a question.'}), 400

    answer = agent.answer_question(question, {
        'get_latest_analysis': _get_latest_analysis,
        'list_recent_analyses': _list_recent_analyses,
    })
    return jsonify({'answer': answer})


@app.route('/compare', methods=['POST'])
def compare():
    urls = (request.get_json(silent=True) or {}).get('urls', [])
    urls = [u.strip() for u in urls if isinstance(u, str) and u.strip()]
    if not 2 <= len(urls) <= 4:
        return jsonify({'error': 'Provide between 2 and 4 URLs to compare.'}), 400
    if not all(u.startswith(('http://', 'https://')) for u in urls):
        return jsonify({'error': 'Every URL must start with http:// or https://'}), 400

    results = []
    for url in urls:
        try:
            result = analyze_website(url)
        except requests.RequestException as exc:
            return jsonify({'error': f'Could not fetch {url}: {exc}'}), 400
        _website, recommendations = _persist_analysis(url, result)
        result['recommendations'] = recommendations
        results.append({'url': url, 'result': result})

    summary = agent.compare_websites([
        {
            'url': r['url'],
            'seoScore': r['result']['seo']['score'],
            'geoScore': r['result']['geo']['score'],
            'pagespeedScore': (r['result']['pagespeed'] or {}).get('performanceScore'),
            'loadTime': r['result']['loadTime'],
            'ttfb': r['result']['ttfb'],
        }
        for r in results
    ])

    return jsonify({'results': results, 'summary': summary})


if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    app.run(debug=True, port=8000)
