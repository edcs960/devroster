"""The app screen's launchd watch notices (T-197 PR②b): adapters.launchd_screen and the two app routes."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import browser_timeout

from agent_dev.adapters import launchd_reads, launchd_screen, launchd_watch
from agent_dev.adapters import launchd_records as lr
from agent_dev.domain import launchd_events as le
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt
from agent_dev.ui import launchd_routes, session
from agent_dev.ui.studio_server import make_server

BROWSER = Path(__file__).with_name("launchd_notice_browser.cjs")

class Stranger(http.client.HTTPConnection):
    session_cookie = False  # conftest.py adds the cookie to every other local request


SEEN_HEADERS = {"X-DevRoster-Action": "launchd-seen", "Content-Type": "application/json"}


def change(index: int, **extra) -> dict:
    label = f"com.example.n{index:02d}"
    return {"type": "change", "label_id": lo.label_id(label.encode()), "label": label, "before": "enabled",
            "after": "disabled", "ambiguous": False, "verified": True, "plist_read": True, "before_confirmed": True,
            "from": 100.0 + index, "to": 105.0 + index, "gap": False, "domains": ["gui"], "phase": "running",
            "kinds": ["gate"], "grade": "notice", **extra}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(launchd_screen, "WATCHED", True)
    return tmp_path


def record(events: list[dict]) -> lr.Store:
    store = lr.Store(launchd_watch.record_folder())
    assert store.add(events) is not None
    return store


@pytest.fixture
def server(home):
    instance = make_server(home / "project", 0)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    yield instance
    instance.shutdown()
    instance.studio.close()
    instance.server_close()
    thread.join(timeout=5)


def call(instance, path, method="GET", headers=None, body: bytes | None = None):
    data = body if body is not None else (b"" if method == "POST" else None)
    request = urllib.request.Request(f"http://127.0.0.1:{instance.server_port}{path}", method=method,
                                     headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def stamp() -> str:
    """The stamp of what the list shows now (a page sends back the one it drew)."""
    try:
        return launchd_screen.notices()["stamp"]
    except launchd_screen.Unreadable:
        return "0" * 64


def seen(instance, epoch, through, headers=None, shown=None):
    body = json.dumps({"epoch": epoch, "through": through, "stamp": stamp() if shown is None else shown}).encode("utf-8")
    return call(instance, launchd_routes.SEEN, "POST", {**SEEN_HEADERS, **(headers or {})}, body)


# --- the module ------------------------------------------------------------------------------------


def test_nothing_is_listed_where_the_watch_does_not_run(home, monkeypatch):
    record([change(1)])
    monkeypatch.setattr(launchd_screen, "WATCHED", False)
    assert launchd_screen.notices() == launchd_screen.NOTHING
    assert launchd_screen.mark_seen("0" * 16, 1, "0" * 64) is False


def test_no_record_is_an_empty_list(home):
    listed = launchd_screen.notices()
    assert (listed["epoch"], listed["notices"], listed["more"]) == ("", [], 0)


def test_notices_come_oldest_first_ten_at_a_time_in_the_cli_words(home):
    store = record([change(index) for index in range(1, 13)])
    epoch, found = store.unseen()
    listed = launchd_screen.notices()
    assert listed["epoch"] == epoch and listed["more"] == 2
    assert [notice["seq"] for notice in listed["notices"]] == list(range(1, 11))
    words = lt.warning(found[0], 0)
    first = listed["notices"][0]
    # the CLI's lines, then (a command follows) the line to check the value now
    assert (first["seq"], first["title"], first["lines"]) == (1, words.title, [*words.lines, lt.check_first(found[0])])
    # A confirmed change of a name shown whole: the CLI's command, for this user's gui domain.
    assert first["command"].startswith("launchctl enable gui/") and first["command"].endswith("/com.example.n01")


def test_a_change_the_override_file_did_not_confirm_has_no_command(home):
    record([change(1, verified=False)])
    notice = launchd_screen.notices()["notices"][0]
    assert notice["command"] is None and lt.NO_COMMAND["differ"] in notice["lines"]


def test_a_record_that_does_not_read_back_is_unreadable_not_empty(home):
    record([change(1)])
    folder = launchd_watch.record_folder()
    (folder / "events.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(launchd_screen.Unreadable):
        launchd_screen.notices()


def test_marking_seen_reports_a_lock_or_write_failure_apart_from_a_new_epoch(home, monkeypatch):
    store = record([change(1)])
    epoch = store.unseen()[0]
    assert launchd_screen.mark_seen("f" * 16 if epoch != "f" * 16 else "e" * 16, 1, stamp()) is False

    def busy(self, epoch, through, limit=None):
        raise TimeoutError("lock")

    monkeypatch.setattr(lr.Store, "mark_seen", busy)
    with pytest.raises(launchd_screen.Unreadable):
        launchd_screen.mark_seen(epoch, 1, "0" * 64)


def test_words_a_merge_changed_since_the_list_was_drawn_are_not_marked_seen(server):
    # Review b-2 (P2): an unconfirmed change was shown without a command; a later observation of
    # the same change confirmed it, which adds the command under the same number. 확인함 from the
    # old list is 409 (the page draws the new words first), not a mark over words never shown.
    store = record([change(1, verified=False)])
    status, before = call(server, launchd_routes.LIST)
    assert status == 200 and before["notices"][0]["command"] is None
    store.add([change(1)])
    status, after = call(server, launchd_routes.LIST)
    assert [n["seq"] for n in after["notices"]] == [1] and after["notices"][0]["command"]
    assert after["stamp"] != before["stamp"]
    assert seen(server, before["epoch"], 1, shown=before["stamp"]) == (409, {"error": launchd_routes.CHANGED})
    assert len(store.unseen()[1]) == 1
    assert seen(server, after["epoch"], 1, shown=after["stamp"]) == (200, {"seen": True})
    assert store.unseen()[1] == []


def test_a_mark_reaches_only_the_notices_the_page_showed(server):
    store = record([change(index) for index in range(1, 13)])
    listed = call(server, launchd_routes.LIST)[1]
    assert seen(server, listed["epoch"], 12, shown=listed["stamp"]) == (200, {"seen": True})
    assert [event["seq"] for event in store.unseen()[1]] == [11, 12]  # not shown yet: still to see


# --- the routes ------------------------------------------------------------------------------------


def test_the_list_route_and_seen_route_clear_the_notices(server):
    store = record([change(index) for index in range(1, 13)])
    status, listed = call(server, launchd_routes.LIST)
    assert status == 200 and [n["seq"] for n in listed["notices"]] == list(range(1, 11)) and listed["more"] == 2
    assert seen(server, listed["epoch"], 10) == (200, {"seen": True})
    status, rest = call(server, launchd_routes.LIST)
    assert [n["seq"] for n in rest["notices"]] == [11, 12] and rest["more"] == 0
    assert seen(server, rest["epoch"], 99) == (200, {"seen": True})  # cut to the last number
    assert call(server, launchd_routes.LIST)[1]["notices"] == []
    assert seen(server, rest["epoch"], 3) == (200, {"seen": True})  # never backwards
    assert store.unseen()[1] == []


def test_seen_refuses_a_request_a_plain_form_or_another_site_could_send(server):
    store = record([change(1)])
    epoch = store.unseen()[0]
    assert seen(server, epoch, 1, {"X-DevRoster-Action": "quit"})[0] == 403
    assert seen(server, epoch, 1, {"Origin": "https://example.test"})[0] == 403
    assert seen(server, epoch, 1, {"Content-Type": "text/plain"})[0] == 415
    big = json.dumps({"epoch": epoch, "through": 1, "stamp": stamp(), "pad": "x" * 2000}).encode("utf-8")
    assert call(server, launchd_routes.SEEN, "POST", SEEN_HEADERS, big)[0] == 413
    good = stamp()
    for body in ({"epoch": epoch, "through": "1", "stamp": good}, {"epoch": epoch, "through": True, "stamp": good},
                 {"epoch": epoch, "through": 0, "stamp": good}, {"epoch": "not-an-epoch", "through": 1, "stamp": good},
                 {"epoch": epoch[:-1] + "g", "through": 1, "stamp": good}, [epoch, 1], {"epoch": epoch, "through": 1},
                 {"epoch": epoch, "through": 1, "stamp": good.upper()}, {"epoch": epoch, "through": 1, "stamp": good[:-1]},
                 {"epoch": epoch, "through": 1, "stamp": 1}):
        assert call(server, launchd_routes.SEEN, "POST", SEEN_HEADERS, json.dumps(body).encode("utf-8"))[0] == 400, body
    assert call(server, launchd_routes.SEEN, "POST", SEEN_HEADERS, b"\xff\xfe{}")[0] == 400
    other = "0" * 16 if epoch != "0" * 16 else "1" * 16
    status, answer = seen(server, other, 1)
    assert status == 409 and answer["error"] == launchd_routes.CHANGED
    assert len(store.unseen()[1]) == 1  # nothing above marked it seen
    assert not store.seen_path.exists()


def raw_post(instance, head: list[tuple[str, str]], body: bytes = b"", *, half_close: bool = False) -> int:
    """A POST written by hand (lengths a client library would fix); the session headers as conftest adds them."""
    with socket.create_connection(("127.0.0.1", instance.server_port), timeout=5) as connection:
        lines = [f"POST {launchd_routes.SEEN} HTTP/1.1", f"Host: 127.0.0.1:{instance.server_port}",
                 f"Cookie: {session.COOKIE_PREFIX}test={session.SECRET}",
                 f"{session.TAB_HEADER}: {session.tab_for(instance.server_port)}",
                 *(f"{name}: {value}" for name, value in [*SEEN_HEADERS.items(), *head])]
        connection.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body)
        if half_close:
            connection.shutdown(socket.SHUT_WR)
        reply = connection.makefile("rb").readline().decode("latin-1")
    return int(reply.split()[1])


def test_seen_answers_each_bad_length_with_its_own_status(server):
    epoch = record([change(1)]).unseen()[0]
    body = json.dumps({"epoch": epoch, "through": 1, "stamp": stamp()}).encode("utf-8")
    size = str(len(body))
    assert raw_post(server, [], body) == 411  # no length
    assert raw_post(server, [("Content-Length", "x")], body) == 400
    assert raw_post(server, [("Content-Length", size), ("Content-Length", size)], body) == 400
    assert raw_post(server, [("Content-Length", "12345678")], body) == 413
    assert raw_post(server, [("Content-Length", "9" * 5000)], body) == 413
    assert raw_post(server, [("Transfer-Encoding", "chunked")], b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)) == 400
    assert raw_post(server, [("Content-Length", str(len(body) + 20))], body, half_close=True) == 400  # short body
    assert raw_post(server, [("Content-Length", "00000" + size)], body) == 200  # zeros in front: the same length


def test_each_route_needs_the_cookie_and_this_ports_tab_key(server):
    record([change(1)])
    folder = launchd_watch.record_folder()
    port = server.server_port
    cookie = f"{session.COOKIE_PREFIX}test={session.SECRET}"
    for path, method in ((launchd_routes.LIST, "GET"), (launchd_routes.SEEN, "POST")):
        for headers in ({"Cookie": cookie}, {session.TAB_HEADER: session.tab_for(port)},
                        {"Cookie": cookie, session.TAB_HEADER: session.tab_for(port + 1)},
                        {"Cookie": cookie, session.TAB_HEADER: session.tab_for(port), "Origin": "https://example.test"}):
            connection = Stranger("127.0.0.1", port, timeout=5)
            body = json.dumps({"epoch": "0" * 16, "through": 1}).encode("utf-8") if method == "POST" else None
            connection.request(method, path, body=body, headers={**SEEN_HEADERS, **headers})
            status = connection.getresponse().status
            connection.close()
            assert status == 403, (path, headers)
    assert not (folder / "seen.json").exists()


def test_a_damaged_record_is_a_retry_on_both_routes_not_empty_nor_changed(server):
    store = record([change(1)])
    epoch = store.unseen()[0]
    store.events_path.write_text("{not json", encoding="utf-8")
    assert call(server, launchd_routes.LIST) == (503, {"error": launchd_routes.UNREAD})
    assert seen(server, epoch, 1) == (503, {"error": launchd_routes.UNSAVED})


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need rights on Windows")
def test_a_broken_link_where_the_record_should_be_is_unreadable(home):
    folder = launchd_watch.record_folder()
    record([change(1)])
    (folder / "events.json").unlink()
    (folder / "events.json").symlink_to(folder / "gone.json")
    with pytest.raises(launchd_screen.Unreadable):
        launchd_screen.notices()
    # doctor reads it the same way (review b-2): a failed read, not "no record"
    assert launchd_reads.doctor(lr.Store(folder), 0, None, time.time(), False) == launchd_reads.READ_FAILED


def test_a_record_that_cannot_be_read_answers_retry_not_empty(server, monkeypatch):
    def unreadable():
        raise launchd_screen.Unreadable

    monkeypatch.setattr(launchd_screen, "notices", unreadable)
    status, answer = call(server, launchd_routes.LIST)
    assert status == 503 and answer == {"error": launchd_routes.UNREAD}


def test_a_seen_mark_that_cannot_be_saved_answers_retry(server, monkeypatch):
    epoch = record([change(1)]).unseen()[0]

    def unsaved(epoch, through, shown):
        raise launchd_screen.Unreadable

    monkeypatch.setattr(launchd_screen, "mark_seen", unsaved)
    assert seen(server, epoch, 1) == (503, {"error": launchd_routes.UNSAVED})


def test_the_routes_do_not_start_the_keychain_read(server, monkeypatch):
    from agent_dev.adapters import secrets

    started = []
    monkeypatch.setattr(secrets, "unreadable_status", lambda *args, **kwargs: started.append(args) or [])
    epoch = record([change(1)]).unseen()[0]
    call(server, launchd_routes.LIST)
    seen(server, epoch, 1)
    assert started == []
    call(server, "/api/tasks")
    assert started  # other screens' API calls still do


def test_the_open_status_answer_says_nothing_about_the_watch(server):
    record([change(1)])
    connection = Stranger("127.0.0.1", server.server_port, timeout=5)
    connection.request("GET", "/api/app/status")
    answer = json.loads(connection.getresponse().read())
    connection.close()
    assert "launchd" not in json.dumps(answer) and "notices" not in answer


def test_the_notices_on_top_of_the_screens_in_a_real_browser(server):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    odd = "com.example.odd"
    record([change(0, label=odd, label_id=lo.label_id(odd.encode()), verified=False),
            *(change(index) for index in range(1, 12))])
    from agent_dev.ui import dashboard

    board = dashboard.make_server(server.studio.root, 0)
    thread = threading.Thread(target=board.serve_forever, daemon=True)
    thread.start()
    try:
        try:
            result = subprocess.run(
                ["node", str(BROWSER), module, executable, f"http://127.0.0.1:{server.server_port}",
                 f"http://127.0.0.1:{board.server_port}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(150), check=False,
            )  # fmt: skip
        except subprocess.TimeoutExpired as stopped:  # the steps it reached
            pytest.fail(f"node가 기한 안에 끝나지 않음: {stopped.stdout!r} {stopped.stderr!r}")
    finally:
        board.shutdown()
        board.server_close()
        thread.join(timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("ok")


def test_the_read_only_dashboard_has_no_launchd_routes(home):
    # The page there stops asking on this 404 (launchd_notice_browser.cjs, part two).
    from agent_dev.ui import dashboard

    record([change(1)])
    instance = dashboard.make_server(home / "project", 0)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        from agent_dev.adapters import secrets

        started = []
        original = secrets.unreadable_status
        secrets.unreadable_status = lambda *args, **kwargs: started.append(args) or []
        try:
            status, _ = call(instance, launchd_routes.LIST)
        finally:
            secrets.unreadable_status = original
        assert status == 404 and started == []  # answered before the keychain read starts
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)


def test_a_notice_past_its_30_days_leaves_the_list_at_once_not_on_the_hour(server, monkeypatch):
    # Review b-3 (P2): the list was cached for the hour with the 30 days applied, while 확인함
    # applied them now: one notice past its days made every 확인함 a 409 until the hour turned.
    start = 1_000_000 * 3600 + 100
    now = [start]
    folder = launchd_watch.record_folder()
    store = lr.Store(folder, clock=lambda: now[0])
    monkeypatch.setitem(launchd_screen._STORES, folder, store)
    assert store.add([change(1)]) is not None
    now[0] = start + 50
    assert store.add([change(2)]) is not None
    now[0] = start + le.SHOW_DAYS * le.DAY - 10
    before = call(server, launchd_routes.LIST)[1]
    assert [n["seq"] for n in before["notices"]] == [1, 2]
    now[0] = start + le.SHOW_DAYS * le.DAY + 10  # the first one's days are over, in the same hour
    after = call(server, launchd_routes.LIST)[1]
    assert [n["seq"] for n in after["notices"]] == [2]
    assert seen(server, before["epoch"], 2, shown=before["stamp"])[0] == 409
    assert seen(server, after["epoch"], 2, shown=after["stamp"]) == (200, {"seen": True})
    assert store.unseen()[1] == []


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need rights on Windows")
def test_a_linked_record_folder_is_unreadable_on_the_screen_and_in_doctor(home):
    # Review b-3 (P3): the screen read through the link, but 확인함 never writes through it.
    other = home / "elsewhere"
    assert lr.Store(other).add([change(1)]) is not None
    folder = launchd_watch.record_folder()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(other, target_is_directory=True)
    with pytest.raises(launchd_screen.Unreadable):
        launchd_screen.notices()
    assert launchd_reads.doctor(lr.Store(folder), 0, None, time.time(), False) == launchd_reads.READ_FAILED


def test_a_file_where_the_record_folder_should_be_is_unreadable_even_after_an_empty_list(home):
    # Review b-4 (P3): "missing" was cached for any lstat error, so a file put in the folder's
    # place kept answering the empty list.
    assert launchd_screen.notices()["notices"] == []
    folder = launchd_watch.record_folder()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("not a folder", encoding="utf-8")
    with pytest.raises(launchd_screen.Unreadable):
        launchd_screen.notices()


def test_a_refused_mark_reads_the_files_again(server):
    # Review b-4 (P2): a file changed in place with its stamp kept; the 409 drops the cached read,
    # so the next list shows what 확인함 compared with.
    store = record([change(1, verified=False)])
    before = call(server, launchd_routes.LIST)[1]
    cached = launchd_screen._store()
    stale = cached._cache
    assert stale is not None
    store.add([change(1)])  # the command now
    cached._cache = (lr._stamp(cached.events_path) + lr._stamp(cached.seen_path) + stale[0][6:], stale[1])
    assert call(server, launchd_routes.LIST)[1]["stamp"] == before["stamp"]  # the cache still answers
    assert seen(server, before["epoch"], 1, shown=before["stamp"])[0] == 409
    assert call(server, launchd_routes.LIST)[1]["notices"][0]["command"]


def test_a_revert_command_comes_after_a_line_to_check_the_value_now(home):
    # Review b-10: the screen shows a notice later than the change; the value may have moved on
    # (a later change, trimmed or summed up, a failed read...), which the record cannot settle for
    # sure. Every command comes after the check, in the domain the command names; none without one.
    record([change(1), change(2, verified=False)])
    first, second = launchd_screen.notices()["notices"]
    assert first["command"].startswith("launchctl enable gui/")
    check = lt.check_first(change(1))
    # DevRoster's own command rule by its own code (reviews b-11 to b-15, tests/test_launchd_check.py)
    assert first["lines"][-1] == check and "devroster launchd-check com.example.n01 disabled " in check
    assert "'맞음'이 나올 때만" in check
    assert second["command"] is None and all("launchd-check" not in line for line in second["lines"])


def same_name(seq: int, before: str, after: str, start: float, **extra) -> dict:
    return change(1, seq=seq, before=before, after=after, recorded=1000.0, **{"from": start, "to": start + 5, **extra})


@pytest.mark.parametrize(("events", "later"), [
    # A→B, B→none, none→B: the first one's revert would undo the default the last one keeps (review b-16)
    ([same_name(1, "enabled", "disabled", 100), same_name(2, "disabled", "none", 110),
      same_name(3, "none", "disabled", 120)], {1, 2}),
    # A→B, B→A, A→B: only the last one's revert is the value now
    ([same_name(1, "enabled", "disabled", 100), same_name(2, "disabled", "enabled", 110),
      same_name(3, "enabled", "disabled", 120)], {1, 2}),
    # a later change seen already, or kept as a record only, counts the same
    ([same_name(1, "enabled", "disabled", 100), same_name(2, "disabled", "enabled", 110, grade="record")], {1}),
    # overlapping: not surely earlier
    ([same_name(1, "enabled", "disabled", 100), same_name(2, "disabled", "enabled", 103)], {1, 2}),
    # the same change observed twice (overlapping, same values) is one change (review b-17)
    ([same_name(1, "enabled", "disabled", 100), same_name(2, "enabled", "disabled", 50, grade="record",
                                                          to=200.0)], set()),
    # an earlier one, or another name, does not
    ([same_name(1, "enabled", "disabled", 100), change(2, seq=2, **{"from": 110.0, "to": 115.0, "recorded": 1000.0})],
     set()),
    # a summary naming it, one whose names were cut, a trim of the record
    ([same_name(1, "enabled", "disabled", 100),
      {"type": "flood", "grade": "record", "seq": 2, "count": 1, "label_ids": [lo.label_id(b"com.example.n01")],
       "from": 110.0, "to": 115.0, "domains": ["gui"]}], {1}),
    ([same_name(1, "enabled", "disabled", 100),
      {"type": "flood", "grade": "record", "seq": 2, "count": 30, "label_ids": [lo.label_id(b"com.example.zz")],
       "from": 110.0, "to": 115.0, "domains": ["gui"]}], {1}),
    ([same_name(1, "enabled", "disabled", 100),
      {"type": "status", "grade": "notice", "seq": 2, "status": "record_trimmed", "last": 200.0, "first": 200.0,
       "domains": []}], {1}),
])
def test_a_change_the_record_holds_a_later_change_of_gives_no_revert_command(events, later):
    found = le.unseen({"events": events}, 0, 1000.0)
    assert {event["seq"] for event in found if event.get("later")} == later
    for event in found:
        if event["type"] != "change":
            continue
        words = lt.warning(event, 501)
        if event["seq"] in later:
            assert words.command is None and lt.NO_COMMAND["later"] in words.lines
    assert all("later" not in event for event in events)  # the record itself is left as it is


def test_the_screen_drops_the_command_of_a_change_made_again_since(home):
    record([same_name(1, "enabled", "disabled", 100, verified=True), same_name(2, "disabled", "enabled", 110)])
    first, second = launchd_screen.notices()["notices"]
    assert first["command"] is None and lt.NO_COMMAND["later"] in first["lines"]
    assert all("launchd-check" not in line for line in first["lines"])
    assert second["command"] is not None and "devroster launchd-check com.example.n01 enabled " in second["lines"][-1]
