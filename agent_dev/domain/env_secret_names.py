"""Which shell and root ``.env`` values are secrets beyond the old name rule (T-186).

A value in the mask list is not only hidden: backups, Studio sends and publishing refuse
content that holds it. So a value found by the wider rule here is kept out of the list when it
is common text (short, a number, a common word, a path, an address without credentials).
Values under the old rule (``is_secret_key``) are masked as before, whatever they are.
"""

import re
import urllib.parse
from collections.abc import Callable

OLD = re.compile(r"(^|_)(TOKEN|KEY|SECRET|PASSWORD|PAT|CREDENTIAL)(_|$)", re.IGNORECASE)

# Anywhere in the name: words that only name secrets.
STRONG = frozenset({
    "TOKEN", "KEY", "SECRET", "PASSWORD", "PASSWORDS", "PASSWD", "PASSPHRASE", "PAT",
    "CREDENTIAL", "CREDENTIALS", "APIKEY",
})  # fmt: skip
# Only as the last piece: words that also start plain settings (AUTH_URL, COOKIE_NAME, JWT_ISSUER).
WEAK = frozenset({
    "AUTH", "AUTHORIZATION", "COOKIE", "PASS", "PWD", "CRED", "CREDS", "KEYS", "SECRETS", "TOKENS", "JWT",
})  # fmt: skip
# A piece ending in one of these (PGPASSWORD, GITHUBTOKEN, SIGNINGKEY). A glued PASS is left
# out: BYPASS and ASKPASS end in it.
ENDINGS = (
    "PASSWORD", "PASSWD", "PASSPHRASE", "SECRET", "TOKEN", "APIKEY", "AUTHKEY", "SECRETKEY",
    "PRIVATEKEY", "ACCESSKEY", "SIGNINGKEY", "ENCRYPTIONKEY", "MASTERKEY", "HMACKEY",
)  # fmt: skip
NOT_ENDINGS = frozenset({"TIKTOKEN"})
KNOWN = frozenset({"DOCKER_AUTH_CONFIG", "BW_SESSION", "FASTLANE_SESSION"})
KNOWN_PREFIXES = ("OP_SESSION_",)
# The shell's own folders and the agent socket: paths, never secrets.
EXCEPT = frozenset({"PWD", "OLDPWD", "SSH_AUTH_SOCK"})
# A last piece that describes a secret instead of holding it (APIKEY_HEADER, TOKEN_URL).
DESCRIBES = frozenset({
    "HEADER", "NAME", "URL", "URI", "ENDPOINT", "HOST", "PORT", "ISSUER", "AUDIENCE", "AUD", "ALG",
    "ALGORITHM", "TYPE", "MODE", "PREFIX", "EXPIRY", "EXPIRES", "TTL", "LENGTH", "SIZE", "LIMIT",
    "COUNT", "ENABLED", "DISABLED", "REGION", "FILE", "PATH", "DIR", "FOLDER",
})  # fmt: skip
COMMON = frozenset({
    "true", "false", "yes", "no", "on", "off", "none", "null", "nil", "empty",
    "postgres", "password", "changeme", "example", "secret", "admin", "root", "guest", "default", "test",
    "bearer", "basic", "digest", "oauth", "oauth2", "plain", "login", "cram-md5", "sessionid",
    "authenticated", "anonymous", "keychain",
})  # fmt: skip
SHORTEST = 6  # as environment.short_secret_keys: shorter values hide the same letters elsewhere
TOKEN_SHORTEST = 20
_VERSION = re.compile(r"V\d+")
_PATH_START = re.compile(r"(?:/|~/|[A-Za-z]:[\\/])")
_PATH_TEXT = re.compile(r"[A-Za-z0-9._/~:\\-]+")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_AUTHORITY_END = re.compile(r"[/?#\s,;\"'\])]")
_OAUTH_FILLERS = frozenset({"x-oauth-basic", "x"})


def _pieces(key: str) -> list[str]:
    """Upper-case pieces of a name: numbers, ``V2`` and trailing digits dropped (DB_PASSWORD2, CI_JOB_JWT_V2)."""
    pieces: list[str] = []
    for piece in re.split(r"[_.-]+", key.upper()):
        if not piece or piece.isdigit() or _VERSION.fullmatch(piece):
            continue
        pieces.append(piece.rstrip("0123456789") or piece)
    return pieces


def secret_name(key: str) -> str | None:
    """"old" for the old rule (masked whatever the value), "new" for a name only the wider rule
    finds (masked when the value can be a secret), None otherwise."""
    if OLD.search(key):
        return "old"
    name = key.upper()
    if name in EXCEPT:
        return None
    if name in KNOWN or name.startswith(KNOWN_PREFIXES):
        return "new"
    pieces = _pieces(key)
    if not pieces or pieces[-1] in DESCRIBES:
        return None
    if pieces[-1] in WEAK or any(piece in STRONG for piece in pieces):
        return "new"
    if any(piece.endswith(ENDINGS) and piece not in NOT_ENDINGS for piece in pieces):
        return "new"
    return None


def maskable(value: str, exists: Callable[[str], bool]) -> bool:
    """Whether a value found by the wider rule can be a secret: not short, not a number, not a
    common word, not a whole address without credentials, not a path. ``exists`` tells whether a
    path is there (the caller's file system)."""
    text = value.strip()
    if len(text) < SHORTEST or text.isdigit() or text.lower() in COMMON:
        return False
    scheme = _SCHEME.match(text)
    if scheme and "@" not in _authority(text, scheme.end()):
        return False
    if _PATH_START.match(text):
        if _PATH_TEXT.fullmatch(text) and any(c in text for c in "._-"):
            return False  # path letters only; standard base64 holds "+" or "=" or none of "._-"
        try:
            if exists(text):  # a path that is there, spaces and all ("Application Support")
                return False
        except (OSError, ValueError):
            pass
    return True


def _authority(text: str, start: int) -> str:
    end = _AUTHORITY_END.search(text, start)
    return text[start : end.start() if end else len(text)]


def url_secrets(value: str, exists: Callable[[str], bool]) -> set[str]:
    """Passwords (and token user parts) of every ``scheme://userinfo@`` in a value, raw and
    percent-decoded, each that can be a secret. Every scheme position is read on its own, so
    addresses joined by "," or ";" are all read; the last "@" of the authority ends userinfo."""
    found: set[str] = set()
    for match in _SCHEME.finditer(value):
        authority = _authority(value, match.end())
        if "@" not in authority:
            continue
        userinfo = authority.rsplit("@", 1)[0]
        scheme = match.group(0)[:-3].lower()
        user, colon, password = userinfo.partition(":")
        candidates: list[str] = []
        if colon and password and password.lower() not in _OAUTH_FILLERS:
            if password not in {user, scheme} and urllib.parse.unquote(password) not in {user, scheme}:
                candidates += [password, urllib.parse.unquote(password)]
        else:
            token = user if colon else userinfo
            if len(token) >= TOKEN_SHORTEST and any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
                candidates += [token, urllib.parse.unquote(token)]
        found |= {text for text in candidates if text and maskable(text, exists)}
    return found
