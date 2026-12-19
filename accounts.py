"""Who is signed in, and creating, re-passwording and deleting accounts (used by the sign-in pages and manage.py)."""
import hashlib
import hmac
import json
import secrets
from datetime import timedelta

from flask import has_request_context, request, session
from werkzeug.security import generate_password_hash

import backup
import config
import mail
import totp
from core import app, db
from models import (
    Check,
    Competitor,
    CompetitorSnapshot,
    DigestSetting,
    Job,
    LoginSession,
    PasswordReset,
    RateHit,
    Recommendation,
    RecoveryCode,
    SignupRequest,
    SlowResource,
    TrackedUrl,
    User,
    VisibilityAnswer,
    VisibilityBrand,
    VisibilityQuestion,
    VisibilityRun,
    Website,
    _utcnow,
)


def _current_user():
    """The signed-in account for this request, or None."""
    if not has_request_context():
        return None
    # Cached on the request (not on flask.g, which outlives a request when an app context is already open).
    if 'wpa.user' not in request.environ:
        request.environ['wpa.user'] = None
        request.environ['wpa.session'] = None
        row = db.session.get(LoginSession, session['sid']) if isinstance(session.get('sid'), int) else None
        if row is not None and hmac.compare_digest(_hash_secret(str(session.get('sv', ''))), row.token_hash):
            now = _utcnow()
            if row.last_seen_at and now - row.last_seen_at > timedelta(days=config.SESSION_DAYS):
                db.session.delete(row)  # idle for longer than a cookie lasts
                db.session.commit()
            else:
                user = db.session.get(User, row.user_id)
                if user:
                    request.environ['wpa.user'] = user
                    request.environ['wpa.session'] = row
                    if not row.last_seen_at or now - row.last_seen_at > SEEN_UPDATE_INTERVAL:
                        row.last_seen_at = now  # not on every request: that would be a write per page view
                        db.session.commit()
    return request.environ['wpa.user']


def current_session_id():
    """The LoginSession of this request, or None."""
    _current_user()
    row = request.environ.get('wpa.session') if has_request_context() else None
    return row.id if row else None


def _current_user_id():
    user = _current_user()
    return user.id if user else None


def _auth_enabled():
    # Open sign-up means strangers can reach the app, so it is never left open to people with no account.
    return config.REQUIRE_LOGIN or config.OPEN_SIGNUP or db.session.query(User.id).first() is not None


def signup_available():
    """Whether the sign-up page can work: it is switched on, and email can go out to confirm addresses."""
    return config.OPEN_SIGNUP and mail.is_configured()


def _is_authenticated():
    return not _auth_enabled() or _current_user() is not None


def normalize_email(email):
    return (email or '').strip().lower()


def _hash_secret(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


# How stale last_seen_at may get before a request refreshes it.
SEEN_UPDATE_INTERVAL = timedelta(minutes=5)


def _signed_in_as(user):
    session.clear()  # a fresh session, so nothing from before the login carries over
    secret = secrets.token_hex(32)
    row = LoginSession(user_id=user.id, token_hash=_hash_secret(secret),
                       user_agent=(request.headers.get('User-Agent') or '')[:200] or None)
    db.session.add(row)
    db.session.commit()
    session['sid'] = row.id
    session['sv'] = secret
    session.permanent = True
    request.environ.pop('wpa.user', None)  # the answer for this request may have been cached before the login


def revoke_sessions(user_id, keep=None):
    """Signs the account out of every device (except the one session `keep`, if given). Returns how many ended."""
    query = LoginSession.query.filter(LoginSession.user_id == user_id)
    if keep is not None:
        query = query.filter(LoginSession.id != keep)
    count = query.delete(synchronize_session='fetch')  # also forgets the deleted objects this session holds
    db.session.commit()
    return count


def end_session(session_id, user_id):
    """Ends one of this account's sessions (never another account's). Returns whether there was one."""
    count = (LoginSession.query.filter(LoginSession.id == session_id, LoginSession.user_id == user_id)
             .delete(synchronize_session='fetch'))
    db.session.commit()
    return count == 1


def describe_device(user_agent):
    """A short, human name for a browser's User-Agent string, such as 'Chrome on Windows'."""
    ua = user_agent or ''
    browser = next((name for marker, name in (('Edg/', 'Edge'), ('OPR/', 'Opera'), ('Firefox/', 'Firefox'),
                                              ('Chrome/', 'Chrome'), ('Safari/', 'Safari')) if marker in ua), None)
    system = next((name for marker, name in (('Windows', 'Windows'), ('Android', 'Android'), ('iPhone', 'iOS'),
                                             ('iPad', 'iOS'), ('Mac OS X', 'macOS'), ('Linux', 'Linux'))
                   if marker in ua), None)
    if browser and system:
        return f'{browser} on {system}'
    return browser or system or 'Unknown device'


# ---- two-factor sign-in (see totp.py)

def two_factor_enabled(user):
    return user.totp_secret is not None


def verify_second_factor(user, code):
    """Whether this is a good authenticator code or an unused recovery code for the account. A good code is
    spent (an authenticator code cannot be replayed, a recovery code works once). Commits when it succeeds."""
    step = totp.verify(user.totp_secret, code, user.totp_last_step) if user.totp_secret else None
    if step is not None:
        user.totp_last_step = step
        db.session.commit()
        return True
    wanted = totp.hash_recovery_code(code)
    if totp.normalize_recovery_code(code):
        spare = RecoveryCode.query.filter_by(user_id=user.id, code_hash=wanted, used_at=None).first()
        if spare is not None:
            spare.used_at = _utcnow()
            db.session.commit()
            return True
    return False


def issue_recovery_codes(user):
    """Replaces the account's recovery codes with a fresh set and returns the codes themselves, which are
    shown once: only their hashes are kept."""
    RecoveryCode.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    codes = totp.new_recovery_codes()
    for code in codes:
        db.session.add(RecoveryCode(user_id=user.id, code_hash=totp.hash_recovery_code(code)))
    db.session.commit()
    return codes


def recovery_codes_left(user):
    return RecoveryCode.query.filter_by(user_id=user.id, used_at=None).count()


def turn_off_two_factor(user):
    user.totp_secret = None
    user.totp_last_step = None
    RecoveryCode.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    db.session.commit()


# ---- account management (used by manage.py; needs an app context)

class AccountError(ValueError):
    """A request the account commands refuse, with a message fit to show."""


def create_user(email, password):
    """Adds an account. The first one also takes over everything made while the app was open and
    single-user, so existing tracked URLs, history and reports are not orphaned."""
    email = normalize_email(email)
    if '@' not in email or ' ' in email or len(email) > 255:
        raise AccountError('That does not look like an email address.')
    if len(password) < config.MIN_PASSWORD_LENGTH:
        raise AccountError(f'Use a password of at least {config.MIN_PASSWORD_LENGTH} characters.')
    if User.query.filter_by(email=email).first():
        raise AccountError(f'{email} already has an account.')
    is_first = db.session.query(User.id).first() is None
    user = User(email=email, password_hash=generate_password_hash(password))
    db.session.add(user)
    db.session.flush()
    claimed = 0
    if is_first:
        for model in (Website, TrackedUrl, Job):
            claimed += model.query.filter(model.user_id.is_(None)).update({'user_id': user.id}, synchronize_session=False)
        for model in (Competitor, CompetitorSnapshot, VisibilityBrand, VisibilityQuestion, VisibilityRun,
                      VisibilityAnswer):   # not counted as analysis records
            model.query.filter(model.user_id.is_(None)).update({'user_id': user.id}, synchronize_session=False)
    db.session.commit()
    return user, claimed


def set_user_password(email, password):
    user = User.query.filter_by(email=normalize_email(email)).first()
    if not user:
        raise AccountError(f'No account for {email}.')
    if len(password) < config.MIN_PASSWORD_LENGTH:
        raise AccountError(f'Use a password of at least {config.MIN_PASSWORD_LENGTH} characters.')
    user.password_hash = generate_password_hash(password)
    revoke_sessions(user.id)  # signs the account out everywhere
    PasswordReset.query.filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)) \
        .update({'used_at': _utcnow()}, synchronize_session=False)
    db.session.commit()


def delete_user(email):
    """Removes the account and everything it owns. Returns how many analyses were deleted."""
    user = User.query.filter_by(email=normalize_email(email)).first()
    if not user:
        raise AccountError(f'No account for {email}.')
    return delete_account(user)


def would_leave_the_app_open(user):
    """Whether deleting this account would leave no account at all while nothing else requires a login, which
    turns the app back into the open single-user one that anyone who reaches it can use."""
    others = db.session.query(User.id).filter(User.id != user.id).first()
    return others is None and not (config.REQUIRE_LOGIN or config.OPEN_SIGNUP)


def delete_account(user, record=True):
    """Removes this account and everything it owns, including the reports it shared (their links stop
    working). Returns how many analyses were deleted. The deletion is noted in a log beside the database
    (see backup.py) so that restoring an older backup can remove the account again."""
    email = user.email
    owned = db.session.query(Website.id).filter(Website.user_id == user.id)
    for child in (SlowResource, Check, Recommendation):
        child.query.filter(child.website_id.in_(owned)).delete(synchronize_session=False)
    analyses = Website.query.filter(Website.user_id == user.id).delete(synchronize_session=False)
    TrackedUrl.query.filter(TrackedUrl.user_id == user.id).delete(synchronize_session=False)
    Job.query.filter(Job.user_id == user.id).delete(synchronize_session=False)
    PasswordReset.query.filter(PasswordReset.user_id == user.id).delete(synchronize_session=False)
    LoginSession.query.filter(LoginSession.user_id == user.id).delete(synchronize_session=False)
    RecoveryCode.query.filter(RecoveryCode.user_id == user.id).delete(synchronize_session=False)
    DigestSetting.query.filter(DigestSetting.user_id == user.id).delete(synchronize_session=False)
    CompetitorSnapshot.query.filter(CompetitorSnapshot.user_id == user.id).delete(synchronize_session=False)
    Competitor.query.filter(Competitor.user_id == user.id).delete(synchronize_session=False)
    for model in (VisibilityAnswer, VisibilityRun, VisibilityQuestion, VisibilityBrand):
        model.query.filter(model.user_id == user.id).delete(synchronize_session=False)
    SignupRequest.query.filter(SignupRequest.email == user.email).delete(synchronize_session=False)
    # Rate-limit counters are keyed by account number, which a later account may reuse.
    db.session.execute(RateHit.delete().where(RateHit.c.key.like(f'%:user{user.id}')))
    db.session.delete(user)
    db.session.commit()
    if record:
        _forget_in_copies(email)
    return analyses


def _forget_in_copies(email):
    """Notes the deletion in the erasure log and removes the account from the existing backups and restore safety
    copies. Neither can undo the deletion, so a failure is logged for the operator rather than raised."""
    log = backup.erasure_log_path(db.engine, config.ERASURE_LOG)
    if log:
        try:
            backup.record_erasure(log, email, _utcnow())
        except OSError:
            app.logger.exception('Could not write the erasure log %s: restoring an older backup could bring a deleted '
                                 'account back', log)
    else:
        app.logger.warning('No erasure log for this database (set ERASURE_LOG): restoring an older backup could bring '
                           'a deleted account back')
    try:
        database = backup.database_path(db.engine)
    except backup.BackupError:
        database = None  # only SQLite files can be scrubbed; other databases are backed up with their own tools
    scrubbed, failed = backup.scrub_copies(email, database, config.BACKUP_DIR)
    for path, reason in failed:
        app.logger.error('Could not remove a deleted account from the backup %s (%s): it still holds that data', path, reason)
    if scrubbed:
        app.logger.info('Removed a deleted account from %d backup file(s)', scrubbed)


def reapply_erasures(log):
    """After a restore: deletes every account the log says was deleted since it was created. Returns how many."""
    erasures = backup.read_erasures(log)
    removed = 0
    for user in User.query.all():
        if backup.was_erased(erasures, user.email, user.created_at):
            delete_account(user, record=False)
            removed += 1
    return removed


def _iso(moment):
    return moment.isoformat() if moment else None


def _competitors_export(user):
    result = []
    for competitor in Competitor.query.filter_by(user_id=user.id).order_by(Competitor.id):
        tracked = db.session.get(TrackedUrl, competitor.tracked_id)
        snapshots = (CompetitorSnapshot.query.filter_by(competitor_id=competitor.id)
                     .order_by(CompetitorSnapshot.id).all())
        result.append({
            'url': competitor.url, 'comparedWith': tracked.url if tracked else None,
            'snapshots': [{'analyzedAt': _iso(s.created_at), 'seoScore': s.seo_score, 'geoScore': s.geo_score,
                           'pagespeedScore': s.pagespeed_score} for s in snapshots]})
    return result


def _visibility_export(user):
    result = []
    for brand in VisibilityBrand.query.filter_by(user_id=user.id).order_by(VisibilityBrand.id):
        answers = VisibilityAnswer.query.filter_by(brand_id=brand.id).order_by(VisibilityAnswer.id).all()
        runs = VisibilityRun.query.filter_by(brand_id=brand.id).order_by(VisibilityRun.id).all()
        result.append({
            'name': brand.name, 'website': brand.url, 'otherNames': (brand.aliases or '').split('\n') if brand.aliases else [],
            'questions': [q.text for q in VisibilityQuestion.query.filter_by(brand_id=brand.id).order_by(VisibilityQuestion.id)],
            'runs': [{'askedAt': _iso(run.created_at), 'asked': run.asked, 'answered': run.answered, 'named': run.mentioned,
                      'answers': [{'question': a.question, 'answer': a.answer, 'error': a.error, 'named': a.mentioned,
                                   'sources': a.sources_json, 'others': a.others_json, 'otherRoles': a.others_roles_json,
                                   'yourPage': a.page_json, 'howNamed': a.role_json}
                                  for a in answers if a.run_id == run.id]} for run in runs]})
    return result


def _budget_export(tracked):
    try:
        return json.loads(tracked.budget_json) if tracked.budget_json else None
    except ValueError:
        return None


def _digest_export(user):
    setting = DigestSetting.query.filter_by(user_id=user.id).first()
    if setting is None:
        return None
    return {'frequency': setting.frequency, 'byEmail': setting.by_email, 'webhookUrl': setting.webhook_url,
            'lastSentAt': _iso(setting.last_sent_at)}


def export_account(user):
    """Everything this app holds about one account, as plain data: the account itself (never its password hash
    or session token), every saved analysis with its checks and recommendations, tracked URLs and reports."""
    analyses = []
    for site in Website.query.filter_by(user_id=user.id).order_by(Website.id):
        analyses.append({
            'url': site.url,
            'analyzedAt': _iso(site.created_at),
            'loadTime': site.load_time,
            'ttfb': site.ttfb,
            'pageWeight': site.page_weight,
            'totalWeight': site.total_weight,
            'requestCount': site.request_count,
            'cacheControl': site.cache_control,
            'contentEncoding': site.content_encoding,
            'etag': site.etag,
            'lcp': site.lcp,
            'cls': site.cls,
            'inp': site.inp,
            'pagespeedScore': site.pagespeed_score,
            'pagespeedFieldLcp': site.pagespeed_field_lcp,
            'pagespeedFieldCls': site.pagespeed_field_cls,
            'pagespeedFieldInp': site.pagespeed_field_inp,
            'seoScore': site.seo_score,
            'geoScore': site.geo_score,
            'a11yScore': site.a11y_score,
            'reportId': site.report_id,
            'pageProblem': site.problem,
            'slowResources': [{'url': r.url, 'loadTime': r.load_time} for r in site.slow_resources],
            'network': json.loads(site.network_json) if site.network_json else None,
            'checks': [{'category': c.category, 'id': c.check_id, 'label': c.label, 'status': c.status,
                        'detail': c.detail} for c in site.checks],
            'recommendations': [{'priority': r.priority, 'issue': r.issue, 'impact': r.impact, 'fix': r.fix}
                                for r in site.recommendations],
        })
    tracked = [{'url': t.url, 'frequency': t.frequency, 'webhookUrl': t.webhook_url,
                'lastRunAt': _iso(t.last_run_at), 'lastStatus': t.last_status, 'lastError': t.last_error,
                'createdAt': _iso(t.created_at), 'budget': _budget_export(t)}
               for t in TrackedUrl.query.filter_by(user_id=user.id).order_by(TrackedUrl.id)]
    reports = []
    for job in Job.query.filter_by(user_id=user.id).order_by(Job.id):
        try:
            result = json.loads(job.result_data) if job.result_data else None
        except ValueError:
            result = None
        reports.append({'reportId': job.public_id, 'type': job.job_type, 'url': job.url, 'status': job.status,
                        'error': job.error, 'createdAt': _iso(job.created_at), 'finishedAt': _iso(job.finished_at),
                        'result': result})
    return {
        'exportedAt': _iso(_utcnow()),
        'account': {'email': user.email, 'createdAt': _iso(user.created_at)},
        'analyses': analyses,
        'trackedUrls': tracked,
        'competitors': _competitors_export(user),
        'aiVisibility': _visibility_export(user),
        'digest': _digest_export(user),
        'reports': reports,
    }
