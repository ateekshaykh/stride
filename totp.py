"""Time-based one-time passwords (RFC 6238: 30-second steps, six digits, HMAC-SHA1), the format authenticator
apps such as Google Authenticator, Authy, 1Password and Aegis use. Standard library only.

Also the one-time recovery codes that stand in for the app when a phone is lost."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
# A phone's clock may be a little off, so the step before and after the current one are accepted too.
WINDOW = 1

RECOVERY_CODE_COUNT = 8
_RECOVERY_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'  # no look-alikes (l, i, o, 0, 1)


def new_secret() -> str:
    """A fresh random secret, as the base32 text authenticator apps ask for (160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode()


def _code_for_step(secret: str, step: int) -> str:
    key = base64.b32decode(secret.upper() + '=' * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = (struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS
    return str(number).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def code_now(secret: str, now: float | None = None) -> str:
    return _code_for_step(secret, current_step(now))


def verify(secret: str, code: str, last_step: int | None = None, now: float | None = None) -> int | None:
    """The step the code belongs to if it is right and has not been used, otherwise None. Pass the last step
    that was accepted for this account: a code (or an earlier one) is refused after that, so a code that
    someone watched being typed cannot be replayed."""
    code = ''.join(ch for ch in (code or '') if ch.isdigit())
    if len(code) != DIGITS:
        return None
    step_now = current_step(now)
    for step in range(step_now - WINDOW, step_now + WINDOW + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(_code_for_step(secret, step), code):
            return step
    return None


def provisioning_uri(secret: str, email: str, issuer: str) -> str:
    """The otpauth:// address that authenticator apps read from a QR code, or open when it is tapped on a phone."""
    label = quote(f'{issuer}:{email}', safe='')
    return f'otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe="")}&digits={DIGITS}&period={STEP_SECONDS}'


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """One-time codes like 'k7m2x-9pqrt' (about 50 bits each), shown once and stored only as hashes."""
    def group() -> str:
        return ''.join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(5))
    return [f'{group()}-{group()}' for _ in range(count)]


def normalize_recovery_code(code: str) -> str:
    return ''.join(ch for ch in (code or '').lower() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    return hashlib.sha256(normalize_recovery_code(code).encode()).hexdigest()
