import re

import pytest


def test_unknown_url_is_json_not_an_html_page(client):
    response = client.get('/definitely-not-a-route')
    assert response.status_code == 404
    assert response.is_json and response.get_json()['error']


def test_wrong_method_is_json(client):
    response = client.get('/analyze')   # the route only accepts POST
    assert response.status_code == 405
    assert response.is_json and response.get_json()['error']


def test_unhandled_error_is_a_generic_json_500(client, appmod, monkeypatch):
    def explode():
        raise RuntimeError('internal detail that must not reach the browser')
    monkeypatch.setattr(appmod.limits, '_too_busy', explode)
    response = client.post('/analyze', json={'param_name': 'https://example.com'})
    assert response.status_code == 500
    assert response.is_json
    assert 'internal detail' not in response.get_data(as_text=True)
    assert 'Something went wrong' in response.get_json()['error']


def test_debug_mode_keeps_the_debugger_instead_of_swallowing_errors(client, appmod, monkeypatch):
    def explode():
        raise RuntimeError('boom')
    monkeypatch.setattr(appmod.limits, '_too_busy', explode)
    monkeypatch.setattr(appmod.app, 'debug', True)
    with pytest.raises(RuntimeError):
        client.post('/analyze', json={'param_name': 'https://example.com'})


def test_intentional_http_errors_keep_their_own_message_and_status(client):
    assert client.get('/jobs/999999').get_json() == {'error': 'Job not found.'}
    assert client.post('/tracked/999999/run-now').status_code == 404


# ---- the page itself

def test_page_has_a_description_and_a_noscript_notice(client):
    html = client.get('/').get_data(as_text=True)
    assert '<meta name="description"' in html
    assert re.search(r'<noscript><p class="noscript-notice">[^<]*JavaScript[^<]*</p></noscript>', html)  # visible, not hidden


def stylesheets(client):
    return ''.join(client.get(f'/static/css/{name}.css').get_data(as_text=True) for name in ('theme', 'app'))


def test_pressed_state_is_darker_than_hover(client):
    html = stylesheets(client)
    assert re.search(r'button\[type="submit"\]:active,\s*button\[type="button"\]:active\s*\{[^}]*--primary-fill-active', html)
    hover = re.search(r'--primary-fill-hover:\s*(#[0-9a-f]{6})', html).group(1)
    active = re.search(r'--primary-fill-active:\s*(#[0-9a-f]{6})', html).group(1)

    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4 for c in channels]
        return .2126 * r + .7152 * g + .0722 * b

    assert luminance(active) < luminance(hover)               # visibly darker when pressed
    assert (1.05) / (luminance(active) + .05) >= 7            # white text stays well above AA contrast


def test_a_busy_button_does_not_darken_when_clicked(client):
    # Equal specificity, so the disabled rule must come later in the stylesheet to win.
    html = stylesheets(client)
    pressed = re.search(r'button\[type="submit"\]:active,\s*button\[type="button"\]:active\s*\{\s*background-color', html)
    disabled = re.search(r'button:disabled:hover,\s*button:disabled:active\s*\{[^}]*background-color: var\(--primary-fill\);', html)
    assert pressed and disabled
    assert disabled.start() > pressed.start()
