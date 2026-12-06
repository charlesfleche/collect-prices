import pytest

from collect_prices.http.robots import MAX_ROBOTS_BYTES, Access, RobotsPolicy, decode_robots

AVRIL = """\
User-agent: *
Disallow: /catalogsearch/*
Disallow: /catalog/
Disallow: /checkout/
Disallow: /*.php$
Disallow: /*SID=
Disallow: /*.pdf

User-agent: curl
Disallow: /

User-agent: python-requests
Disallow: /
"""


def rules(text: str) -> RobotsPolicy:
    return RobotsPolicy(Access.RULES, "test", text)


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/fr/lait-2-4-l-12345.html", True),
        ("/sitemaps/sitemap_ca_fr.xml", True),
        ("/catalogsearch/result/?q=lait", False),
        ("/catalog/product/view/id/1", False),
        ("/index.php", False),  # "$": ends with .php
        ("/index.php5", True),
        ("/fr/page?SID=abc", False),
        ("/flyer.pdf", False),
    ],
)
def test_avril_rules(path: str, allowed: bool) -> None:
    assert rules(AVRIL).allows(f"https://avril.ca{path}") is allowed


def test_named_group_wins_over_star_and_ignores_case() -> None:
    policy = rules("User-agent: *\nDisallow: /\n\nUser-agent: COLLECT-PRICES\nAllow: /\n")
    assert policy.allows("https://a.test/x")
    other = rules("User-agent: *\nAllow: /\n\nUser-agent: collect-prices\nDisallow: /p\n")
    assert not other.allows("https://a.test/p/1")
    assert other.allows("https://a.test/q")


# RFC 9309 section 5.2 (longest match) and 2.2.2 (Allow wins a tie).
@pytest.mark.parametrize(
    ("text", "path", "allowed"),
    [
        ("Allow: /example/page/\nDisallow: /example/page/disallowed.gif", "/example/page/", True),
        (
            "Allow: /example/page/\nDisallow: /example/page/disallowed.gif",
            "/example/page/disallowed.gif",
            False,
        ),
        ("Allow: /folder\nDisallow: /folder", "/folder/page", True),  # tie: Allow wins
        ("Disallow: /folder\nAllow: /folder", "/folder/page", True),
        ("Disallow: /*.gif$", "/a/b.gif", False),
        ("Disallow: /*.gif$", "/a/b.gif?x=1", True),
        ("Disallow: /\nAllow: /$", "/", True),
        ("Disallow: /\nAllow: /$", "/page", False),
        ("Disallow: /fish*", "/fishheads", False),
        ("Disallow: /fish*", "/Fish.asp", True),  # paths are case-sensitive
        ("Disallow:", "/anything", True),  # empty disallow
    ],
)
def test_rfc_matching(text: str, path: str, allowed: bool) -> None:
    assert rules(f"User-agent: *\n{text}\n").allows(f"https://a.test{path}") is allowed


def test_crawl_delay_of_matched_group() -> None:
    assert rules("User-agent: *\nCrawl-delay: 60\n").crawl_delay == 60.0
    assert rules("User-agent: *\nDisallow:\n").crawl_delay is None
    named = rules("User-agent: *\nCrawl-delay: 5\n\nUser-agent: collect-prices\nCrawl-delay: 90\n")
    assert named.crawl_delay == 90.0


def test_allow_all_and_disallow_all() -> None:
    assert RobotsPolicy(Access.ALLOW_ALL, "404").allows("https://a.test/x")
    assert not RobotsPolicy(Access.DISALLOW_ALL, "503").allows("https://a.test/x")
    assert RobotsPolicy(Access.DISALLOW_ALL, "503").crawl_delay is None


def test_decode_keeps_500_kib() -> None:
    body = b"User-agent: *\n" + b"#" * (MAX_ROBOTS_BYTES * 2)
    assert len(decode_robots(body)) == MAX_ROBOTS_BYTES
