"""The privacy policy and the terms of service.

Both are written from what this app really does (what it stores, who receives data, how long things are kept), and the
parts that depend on how it is set up are filled in from the live configuration: the retention periods, and which
outside services are in use (OpenAI, PageSpeed Insights, TypeSafe's Jev, error monitoring, email). A service that is not configured is
not mentioned as one that receives data.

They are a plain-language starting point, not legal advice: the operator should have them reviewed for their own
country, and set LEGAL_OPERATOR_NAME and LEGAL_CONTACT_EMAIL so the pages say who is responsible and how to reach them.
"""
import os

from flask import Blueprint, render_template

import agent
import config
import jev
import mail

legal = Blueprint('legal', __name__)

LEGAL_UPDATED = '14 December 2026'  # change it whenever the wording changes


def _context():
    return {
        'updated': LEGAL_UPDATED,
        'operator': config.LEGAL_OPERATOR_NAME or 'the operator of this site',
        'operator_named': bool(config.LEGAL_OPERATOR_NAME),
        'contact': config.LEGAL_CONTACT_EMAIL,
        'uses_openai': agent.is_configured(),
        'uses_pagespeed': bool(os.environ.get('PAGESPEED_API_KEY')),
        'uses_jev': jev.is_configured(),
        'uses_monitoring': bool(os.environ.get('SENTRY_DSN', '').strip()),
        'sends_email': mail.is_configured(),
        'report_days': config.REPORT_RETENTION_DAYS,
        'history_days': config.WEBSITE_RETENTION_DAYS,
        'session_days': config.SESSION_DAYS,
        'backup_keep': config.BACKUP_KEEP if config.BACKUP_DIR else 0,
    }


@legal.route('/privacy', methods=['GET'])
def privacy():
    return render_template('privacy.html', **_context())


@legal.route('/terms', methods=['GET'])
def terms():
    return render_template('terms.html', **_context())
