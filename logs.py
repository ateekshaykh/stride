"""Structured (JSON) logging, switched on with LOG_FORMAT=json."""
import json
import logging
import os
from datetime import UTC, datetime

from flask import has_request_context, request


class _JsonLogFormatter(logging.Formatter):
    """One JSON object per line, so logs from several processes sharing one stdout/stderr (or
    shipped somewhere that parses logs) can be told apart and filtered on, instead of plain text
    that only reads well one process at a time."""

    def format(self, record):
        payload = {
            'time': datetime.fromtimestamp(record.created, UTC).isoformat(timespec='milliseconds'),
            'level': record.levelname,
            'logger': record.name,
            'pid': record.process,
            'message': record.getMessage(),
        }
        if has_request_context():
            payload['method'] = request.method
            payload['path'] = request.path
            try:
                from accounts import _current_user_id as current_user_id  # needs the database, which needs this
                user_id = current_user_id()
            except Exception:
                user_id = None
            if user_id is not None:
                payload['userId'] = user_id
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(environ=os.environ, root_logger=None):
    """Switches every logger to one JSON object per line when LOG_FORMAT=json (the Docker image
    sets it); otherwise leaves Python's usual plain text alone. Runs at import time, before
    anything has a chance to log or Flask installs its own default handler. `root_logger` is for
    tests, so they can check this without touching the real root logger (which pytest's own log
    capture also depends on)."""
    if environ.get('LOG_FORMAT', '').strip().lower() != 'json':
        return
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonLogFormatter())
    root_logger = root_logger if root_logger is not None else logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)
