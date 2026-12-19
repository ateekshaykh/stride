"""Advice about the words that stand in for things: a link's text and an image's alt text. Code finds the plain cases:
link text that says nothing about where it leads, and alt text that is a file name, a number or a placeholder word. It
cannot tell whether an alt text fits its image, so Jev is asked that, one request per image.

Like the other content checks (content_checks.py), these change no score, never raise an alert, and only pass or warn.
A check with nothing to look at is left out, and so is the image check without a TYPESAFE_API_KEY."""
import io
import logging
import re
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image, ImageOps, ImageStat

import jev
from seo_checks import PASS, WARN, _check

logger = logging.getLogger(__name__)

GENERIC_LINK = re.compile(r'(?:click here|here|read more|learn more|more|see more|view more|details|this|this page|link|go|'
                          r'continue|continue reading|find out more|more info|more information|see all|view all|view)', re.I)
BARE_ADDRESS = re.compile(r'(?:https?://|www\.)\S+', re.I)
FILE_NAME_ALT = re.compile(r'.*\.(?:jpe?g|png|gif|webp|svg|avif)|(?:img|dsc|dscn|screenshot|screen shot)[-_ ]?\d[\w .-]*', re.I)
PLACEHOLDER_ALT = re.compile(r'(?:image|img|photo|picture|graphic|icon|logo|banner|thumbnail|placeholder|alt|alt text|untitled)'
                             r'(?:[-_ ]?\d+)?', re.I)
NUMBER_ALT = re.compile(r'[\d\s_./#-]+')
NUMBER_DIGITS = 6  # fewer may well be what the picture shows: a year, a price, a model number
QUOTED = 5  # examples named in a check's detail
QUOTED_CHARS = 80

# The image check. Jev takes PNG and JPEG with each side from 280 to 1568 pixels.
QUESTION = 'Does `alt_text` describe what `image` shows?'
SURE_YES, SURE_NO = 0.7, 0.3
MAX_IMAGES = 6  # judged on one page, each in its own request
MAX_TRIES = 12  # looked at to find them
MAX_IMAGE_BYTES = 5_000_000
MAX_PIXELS = 12_000_000
MIN_SOURCE_SIDE = 100  # smaller ones are icons; from here up an image can be enlarged to what Jev accepts
MIN_SIDE, MAX_SIDE = 280, 1568
SEND_SIDE = 768  # the longer side of what is sent: tokens grow with the area
IMAGE_REF = 'stride-page-image'  # stands for the picture in the request; unlikely to occur in an alt text
FETCH_TIMEOUT = 10
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; Stride/1.0)'}


def _words(text: Any) -> str:
    return ' '.join(str(text or '').split())


def _count(number: int, noun: str) -> str:
    return f'{number} {noun}' if number == 1 else f'{number} {noun}s'


def _quoted(texts: list[str]) -> str:
    """'"Learn more" ×3, "here"': the commonest first."""
    counted = Counter(text[:QUOTED_CHARS] for text in texts).most_common()
    shown = ', '.join(f'"{text}"' + (f' ×{times}' if times > 1 else '') for text, times in counted[:QUOTED])
    return shown + (f' and {len(counted) - QUOTED} more' if len(counted) > QUOTED else '')


# ---- link wording

def link_names(soup: Any) -> Iterator[str]:
    """What each link to another page is called: its aria-label, or else its words and the alt text of images in it.
    A link with no name at all is left to the accessibility audit."""
    for anchor in soup.find_all('a', href=True):
        href = anchor['href'].strip().lower()
        if not href or href.startswith(('#', 'javascript:', 'mailto:', 'tel:')) or anchor.get('aria-labelledby'):
            continue
        inside = [anchor.get_text(' ', strip=True), *(img.get('alt') or '' for img in anchor.find_all('img'))]
        name = _words(anchor.get('aria-label')) or _words(' '.join(inside))
        if name:
            yield name


def link_text_check(soup: Any) -> Any:
    names = list(link_names(soup))
    if not names:
        return None
    vague = [name for name in names
             if GENERIC_LINK.fullmatch(name.strip(' .:!…›»→>←«‹<|–—-')) or BARE_ADDRESS.fullmatch(name)]
    if not vague:
        return _check('content_link_text', 'Link wording', PASS,
                      f'No generic wording or bare addresses among {_count(len(names), "link")}.')
    return _check('content_link_text', 'Link wording', WARN,
                  f'{len(vague)} of {_count(len(names), "link")} {"says" if len(vague) == 1 else "say"} little on their own: '
                  f'{_quoted(vague)}. Word each link so that it names where it leads.')


# ---- alt text, as far as code can tell

def _is_stand_in(alt: str) -> bool:
    """Whether an alt text is a file name, a long number or a placeholder word rather than a description."""
    number = NUMBER_ALT.fullmatch(alt) and sum(c.isdigit() for c in alt) >= NUMBER_DIGITS
    return bool(number or FILE_NAME_ALT.fullmatch(alt) or PLACEHOLDER_ALT.fullmatch(alt))


def _described(soup: Any) -> list[tuple[Any, str]]:
    """The images that have alt text. An empty one marks a decoration, and a missing one is the SEO check's business."""
    return [(img, alt) for img in soup.find_all('img') if (alt := _words(img.get('alt')))]


def alt_wording_check(soup: Any) -> Any:
    alts = [alt for _img, alt in _described(soup)]
    if not alts:
        return None
    stand_ins = [alt for alt in alts if _is_stand_in(alt)]
    if not stand_ins:
        return _check('content_alt_wording', 'Alt text is written out', PASS,
                      f'No file names, long numbers or placeholder words among {_count(len(alts), "alt text")}.')
    return _check('content_alt_wording', 'Alt text is written out', WARN,
                  f'{len(stand_ins)} of {_count(len(alts), "alt text")} {"is" if len(stand_ins) == 1 else "are"} only a file name, '
                  f'number or placeholder word: {_quoted(stand_ins)}. Say what each image shows or what it is for.')


# ---- whether alt text fits its image

def _address(img: Any, base: str) -> str | None:
    """Where an image comes from, looking past the placeholder a lazy-loading page puts in src."""
    first_of_set = (img.get('srcset') or img.get('data-srcset') or '').split(',')[0].split()
    for value in (img.get('data-src'), img.get('data-lazy-src'), img.get('src'), first_of_set[0] if first_of_set else None):
        value = (value or '').strip()
        if value and not value.startswith('data:'):
            try:
                address = urljoin(base, value)
                return address if urlsplit(address).scheme in ('http', 'https') else None
            except ValueError:
                return None
    return None


def candidates(soup: Any, base: str) -> list[tuple[str, str]]:
    """(address, alt) of the images worth asking about, in page order. The alt of an image in a link or a button rightly
    says where it leads or what it does, not what it looks like, so those are left alone. One whose alt is plainly a
    stand-in needs no model to say so, and an SVG cannot be sent."""
    found: dict[str, str] = {}
    for img, alt in _described(soup):
        if img.find_parent(['a', 'button']):
            continue
        address = _address(img, base)
        if address and not _is_stand_in(alt) and not urlsplit(address).path.lower().endswith('.svg'):
            found.setdefault(address, alt)
    return list(found.items())


def _download(address: str) -> bytes | None:
    """The image's bytes, or None when it could not be had or is too large. url_safety's connection guard, installed for
    the whole app, keeps this off private addresses."""
    try:
        with requests.get(address, timeout=FETCH_TIMEOUT, headers=HEADERS, stream=True) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_content(65536):
                body += chunk
                if len(body) > MAX_IMAGE_BYTES:
                    return None
            return bytes(body)
    except (requests.RequestException, ValueError):
        return None


def _flattened(image: Any) -> Any:
    """Without transparency, on a background that does not hide the picture: a white logo would vanish on white."""
    alpha = image.getchannel('A')
    if alpha.getextrema()[0] == 255:
        return image.convert('RGB')
    drawn = alpha.point(lambda a: 255 if a > 128 else 0)
    if drawn.getbbox() is None:
        return None  # nothing to see
    light = ImageStat.Stat(image.convert('L'), mask=drawn).mean[0] > 180
    background = Image.new('RGB', image.size, (40, 40, 40) if light else (255, 255, 255))
    background.paste(image, mask=alpha)
    return background


def prepare(data: bytes) -> bytes | None:
    """The image as a JPEG Jev accepts, or None when it is not one worth sending. The file is someone else's, so its
    size is checked before its pixels are read."""
    try:
        with Image.open(io.BytesIO(data), formats=('PNG', 'JPEG', 'WEBP', 'GIF')) as opened:
            width, height = opened.size
            if (width * height > MAX_PIXELS or min(width, height) < MIN_SOURCE_SIDE
                    or max(width, height) * MIN_SIDE > min(width, height) * MAX_SIDE):
                return None
            upright = ImageOps.exif_transpose(opened) or opened  # turned as the camera said
            image = _flattened(upright.convert('RGBA'))
        if image is None:
            return None
        width, height = image.size
        scale = max(min(1.0, SEND_SIDE / max(width, height)), MIN_SIDE / min(width, height))
        size = (min(MAX_SIDE, max(MIN_SIDE, round(width * scale))), min(MAX_SIDE, max(MIN_SIDE, round(height * scale))))
        out = io.BytesIO()
        image.resize(size).save(out, 'JPEG', quality=85)
        return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def fit_probability(picture: bytes, alt: str) -> float | None:
    """How likely it is that the alt text describes the picture (as prepare() returns it)."""
    answers = jev.ask({'image': IMAGE_REF, 'alt_text': alt[:300]}, {'fits': jev.noul(QUESTION)},
                      images={IMAGE_REF: picture})
    return jev.probability(answers, 'fits')


def alt_match_check(soup: Any, base: str, downloaded: dict[str, bytes]) -> Any:
    """`downloaded` holds images the analyzer already has, by address; others are fetched here."""
    if not jev.is_configured():
        return None
    wanted = candidates(soup, base)[:MAX_TRIES]
    with ThreadPoolExecutor(MAX_IMAGES) as pool:
        files = list(pool.map(lambda item: downloaded.get(item[0]) or _download(item[0]), wanted))
    ready: list[tuple[bytes, str]] = []
    for (_address_of, alt), data in zip(wanted, files, strict=True):
        picture = prepare(data) if data else None  # one at a time: a large image takes a lot of memory to read
        if picture:
            ready.append((picture, alt))
        if len(ready) == MAX_IMAGES:
            break
    if not ready:
        return None
    with ThreadPoolExecutor(MAX_IMAGES) as pool:
        chances = list(pool.map(lambda item: fit_probability(*item), ready))
    judged = [(alt, chance) for (_picture, alt), chance in zip(ready, chances, strict=True) if chance is not None]
    wrong = [alt for alt, chance in judged if chance <= SURE_NO]
    if wrong:
        return _check('content_alt_match', 'Alt text describes the image', WARN,
                      f'AI judgment ({jev.label()}): {len(wrong)} of {_count(len(judged), "image")} looked at '
                      f'{"has" if len(wrong) == 1 else "have"} alt text that does not seem to describe the picture. Unless it '
                      f'names a video the image starts, rewrite it to say what is shown: {_quoted(wrong)}.')
    if any(chance >= SURE_YES for _alt, chance in judged):
        found = ('the alt text of the one image looked at seems to describe it' if len(judged) == 1
                 else f'none of the {len(judged)} images looked at has alt text that seems wrong')
        return _check('content_alt_match', 'Alt text describes the image', PASS, f'AI judgment ({jev.label()}): {found}.')
    return None


def run_checks(soup: Any, base: str, downloaded: dict[str, bytes] | None = None, judge_images: bool = True) -> list[Any]:
    """The checks there is something to say about. The image check is last: it sends the most, and when a spending cap
    is near the others have been asked already."""
    checks = [link_text_check(soup), alt_wording_check(soup)]
    if judge_images:
        try:
            checks.append(alt_match_check(soup, base, downloaded or {}))
        except Exception:
            logger.warning('Judging the images\u2019 alt text failed', exc_info=True)
    return [check for check in checks if check]
