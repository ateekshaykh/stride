"""Structured (JSON) logging: off by default, on with LOG_FORMAT=json (the Docker image sets it)."""
import json
import logging
import sys

import pytest


def make_record(logger='myapp', level=logging.INFO, msg='hello %s', args=('world',), exc_info=None):
    return logging.LogRecord(logger, level, __file__, 1, msg, args, exc_info)


def test_basic_fields(appmod):
    record = make_record()
    payload = json.loads(appmod._JsonLogFormatter().format(record))
    assert payload['level'] == 'INFO'
    assert payload['logger'] == 'myapp'
    assert payload['message'] == 'hello world'  # %s already interpolated, same as plain-text logging
    assert payload['pid'] == record.process
    assert 'T' in payload['time']  # an ISO timestamp
    assert 'method' not in payload and 'userId' not in payload  # no request was in progress


def test_exception_info_is_included(appmod):
    try:
        raise ValueError('boom')
    except ValueError:
        record = make_record(level=logging.ERROR, msg='it broke', args=(), exc_info=sys.exc_info())
    payload = json.loads(appmod._JsonLogFormatter().format(record))
    assert 'ValueError: boom' in payload['exception']


def test_request_context_adds_method_and_path(appmod):
    with appmod.app.test_request_context('/tracked?x=1', method='POST'):
        payload = json.loads(appmod._JsonLogFormatter().format(make_record()))
    assert payload['method'] == 'POST' and payload['path'] == '/tracked'
    assert 'userId' not in payload  # nobody signed in


def test_signed_in_user_id_is_included(appmod, app_ctx):
    user, _claimed = app_ctx.create_user('alice@example.com', 'correct horse battery')
    with appmod.app.test_request_context('/'):
        from flask import session
        session['uid'] = user.id
        session['sv'] = user.session_token
        payload = json.loads(appmod._JsonLogFormatter().format(make_record()))
    assert payload['userId'] == user.id


@pytest.fixture
def isolated_logger():
    # A throwaway logger, never the real root: pytest's own log capture (caplog) depends on the
    # real root logger's handlers, which _configure_logging would otherwise replace for good.
    logger = logging.Logger('test-configure-logging')
    logger.setLevel(logging.WARNING)
    return logger


def test_plain_text_by_default(appmod, isolated_logger):
    appmod._configure_logging({}, root_logger=isolated_logger)
    assert isolated_logger.handlers == []  # untouched


@pytest.mark.parametrize('value', ['json', 'JSON', ' json '])
def test_log_format_json_switches_every_logger_to_json(appmod, isolated_logger, value):
    appmod._configure_logging({'LOG_FORMAT': value}, root_logger=isolated_logger)
    assert len(isolated_logger.handlers) == 1
    assert isinstance(isolated_logger.handlers[0].formatter, appmod._JsonLogFormatter)
    assert isolated_logger.level == logging.INFO


def test_other_log_format_values_leave_plain_text(appmod, isolated_logger):
    appmod._configure_logging({'LOG_FORMAT': 'text'}, root_logger=isolated_logger)
    assert isolated_logger.handlers == []
