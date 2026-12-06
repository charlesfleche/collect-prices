from pathlib import Path

import httpx
import pytest

from collect_prices.http import challenges

FIXTURES = Path(__file__).parent / "fixtures"


def load(path: Path) -> tuple[int, httpx.Headers, bytes]:
    """Read a fixture: status line, header lines, a blank line, then the body."""
    head, _, body = path.read_bytes().partition(b"\n\n")
    status, *header_lines = head.decode().splitlines()
    pairs = [line.split(": ", 1) for line in header_lines]
    headers = httpx.Headers([(name, value) for name, value in pairs])
    return int(status), headers, body


CHALLENGE_FIXTURES = sorted((FIXTURES / "challenges").glob("*.http"))


def test_every_signature_has_a_fixture() -> None:
    names = {path.stem.replace("-", ":", 1) for path in CHALLENGE_FIXTURES}
    signatures = {signature.name for signature in challenges.SIGNATURES}
    assert signatures <= names | {"cloudflare:body"}


@pytest.mark.parametrize("path", CHALLENGE_FIXTURES, ids=lambda path: path.stem)
def test_challenge_fixture_is_detected(path: Path) -> None:
    assert challenges.detect(*load(path)) is not None


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("cloudflare-cf-mitigated", "cloudflare:cf-mitigated"),
        ("cloudflare-server-status", "cloudflare:server-status"),
        ("cloudflare-body", "cloudflare:body"),
        ("cloudflare-1005", "cloudflare:body"),
        ("akamai-server-status", "akamai:server-status"),
        ("akamai-access-denied", "akamai:access-denied"),
        ("akamai-body", "akamai:body"),
        ("datadome-headers", "datadome:headers"),
        ("datadome-body", "datadome:body"),
        ("perimeterx-cookie", "perimeterx:cookie"),
        ("perimeterx-body", "perimeterx:body"),
        ("imperva-header", "imperva:header"),
        ("imperva-body", "imperva:body"),
        ("captcha-body", "captcha:body"),
        ("captcha-title", "captcha:title"),
    ],
)
def test_signature_names(fixture: str, expected: str) -> None:
    assert challenges.detect(*load(FIXTURES / "challenges" / f"{fixture}.http")) == expected


@pytest.mark.parametrize("fixture", ["avril-cloudflare-normal", "cloudflare-404-normal"])
def test_normal_cloudflare_pages_are_not_challenges(fixture: str) -> None:
    assert challenges.detect(*load(FIXTURES / "pages" / f"{fixture}.http")) is None


def test_header_alone_is_not_enough() -> None:
    # server: cloudflare, AkamaiGHost, x-iinfo or _px cookies on a 200 are normal.
    headers = httpx.Headers(
        {"server": "AkamaiGHost", "x-iinfo": "1", "set-cookie": "_px3=a", "x-datadome": "1"}
    )
    assert challenges.detect(200, headers, b"<html><title>Pommes</title></html>") is None


def test_matching_ignores_case() -> None:
    assert challenges.detect(200, httpx.Headers(), b"<TITLE>Access Blocked</TITLE>") is not None
    assert challenges.detect(200, httpx.Headers(), b"JUST A MOMENT...") is not None


def test_only_first_64_kib_of_text_bodies() -> None:
    late = b"x" * (64 * 1024) + b"g-recaptcha"
    assert challenges.detect(200, httpx.Headers({"content-type": "text/html"}), late) is None
    binary = httpx.Headers({"content-type": "application/zip"})
    assert challenges.detect(200, binary, b"g-recaptcha") is None


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("https://avril.ca/cdn-cgi/challenge-platform/h/b", "redirect:challenge-path"),
        ("https://www.walmart.ca/_sec/cp_challenge/x", "redirect:challenge-path"),
        ("https://avril.ca/fr/customer/account/login/", "redirect:login"),
        ("https://www.metro.ca/connexion", "redirect:login"),
        ("https://avril.ca/fr/lait-2-4-l-123.html", None),
        ("https://avril.ca/fr/blogin-recipes", None),
    ],
)
def test_detect_redirect(target: str, expected: str | None) -> None:
    assert challenges.detect_redirect(target) == expected
