"""Checks on the repository's own files, so a bad edit cannot ship quietly."""
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {'.py', '.js', '.html', '.md', '.yml', '.yaml', '.txt', '.sh', '.example', '.css', '.json'}


def tracked_text_files():
    listing = subprocess.run(['git', 'ls-files'], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / name for name in listing.split('\n')
            if name and ((ROOT / name).suffix in TEXT_SUFFIXES or name in ('Dockerfile', '.dockerignore'))
            and (ROOT / name).exists()]


def test_every_text_file_is_valid_utf8():
    # Browsers decode the page's scripts as UTF-8; a stray Windows-1252 byte (a pasted dash or ellipsis)
    # shows up on screen as a replacement character.
    broken = []
    for path in tracked_text_files():
        try:
            path.read_bytes().decode('utf-8')
        except UnicodeDecodeError as error:
            broken.append(f'{path.relative_to(ROOT)} (byte {error.start})')
    assert broken == []


def test_no_replacement_characters_in_the_page_or_its_scripts():
    names = [str(p.relative_to(ROOT)) for p in (ROOT / 'static' / 'js').glob('*.js')]
    for name in names + ['templates/index.html', 'templates/login.html']:
        assert '\ufffd' not in (ROOT / name).read_text(encoding='utf-8'), name


def test_the_dockerfile_base_image_matches_the_pinned_playwright():
    """The image ships the Chromium build one Playwright version expects. If requirements.txt moves to a
    newer Playwright without the Dockerfile (or the reverse), the container's browser would not launch."""
    import re
    pinned = re.search(r'^playwright==([\d.]+)', (ROOT / 'requirements.txt').read_text(encoding='utf-8'), re.M)
    image = re.search(r'^FROM mcr\.microsoft\.com/playwright/python:v([\d.]+)-',
                      (ROOT / 'Dockerfile').read_text(encoding='utf-8'), re.M)
    assert pinned and image, 'could not find the Playwright version in requirements.txt or the Dockerfile'
    assert pinned.group(1) == image.group(1), (
        f'requirements.txt pins playwright {pinned.group(1)} but the Dockerfile uses the {image.group(1)} image; '
        'change both together')



def test_the_docker_image_limits_how_many_chromiums_a_compare_opens():
    """Two job workers times COMPARE_PARALLELISM Chromiums run at once; the app's default of 2 can mean four,
    which a small container may not have the memory for. The image sets it to 1 so a stock `docker run` is safe."""
    import re
    env = re.search(r'^ENV .*?(?=^[A-Z]+ |\Z)', (ROOT / 'Dockerfile').read_text(encoding='utf-8'), re.M | re.S)
    assert env and re.search(r'\bCOMPARE_PARALLELISM=1\b', env.group(0)), 'the Dockerfile ENV should set COMPARE_PARALLELISM=1'
