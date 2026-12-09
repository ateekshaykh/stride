"""Retention, automatic backups, and the scheduler that runs them with the stalled-job sweep and the
tracked-URL crawls."""
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

import backup
import config
from core import app, db
from jobs import _fail_stalled_jobs
from models import (
    Check,
    Competitor,
    CompetitorSnapshot,
    Job,
    LoginSession,
    Recommendation,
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
    limiter,
)
from tracking import _run_due_scheduled_crawls


def _prune_old_data(now=None):
    """Deletes old jobs and very old analysis history so the database cannot grow forever.
    Finished reports (the shareable links, each holding a full result) are kept config.REPORT_RETENTION_DAYS;
    failed and stuck jobs only config.JOB_RETENTION_DAYS. Returns how many rows of each kind were removed.
    A retention of 0 days keeps that data."""
    now = now or _utcnow()
    removed = {'jobs': 0, 'analyses': 0}
    if config.JOB_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=config.JOB_RETENTION_DAYS)
        removed['jobs'] += (Job.query.filter(Job.created_at < cutoff, Job.status != 'done')
                            .delete(synchronize_session=False))
    if config.REPORT_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=config.REPORT_RETENTION_DAYS)
        removed['jobs'] += (Job.query.filter(Job.created_at < cutoff, Job.status == 'done')
                            .delete(synchronize_session=False))
    if config.WEBSITE_RETENTION_DAYS > 0:
        cutoff = now - timedelta(days=config.WEBSITE_RETENTION_DAYS)
        old_ids = db.session.query(Website.id).filter(Website.created_at < cutoff)
        for child in (SlowResource, Check, Recommendation):
            child.query.filter(child.website_id.in_(old_ids)).delete(synchronize_session=False)
        removed['analyses'] = Website.query.filter(Website.created_at < cutoff).delete(synchronize_session=False)
        CompetitorSnapshot.query.filter(CompetitorSnapshot.created_at < cutoff).delete(synchronize_session=False)
        old_runs = db.session.query(VisibilityRun.id).filter(VisibilityRun.created_at < cutoff)
        VisibilityAnswer.query.filter(VisibilityAnswer.run_id.in_(old_runs)).delete(synchronize_session=False)
        VisibilityRun.query.filter(VisibilityRun.created_at < cutoff).delete(synchronize_session=False)
    # Work that finished just after its account was deleted (a CLI delete-user or a self-service delete while an
    # analysis was running) belongs to nobody, and an account number can be reused, so it must not linger.
    existing = db.session.query(User.id)
    orphaned = Website.user_id.isnot(None) & Website.user_id.notin_(existing)
    orphan_ids = db.session.query(Website.id).filter(orphaned)
    for child in (SlowResource, Check, Recommendation):
        child.query.filter(child.website_id.in_(orphan_ids)).delete(synchronize_session=False)
    removed['analyses'] += Website.query.filter(orphaned).delete(synchronize_session=False)
    for model in (VisibilityAnswer, VisibilityRun, VisibilityQuestion, VisibilityBrand, CompetitorSnapshot, Competitor,
                  TrackedUrl, Job):   # children before what they hang from
        removed['jobs'] += (model.query.filter(model.user_id.isnot(None), model.user_id.notin_(existing))
                            .delete(synchronize_session=False))
    # Sessions nobody has used for as long as a cookie lasts can never be used again.
    idle = now - timedelta(days=config.SESSION_DAYS)
    LoginSession.query.filter(LoginSession.last_seen_at < idle).delete(synchronize_session=False)
    # Sign-ups whose link was never opened (or was, long ago) hold only a password hash and an address.
    SignupRequest.query.filter(SignupRequest.expires_at < now - timedelta(days=1)).delete(synchronize_session=False)
    db.session.commit()
    return removed


def _run_backup():
    """Makes an automatic backup if config.BACKUP_DIR is set and the newest one is more than about a day old.
    Checked every few hours, so a process that was down at the usual time catches up, and several processes
    sharing a database do not each make their own (the first to notice does, and the rest see it)."""
    if not config.BACKUP_DIR:
        return None
    with app.app_context():
        try:
            age = backup.newest_backup_age(config.BACKUP_DIR)
            if age is not None and age < config.BACKUP_MIN_AGE_HOURS * 3600:
                return None
            path = backup.create_backup(backup.database_path(db.engine), config.BACKUP_DIR, keep=config.BACKUP_KEEP)
            app.logger.info('Backed up the database to %s', path)
            return path
        except Exception:
            app.logger.exception('The scheduled backup failed')
            return None


def _run_prune():
    with app.app_context():
        try:
            _prune_old_data()
            limiter.prune()
        except Exception:
            db.session.rollback()
            app.logger.exception('Pruning old data failed')


def _run_fail_stalled():
    with app.app_context():
        try:
            _fail_stalled_jobs()
        except Exception:
            db.session.rollback()
            app.logger.exception('Checking for stalled jobs failed')


def _run_digests():
    import digest  # imported here: digest needs the tracking module, which needs this one's neighbours
    try:
        digest.run_due_digests()
    except Exception:
        db.session.rollback()
        app.logger.exception('Sending digests failed')


def _run_visibility():
    import visibility  # imported here, like the digest
    try:
        visibility.run_due_visibility()
    except Exception:
        db.session.rollback()
        app.logger.exception('The AI visibility checks failed')


def start_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(_run_due_scheduled_crawls, 'interval', minutes=60)
    scheduler.add_job(_run_prune, 'interval', hours=24)
    scheduler.add_job(_run_fail_stalled, 'interval', minutes=5)
    scheduler.add_job(_run_digests, 'interval', minutes=60)
    scheduler.add_job(_run_visibility, 'interval', minutes=60)
    if config.BACKUP_DIR:
        scheduler.add_job(_run_backup, 'interval', hours=6, next_run_time=datetime.now(UTC))
    scheduler.start()
    return scheduler
