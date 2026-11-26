"""Settings in a .env file must reach config.py however the modules happen to be imported."""
import importlib

import config


def test_config_reads_dotenv_itself_before_it_reads_the_environment(monkeypatch):
    def fake_load_dotenv():
        monkeypatch.setenv('TRUSTED_PROXY_COUNT', '4')  # what a .env line would do

    monkeypatch.delenv('SKIP_DOTENV')
    monkeypatch.delenv('TRUSTED_PROXY_COUNT', raising=False)
    monkeypatch.setattr('dotenv.load_dotenv', fake_load_dotenv)
    try:
        importlib.reload(config)
        assert config.TRUSTED_PROXY_COUNT == 4
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_skip_dotenv_leaves_the_environment_alone(monkeypatch):
    monkeypatch.setattr('dotenv.load_dotenv', lambda: monkeypatch.setenv('TRUSTED_PROXY_COUNT', '4'))
    monkeypatch.delenv('TRUSTED_PROXY_COUNT', raising=False)
    try:
        importlib.reload(config)  # SKIP_DOTENV=1 is set for the whole test run
        assert config.TRUSTED_PROXY_COUNT == 0
    finally:
        monkeypatch.undo()
        importlib.reload(config)
