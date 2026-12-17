"""The privacy policy and terms of service: public, tied to what the app really does, and linked from the pages people see first."""
import re

import pytest

import legal

PASSWORD = 'correct horse battery'


@pytest.fixture
def locked(client, app_ctx):
    app_ctx.create_user('alice@example.com', PASSWORD)  # an account exists, so everything else needs a sign-in
    return client


@pytest.mark.parametrize('path', ['/privacy', '/terms'])
def test_the_legal_pages_open_without_signing_in(locked, path):
    response = locked.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'Last updated {legal.LEGAL_UPDATED}' in html
    scripts = re.findall(r'<script\b([^>]*)>(.*?)</script>', html, re.S)
    assert all('src=' in attributes and not body.strip() for attributes, body in scripts)  # the Content-Security-Policy forbids inline scripts


def test_the_operator_named_in_the_configuration_appears_on_both_pages(locked, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'LEGAL_OPERATOR_NAME', 'Acme Ltd')
    monkeypatch.setattr(app_ctx.config, 'LEGAL_CONTACT_EMAIL', 'legal@acme.example')
    for path in ('/privacy', '/terms'):
        html = locked.get(path).get_data(as_text=True)
        assert 'Acme Ltd' in html and 'mailto:legal@acme.example' in html


def test_without_configuration_the_pages_still_make_sense(locked):
    html = locked.get('/privacy').get_data(as_text=True)
    assert 'the operator of this site' in html and 'mailto:' not in html


def test_the_privacy_policy_only_names_the_services_that_are_in_use(locked, monkeypatch):
    plain = locked.get('/privacy').get_data(as_text=True)
    assert 'OpenAI' not in plain and 'PageSpeed' not in plain and 'error-monitoring' not in plain
    assert 'No outside service receives your data' in plain
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    monkeypatch.setenv('PAGESPEED_API_KEY', 'k')
    monkeypatch.setenv('SENTRY_DSN', 'https://k@sentry.example/1')
    full = locked.get('/privacy').get_data(as_text=True)
    assert '<strong>OpenAI</strong>' in full and 'PageSpeed Insights' in full and 'error-monitoring service' in full
    assert 'No outside service receives your data' not in full


def test_the_privacy_policy_names_typesafe_only_when_jev_is_in_use(locked, monkeypatch):
    assert 'TypeSafe' not in locked.get('/privacy').get_data(as_text=True)
    monkeypatch.setenv('TYPESAFE_API_KEY', 'k')
    html = locked.get('/privacy').get_data(as_text=True)
    assert '<strong>TypeSafe AI</strong>' in html and 'No outside service receives your data' not in html


def test_the_retention_periods_come_from_the_configuration(locked, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'REPORT_RETENTION_DAYS', 11)
    monkeypatch.setattr(app_ctx.config, 'WEBSITE_RETENTION_DAYS', 222)
    html = locked.get('/privacy').get_data(as_text=True)
    assert 'Finished reports: 11 days' in html and 'Analysis history: 222 days' in html


def test_what_the_policy_promises_about_deletion_and_export_exists(locked):
    html = locked.get('/privacy').get_data(as_text=True)
    assert '/account/export' not in html  # described, not linked: the page is public
    paths = {rule.rule for rule in locked.application.url_map.iter_rules()}
    assert {'/account/export', '/account/delete'} <= paths


def test_the_landing_page_and_login_page_link_to_both(locked):
    for path in ('/', '/login'):
        html = locked.get(path).get_data(as_text=True)
        assert 'href="/privacy"' in html and 'href="/terms"' in html, path


def test_opening_sign_up_without_naming_the_operator_warns(app_ctx, monkeypatch):
    import app as appmod
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setattr(app_ctx.config, 'LEGAL_OPERATOR_NAME', '')
    assert any('LEGAL_OPERATOR_NAME' in w for w in appmod.signup_warnings())
    monkeypatch.setattr(app_ctx.config, 'LEGAL_OPERATOR_NAME', 'Acme')
    monkeypatch.setattr(app_ctx.config, 'LEGAL_CONTACT_EMAIL', 'a@acme.example')
    assert not any('LEGAL_OPERATOR_NAME' in w for w in appmod.signup_warnings())
