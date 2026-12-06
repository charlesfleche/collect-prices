"""Signatures of bot challenges and blocks (docs/politeness.md section 9.2).

``detect`` looks at the status, the headers and the first 64 KiB of the body. Matching
ignores case. Each signature has a test fixture in ``tests/fixtures/challenges/``.

``server: cloudflare`` or a ``__cf_bm`` cookie alone is not a challenge: Avril answers
normal pages through Cloudflare.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

BODY_PREFIX = 64 * 1024


@dataclass(frozen=True, slots=True)
class Signature:
    name: str
    matches: Callable[[int, httpx.Headers, str], bool]


def _header(name: str, pattern: str) -> Callable[[httpx.Headers], bool]:
    regex = re.compile(pattern, re.IGNORECASE)
    return lambda headers: any(regex.search(value) for value in headers.get_list(name))


def _body(*needles: str) -> Callable[[int, httpx.Headers, str], bool]:
    lowered = tuple(needle.lower() for needle in needles)
    return lambda _status, _headers, body: any(needle in body for needle in lowered)


_cf_mitigated = _header("cf-mitigated", r"challenge")
_server_cloudflare = _header("server", r"cloudflare")
_server_akamai = _header("server", r"akamaighost")
_datadome = _header("set-cookie", r"(^|;\s*)datadome=")
_px_cookie = _header("set-cookie", r"^_px")
_x_iinfo = _header("x-iinfo", r".")
_title = re.compile(r"<title[^>]*>([^<]*)</title>", re.IGNORECASE)


def _datadome_headers(status: int, headers: httpx.Headers, _body: str) -> bool:
    has_header = "x-datadome" in headers or "x-dd-b" in headers or _datadome(headers)
    return status == 403 and has_header


def _generic_title(_status: int, _headers: httpx.Headers, body: str) -> bool:
    match = _title.search(body)
    return match is not None and re.search(r"captcha|robot|blocked", match[1]) is not None


SIGNATURES: tuple[Signature, ...] = (
    Signature("cloudflare:cf-mitigated", lambda _s, h, _b: _cf_mitigated(h)),
    Signature(
        "cloudflare:server-status",
        lambda s, h, _b: s in {403, 503} and _server_cloudflare(h),
    ),
    Signature(
        "cloudflare:body",
        _body(
            "Just a moment...",
            "/cdn-cgi/challenge-platform/",
            "cf-chl-",
            "challenges.cloudflare.com",
            "Attention Required! | Cloudflare",
            "error code: 1005",
            "error code: 1006",
            "error code: 1020",
        ),
    ),
    Signature("akamai:server-status", lambda s, h, _b: s in {403, 418} and _server_akamai(h)),
    Signature(
        "akamai:access-denied",
        lambda _s, _h, b: "access denied" in b and "reference #" in b,
    ),
    Signature(
        "akamai:body",
        _body("errors.edgesuite.net", "sec-if-cpt-container", "bm-verify", "/_sec/cp_challenge/"),
    ),
    Signature("datadome:headers", _datadome_headers),
    Signature("datadome:body", _body("captcha-delivery.com")),
    Signature("perimeterx:cookie", lambda s, h, _b: s == 403 and _px_cookie(h)),
    Signature("perimeterx:body", _body("px-captcha", "Press & Hold", "Press &amp; Hold")),
    Signature("imperva:header", lambda s, h, _b: s == 403 and _x_iinfo(h)),
    Signature("imperva:body", _body("_Incapsula_Resource", "Incapsula incident ID")),
    Signature("captcha:body", _body("g-recaptcha", "hcaptcha.com", "cf-turnstile")),
    Signature("captcha:title", _generic_title),
)

# A redirect to one of these paths is a block (section 9.1).
_CHALLENGE_PATHS = ("/cdn-cgi/challenge-platform/", "/_sec/cp_challenge/")
_LOGIN_PATH = re.compile(r"(^|/)(login|log-in|signin|sign-in|connexion|se-connecter)(/|$|\.)")


def _is_text(headers: httpx.Headers) -> bool:
    content_type = headers.get("content-type", "").lower()
    return not content_type or "html" in content_type or content_type.startswith("text/")


def detect(status: int, headers: httpx.Headers, body: bytes) -> str | None:
    """Return the name of the first matching signature, or None."""
    text = ""
    if _is_text(headers):
        text = body[:BODY_PREFIX].decode("utf-8", errors="replace").lower()
    for signature in SIGNATURES:
        if signature.matches(status, headers, text):
            return signature.name
    return None


def detect_redirect(target: str) -> str | None:
    """Return a reason if a redirect target is a challenge or a login page."""
    path = urlsplit(target).path.lower()
    if any(path.startswith(prefix) for prefix in _CHALLENGE_PATHS):
        return "redirect:challenge-path"
    if _LOGIN_PATH.search(path):
        return "redirect:login"
    return None
