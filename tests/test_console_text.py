"""T-18: console errors from a preview are masked before they are cut, merged and capped."""

from agent_dev.domain import console_text
from agent_dev.domain.content import redact


def public(secrets):
    return lambda text: redact(text, secrets)


def test_personal_data_and_credentials_are_removed():
    text = (
        "GET https://user:pw@api.example.test/v1/items?token=abc#x failed for jane.doe@corp.example "
        "password=hunter2 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload\n"
        "at /Users/jane/project/app.js and C:\\\\Users\\\\jane\\\\app.js data:text/html;base64,PHNjcmlwdD4="
    )
    clean = console_text.scrub(text)
    for leaked in ("user:pw", "token=abc", "#x", "jane.doe", "hunter2", "eyJhbGci", "/Users/jane", "PHNjcmlwdD4"):
        assert leaked not in clean, leaked
    assert "https://api.example.test/v1/items" in clean and "[이메일]" in clean and "/Users/[사용자]" in clean


def test_sources_keep_only_origin_path_and_line():
    assert console_text.source("https://u:p@app.test:8080/a/b.js?x=1#y", 12) == "https://app.test:8080/a/b.js:12"
    assert console_text.source("data:text/javascript,alert(1)", 1) == "(인라인 스크립트)"
    assert console_text.source("javascript:alert(1)", 1) == "" and console_text.source("", 0) == ""


def test_a_secret_across_the_cut_is_masked_before_the_text_is_cut():
    secret = "S" * 40
    raw = [{"kind": "console", "text": "x" * (console_text.TEXT_LIMIT - 10) + secret, "url": "", "line": 0}]
    (row,), total, truncated = console_text.entries(raw, public((secret,)))
    assert "S" * 10 not in row["text"] and total == 1 and truncated is False


def test_repeats_merge_and_many_kinds_are_capped():
    raw = [{"kind": "console", "text": "same", "url": "http://a.test/x.js", "line": 3}] * 5
    raw += [{"kind": "exception", "text": f"error {i}", "url": "", "line": 0} for i in range(60)]
    rows, total, truncated = console_text.entries(raw + ["not a dict"], public(()))
    assert rows[0] == {"kind": "console", "text": "same", "source": "http://a.test/x.js:3", "count": 5}
    assert len(rows) == console_text.MAX_ENTRIES and total == 65 and truncated is True
    assert console_text.entries([], public(())) == ([], 0, False)


def test_credentials_printed_as_json_are_masked():
    text = 'state {"password":"hunter2","api_key":"company-key-12345","access_token": "tok", "user": "kim"} cfg apiKey=k1;client_secret=s2'
    clean = console_text.scrub(text)
    for leaked in ("hunter2", "company-key-12345", '"tok"', "k1", "s2"):
        assert leaked not in clean, leaked
    assert '"user": "kim"' in clean and '"password":[가림]' in clean


def test_a_long_message_is_masked_whole_and_a_bad_source_never_breaks_the_capture():
    secret = "R" * 41
    text = "https://app.test/x?" + "q" * 1950 + secret + " end"
    (row,), _, _ = console_text.entries([{"kind": "console", "text": text, "url": "http://127.0.0.1:bad/app.js", "line": 2}], public((secret,)))
    assert "R" * 5 not in row["text"] and row["source"] == ""


def test_events_the_worker_dropped_count_and_mark_the_list_cut():
    raw = [{"kind": "console", "text": "same", "url": "", "line": 0}] * 500
    rows, total, truncated = console_text.entries(raw, public(()), dropped=60)
    assert len(rows) == 1 and total == 560 and truncated is True


def test_whole_array_object_and_cookie_values_are_masked():
    clean = console_text.scrub('{"tokens":["alpha","bravo"],"secret":{"a":"charlie"}} Cookie: session=delta; refresh=echo')
    assert "hunter2" not in console_text.scrub("Error: password=hunter2") and "x9" not in console_text.scrub('msg: {"token":"x9"}')
    for text in ("Authorization: Basic dTpw", "Authorization: Bearer abc1234", 'headers {"Authorization":"Bearer short1"}', "password=foo@bar.com:suffix", "password=[가림]hunter2", "Authorization: [가림] actual-auth", "Cookie: [가림]; refresh=actual-cookie", "Cookie: [가림], refresh=actual-cookie", "Authorization: [가림]} actual-auth", '"Cookie"=[가림], refresh=actual-cookie'):
        clean = console_text.scrub(text)
        for leaked in ("dTpw", "abc1234", "short1", "suffix", "foo@", "hunter2", "actual-auth", "actual-cookie"):
            assert leaked not in clean, (text, clean)
        nested = console_text.scrub('{"secret":{"metadata":{"type":"o}a]uth"},"value":"charlie2"},"tokens":[["alpha2"],["bravo2"]],"headers":{"Cookie":"session=delta2; refresh=echo2"},"user":"kim"}')
    for leaked in ("charlie2", "alpha2", "bravo2", "delta2", "echo2"):
        assert leaked not in nested, leaked
    assert '"user":"kim"' in nested
    for leaked in ("alpha", "bravo", "charlie", "delta", "echo"):
        assert leaked not in clean, leaked


def test_masking_a_long_text_stays_fast():
    import time

    started = time.process_time()
    for text in ("x" * 20000, "a-" * 10000, "token" * 4000, "a.b+" * 5000 + "@", "x=" * 10000, "a:[" * 6666, "token=[" * 2800):
        console_text.scrub(text)
    assert time.process_time() - started < 1.0


def test_a_lone_surrogate_never_breaks_storing_the_capture():
    from agent_dev.domain.content import digest

    rows, _, _ = console_text.entries([{"kind": "console", "text": "bad \ud800 text", "url": "http://a.test/\ud800.js", "line": 1}], public(()))
    digest(rows)  # stored with the manifest digest


def test_repeated_and_long_errors_are_masked_in_bounded_time():
    import time

    pem = "-----BEGIN PRIVATE KEY----- " * 140  # about 4,000 characters, the worker's largest text
    raw = [{"kind": "console", "text": pem, "url": "", "line": 0}] * 500
    raw += [{"kind": "console", "text": pem + str(i), "url": "", "line": 0} for i in range(50)]
    started = time.process_time()
    rows, total, _ = console_text.entries(raw, lambda text: redact(text, ()))
    assert time.process_time() - started < 3.0 and total == 550 and sum(r["count"] for r in rows) == 550


def test_showing_stored_entries_masks_secrets_registered_later_only():
    rows = [{"kind": "console", "text": "key late-secret-1 and password=[가림]", "source": "", "count": 1}]
    (row,) = console_text.shown(rows, public(("late-secret-1",)))
    assert "late-secret-1" not in row["text"] and row["text"].endswith("password=[가림]")
