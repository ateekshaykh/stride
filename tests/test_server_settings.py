import pytest


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost', '::1'])
def test_loopback_defaults_to_debug_on(appmod, host):
    settings = appmod.server_settings({'HOST': host})
    assert settings['debug'] is True and settings['warning'] is None


def test_default_host_is_localhost_with_debug(appmod):
    assert appmod.server_settings({}) == {'host': '127.0.0.1', 'port': 8000, 'debug': True, 'warning': None}


@pytest.mark.parametrize('host', ['0.0.0.0', '192.168.1.20', 'example.com', '::', '127.0.0.2'])
def test_non_loopback_defaults_to_debug_off(appmod, host):
    settings = appmod.server_settings({'HOST': host})
    assert settings['debug'] is False and settings['warning'] is None
    assert settings['host'] == host


def test_forcing_debug_on_a_public_host_warns(appmod):
    settings = appmod.server_settings({'HOST': '0.0.0.0', 'FLASK_DEBUG': '1'})
    assert settings['debug'] is True
    assert '0.0.0.0' in settings['warning'] and 'run code' in settings['warning']


def test_debug_can_be_turned_off_on_localhost(appmod):
    assert appmod.server_settings({'FLASK_DEBUG': '0'})['debug'] is False


@pytest.mark.parametrize('value', ['true', 'yes', 'on', '2', ''])
def test_only_the_literal_1_enables_debug_on_a_public_host(appmod, value):
    assert appmod.server_settings({'HOST': '0.0.0.0', 'FLASK_DEBUG': value})['debug'] is False


def test_port_comes_from_the_environment(appmod):
    assert appmod.server_settings({'PORT': '9100'})['port'] == 9100


# The reloader runs the file twice (watcher + child); the scheduler must start exactly once.
@pytest.mark.parametrize('debug,run_main,expected', [
    (False, None, True),     # no reloader: start
    (False, 'true', True),
    (True, None, False),     # reloader's watcher process: do not start
    (True, 'true', True),    # reloader's child process: start
    (True, 'false', False),
])
def test_scheduler_starts_in_exactly_one_process(appmod, debug, run_main, expected):
    environ = {} if run_main is None else {'WERKZEUG_RUN_MAIN': run_main}
    assert appmod.should_start_scheduler(debug, environ) is expected


@pytest.fixture
def fake_runtime(appmod, monkeypatch):
    events = {'scheduler_started': 0, 'jobs': [], 'run': None}

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            events['jobs'].append((func.__name__, trigger, kwargs))

        def start(self):
            events['scheduler_started'] += 1

    monkeypatch.setattr(appmod.maintenance, 'BackgroundScheduler', FakeScheduler)
    monkeypatch.setattr(appmod.app, 'run', lambda **kwargs: events.update(run=kwargs))
    monkeypatch.setattr(appmod.app_py, 'server_settings', lambda: events.setdefault('settings', {
        'host': '127.0.0.1', 'port': 8123, 'debug': False, 'warning': None}))
    return events


def test_main_starts_scheduler_and_server(appmod, fake_runtime):
    appmod.main()
    assert fake_runtime['scheduler_started'] == 1
    assert fake_runtime['jobs'] == [('_run_due_scheduled_crawls', 'interval', {'minutes': 60}),
                                    ('_run_prune', 'interval', {'hours': 24}),
                                    ('_run_fail_stalled', 'interval', {'minutes': 5}),
                                    ('_run_digests', 'interval', {'minutes': 60}),
                                    ('_run_visibility', 'interval', {'minutes': 60})]
    assert fake_runtime['run'] == {'debug': False, 'host': '127.0.0.1', 'port': 8123}


def test_main_skips_scheduler_in_the_reloader_watcher(appmod, fake_runtime, monkeypatch):
    fake_runtime['settings'] = {'host': '127.0.0.1', 'port': 8123, 'debug': True, 'warning': None}
    monkeypatch.delenv('WERKZEUG_RUN_MAIN', raising=False)
    appmod.main()
    assert fake_runtime['scheduler_started'] == 0
    assert fake_runtime['run']['debug'] is True


def test_main_prints_the_warning(appmod, fake_runtime, capsys):
    fake_runtime['settings'] = {'host': '0.0.0.0', 'port': 8123, 'debug': True, 'warning': 'WARNING: careful'}
    appmod.main()
    assert 'WARNING: careful' in capsys.readouterr().out
