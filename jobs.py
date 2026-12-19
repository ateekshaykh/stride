"""Background analysis: running Analyze and Compare jobs, saving their results, and keeping track of
jobs that were interrupted by a restart."""
import contextlib
import functools
import json
import logging
import os
import secrets
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import timedelta
from urllib.parse import urlsplit

import requests
from sqlalchemy import func, or_
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError

import agent
import config
import performance_analyzer
from accounts import _current_user_id
from core import app, db
from models import Check, Job, Recommendation, SlowResource, User, Website, _utcnow
from performance_analyzer import SiteBlockedError

executor = ThreadPoolExecutor(max_workers=2)


def _friendly_error(exc):
    """A sentence a user can act on, instead of a raw requests/urllib3 exception string."""
    if isinstance(exc, SiteBlockedError):
        return str(exc)
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f'The site returned HTTP {exc.response.status_code}.'
    if isinstance(exc, requests.Timeout):
        return 'The site did not respond in time.'
    if isinstance(exc, requests.ConnectionError):
        return 'Could not connect to the site.'
    return 'The site could not be fetched.'


INTERRUPTED_MESSAGE = ('This analysis was interrupted (the server restarted or stopped responding while it ran). '
                       'Please run it again.')

# Jobs this process has accepted and not finished. If the process is told to stop, these are the ones whose
# work is about to be lost, so they can be failed at once instead of being left "running".
_jobs_in_flight = set()
_jobs_in_flight_lock = threading.Lock()


def _expect_job(job_id):
    with _jobs_in_flight_lock:
        _jobs_in_flight.add(job_id)


def _job_finished(job_id):
    with _jobs_in_flight_lock:
        _jobs_in_flight.discard(job_id)


def _fail_stalled_jobs(now=None):
    """Marks jobs nobody is working on any more as failed, so the page and shared links stop saying
    "running". A job counts as dead when it has shown no sign of life (no progress, no change at all) for
    config.JOB_STALL_MINUTES (config.JOB_QUEUE_MINUTES if it never started). It is one UPDATE, so several processes can
    run it at once, and a job another process is really working on is left alone because it keeps moving."""
    now = now or _utcnow()
    last_sign = func.coalesce(Job.updated_at, Job.created_at)
    stalled = or_(
        (Job.status == 'running') & (last_sign < now - timedelta(minutes=config.JOB_STALL_MINUTES)),
        (Job.status == 'queued') & (last_sign < now - timedelta(minutes=config.JOB_QUEUE_MINUTES)),
    )
    count = (Job.query.filter(stalled)
             .update({'status': 'error', 'error': INTERRUPTED_MESSAGE, 'stage': None, 'finished_at': now,
                      'updated_at': now}, synchronize_session=False))
    db.session.commit()
    if count:
        app.logger.warning('Marked %s stalled job(s) as interrupted', count)
    return count


def interrupt_my_jobs():
    """Fails, right now, every job this process has accepted and not finished. Used when the process is
    told to stop (a deploy, `docker stop`), so people see the failure at once, not when the sweep notices."""
    with _jobs_in_flight_lock:
        ids = list(_jobs_in_flight)
    if not ids:
        return 0
    now = _utcnow()
    with app.app_context():
        count = (Job.query.filter(Job.id.in_(ids), Job.status.in_(('queued', 'running')))
                 .update({'status': 'error', 'error': INTERRUPTED_MESSAGE, 'stage': None, 'finished_at': now,
                          'updated_at': now}, synchronize_session=False))
        db.session.commit()
    return count


def shutdown_now(exit_process=os._exit):
    """What to do when the process is told to stop (SIGTERM from `docker stop` or a deploy): fail the jobs this
    process was running, so people are told straight away, send any pending error reports, and exit. It does
    not wait for running analyses, which Docker would kill after its grace period anyway."""
    try:
        interrupted = interrupt_my_jobs()
        if interrupted:
            app.logger.warning('Shutting down; %s running job(s) marked as interrupted', interrupted)
    except Exception:
        app.logger.exception('Could not mark running jobs as interrupted while shutting down')
    with contextlib.suppress(Exception):  # monitoring is optional and must not hold up a shutdown
        import sentry_sdk
        sentry_sdk.flush(timeout=2)
    logging.shutdown()
    exit_process(0)


def _job_progress(job, prefix=''):
    """Returns a callback that records what a running job is doing, for the UI to show."""
    def report(stage):
        job.stage = (prefix + stage)[:200]
        db.session.commit()
    return report


class AccountDeleted(Exception):
    """The account this work belongs to was deleted while it ran; the result is thrown away, not saved."""


def _persist_analysis(url, result, progress=None, report_id=None, user_id=None):
    if user_id is not None and db.session.get(User, user_id) is None:
        raise AccountDeleted
    headers = result['headers']
    vitals = result['coreWebVitals']
    pagespeed = result['pagespeed'] or {}
    field_metrics = pagespeed.get('fieldMetrics', {})
    seo = result['seo']
    geo = result['geo']
    website = Website(
        url=url,
        report_id=report_id,
        user_id=user_id,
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
        a11y_score=(result.get('a11y') or {}).get('score'),
        network_json=json.dumps(result['network']) if result.get('network') else None,
        problem_json=json.dumps(result['pageProblem']) if result.get('pageProblem') else None,
    )
    db.session.add(website)
    for resource in result['slowResources']:
        db.session.add(SlowResource(url=resource['url'], load_time=resource['loadTime'], website=website))
    for category, group in (('seo', seo), ('geo', geo), ('a11y', result.get('a11y') or {'checks': []}),
                            ('content', result.get('content') or {'checks': []})):
        for check in group['checks']:
            db.session.add(Check(
                category=category,
                check_id=check['id'],
                label=check['label'],
                status=check['status'],
                detail=check['detail'],
                website=website,
            ))

    if progress:
        progress('Writing recommendations')
    if result.get('pageProblem'):  # advice on improving an error page or a sign-in form would be beside the point
        recommendations, result['recommendationsStatus'] = [], 'page_problem'
    else:
        recommendations = agent.generate_recommendations(url, result) or []
        result['recommendationsStatus'] = agent.last_status()  # why there are none, if the AI could not be asked or did not answer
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


def ignoring_deleted_rows(work):
    """Background work whose job (or tracked URL) is deleted while it runs, because its account was, stops
    quietly: there is nobody left to tell, and the database no longer has the row to update."""
    @functools.wraps(work)
    def run(*args, **kwargs):
        try:
            return work(*args, **kwargs)
        except (ObjectDeletedError, StaleDataError):
            db.session.rollback()
            app.logger.info('Dropped %s: its account was deleted while it ran', work.__name__)
    return run


@ignoring_deleted_rows
def _run_analyze_job(job_id, url):
    try:
        _do_analyze_job(job_id, url)
    finally:
        _job_finished(job_id)


def _do_analyze_job(job_id, url):
    with app.app_context():
        job = db.session.get(Job, job_id)
        if job is None:  # its account was deleted while it waited
            return
        job.status = 'running'
        db.session.commit()
        progress = _job_progress(job)
        owner_id, report_id = job.user_id, job.public_id  # read now: the row is gone if the account is deleted
        try:
            result = performance_analyzer.analyze_website(url, allow_partial=True, progress=progress)
            result['url'] = url
            result['analyzedAt'] = _utcnow().isoformat()
            # Partial results (site blocked our scanner) are shown but not stored: they
            # are not comparable to full runs and would trip score-drop alerts.
            if not result.get('partial'):
                _website, recommendations = _persist_analysis(url, result, progress, report_id=report_id, user_id=owner_id)
                result['recommendations'] = recommendations
            job.result_data = json.dumps(result, default=str)
            job.status = 'done'
        except AccountDeleted:
            db.session.rollback()
            return
        except requests.RequestException as exc:
            db.session.rollback()
            job.status = 'error'
            job.error = _friendly_error(exc)
        except Exception as exc:
            app.logger.exception('Analyze job %s for %s failed', job_id, url)
            db.session.rollback()
            job.status = 'error'
            job.error = str(exc)
        job.stage = None
        job.finished_at = _utcnow()
        db.session.commit()


def _saving_progress(label, show_progress):
    """A progress callback that names the site being saved. A function of its own so each call gets
    its own label (a closure inside the loop would see only the last one)."""
    return lambda stage: show_progress(f'{label}: {stage}')


def _analyze_sites(job, urls):
    """Analyzes the sites a few at a time and returns one entry per URL, in the order given.

    Only the worker threads fetch and measure; everything that touches the database (progress,
    saving results) stays on this thread, because a database session is not thread safe."""
    owner_id = job.user_id  # read now: the row is gone if the account is deleted
    stages = {}  # url index -> what that site is doing now; written by worker threads
    stages_lock = threading.Lock()
    finished = set()
    shown = [None]

    def show_progress(extra=None):
        with stages_lock:
            parts = [stages[i] for i in sorted(stages) if i not in finished]
        text = ' | '.join(parts + ([extra] if extra else []))[:200]
        if text and text != shown[0]:
            shown[0] = text
            job.stage = text
            db.session.commit()

    def analyze_one(index, url):
        host = urlsplit(url).hostname

        def report(stage):
            with stages_lock:
                stages[index] = f'Site {index + 1} of {len(urls)} ({host}): {stage}'

        try:
            return performance_analyzer.analyze_website(url, allow_partial=True, progress=report)
        except requests.RequestException as exc:
            return exc  # handed back rather than raised: one site we cannot read must not sink the rest

    results = [None] * len(urls)
    pool = ThreadPoolExecutor(max_workers=max(1, min(config.COMPARE_PARALLELISM, len(urls))))
    try:
        futures = {pool.submit(analyze_one, index, url): index for index, url in enumerate(urls)}
        pending = set(futures)
        while pending:
            done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
            for future in done:
                index = futures[future]
                url = urls[index]
                finished.add(index)
                outcome = future.result()  # an unexpected failure ends the whole job, as it always did
                if isinstance(outcome, requests.RequestException):
                    results[index] = {'url': url, 'error': _friendly_error(outcome)}
                    continue
                if not outcome.get('partial'):
                    label = f'Site {index + 1} of {len(urls)} ({urlsplit(url).hostname})'
                    _website, recommendations = _persist_analysis(
                        url, outcome, _saving_progress(label, show_progress), user_id=owner_id)
                    outcome['recommendations'] = recommendations
                results[index] = {'url': url, 'result': outcome}
            show_progress()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # on failure, stop starting sites we no longer need
    return results


@ignoring_deleted_rows
def _run_compare_job(job_id, urls):
    try:
        _do_compare_job(job_id, urls)
    finally:
        _job_finished(job_id)


def _do_compare_job(job_id, urls):
    with app.app_context():
        job = db.session.get(Job, job_id)
        if job is None:  # its account was deleted while it waited
            return
        job.status = 'running'
        db.session.commit()
        try:
            results = _analyze_sites(job, urls)

            analyzed = [r for r in results if 'result' in r]
            if not analyzed:
                details = ' '.join(f"{r['url']}: {r['error']}" for r in results)
                raise RuntimeError(f'None of the sites could be analyzed. {details}')

            summary, summary_status = None, None
            if len(analyzed) >= 2:  # a single site has nothing to be compared with
                job.stage = 'Writing the comparison'
                db.session.commit()
                summary = agent.compare_websites([_compare_entry(r) for r in results])
                summary_status = agent.last_status()
            job.result_data = json.dumps({'results': results, 'summary': summary, 'summaryStatus': summary_status}, default=str)
            job.status = 'done'
        except AccountDeleted:
            db.session.rollback()
            return
        except Exception as exc:
            app.logger.exception('Compare job %s for %s failed', job_id, urls)
            db.session.rollback()
            job.status = 'error'
            job.error = str(exc)
        job.stage = None
        job.finished_at = _utcnow()
        db.session.commit()


def _compare_entry(entry):
    """One site as the comparison summary should see it, including honesty about gaps."""
    if 'error' in entry:
        return {'url': entry['url'], 'unavailable': entry['error']}
    result = entry['result']
    summary = {
        'url': entry['url'],
        'seoScore': result['seo']['score'],
        'geoScore': result['geo']['score'],
        'pagespeedScore': (result['pagespeed'] or {}).get('performanceScore'),
        'loadTime': result['loadTime'],
        'ttfb': result['ttfb'],
    }
    if result.get('partial'):
        summary['partial'] = 'the site blocked our scanner; only some metrics are available'
    if result.get('pageProblem'):
        summary['problem'] = result['pageProblem']['message']
    return summary


def _new_job(job_type, url=None):
    job = Job(job_type=job_type, status='queued', public_id=secrets.token_urlsafe(9), url=url,
              user_id=_current_user_id())
    db.session.add(job)
    db.session.commit()
    return job


def _job_ref(job):
    return {'jobId': job.id, 'reportId': job.public_id, 'status': job.status}


def _is_complete(result):
    """Whether an analysis is worth showing again instead of re-running. A partial result (the site
    blocked our scanner), one where PageSpeed failed, or one whose AI service was unavailable might come out whole on
    the next try, so those are never reused."""
    if result.get('partial') or result.get('pageProblem'):  # a sign-in wall or an outage may be gone on the next try
        return False
    if result.get('recommendationsStatus') == agent.UNAVAILABLE:  # the AI service failed; the next try may work
        return False
    pagespeed = result.get('pagespeed')
    return not (isinstance(pagespeed, dict) and pagespeed.get('error'))


def _recent_analysis(url):
    """A complete analysis of this exact URL from the last few minutes, if there is one."""
    if config.ANALYSIS_CACHE_MINUTES <= 0:
        return None
    cutoff = _utcnow() - timedelta(minutes=config.ANALYSIS_CACHE_MINUTES)
    candidates = (Job.query
                  .filter(Job.job_type == 'analyze', Job.url == url, Job.status == 'done', Job.finished_at > cutoff,
                          Job.user_id == _current_user_id())
                  .order_by(Job.id.desc()).limit(5).all())
    for job in candidates:
        try:
            if _is_complete(json.loads(job.result_data or '{}')):
                return job
        except ValueError:
            continue
    return None


def _job_payload(job):
    response = {**_job_ref(job), 'type': job.job_type}
    if job.status in ('queued', 'running') and job.stage:
        response['stage'] = job.stage
    if job.status == 'done':
        response['result'] = json.loads(job.result_data)
        if config.REPORT_RETENTION_DAYS > 0:  # when the link stops working, so the page can say so
            response['expiresAt'] = ((job.created_at or _utcnow()) + timedelta(days=config.REPORT_RETENTION_DAYS)).isoformat()
    elif job.status == 'error':
        response['error'] = job.error
    return response
