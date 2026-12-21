"""Watch launchd's enable/disable overrides around isolated runs, and warn (T-197 (A)).

Code inside an isolated run can still call ``launchctl disable|enable`` (launchd's database is no
file the sandbox guards); the override outlives the run. Who made it is unknown, so it is not undone:
- each isolated run is counted (``begin`` … ``Run.end``). The first takes a baseline of ``gui/<uid>``
  and ``user/<uid>``; a thread samples every 5 seconds while runs are active and for 60 seconds after
  the last ended (a detached child may act late), and the last end samples at once;
- a short CLI hands its grace period to the app through a handoff file; changes made while nobody
  watched are recorded, at a lower grade, at the next baseline from the last kept ``last.json``;
- events go to ``launchd_records.Store``, notices to reporters (CLI stderr, the AI CLI run log).
``begin``/``Run.end`` never raise. Only ``launchctl print-disabled`` is run, never ``enable``/``disable``.
"""

from __future__ import annotations

import atexit
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent_dev.adapters import launchd_reads, sandbox_cache_use
from agent_dev.adapters.launchd_reads import PlistReader, console_owner
from agent_dev.adapters.launchd_records import FOLDER, NewerRecord, Store
from agent_dev.core.storage_locations import management_root
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt
from agent_dev.domain.errors import DomainError
from agent_dev.storage.process_registry import GONE, start_identity

LOGGER = logging.getLogger(__name__)
LAUNCHCTL = "/bin/launchctl"
CHILD_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
SWITCH = "DEVROSTER_TEST_LAUNCHD_WATCH"
PERIOD, GRACE, READ_TIMEOUT, START_WAIT = 5.0, 60.0, 1.0, 2.0
CONFIG_KEY = "launchd_watch"
UNSAVED_MOST = 200  # events told while the record failed, kept to be saved later (the newest)
COLLECT_TRIES = 3  # failed collect-only rounds before the thread leaves collecting to the next run

IDLE, STARTING, ACTIVE, ENDING, GRACE_STATE = "idle", "starting", "active", "ending", "grace"
Reporter = Callable[[lt.Notice | str], None]


def switched_off(environ: dict[str, str] | None = None) -> bool:
    """The test-only switch: ``DEVROSTER_TEST_LAUNCHD_WATCH=off`` turns watching off everywhere."""
    return (os.environ if environ is None else environ).get(SWITCH, "") == "off"


def read_domain(domain: str, uid: int) -> lo.DomainRead:
    """``launchctl print-disabled <domain>/<uid>``: the one process this module ever starts."""
    argv = [LAUNCHCTL, "print-disabled", f"{domain}/{uid}"]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=READ_TIMEOUT,
                              env=CHILD_ENV, check=False)
    except subprocess.TimeoutExpired:
        return lo.failed(lo.TIMEOUT)
    except OSError:
        return lo.failed(lo.EXEC)
    return lo.parse(done.stdout) if done.returncode == 0 else lo.failed(lo.EXEC)


class Run:
    """One isolated run being watched. ``end`` counts once, never raises."""

    def __init__(self, monitor: Monitor | None, kind: str):
        self.monitor, self.kind = monitor, kind
        self._lock = threading.Lock()
        self._ended = monitor is None

    def end(self) -> bool:
        """End the run; whether its last sample found something to notice (the run log's line)."""
        with self._lock:
            if self._ended:
                return False
            self._ended = True
        if self.monitor is not None:
            try:
                return self.monitor.finish(self.kind)
            except Exception:  # noqa: BLE001 - watching never fails a run
                log_once("end")
        return False


NOT_WATCHED = Run(None, "")


def _said(views: dict[str, lo.View]) -> dict[str, object]:
    """What a sample says, without when (a later sample saying the same needs no keep)."""
    return {name: (view.values, view.ambiguous, view.malformed) for name, view in views.items()}
_LOGGED: set[str] = set()


def log_once(what: str) -> None:
    if what not in _LOGGED:
        _LOGGED.add(what)
        LOGGER.warning("launchd 감시의 %s 단계를 건너뜀", lt.STEPS.get(what, "기타"))


class Monitor:
    """One process's watch, safe from any thread. Tests inject reads, store, clocks, ids and ``spawn=False``."""

    def __init__(self, store: Store | Callable[[], Store | None] | None, *,
                 read: Callable[[str, int], lo.DomainRead] = read_domain, plist: Callable[[], lo.PlistRead | None] | None = None,
                 uid: int = 0, console: Callable[[], int | None] = console_owner, clock: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic, pid: int | None = None, app: bool = False,
                 spawn: bool = True, period: float = PERIOD, grace: float = GRACE):
        self._store_source = store
        self._store: Store | None = store if isinstance(store, Store) else None
        self.read, self.uid, self.console, self.clock, self.mono = read, uid, console, clock, mono
        self.plist = plist if plist is not None else PlistReader(uid)
        self.pid = os.getpid() if pid is None else pid
        self.app, self.spawn, self.period, self.grace = app, spawn, period, grace
        self._cv = threading.Condition()
        self._sample_lock = threading.Lock()
        self._flush_lock = threading.Lock()  # one flush at a time: taken, saved or put back as a whole
        self._file_lock = threading.Lock()
        self._task_lock = threading.Lock()
        self.state = IDLE
        self.count = 0
        self.generation = 0
        self.kinds: Counter[str] = Counter()
        self.interval: set[str] = set()
        self.grace_kinds: list[str] = []
        self.grace_until = 0.0
        self.following_until = self.follow_closed = 0.0
        self.serving = False
        self.chain = lo.Chain()
        self.queue: list[lo.Event] = []
        self.inflight: list[lo.Event] = []  # taken by the flush under way, not saved yet
        self.unsaved: list[lo.Event] = []  # told already, the record failed: saved next round
        # Told but never saved (past the cap, a newer record): the chain never moves the kept sample.
        self.lost = False
        self.tasks: list[tuple[str, Any]] = []
        self.front = 0  # under _task_lock: where a batch puts back what it put off (in order, before newer tasks)
        self.pause_until = 0.0  # a failed comparison is tried again after a round's wait, not at once
        self.thread: threading.Thread | None = None
        self.marker = f"{self.pid}-{secrets.token_hex(4)}"
        self.marked = False
        self.followed: dict[str, tuple[int, float]] = {}  # handoff -> (generation, until)
        self.keep_due = False  # a kept sample is due: a followed handoff, or a keep that had to wait
        self.reporters: list[Reporter] = []
        self.reminded = False
        self.collect_due = self.outside_due = False
        self.collect_misses = 0  # collect rounds failed in a row (since this run began)
        # The baseline went through Store.advance: only then are later samples kept (none passed over).
        self.advanced = False

    # --- the store ------------------------------------------------------------------------------

    def store(self) -> Store | None:
        if self._store is None and callable(self._store_source):
            try:
                self._store = self._store_source()
            except Exception:  # noqa: BLE001 - no management folder: watch and report, keep no record
                log_once("store")
                self._store_source = None
        return self._store

    # --- run lifetime ---------------------------------------------------------------------------

    def begin(self, kind: str) -> Run:
        with self._cv:
            if self.state == STARTING:  # waited before counted: an interrupt here leaves nothing behind
                self._cv.wait_for(lambda: self.state != STARTING, START_WAIT)
            self.count += 1
            self.generation += 1
            self.kinds[kind] += 1
            self.interval.add(kind)
            if not self.reminded:
                self.reminded = True
                self.tasks.append(("remind", None))
            # Last round run, and its last sample kept: until then a run carries the chain on.
            fresh = self.state == IDLE and self.mono() >= self.following_until <= self.follow_closed and not self._keeping()
            if fresh:
                self.state = STARTING
                self.chain = lo.Chain()
            elif self.state != STARTING:
                self.state = ACTIVE
                if self.marked:
                    self.tasks.append(("unmark", None))
            self._wake()
        if not fresh:
            return Run(self, kind)
        try:
            at, _ = self._step("running")
        except BaseException:
            with self._cv:
                self.count -= 1
                self.kinds[kind] -= 1
                self.state = IDLE
                self._cv.notify_all()
            raise
        with self._cv:
            if self.state == STARTING:
                self.state = ACTIVE
            self.advanced = self.lost = False
            self.collect_due, self.collect_misses = True, 0  # handoffs of processes that stopped with unsaved events
            self.tasks.append(("outside", (at, self.chain)))
            self._cv.notify_all()
            self._wake()
        return Run(self, kind)

    def finish(self, kind: str) -> bool:
        with self._cv:
            self.count -= 1
            self.kinds[kind] -= 1
            if self.count > 0:
                return False
            self.state = ENDING
            generation = self.generation
            kinds = sorted(self.interval)
        _, events = self._step("running")
        noticed = any(event.get("grade") == "notice" for event in events)
        with self._cv:
            if self.generation != generation or self.count > 0:
                return noticed
            self.state = GRACE_STATE
            self.grace_until = self.mono() + self.grace
            self.grace_kinds = kinds
            self._wake()
        if not self.app:
            self._run_tasks(final=True)  # the baseline's comparison first: a short command may exit before the thread
            self._compare_due()
            self._mark(generation)
        self._flush()  # saved now even if the handoff or the baseline's comparison failed
        self.keep_due = True  # kept now (one may exit before the grace ends) and at its end (never backwards)
        self._keep_last()
        return noticed

    def close(self) -> None:
        """The app's exit: what it watched is kept (best effort; changes saved were kept the round after)."""
        try:
            self._run_tasks(final=True)  # a comparison still due first, as at a short command's end
            self._compare_due()
            self._flush()
            self._keep_last()
        except Exception:  # noqa: BLE001 - watching never fails an exit
            log_once("end")

    def _mark(self, generation: int) -> None:
        """Write the handoff now (a short CLI may exit next); its sample and pending are taken together."""
        store = self.store()
        if store is None:
            return
        with self._file_lock, self._sample_lock, self._cv:
            # Idle too while marked: the grace's last sample may be unsaved when it closed.
            if self.generation != generation or self.state != GRACE_STATE and not (self.state == IDLE and self.marked):
                return
            views = self.chain.views()
            kinds, pending = list(self.grace_kinds), [*self.unsaved, *self.inflight, *self.queue]
            if not views:
                return
            start = start_identity(self.pid)
            head = {"version": 1, "pid": self.pid, "start": None if start in (None, GONE) else str(start),
                    "generation": generation, "until": self.clock() + self.grace_until - self.mono(),
                    "at": max(view.at for view in views.values()), "kinds": kinds, "pending": pending}
            try:
                store.write_marker(self.marker, head, lo.compact(views, names=False))
                self.marked = True
            except Exception:  # noqa: BLE001 - watching never fails a run
                log_once("handoff")

    # --- sampling -------------------------------------------------------------------------------

    def _reads(self) -> dict[str, lo.DomainRead]:
        reads = {domain: self.read(domain, self.uid) for domain in lo.DOMAINS}
        if not reads[lo.GUI].good and reads[lo.GUI].state == lo.FAILED and self.console() not in (None, self.uid):
            reads[lo.GUI] = lo.DomainRead(lo.NO_GUI)
        return reads

    def _step(self, phase: str, only_status: bool = False) -> tuple[float, list[lo.Event]]:
        """One sample; its events are queued before the sample lock is let go (never in no list)."""
        with self._sample_lock:
            return self._observe(phase, only_status)

    def _observe(self, phase: str, only_status: bool, chain: lo.Chain | None = None) -> tuple[float, list[lo.Event]]:
        """``_step`` with the sample lock already held (``chain``: a handoff's, compared apart)."""
        with self._cv:
            kinds = sorted(self.interval) or list(self.grace_kinds)
            if chain is None:
                self.interval = {kind for kind, count in self.kinds.items() if count > 0}
                chain = self.chain
        reads = self._reads()
        at = self.clock()
        events = chain.observe(at, reads, self.plist, phase, kinds)
        with self._cv:
            self.queue += [event for event in events if not only_status or event["type"] == "status"]
        return at, events

    # --- the thread -----------------------------------------------------------------------------

    def _wake(self) -> None:
        """Called with ``_cv`` held: start the thread if it is not running, else wake it."""
        if not self.spawn:
            return
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._loop, name="devroster-launchd-watch", daemon=True)
            try:
                self.thread.start()
            except RuntimeError:  # no thread now: runs still sample at begin and end, tried again next wake
                self.thread = None
                log_once("thread")
        self._cv.notify_all()

    def _keeping(self) -> bool:
        return self.keep_due and self.advanced and not self.lost

    def _busy(self) -> bool:
        return (self.state != IDLE or self.serving or bool(self.queue) or bool(self.tasks) or bool(self.unsaved)
                or (self.collect_due and self._store is not None and self.collect_misses < COLLECT_TRIES)
                or self.mono() < self.following_until or self._keeping())

    def _loop(self) -> None:
        try:
            while True:
                with self._cv:
                    if not self._busy():
                        self.thread = None
                        return
                    if not self.queue and (not self.tasks or self.mono() < self.pause_until):
                        self._cv.wait(self.period)
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - one bad round never ends the watch
                    log_once("tick")
        finally:
            with self._cv:
                if self.thread is threading.current_thread():
                    self.thread = None

    def tick(self) -> None:
        """One round: pending work, then a sample if one is due, then the app's handoffs."""
        self._run_tasks()
        with self._cv:
            state, now = self.state, self.mono()
            ended, closing = state == GRACE_STATE and now >= self.grace_until, (self.generation, self.grace_until)
            following = now < self.following_until
            # Following's last round samples too, counted as run only after it (a run meanwhile keeps the chain).
            follow_end, closing_follow = not following and self.following_until > self.follow_closed, self.following_until
        if state in (ACTIVE, GRACE_STATE) or following or follow_end:
            phase = "running" if state == ACTIVE else "grace" if state == GRACE_STATE else "handoff"
            self._step(phase)  # at the end of the grace period too: its last sample
            self._compare_due()
        if follow_end:
            with self._cv:  # kept like a grace's end, even after the app's own grace was kept
                self.keep_due = True
        if ended:
            with self._cv:  # closed only if it is still the grace period that was ending
                ended = self.state == GRACE_STATE and (self.generation, self.grace_until) == closing
                self.state = state = IDLE if ended else self.state
                self.keep_due = self.keep_due or ended  # with the switch: a run beginning now carries the chain on
        if ended or (self.keep_due and state in (IDLE, ACTIVE, GRACE_STATE)):  # following too
            self._keep_last()
        if follow_end:  # closed after the keep: a run beginning before it keeps the followed chain
            with self._cv:
                self.follow_closed = max(self.follow_closed, closing_follow)
        if self.serving:
            self._follow()
        self._flush()
        if self.marked and state == IDLE:
            self._unmark(idle=True)

    def _run_tasks(self, final: bool = False) -> None:
        """One batch at a time: an end waits for the thread's batch (its baseline's comparison)."""
        with self._task_lock:
            with self._cv:
                tasks, self.tasks = self.tasks, []
            try:
                for name, value in tasks:
                    # An older comparison waits (never passed), as does a failed one until its round's wait ends.
                    if name in ("outside", "start") and (self.front or value and value[2:] == (True,) and not final
                                                         and self.mono() < self.pause_until):
                        with self._cv:
                            self.tasks.insert(self.front, (name, value))
                            self.front += 1
                        continue
                    try:
                        {"outside": lambda value: self._outside(*value), "unmark": lambda _: self._unmark(),
                         "remind": lambda _: self._remind(), "start": lambda _: self._start()}[name](value)
                    except Exception:  # noqa: BLE001 - one task never stops the rest, nor an end
                        log_once(name)
            finally:
                self.front = 0

    def _compare_due(self) -> None:
        with self._task_lock:  # the baseline read nothing: its first good view, after older comparisons
            try:
                if self.outside_due and self.chain.firsts() and not any(name == "outside" for name, _ in self.tasks):
                    self._outside(0.0)
            finally:
                self.front = 0

    def _start(self) -> None:
        """App start: one sample against the last kept one (time nobody watched)."""
        with self._sample_lock:  # checked and sampled as one: a run beginning meanwhile waits
            with self._cv:
                if self.state != IDLE:
                    return
                self.chain = chain = lo.Chain()
            at, _ = self._observe("handoff", only_status=True)
        with self._cv:
            self.advanced = self.lost = False
        self._outside(at, chain)  # its own chain, even if a run began since

    def _flush(self) -> None:
        """Save the queue: taken, saved or put back under one lock (``_keep_last`` never sees it half done)."""
        with self._flush_lock:
            with self._cv:
                events, self.queue = self.queue, []
                self.inflight = events
            try:
                self._save(events)
            finally:
                with self._cv:
                    self.inflight = []

    def _save(self, events: list[lo.Event]) -> None:
        store = self.store()
        if store is None:  # no management folder: told here, no record kept
            self._tell(events)
            return
        with self._cv:
            unsaved, self.unsaved = self.unsaved, []
            self.inflight = [*unsaved, *self.inflight]
        if unsaved:  # told when the record failed: saved now, not told again
            try:
                kept = store.add(unsaved)
            except NewerRecord:
                log_once("record")
                self.lost, kept = True, []
            except Exception:  # noqa: BLE001 - a full disk, say, or anything else: kept for the next round
                log_once("save")
                kept = None
            if kept is None:
                self._keep_unsaved(unsaved)
            with self._cv:
                self.inflight = list(events)  # this round's batch is still in flight
            if kept is not None:
                self.keep_due = self.keep_due or any(event["type"] == "change" for event in unsaved)
                self._remark()
        with self._cv:
            collect, self.collect_due = self.collect_due, False
        if not (events or collect):
            return
        try:
            # Its own handoff is marked collected in the same write (never collected again after a stop).
            numbered = store.add(events, own=self.marker if self.marked and not self.app else None)
        except NewerRecord:  # a newer DevRoster's record: nothing saved here, told instead
            log_once("record")
            self._tell(events)
            self.lost = True
            return
        except Exception:  # noqa: BLE001 - a full disk, say: told now, saved (and collected) again next round
            log_once("save")
            self._tell(events)
            self._keep_unsaved(events)
            with self._cv:
                self.collect_due = self.collect_due or collect
                self.collect_misses += collect  # a lasting error: the next run collects (the thread may end)
            self._remark(settled=True)
            return
        if numbered is None:  # the record was busy: next round
            with self._cv:
                self.queue, self.inflight = events + self.queue, []
                self.collect_due = self.collect_due or collect
                self.collect_misses += collect  # busy every round: the next run collects (as a failure)
            self._remark()  # into the handoff too: this process may stop before the next round
            return
        self._remark(settled=True)
        self.collect_misses = 0 if collect else self.collect_misses
        self.keep_due = self.keep_due or any(event["type"] == "change" for event in events)  # kept next round
        for event in numbered:
            self._report(lt.warning(event, self.uid))

    def _keep_unsaved(self, events: list[lo.Event]) -> None:
        with self._cv:
            kept = [*self.unsaved, *events]
            self.lost = self.lost or len(kept) > UNSAVED_MOST
            self.unsaved = kept[-UNSAVED_MOST:]

    def _remark(self, settled: bool = False) -> None:
        """Rewrite the handoff's pending; ``settled``: this round's batch is saved or unsaved, not in flight."""
        with self._cv:
            self.inflight = [] if settled else self.inflight
            generation = self.generation
        if self.marked and not self.app:
            self._mark(generation)

    def _tell(self, events: list[lo.Event]) -> None:
        """Report notices that could not be saved (and so got no number) straight away."""
        for event in events:
            if event.get("grade") == "notice":
                self._report(lt.warning(event, self.uid))

    def _report(self, message: lt.Notice | str) -> None:
        for reporter in list(self.reporters):
            try:
                reporter(message)
            except Exception:  # noqa: BLE001 - watching never fails a run
                log_once("report")

    def _remind(self) -> None:
        store = self.store()
        if store is None:
            return
        count = len(store.unseen()[1])
        if count:
            self._report(lt.reminder(count))

    def _outside(self, at: float, chain: lo.Chain | None = None, tried: bool = False) -> None:
        """Compare each domain's first view with the last kept sample (time nobody watched), even on a retry."""
        store = self.store()
        if store is None:
            return
        with self._sample_lock:
            source = chain or self.chain
            views = source.firsts()
        self.outside_due = not views
        if not views:
            return
        try:
            with self._file_lock:  # saved first, then the baseline moves (a stop in between loses nothing)
                numbered = store.advance(lo.compact(views), max(view.at for view in views.values()))
        except NewerRecord:
            log_once("record")
            return
        except (OSError, DomainError):  # tried once more after a round's wait; then the next baseline compares it
            log_once("save")
            if tried:
                return
            numbered, self.pause_until, tried = None, self.mono() + self.period, True
        with self._cv:
            if numbered is None:  # the record was busy: again next round, nothing kept meanwhile
                self.tasks.insert(self.front, ("outside", (at, source, tried)))  # first again, after older put-offs
                self.front += 1
                return
            self.advanced = True
        for event in numbered:  # record grade as a rule: nothing to report
            self._report(lt.warning(event, self.uid))

    def _keep_last(self) -> None:
        """Move the kept sample to the latest views (compared up to each first view) once all is saved."""
        store = self.store()
        with self._sample_lock:
            chain = self.chain
            views, firsts = chain.views(), chain.firsts()
        if not views:  # nothing to keep: the next first view is compared (``outside_due``)
            self.keep_due = False
        if store is None or not views or not self.advanced or self.lost:
            return
        self._flush()
        with self._cv:
            # Not all saved or compared (later, or never), or a new run took over the chain meanwhile.
            if self.queue or self.inflight or self.unsaved or self.lost or self.chain is not chain or any(
                    name == "outside" for name, _ in self.tasks):
                if self.chain is chain:  # another chain's keep_due is its own
                    self.keep_due = True
                return
        try:
            with self._file_lock:
                numbered = store.advance(lo.compact(views), max(view.at for view in views.values()),
                                         first=lo.compact(firsts))
        except NewerRecord:
            log_once("record")
            numbered = False
        except (OSError, DomainError):  # the kept sample stays: the next baseline compares it
            log_once("save")
            numbered = False
        if numbered is None or numbered is False:  # busy: next round (the thread stays while due); failed: dropped
            with self._cv:
                if self.chain is chain:  # a new chain's keep_due is its own
                    self.keep_due = numbered is None
            return
        for event in numbered:
            self._report(lt.warning(event, self.uid))
        with self._sample_lock, self._cv:  # a change saved, or a new chain, since the views were taken: kept next round
            self.keep_due = self.chain is not chain or _said(chain.views()) != _said(views)
        now = self.clock()
        self.followed = {name: seen for name, seen in self.followed.items() if seen[1] > now}

    def _unmark(self, idle: bool = False) -> None:
        store = self.store()
        if store is None or not self.marked:
            return
        with self._file_lock:
            with self._cv:  # it stays while anything is unsaved; a late task never removes a later end's handoff
                if self.unsaved or self.lost or self.queue or self.inflight or (idle and self.state != IDLE) or (
                        not idle and self.state in (GRACE_STATE, IDLE)):
                    return
            store.remove_marker(self.marker)
            self.marked = False

    # --- the app follows handoffs ---------------------------------------------------------------

    def serve(self) -> None:
        """App only: keep the thread, follow other processes' handoffs, check ``last.json`` once."""
        with self._cv:
            if self.serving:
                return
            self.serving = self.app = True
            if self.spawn:  # a monitor without its own thread (tests) leaves its exit to its caller
                atexit.register(self.close)
            self.tasks.append(("start", None))
            self._wake()

    def _follow(self) -> None:
        store = self.store()
        if store is None:
            return
        now = self.clock()
        fresh: list[tuple[str, dict[str, Any]]] = []
        collect = False
        for name, head in store.markers():
            if head["pid"] == self.pid:
                continue
            collect = collect or bool(head["pending"])
            if head["until"] <= now or self.followed.get(name, (None, 0.0))[0] == head["generation"]:
                continue
            if head.get("too_large"):  # no sample to take over: followed, told once
                self.followed[name] = (head["generation"], head["until"])
                with self._cv:
                    self.queue.append(_status("handoff_too_large", now))
            else:
                fresh.append((name, head))
        if collect:
            self.collect_due = True
        for name, head in sorted(fresh, key=lambda item: item[1]["at"]):  # each compared (merged if seen twice)
            try:
                body = store.body(name, head)
            except OSError:
                body = None
            views = lo.expand(body) if body is not None else None
            if not views:  # not followed yet: read again next round (a write may be under way)
                continue
            chain = lo.Chain()
            chain.seed(views)
            with self._sample_lock:
                with self._cv:  # a run that began before this took its own baseline
                    # A domain the handoff lacks is compared with last.json at the keep; a chain still followed stays.
                    if self.state == IDLE and self.mono() >= self.following_until and not self._keeping():
                        self.chain, self.keep_due, self.lost = chain, True, False
                    else:  # its chain stays (domains it has no view of are filled); this one is compared apart
                        have = self.chain.views()
                        self.chain.seed({domain: view for domain, view in views.items() if domain not in have})
                    self.following_until = max(self.following_until, self.mono() + (head["until"] - now))
                at, _ = self._observe("handoff", False, chain)
            if any(view.at >= at for view in chain.views().values()):  # else compared again next round
                self.followed[name] = (head["generation"], head["until"])

def _status(status: str, now: float) -> lo.Event:
    return {"type": "status", "grade": "record", "status": status, "reason": "", "digest": "", "counts": {},
            "domains": [], "first": now, "last": now}


# --- the process's monitor and the module functions every call site uses -------------------------

_MONITOR: Monitor | None = None
_MONITOR_LOCK = threading.Lock()


def record_folder() -> Path:
    return management_root() / FOLDER


def _default() -> Monitor | None:
    global _MONITOR
    with _MONITOR_LOCK:
        if _MONITOR is None and sys.platform == "darwin":
            _MONITOR = Monitor(lambda: Store(record_folder()), uid=os.getuid())
        return _MONITOR


def install(monitor: Monitor | None) -> Monitor | None:
    """Replace this process's monitor (the check server's, tests); returns the previous one."""
    global _MONITOR
    with _MONITOR_LOCK:
        previous, _MONITOR = _MONITOR, monitor
    return previous


def begin(kind: str, *, isolated: bool, source: Callable[[], Monitor | None] | None = None) -> Run:
    """Start counting one run. Never raises; ``NOT_WATCHED`` when there is nothing to watch.
    ``source`` gives the monitor to use (the check server passes its own, or none)."""
    if not isolated or switched_off():
        return NOT_WATCHED
    try:
        monitor = (source or _default)()
        return NOT_WATCHED if monitor is None else monitor.begin(kind)
    except Exception:  # noqa: BLE001 - watching never fails a run
        log_once("begin")
        return NOT_WATCHED


@contextmanager
def watched(wrapped: Any, kind: str, source: Callable[[], Monitor | None] | None = None) -> Iterator[Run]:
    """Watch a short run: release its cache first, then end the run (the sample takes up to 2s)."""
    watch_run = NOT_WATCHED
    try:  # begun inside: an interrupt while it samples still releases the cache
        watch_run = begin(kind, isolated=wrapped.isolation.get("state") == "isolated", source=source)
        yield watch_run
    finally:
        try:
            wrapped.release()
        finally:
            watch_run.end()


def end_when_gone(process: Any, watch_run: Run, release: Callable[[], None], every: float = 0.5) -> bool:
    """For a supervised run (preview): wait for the supervisor, release as before, always end."""
    try:
        return sandbox_cache_use.release_when_gone(process, release, every)
    finally:
        watch_run.end()


def report_to(reporter: Reporter) -> Callable[[], None]:
    """Send this process's new notices to ``reporter``; returns the function that stops it."""
    try:
        monitor = _default()
    except Exception:  # noqa: BLE001 - watching never fails a command
        log_once("begin")
        monitor = None
    if monitor is None:
        return lambda: None
    monitor.reporters.append(reporter)
    return lambda: monitor.reporters.remove(reporter) if reporter in monitor.reporters else None


def serve_handoffs() -> None:
    """The app: follow short commands' grace periods and record time nobody watched."""
    if switched_off():
        return
    try:
        monitor = _default()
        if monitor is not None:
            monitor.serve()
    except Exception:  # noqa: BLE001 - watching never fails a run
        log_once("serve")


READ_FAILED = launchd_reads.READ_FAILED


def doctor_line(store: Store | None = None, *, uid: int = 0, plist: Callable[[], lo.PlistRead | None] | None = None,
                now: float | None = None, off: bool | None = None) -> launchd_reads.Doctor | None:
    """(status, message, fix) for ``devroster doctor`` on macOS; None elsewhere."""
    if store is None:
        if sys.platform != "darwin":
            return None
        uid = os.getuid()
        plist = PlistReader(uid)
        try:
            store = Store(record_folder())
        except Exception:  # noqa: BLE001 - doctor never fails on this check
            return READ_FAILED
    return launchd_reads.doctor(store, uid, plist, time.time() if now is None else now,
                                switched_off() if off is None else off)


def watch_folder(config: dict[str, Any]) -> Path | None:
    """The record folder a parent process put into a child's settings (the check server)."""
    value = config.get(CONFIG_KEY)
    return Path(value) if isinstance(value, str) and os.path.isabs(value) else None


def child_setting() -> dict[str, str]:
    """What a parent puts into a child server's settings so the child records in the same folder
    (a child may not get ``DEVROSTER_HOME``). Empty when there is nothing to watch."""
    if sys.platform != "darwin" or switched_off():
        return {}
    try:
        return {CONFIG_KEY: str(record_folder())}
    except Exception:  # noqa: BLE001 - no management folder: the child simply does not watch
        log_once("child")
        return {}


def child_monitor(config: dict[str, Any]) -> Monitor | None:
    """The check server's own monitor, only when its parent asked for one (never the default:
    without the setting it would guess the management folder)."""
    if sys.platform != "darwin" or switched_off():
        return None
    try:
        folder = watch_folder(config)
        return Monitor(Store(folder), uid=os.getuid()) if folder is not None else None
    except Exception:  # noqa: BLE001 - watching never fails a run
        log_once("child")
        return None
