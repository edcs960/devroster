"""``devroster launchd-check <name> enabled|disabled``: before a revert, is the value still there?

The app screen shows a revert command later than the change it saw, so it puts this check first.
It reads now what a watch sample reads — both domains (``launchd_watch.read_domain``, the same
limits and time limit), then the override file — and answers with ``lo.still``: ②a's command
rule by its own code (reviews b-10 to b-15). It only reads; it starts no watch and writes nothing.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

from agent_dev.adapters import launchd_reads, launchd_watch
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt

Read = Callable[[str, int], lo.DomainRead]


def reads(uid: int, read: Read, console: Callable[[], int | None]) -> dict[str, lo.DomainRead]:
    """Both domains, as the watch reads them (no GUI session of this user: ``no_gui``)."""
    found = {domain: read(domain, uid) for domain in lo.DOMAINS}
    if not found[lo.GUI].good and found[lo.GUI].state == lo.FAILED and console() not in (None, uid):
        found[lo.GUI] = lo.DomainRead(lo.NO_GUI)
    return found


def answer(label: str, value: str, uid: int, read: Read, console: Callable[[], int | None],
           plist: Callable[[], lo.PlistRead | None]) -> bool:
    """The listing first, then the file (a value saved meanwhile is not missed, review b-14)."""
    try:
        key = lo.label_id(label.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    now = reads(uid, read, console)
    return lo.still(now, plist(), key, value)


def main(arguments: list[str]) -> int:
    if len(arguments) != 2 or arguments[1] not in (lo.ENABLED, lo.DISABLED) or not arguments[0]:
        print(lt.CHECK_USAGE, file=sys.stderr)
        return 2
    if sys.platform != "darwin":
        print(lt.CHECK_USAGE, file=sys.stderr)
        return 2
    uid = os.getuid()
    same = answer(arguments[0], arguments[1], uid, launchd_watch.read_domain, launchd_reads.console_owner,
                  launchd_reads.PlistReader(uid))
    print(lt.CHECK_SAME if same else lt.CHECK_DIFFERENT)
    return 0 if same else 1
