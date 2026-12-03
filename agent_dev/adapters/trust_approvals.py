"""Record the user's approval of hooks, of an MCP launch command, or of the workspace itself.

The approval names the workspace's state DB, so it is created first when missing; creating it records
it as created in the trust ledger, which clears earlier approvals of that path. Kept above
workspace_trust (the ledger) because it opens the database, which itself writes to the ledger.
"""

import contextlib

from agent_dev.adapters import workspace_trust
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.domain.errors import DomainError


def _database(config_root):
    database = workspace_trust.locations_for(config_root).state_db
    if not database.is_file():
        Database(database)
    return database


def approve_command(config_root, name: str, digest_value: str, actor: str, base: str = "", expected=None) -> bool:
    return workspace_trust.record_command_approval(_database(config_root), name, digest_value, actor, base, expected)


def approve_hooks(config_root, digest_value: str, actor: str) -> None:
    workspace_trust.record_hook_approval(_database(config_root), digest_value, actor)


def trust(root, actor: str, *, expected_db, outside: str) -> None:
    """Trust exactly what the user reviewed (trust_review.approve checks the digest first)."""
    workspace_trust.record_trust(root, actor, expected_db=expected_db, outside=outside, create_database=Database)


def before_write(root):
    """Before DevRoster writes the messenger or environment file (under the setup lock): the parts
    as they are, only when they give exactly the trusted pin (one read, compared with the ledger);
    None otherwise (nothing will be pinned)."""
    from agent_dev.adapters import trust_outside

    try:
        pinned = workspace_trust.pinned_outside(root)
        if pinned is None:
            return None
        current = trust_outside.parts(root)
    except (trust_outside.OutsideUnreadable, DomainError, OSError, ValueError):
        return None
    return current if trust_outside.digest_of(current) == pinned else None


def after_write(root, before, *, messenger=None, environment=None) -> None:
    """After that write: pin what was trusted with only DevRoster's own change applied. If anything
    else changed meanwhile (a write that skipped the lock), the pin stays and the folder asks for
    review instead of trusting the other change. ``messenger`` / ``environment`` is the content
    written (the file's JSON value)."""
    from agent_dev.adapters import trust_outside

    if before is None:
        return
    expected = dict(before)
    if messenger is not None:
        expected["messenger"] = trust_outside.messenger_of(messenger)
    if environment is not None:
        expected["environment"] = trust_outside.environment_of(environment)
    workspace_trust.record_outside(root, create_database=Database, expected=trust_outside.digest_of(expected))


@contextlib.contextmanager
def saving_outside(root):
    """Around a DevRoster write of the messenger or environment file: under the setup lock, note
    the trusted parts just before; the caller passes what it wrote to the yielded function, and
    only that change is pinned after. A save never turns files changed outside DevRoster into
    trusted ones."""
    from agent_dev.adapters.trust_outside import setup_lock

    save = _Save(root)
    with setup_lock(root):
        save.before = before_write(root)
        yield save
        if save.written:
            after_write(root, save.before, **save.written)


class _Save:
    """What a write under ``saving_outside`` reports: ``save(messenger=…)`` / ``save(environment=…)``
    with the content written; ``save.unchanged("environment")`` before deriving the new content
    from the file as it is now (it must still be the trusted one, else nothing is pinned)."""

    def __init__(self, root):
        self.root = root
        self.before: dict | None = None
        self.written: dict = {}

    def __call__(self, **written):
        self.written.update(written)

    def unchanged(self, part: str) -> bool:
        from agent_dev.adapters import trust_outside

        if self.before is None:
            return False
        try:
            now = trust_outside.parts(self.root)[part]
        except (trust_outside.OutsideUnreadable, DomainError, OSError, ValueError):
            now = object()
        if now != self.before[part]:
            self.before = None  # read something else than the pin: pin nothing after the write
            return False
        return True
