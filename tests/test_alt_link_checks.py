"""The advice about link wording and alt text: what code counts, which images are sent to be judged and how, and what is
made of the answers."""
import base64
import io

import pytest
import requests
from bs4 import BeautifulSoup
from PIL import Image

import alt_link_checks as checks
from seo_checks import PASS, WARN

BASE = 'https://shop.example/kettles/'


def soup(html):
    return BeautifulSoup(html, 'html.parser')


def picture(width, height, fmt='JPEG', colour=(200, 30, 30), mode='RGB'):
    out = io.BytesIO()
    Image.new(mode, (width, height), colour).save(out, fmt)
    return out.getvalue()


def opened(data):
    return Image.open(io.BytesIO(data))


# ---- link wording

def test_links_that_say_nothing_about_where_they_lead_are_counted_and_quoted():
    html = ('<a href="/a">Learn more</a><a href="/b">learn more </a><a href="/c">Read more →</a>'
            '<a href="/d">https://shop.example/d</a><a href="/e">Our kettle guide</a>')
    check = checks.link_text_check(soup(html))
    assert check['status'] == WARN and check['id'] == 'content_link_text'
    assert check['detail'].startswith('4 of 5 links say little on their own:')
    assert '"Learn more"' in check['detail'] and '"https://shop.example/d"' in check['detail']


def test_a_link_is_judged_by_the_name_a_reader_is_given():
    html = ('<a href="/a" aria-label="Kettle guide">more</a>'                       # the label replaces the words
            '<a href="/b"><img src="x.png" alt="Copper kettles"></a>'                # an image names its link
            '<a href="#top">here</a><a href="mailto:a@b.example">here</a>'           # not links to another page
            '<a href="/c" aria-labelledby="heading">more</a><a href="/d"></a>')     # named elsewhere, or not at all
    check = checks.link_text_check(soup(html))
    assert check['status'] == PASS and 'among 2 links' in check['detail']
    assert checks.link_text_check(soup('<p>No links.</p>')) is None


def test_only_a_handful_of_examples_are_quoted():
    html = ''.join(f'<a href="/{n}">www.site{n}.example</a>' for n in range(8))
    assert 'and 3 more' in checks.link_text_check(soup(html))['detail']


# ---- alt text, as far as code can tell

@pytest.mark.parametrize('alt', ['195309752642', '12-34-56 78', 'IMG_2041', 'DSC01234.JPG', 'hero-banner.webp', 'image',
                                 'Photo 3', 'logo', 'Screenshot 2026-01-02'])
def test_a_stand_in_for_a_description_is_caught(alt):
    check = checks.alt_wording_check(soup(f'<img src="a.jpg" alt="{alt}">'))
    assert check['status'] == WARN and alt in check['detail']


@pytest.mark.parametrize('alt', ['A copper kettle', '2024', 'iPhone 17', 'Acme logo', 'Screenshot of the billing page'])
def test_a_description_is_not(alt):
    assert checks.alt_wording_check(soup(f'<img src="a.jpg" alt="{alt}">'))['status'] == PASS


def test_images_without_alt_text_are_left_to_the_seo_check():
    assert checks.alt_wording_check(soup('<img src="a.jpg"><img src="b.jpg" alt=""><img src="c.jpg" alt="  ">')) is None


# ---- which images are asked about

def test_the_images_asked_about_are_the_described_ones_wherever_their_address_is():
    html = ('<img src="data:image/gif;base64,AAAA" data-src="lazy.jpg" alt="Lazy kettle">'
            '<img srcset="/set-1.jpg 1x, /set-2.jpg 2x" alt="Kettle set">'
            '<img src="/drawing.SVG?v=2" alt="A drawing"><img src="/n.jpg" alt="195309752642">'
            '<img src="/decoration.jpg" alt=""><img src="/bare.jpg"><img src="lazy.jpg" alt="Lazy kettle again">'
            '<img src="javascript:alert(1)" alt="Not an address">')
    assert checks.candidates(soup(html), BASE) == [(BASE + 'lazy.jpg', 'Lazy kettle'),
                                                   ('https://shop.example/set-1.jpg', 'Kettle set')]


def test_an_image_that_is_a_link_or_a_button_is_not_asked_about(judged):
    html = ('<a href="/switch"><picture><img src="a.jpg" alt="Switch to us"></picture></a>'
            '<button><img src="b.jpg" alt="Open the menu"></button><img src="c.jpg" alt="A kettle">')
    assert checks.candidates(soup(html), BASE) == [(BASE + 'c.jpg', 'A kettle')]


# ---- making a picture Jev accepts

@pytest.mark.parametrize(('size', 'sent'), [
    ((2000, 1000), (768, 384)), ((150, 150), (280, 280)), ((500, 400), (500, 400)), ((1200, 240), (1400, 280)),
])
def test_a_picture_is_shrunk_or_enlarged_to_what_jev_accepts(size, sent):
    result = opened(checks.prepare(picture(*size)))
    assert result.format == 'JPEG' and result.size == sent


@pytest.mark.parametrize('data', [
    picture(90, 400),            # an icon
    picture(2000, 200),          # too long and thin for any size Jev takes
    b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', b'not an image', picture(400, 400)[:200],
])
def test_a_picture_not_worth_sending_is_left_out(data):
    assert checks.prepare(data) is None


def test_a_very_large_picture_is_refused_before_it_is_read(monkeypatch):
    monkeypatch.setattr(checks, 'MAX_PIXELS', 100_000)
    assert checks.prepare(picture(400, 400)) is None


@pytest.mark.parametrize('fmt', ['PNG', 'WEBP', 'GIF'])
def test_other_formats_become_jpeg(fmt):
    assert opened(checks.prepare(picture(400, 300, fmt))).format == 'JPEG'


@pytest.mark.parametrize(('ink', 'dark'), [((255, 255, 255, 255), True), ((10, 10, 10, 255), False)])
def test_a_see_through_logo_is_put_on_a_background_it_shows_up_against(ink, dark):
    image = Image.new('RGBA', (400, 400), (0, 0, 0, 0))
    image.paste(ink, (100, 100, 300, 300))
    out = io.BytesIO()
    image.save(out, 'PNG')
    background = opened(checks.prepare(out.getvalue())).getpixel((5, 5))
    assert (sum(background) < 300) is dark


def test_a_picture_with_nothing_drawn_is_left_out():
    assert checks.prepare(picture(400, 400, 'PNG', (0, 0, 0, 0), 'RGBA')) is None


class Download:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        return (self.body[at:at + size] for at in range(0, len(self.body), size))


def test_a_download_stops_at_the_size_limit(monkeypatch):
    monkeypatch.setattr(checks, 'MAX_IMAGE_BYTES', 100_000)
    monkeypatch.setattr(checks.requests, 'get', lambda url, **kw: Download(b'x' * 100_000))
    assert len(checks._download('https://a.example/1.jpg')) == 100_000
    monkeypatch.setattr(checks.requests, 'get', lambda url, **kw: Download(b'x' * 100_001))
    assert checks._download('https://a.example/1.jpg') is None
    monkeypatch.setattr(checks.requests, 'get', lambda url, **kw: (_ for _ in ()).throw(requests.ConnectionError()))
    assert checks._download('https://a.example/1.jpg') is None


# ---- the request

def test_a_picture_is_sent_beside_its_alt_text_with_the_beta_opted_into(fake_jev):
    fake_jev.answers = {'fits': {'noul': 0.9}}
    assert checks.fit_probability(b'jpeg-bytes', 'A kettle ' + 'x' * 500) == 0.9
    [(_url, sent)] = fake_jev
    body = sent['json']
    assert sent['headers']['TypeSafe-Danger-Zone-Images'] == 'true' and sent['timeout'] == 20.0
    assert body['state']['image'] == checks.IMAGE_REF and len(body['state']['alt_text']) == 300
    asset = body['assets'][checks.IMAGE_REF]
    assert (asset['type'], asset['format'], base64.b64decode(asset['data_base64'])) == ('image', 'jpg', b'jpeg-bytes')
    assert body['questions']['fits']['instructions'] == checks.QUESTION


def test_a_request_without_a_picture_opts_into_nothing(fake_jev):
    checks.jev.ask({'a': 1}, {'q': checks.jev.noul('?')})
    [(_url, sent)] = fake_jev
    assert 'assets' not in sent['json'] and list(sent['headers']) == ['Authorization']


# ---- the image check

def page_of(*alts):
    return soup(''.join(f'<img src="{n}.jpg" alt="{alt}">' for n, alt in enumerate(alts)))


@pytest.fixture
def judged(monkeypatch):
    """Jev configured, its judgment taken from a table by alt text; every image downloads as the same square."""
    box = {'chances': {}, 'asked': [], 'fetched': []}

    def fit(data, alt):
        box['asked'].append(alt)
        return box['chances'].get(alt, 0.9)

    monkeypatch.setenv('TYPESAFE_API_KEY', 'ts-test')
    monkeypatch.delenv('JEV_MODEL', raising=False)
    monkeypatch.setattr(checks, 'fit_probability', fit)
    monkeypatch.setattr(checks, '_download', lambda url: box['fetched'].append(url) or picture(400, 400))
    return box


def test_an_alt_text_jev_is_sure_is_wrong_is_warned_about(judged):
    judged['chances'] = {'Our slogan': 0.3, 'A kettle': 0.9, 'Unsure': 0.5}
    check = checks.alt_match_check(page_of('Our slogan', 'A kettle', 'Unsure'), BASE, {})
    assert check['status'] == WARN and check['id'] == 'content_alt_match'
    assert check['detail'].startswith('AI judgment (Jev 1.16): 1 of 3 images looked at')
    assert ' looked at has alt text' in check['detail'] and check['detail'].endswith('what is shown: "Our slogan".')


def test_it_passes_when_none_is_surely_wrong_and_one_surely_fits(judged):
    judged['chances'] = {'Unsure': 0.31}
    check = checks.alt_match_check(page_of('A kettle', 'Unsure'), BASE, {})
    assert check['status'] == PASS and 'none of the 2 images' in check['detail']


def test_one_image_is_spoken_of_as_one(judged):
    check = checks.alt_match_check(page_of('A kettle'), BASE, {})
    assert check['detail'] == 'AI judgment (Jev 1.16): the alt text of the one image looked at seems to describe it.'
    assert 'among 1 link.' in checks.link_text_check(soup('<a href="/a">Kettles</a>'))['detail']
    assert '1 of 1 alt text is only' in checks.alt_wording_check(soup('<img alt="image">'))['detail']


@pytest.mark.parametrize('chance', [0.5, None])
def test_nothing_is_said_when_jev_is_unsure_or_does_not_answer(judged, chance):
    judged['chances'] = {'A kettle': chance}
    assert checks.alt_match_check(page_of('A kettle'), BASE, {}) is None


def test_a_page_with_no_usable_image_shows_nothing(judged, monkeypatch):
    monkeypatch.setattr(checks, '_download', lambda url: picture(50, 50))
    assert checks.alt_match_check(page_of('An icon'), BASE, {}) is None
    assert checks.alt_match_check(soup('<p>No images.</p>'), BASE, {}) is None
    assert not judged['asked']


def test_only_a_few_images_of_a_page_are_judged(judged):
    checks.alt_match_check(page_of(*(f'Kettle {n}' for n in range(30))), BASE, {})
    assert len(judged['asked']) == checks.MAX_IMAGES and len(judged['fetched']) == checks.MAX_TRIES


def test_images_the_analyzer_already_has_are_not_fetched_again(judged):
    checks.alt_match_check(page_of('A kettle', 'A pot'), BASE, {BASE + '0.jpg': picture(400, 400)})
    assert judged['fetched'] == [BASE + '1.jpg']


def test_without_a_key_nothing_is_fetched_or_sent(judged, monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert checks.alt_match_check(page_of('A kettle'), BASE, {}) is None
    assert not judged['fetched'] and not judged['asked']


def test_the_code_checks_stand_without_the_image_check(judged, monkeypatch):
    page = soup('<a href="/a">here</a><img src="a.jpg" alt="A kettle">')
    assert [c['id'] for c in checks.run_checks(page, BASE, judge_images=False)] == ['content_link_text',
                                                                                    'content_alt_wording']
    assert not judged['fetched']
    assert [c['id'] for c in checks.run_checks(page, BASE)][-1] == 'content_alt_match'
    monkeypatch.setattr(checks, 'alt_match_check', lambda *a: (_ for _ in ()).throw(RuntimeError('boom')))
    assert len(checks.run_checks(page, BASE)) == 2
