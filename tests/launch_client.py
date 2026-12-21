"""What the start page's script does with a one-time start address, for tests (T-182 PR④a).

``redeem`` sends the key of an address to ``POST /launch/redeem`` the way ``launch.js`` does, from a
connection without the test cookie and tab key that conftest.py adds to other local requests.
``has_key`` sees a key in either address form, the current one (``#k=``) and the one before PR④a
(``key=``), so a test that a key is *not* shown cannot pass only because the form changed.
"""

import http.client
import json
import re
from urllib.parse import parse_qsl, urlsplit

KEY = re.compile(r"#k=([A-Za-z0-9_-]+)")
OLD_KEY = re.compile(r"[?&;]key=([A-Za-z0-9_-]+)")
ADDRESS = re.compile(r"/launch\?n=[0-9a-f]{16}&next=[^#\s]*#k=[A-Za-z0-9_-]{43}\Z")
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "empty"}


class _Plain(http.client.HTTPConnection):
    session_cookie = False  # conftest.py: no test cookie, no tab key


def has_key(text: str) -> bool:
    return bool(KEY.search(text) or OLD_KEY.search(text))


def key_of(address: str) -> str:
    found = KEY.search(address)
    assert found, address
    return found.group(1)


def redeem(address: str, *, key: str | None = None, headers=None, body: bytes | None = None):
    """POST the key of ``address`` (or ``key``) with what a page of that origin sends.
    ``headers`` adds or, with None, removes headers. Returns (status, headers, answer)."""
    parts = urlsplit(address)
    asked = dict(parse_qsl(parts.query))
    if body is None:
        body = json.dumps({"key": key_of(address) if key is None else key, "next": asked.get("next", "/")}).encode()
    sent = {"Origin": f"http://{parts.netloc}", **SAME_ORIGIN, "Content-Type": "application/json", **(headers or {})}
    connection = _Plain(parts.hostname, parts.port, timeout=5)
    try:
        connection.request("POST", "/launch/redeem", body, {name: value for name, value in sent.items() if value is not None})
        response = connection.getresponse()
        text = response.read().decode("utf-8")
        return response.status, response.headers, json.loads(text) if text else {}
    finally:
        connection.close()
