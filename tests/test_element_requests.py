"""T-182 D19: no screen element asks /api/ itself (an <img src>, a link's href, a form action).

A written address is checked (scripts, HTML in script strings, pages, styles); one carried in a
variable is not: the helpers DevRosterUI.blobImage and DevRosterUI.download are the way.

The screens fetch those answers and show them as blob: object URLs, so every API request goes the
one way a screen's fetch goes (the key that PR④ adds travels with it, never with an element).
"""

import re
from pathlib import Path

from agent_dev.ui import responses

ASSETS = Path(__file__).resolve().parents[1] / "agent_dev" / "ui" / "assets"
QUOTE = r"""['"`]"""
SCRIPT_ELEMENT = (
    re.compile(r"\.(?:src|href|action|data|poster|srcset)\s*=\s*" + QUOTE + r"\s*/api/"),
    re.compile(r"setAttribute\(\s*" + QUOTE + r"(?:src|href|action|data|poster|srcset)" + QUOTE + r"\s*,\s*" + QUOTE + r"\s*/api/"),
)
PAGE_ELEMENT = re.compile(r"""\b(?:src|href|action|data|poster|srcset)\s*=\s*\\?["']?\s*/api/""", re.IGNORECASE)
# A page or a stream opened at an API address, and a style's url(): none carries a screen's fetch.
SCRIPT_NAVIGATION = re.compile(r"(?:window\.open|location\.(?:assign|replace)|new\s+EventSource)\(\s*" + QUOTE + r"\s*/api/|location(?:\.href)?\s*=\s*" + QUOTE + r"\s*/api/")
STYLE_URL = re.compile(r"""url\(\s*["']?\s*/api/""", re.IGNORECASE)


def offenders():
    found = []
    for path in sorted(ASSETS.glob("*.js")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            # HTML written in a script string (innerHTML, insertAdjacentHTML) is checked as a page
            if any(rule.search(line) for rule in (*SCRIPT_ELEMENT, SCRIPT_NAVIGATION, PAGE_ELEMENT, STYLE_URL)):
                found.append(f"{path.name}:{number}")
    for path in sorted([*ASSETS.glob("*.html"), *ASSETS.glob("*.css")]):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PAGE_ELEMENT.search(line) or STYLE_URL.search(line):
                found.append(f"{path.name}:{number}")
    return found


def test_no_screen_element_points_at_the_api():
    assert offenders() == []


def test_the_check_finds_each_kind_of_element_request(tmp_path):
    samples = [
        "img.src='/api/x'", 'link.href = "/api/y"', "a.setAttribute('href', `/api/z`)",
        "f.action='/api/q'", "v.poster='/api/p'",
    ]  # fmt: skip
    for sample in samples:
        assert any(rule.search(sample) for rule in SCRIPT_ELEMENT), sample
    assert PAGE_ELEMENT.search('<img src="/api/a">') and PAGE_ELEMENT.search("<a href='/api/b'>")
    assert PAGE_ELEMENT.search("box.innerHTML = '<img src=\\\"/api/c\\\">'")
    for sample in ("window.open('/api/d')", "location.assign(`/api/e`)", "location.href = '/api/f'", "new EventSource('/api/g')"):
        assert SCRIPT_NAVIGATION.search(sample), sample
    assert STYLE_URL.search("background: url(/api/h)") and STYLE_URL.search('url("/api/i")')
    assert not any(rule.search("UI.blobImage(img, '/api/x')") for rule in SCRIPT_ELEMENT)


def test_every_screen_answer_allows_blob_images_and_nothing_wider():
    assert "img-src 'self' blob:;" in responses.CSP
    for kept in ("default-src 'self'", "script-src 'self'", "object-src 'none'", "frame-ancestors 'none'"):
        assert kept in responses.CSP
    assert "data:" not in responses.CSP and "*" not in responses.CSP
