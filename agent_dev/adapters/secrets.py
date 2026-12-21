"""Execution boundary for registered environment secrets; never persisted as values.

The mask list is every secret-named shell / root ``.env`` value, every project environment
value and every shared connection value. A value kept in the OS store that cannot be returned
now (locked keychain, settings copied from another computer) would be missing from it and so
never masked. ``redaction`` reads everything once and also names what is missing (D-20):
work that sends content out or stores it refuses through ``require_readable`` and masks with
exactly the list that passed the check; screens only warn.
"""

import os
import threading
import time
from pathlib import Path

from agent_dev.adapters import honeytokens, secret_status
from agent_dev.config.settings import is_secret_key
from agent_dev.domain import env_secret_names
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.honeytoken import DecoyText, RegisteredDecoy

UNREADABLE = (
    "OS 보안 저장소에서 읽지 못한 값이 있어 비밀값을 모두 가릴 수 없습니다: {keys}. "
    "키체인 잠금을 확인하거나, 다른 컴퓨터·계정에서 옮겨 온 설정이면 AI·환경 설정"
    "(공유 인증은 공통 설정)에서 값을 다시 입력한 뒤 시도해주세요."
)
_STATUS_TTL = secret_status.TTL
_status_cache = secret_status.cache
_status_lock = secret_status.lock
_status_running = secret_status.running
forget_status = secret_status.forget_status


class SecretsUnreadable(DomainError):
    """A registered value cannot be read, so the mask list is incomplete (D-20)."""

    def __init__(self, missing):
        super().__init__(ErrorCode.AUTH_REQUIRED, UNREADABLE.format(keys=", ".join(missing[:10])))
        self.missing = list(missing)


def _plain(root, names=()):
    """Secret-named values of the shell and the root ``.env`` (plain text, always readable), and
    those of ``names`` (names used as credentials, which may not look secret).

    Beyond the old name rule (T-186): names the wider rule finds (``PGPASSWORD``, ``DB_PASSWD``,
    ``BASIC_AUTH``) when the value can be a secret, and the password of every address with
    credentials (``postgres://user:password@``) whatever the name."""
    # The shell and .env are read separately: one may set a name the other also sets, and both
    # values stay masked.
    pairs = list(os.environ.items())
    path = Path(root) / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                key = key.strip()
                key = key[len("export "):].strip() if key.startswith("export ") else key
                pairs.append((key, value.strip().strip('"').strip("'")))
    names = set(names)
    found = set()
    for key, value in pairs:
        if not value:
            continue
        kind = env_secret_names.secret_name(key)
        if kind == "old" or key in names or (kind == "new" and env_secret_names.maskable(value, os.path.exists)):
            found.add(value)
        found |= env_secret_names.url_secrets(value, os.path.exists)
    return found


def redaction(root, *, env_file=None, shared_dir=None, decoys=True):
    """(mask values, names of values that could not be read), from one read of every store.

    ``env_file`` and ``shared_dir`` are resolved by the caller when this runs on another thread
    (they depend on the environment of the request, e.g. DEVROSTER_HOME). ``decoys``: DevRoster's
    decoy values are masked too wherever content is stored (T-143 ⑥(e)); they are not secrets, so
    reading them never fails and never makes the list incomplete."""
    values, missing, _plain_values = _collect(root, env_file, shared_dir)
    extra = honeytokens.mask_values() if decoys else ()
    return (merged(values, extra) if extra else values), missing


def merged(*lists):
    """Mask lists joined, each value once. A value registered as well as added as a decoy keeps
    both marks whichever list holds it first (``RegisteredDecoy``): the live log leaves out only
    decoy-only values, object keys are masked with every decoy (T-143)."""
    kept = {}
    for values in lists:
        for value in values:
            old = kept.get(value)
            if old is None:
                kept[value] = value
            elif (isinstance(old, DecoyText) or isinstance(value, DecoyText)) and (
                _registered(old) or _registered(value)
            ):
                kept[value] = RegisteredDecoy(value)
    return tuple(kept.values())


def _registered(value):
    return not isinstance(value, DecoyText) or value.registered


def _collect(root, env_file=None, shared_dir=None):
    """(mask values, unreadable names, values left unmasked at the send boundary)."""
    from agent_dev.adapters import os_vault
    from agent_dev.adapters.credential_refs import in_use
    from agent_dev.adapters.credential_store import CredentialStore
    from agent_dev.adapters.environment import load_entries

    entries = load_entries(root, env_file)
    # Values the user marked as plain settings (T-27, D-21) are not secrets: never masked, and
    # one that cannot be read does not make the list incomplete. A never-classified file
    # (settings is None) counts every value, as before.
    settings = set(entries["settings"] or ())
    keys = {*entries["values"], *entries["vault"]}
    loose = set() if entries["settings"] is not None else {k for k in keys if not is_secret_key(k)}
    used = in_use(root)
    # A credential kept only in the shell or .env under a name that does not look secret (an
    # AI tool's or a connection's credential_ref) is masked too.
    shell = set(_plain(root, used or ()))
    values, missing = set(shell), []
    # A name used to log in is masked even when marked as a setting, whichever was saved first;
    # when the uses cannot be read, every value is masked (and nothing is left plain).
    settings = set() if used is None else settings - used
    # Never classified: values whose name does not look secret stay masked here, as before, but
    # are not masked at the send boundary (T-27 2/2) until the user classifies them.
    loose = set() if used is None else loose - used
    project = {}
    for key, value in entries["values"].items():
        if key not in settings:
            project[key] = value
    for key, entry in entries["vault"].items():
        if key in settings:
            continue
        try:
            project[key] = os_vault.reveal_value(entry)
        except os_vault.VaultError:
            missing.append(key)
    values |= set(project.values())
    shared, shared_missing = CredentialStore.shared_state(shared_dir)
    values |= set(shared)
    # A plain value that equals any secret value (another key's, a shared connection's, a
    # secret-named shell one) stays masked.
    secret = shell | set(shared) | {value for key, value in project.items() if key not in loose}
    plain = {value for key, value in project.items() if key in loose} - secret
    return tuple(values - {""}), sorted(missing) + shared_missing, plain


def boundary(root, pinned=(), checked=()):
    """The list to mask content with right before it leaves (AI prompts, commit and PR text,
    drift requirements), from the same read that passed the readability check.

    The checked list (this read, plus ``checked``: a list the caller already holds) without
    values left plain at the boundary (settings never classified whose name does not look
    secret), plus ``pinned``: credential values a run or job already resolved, masked whatever
    the settings say now. Raises ``SecretsUnreadable`` like require_readable."""
    try:
        values, missing, plain = _collect(root)
    except (OSError, ValueError):
        raise SecretsUnreadable(["(환경변수·공유 인증 파일)"]) from None
    if missing:
        raise SecretsUnreadable(missing)
    kept = {value for value in (*values, *checked) if value and value not in plain}
    return tuple(kept | {value for value in pinned if value})


def registered_secrets(root):
    """The mask list as well as it can be read now (screens and local output)."""
    return redaction(root)[0]


def unreadable_values(root):
    """Names of registered values the OS store cannot return now (project keys and
    ``shared:<connection>:<key>``). Plain env and .env values are always readable."""
    try:
        return redaction(root)[1]
    except (DomainError, OSError, ValueError):
        return ["(환경변수·공유 인증 파일)"]


def require_readable(root, *, decoys=True):
    """The complete mask list, or ``SecretsUnreadable`` before anything leaves this computer
    or is stored. Callers mask with the returned list: the same read that passed the check.
    ``decoys=False``: the list without decoy values (a backup warns about those, T-143)."""
    try:
        values, missing = redaction(root) if decoys else redaction(root, decoys=False)
    except (OSError, ValueError):
        raise SecretsUnreadable(["(환경변수·공유 인증 파일)"]) from None
    if missing:
        raise SecretsUnreadable(missing)
    return values


strict_secrets = require_readable


def environment_unclassified(root):
    """Banner flag (T-27): values not classified yet that are not masked when sent. No values,
    no keychain access; never raises (it runs for every page)."""
    from agent_dev.adapters.environment import unclassified_keys

    try:
        return bool(unclassified_keys(root))
    except Exception:  # noqa: BLE001 -- a notice must never break the page that shows it
        return False


def status_checking(root):
    """Whether a background check for this project is still running (no keychain access)."""
    with _status_lock:
        return str(Path(root).resolve()) in _status_running


def unreadable_status(root, wait=False, refresh=True):
    """Cached names of unreadable values for warnings on screens; never refuses.

    Without ``wait`` the OS store is never touched on the caller's thread: a stale or missing
    entry is refreshed in the background (paths resolved here, on the request's thread) and the
    last known answer, or none, is returned. ``refresh=False`` only reads the cache: an
    endpoint answering without a session must not make anyone read the keychain.
    """
    from agent_dev.adapters.credential_store import shared_directory
    from agent_dev.adapters.environment import environment_file

    key, now = str(Path(root).resolve()), time.monotonic()
    with _status_lock:
        cached = _status_cache.get(key)
        fresh = cached is not None and now - cached[0] < _STATUS_TTL
        if fresh or not refresh or (not wait and key in _status_running):
            return cached[1] if cached else []
        started, token = secret_status.generation[0], object()
        if not wait:
            _status_running[key] = token
    try:
        paths = {"env_file": environment_file(root), "shared_dir": shared_directory()}
    except Exception:  # noqa: BLE001 -- a warning must never break the page that shows it
        paths = None

    def work():
        try:
            missing = (
                ["(환경변수·공유 인증 파일)"]
                if paths is None
                else redaction(root, env_file=paths["env_file"], shared_dir=paths["shared_dir"])[1]
            )
        except (DomainError, OSError, ValueError):
            missing = ["(환경변수·공유 인증 파일)"]
        finally:
            # Only this check's own mark is removed: a newer check started after a value was
            # entered again keeps saying "still checking".
            with _status_lock:
                if _status_running.get(key) is token:
                    del _status_running[key]
        with _status_lock:
            if secret_status.generation[0] == started:  # a value entered meanwhile wins
                _status_cache[key] = (time.monotonic(), missing)
        return missing

    if wait:
        return work()
    threading.Thread(target=work, name="secrets-status", daemon=True).start()
    return cached[1] if cached else []
