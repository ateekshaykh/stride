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
