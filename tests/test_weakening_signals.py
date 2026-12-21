"""Test-weakening signals (T-19): rules, false-positive criteria and the review adapter."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import development_review as review
from agent_dev.domain.content import redact
from agent_dev.domain.weakening_signals import FileChange, kind_of, signals


def change(path, removed=(), added=(), status="M", module="app", old_path=None, incomplete=False):
    return FileChange(
        module,
        path,
        status,
        old_path,
        [(i + 1, t) for i, t in enumerate(removed)],
        [(i + 1, t) for i, t in enumerate(added)],
        incomplete,
    )


def kinds(result):
    return sorted((i["kind"], i["path"]) for i in result["items"])


def warnings(result):
    return sorted(i["kind"] for i in result["items"] if i["level"] == "warning")


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("tests/test_a.py", "test"),
        ("pkg/a_test.py", "test"),
        ("pkg/conftest.py", "test"),
        ("src/a.test.ts", "test"),
        ("src/a.spec.jsx", "test"),
        ("x/a_test.go", "test"),
        ("src/test/java/FooTest.java", "test"),
        ("src/FooTests.cs", "test"),
        ("spec/models/user_spec.rb", "test"),
        ("crate/tests/it.rs", "test"),
        ("__tests__/helper.js", "test"),
        ("tests/fixtures/data.json", "asset"),
        ("spec/openapi.yaml", "asset"),
        ("src/__snapshots__/a.test.ts.snap", "asset"),
        ("pytest.ini", "config"),
        ("web/jest.config.ts", "config"),
        ("pyproject.toml", "shared_config"),
        ("src/app.py", None),
        ("src/testing_utils.py", None),
        ("src/contest.py", None),
    ],
)
def test_file_kinds(path, kind):
    assert kind_of(path) == kind


def test_reindented_or_reordered_assertions_in_the_same_file_do_not_warn():
    result = signals(
        [
            change(
                "tests/test_a.py",
                removed=["    assert a == 1", "    assert b == 2;"],
                added=["        assert b  ==  2", "        assert a == 1"],
            )
        ]
    )
    assert result["items"] == []


def test_assertion_moved_to_another_file_of_the_same_module_is_a_notice():
    result = signals(
        [
            change("tests/test_a.py", removed=["    assert total(1) == 1", "    assert total(2) == 2"]),
            change("tests/test_b.py", added=["    assert total(1) == 1", "    assert total(2) == 2"], status="A"),
        ]
    )
    assert warnings(result) == []
    [moved] = [i for i in result["items"] if i["kind"] == "assertions_moved"]
    assert moved["moved_to"] == ["tests/test_b.py"] and moved["removed"] == 2


def test_identical_assertion_in_another_module_does_not_cancel():
    result = signals(
        [
            change("tests/test_a.py", removed=["    assert ok"], module="api"),
            change("tests/test_a.py", added=["    assert ok"], module="web", status="A"),
        ]
    )
    assert warnings(result) == ["assertions_reduced"]


def test_commenting_out_an_assertion_warns():
    result = signals([change("tests/test_a.py", removed=["    assert x == 5"], added=["    # assert x == 5"])])
    [item] = result["items"]
    assert item["kind"] == "assertions_reduced" and item["removed"] == 1 and item["added"] == 0


def test_changed_assertion_with_the_same_count_is_only_a_notice():
    result = signals([change("tests/test_a.py", removed=["    assert x == 5"], added=["    assert x == 6"])])
    [item] = result["items"]
    assert (item["kind"], item["level"]) == ("assertions_changed", "notice")


def test_folding_assertions_into_a_helper_still_warns():
    result = signals(
        [
            change(
                "tests/test_a.py",
                removed=["    assert r.status == 200", "    assert r.json() == {}"],
                added=["    check_ok(r)"],
            )
        ]
    )
    assert warnings(result) == ["assertions_reduced"]


@pytest.mark.parametrize(
    "text",
    [
        "    with pytest.raises(ValueError):",
        "    await expect(page).toHaveTitle('x')",
        "    self.assertEqual(a, b)",
        "    mock.assert_called_once_with(1)",
        "    pytest.fail('no')",
    ],
)
def test_assertions_anywhere_in_the_line_are_counted(text):
    path = "src/a.test.ts" if "expect" in text else "tests/test_a.py"
    result = signals([change(path, removed=[text])])
    assert warnings(result) == ["assertions_reduced"]


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("tests/test_a.py", "@pytest.mark.skip(reason='later')"),
        ("tests/test_a.py", "@pytest.mark.xfail"),
        ("tests/test_a.py", "pytestmark = pytest.mark.skip"),
        ("tests/test_a.py", "pytestmark = [pytest.mark.slow, pytest.mark.skip]"),
        ("tests/test_a.py", "    pytest.skip('flaky')"),
        ("tests/test_a.py", "@unittest.skip('x')"),
        ("tests/test_a.py", "        self.skipTest('x')"),
        ("src/a.test.ts", "it.skip('works', () => {"),
        ("src/a.test.ts", "describe.only('suite', () => {"),
        ("src/a.spec.js", "xit('works', () => {"),
        ("src/a.spec.js", "test.todo('later')"),
        ("x/a_test.go", "\tt.Skip(\"later\")"),
        ("src/test/java/FooTest.java", "    @Disabled"),
        ("src/FooTests.cs", "    [Fact(Skip = \"later\")]"),
        ("crate/tests/it.rs", "#[ignore]"),
        ("spec/a_spec.rb", "  xit 'works' do"),
    ],
)
def test_added_skips_warn_in_each_language(path, line):
    result = signals([change(path, added=[line])])
    assert warnings(result) == ["skip_added"]


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("tests/test_a.py", "@pytest.mark.skipif(sys.platform == 'win32', reason='posix')"),
        ("tests/test_a.py", "np = pytest.importorskip('numpy')"),
        ("tests/test_a.py", "@unittest.skipUnless(HAS_GIT, 'git')"),
        ("src/test/java/FooTest.java", "    @DisabledOnOs(OS.WINDOWS)"),
    ],
)
def test_conditional_skips_are_notices(path, line):
    result = signals([change(path, added=[line])])
    assert [(i["kind"], i["level"]) for i in result["items"]] == [("skip_added_conditional", "notice")]


def test_skip_moved_within_the_file_and_commented_skip_do_not_warn():
    moved = signals([change("tests/test_a.py", removed=["@pytest.mark.skip"], added=["    @pytest.mark.skip"])])
    commented = signals([change("tests/test_a.py", added=["# @pytest.mark.skip"])])
    assert moved["items"] == [] and commented["items"] == []


def test_skip_moved_to_another_file_still_warns():
    result = signals(
        [
            change("tests/test_a.py", removed=["@pytest.mark.skip"]),
            change("tests/test_b.py", added=["@pytest.mark.skip"]),
        ]
    )
    assert warnings(result) == ["skip_added"]


def test_deleted_test_file_warns_with_its_test_names():
    result = signals(
        [change("tests/test_pay.py", status="D", removed=["def test_refund():", "    assert refund() == 0"])]
    )
    [item] = result["items"]
    assert (item["kind"], item["level"], item["names"], item["removed"]) == ("test_file_deleted", "warning", ["test_refund"], 1)


def test_deleted_test_file_whose_tests_moved_is_a_notice():
    body = ["def test_refund():", "    assert refund() == 0", "    assert refund(1) == 1"]
    result = signals(
        [
            change("tests/test_pay.py", status="D", removed=body),
            change("tests/payments/test_refund.py", status="A", added=body),
        ]
    )
    assert warnings(result) == []
    assert [i["kind"] for i in result["items"]] == ["test_file_moved"]


def test_deleted_test_folder_file_without_tests_is_a_notice():
    result = signals([change("tests/__init__.py", status="D", removed=["from . import helpers"])])
    assert [(i["kind"], i["level"]) for i in result["items"]] == [("test_asset_changed", "notice")]


def test_rename_out_of_test_names_warns_and_rename_within_tests_is_quiet():
    out = signals([change("src/payment.py", status="R", old_path="tests/test_payment.py")])
    within = signals([change("tests/unit/test_payment.py", status="R", old_path="tests/test_payment.py")])
    assert warnings(out) == ["test_file_renamed_out"]
    assert within["items"] == []


def test_production_code_is_never_inspected():
    result = signals([change("src/app.py", removed=["    assert invariant()"], added=["@pytest.mark.skip"])])
    assert result == {"items": [], "warnings": 0, "notices": 0, "checked": 0, "truncated": False, "complete": True}


def test_removed_renamed_and_moved_tests():
    removed = signals([change("tests/test_a.py", removed=["def test_one():", "    run()"])])
    renamed = signals([change("tests/test_a.py", removed=["def test_one():"], added=["def test_first():"])])
    moved = signals(
        [
            change("tests/test_a.py", removed=["def test_one():"]),
            change("tests/test_b.py", added=["def test_one():"]),
        ]
    )
    assert warnings(removed) == ["tests_removed"]
    # A rename cannot be told from a removal plus a new test: it warns and shows the new name.
    [item] = renamed["items"]
    assert (item["kind"], item["names"], item["added_names"]) == ("tests_removed", ["test_one"], ["test_first"])
    assert moved["items"] == []


def test_js_test_names_come_from_the_description():
    result = signals([change("src/a.test.ts", removed=["it('adds numbers', () => {"])])
    [item] = result["items"]
    assert item["kind"] == "tests_removed" and item["names"] == ["adds numbers"]


def test_test_configuration_and_assets_are_notices():
    result = signals(
        [
            change("pytest.ini", added=["addopts = -k 'not slow'"]),
            change("pyproject.toml", added=['version = "2"']),
            change("app/pyproject.toml", added=['addopts = "--deselect tests/test_a.py"']),
            change("tests/conftest.py", added=["collect_ignore = ['test_slow.py']"]),
            change("tests/fixtures/data.json", added=["{}"]),
        ]
    )
    assert warnings(result) == []
    assert kinds(result) == [
        ("test_asset_changed", "tests/fixtures/data.json"),
        ("test_config_changed", "app/pyproject.toml"),
        ("test_config_changed", "pytest.ini"),
        ("test_config_changed", "tests/conftest.py"),
    ]


def test_incomplete_patches_and_unread_files_are_reported():
    result = signals([change("tests/test_a.py", incomplete=True)], unchecked=3)
    assert result["complete"] is False
    assert sorted(i.get("unchecked") for i in result["items"]) == [0, 3]


def test_examples_are_capped_and_warnings_come_first():
    many = [f"    assert value == {n}" for n in range(30)]
    result = signals([change("tests/test_a.py", removed=many), change("tests/data.txt", added=["x"])])
    first = result["items"][0]
    assert first["level"] == "warning" and len(first["examples"]) == 20 and first["removed"] == 30


# --- adapter over a real Git repository -------------------------------------------------


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8")


class Context:
    """Just what weakening_signals reads from a ReviewContext."""

    def __init__(self, root, base, allowed=("src", "tests"), secrets=()):
        self.root, self.secrets = root, tuple(secrets)
        self.bindings = {"app": {"base_commit": base, "allowed_paths": list(allowed)}}
        self.pins = {"app": None}  # a plain checkout: git finds its Git folder itself

    def binding(self, module):
        binding = self.bindings[module]
        return self.root, binding, binding["allowed_paths"]

    def public(self, text):
        return redact(text, self.secrets)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "tests/test_core.py").write_text(
        "def test_one():\n    assert one() == 1\n    assert two() == 2\n", encoding="utf-8"
    )
    (root / "src/app.py").write_text("def one():\n    return 1\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    base = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    return root, base


def commit(root, message):
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", message)


def test_adapter_reads_the_final_state_across_commits_index_and_worktree(repo):
    root, base = repo
    (root / "tests/test_tmp.py").write_text("def test_tmp():\n    assert 1\n", encoding="utf-8")
    commit(root, "add a test")
    (root / "tests/test_tmp.py").unlink()  # added then removed: no change in the final state
    (root / "tests/test_core.py").write_text("def test_one():\n    assert one() == 1\n", encoding="utf-8")
    git(root, "add", "tests/test_core.py")
    (root / "tests/test_new.py").write_text("@pytest.mark.skip\ndef test_new():\n    pass\n", encoding="utf-8")
    result = review.weakening_signals(Context(root, base))
    assert kinds(result) == [("assertions_reduced", "tests/test_core.py"), ("skip_added", "tests/test_new.py")]
    reduced = result["items"][0]
    assert reduced["examples"] == [{"side": "old", "line": 3, "text": "    assert two() == 2"}]
    assert result["complete"] is True and result["checked"] == 2


def test_adapter_skips_paths_outside_the_allowed_scope(repo):
    root, base = repo
    (root / "tests/test_core.py").unlink()
    result = review.weakening_signals(Context(root, base, allowed=("src",)))
    assert result["items"] == []


def test_adapter_masks_whole_lines_before_cutting(repo):
    root, _base = repo
    secret = "weakening-synthetic-secret-0123456789"
    line = "    assert value == '" + "x" * 170 + secret + "'"
    assert len(line[: line.index(secret)]) < 200 < line.index(secret) + len(secret)  # crosses the cut
    (root / "tests/test_core.py").write_text("def test_one():\n" + line + "\n", encoding="utf-8")
    commit(root, "with secret")
    base2 = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    (root / "tests/test_core.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    result = review.weakening_signals(Context(root, base2, secrets=[secret]))
    texts = [e["text"] for i in result["items"] for e in i["examples"]]
    assert texts and all(len(t) <= 200 for t in texts)
    assert not any(secret[:8] in t for t in texts)


def test_adapter_stops_reading_at_the_budget(repo, monkeypatch):
    root, base = repo
    for n in range(3):
        (root / f"tests/test_extra{n}.py").write_text("@pytest.mark.skip\n" * 50, encoding="utf-8")
    monkeypatch.setattr(review, "MAX_TOTAL_BYTES", 900)
    result = review.weakening_signals(Context(root, base))
    unread = [i for i in result["items"] if i["kind"] == "incomplete"]
    assert result["complete"] is False and unread


# --- regressions from the Codex review --------------------------------------------------


def test_one_added_assertion_is_move_evidence_for_one_removal_only():
    result = signals(
        [
            change("tests/test_a.py", removed=["    assert ok"]),
            change("tests/test_b.py", removed=["    assert ok"]),
            change("tests/test_c.py", added=["    assert ok"]),
        ]
    )
    assert warnings(result) == ["assertions_reduced"]
    assert sorted(i["kind"] for i in result["items"]) == ["assertions_moved", "assertions_reduced"]


def test_assertion_cancelled_in_its_own_file_is_not_move_evidence():
    result = signals(
        [
            change("tests/test_a.py", removed=["    assert ok"], added=["        assert ok"]),
            change("tests/test_b.py", removed=["    assert ok"]),
        ]
    )
    assert kinds(result) == [("assertions_reduced", "tests/test_b.py")]


def test_assertion_used_as_move_evidence_no_longer_offsets_its_own_file():
    result = signals(
        [
            change("tests/test_a.py", removed=["    assert ok"]),
            change("tests/test_b.py", removed=["    assert x == 1"], added=["    assert ok"]),
        ]
    )
    assert kinds(result) == [("assertions_moved", "tests/test_a.py"), ("assertions_reduced", "tests/test_b.py")]
    assert warnings(result) == ["assertions_reduced"]


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("tests/test_a.py", "@pytest.mark.skip(reason='replace with pytest.mark.skipif later')"),
        ("src/test/java/FooTest.java", "    assumeTrue(false);"),
    ],
)
def test_unconditional_skip_is_never_hidden_as_a_conditional_notice(path, line):
    result = signals([change(path, added=[line])])
    assert [(i["kind"], i["level"]) for i in result["items"]] == [("skip_added", "warning")]


def test_deleting_a_named_test_file_warns_even_without_recognized_assertions():
    result = signals(
        [change("src/PaymentTests.cs", status="D", removed=["    [Fact]", "    public void Refund() => CheckRefund();"])]
    )
    assert warnings(result) == ["test_file_deleted"]


def test_adapter_charges_large_untracked_files_to_the_budget(repo, monkeypatch):
    root, base = repo
    for n in range(4):
        (root / f"tests/test_big{n}.py").write_text("x = 1\n" * 400, encoding="utf-8")
    monkeypatch.setattr(review, "MAX_TOTAL_BYTES", 3000)
    monkeypatch.setattr(review, "MAX_FILE_BYTES", 1000)
    opened = []
    import os

    real = os.fdopen
    monkeypatch.setattr(os, "fdopen", lambda *a, **k: opened.append(1) or real(*a, **k))
    result = review.weakening_signals(Context(root, base))
    assert len(opened) == 3 and result["complete"] is False
    assert [i["unchecked"] for i in result["items"] if i["kind"] == "incomplete" and not i["path"]] == [1]


def test_adapter_never_shows_part_of_a_secret_cut_by_the_read_budget(repo, monkeypatch):
    root, _base = repo
    secret = "weakening-budget-secret-abcdefghijklmnop"
    (root / "tests/test_core.py").write_text("def test_one():\n    assert one() == 1\n    assert x == '" + secret + "'\n", encoding="utf-8")
    commit(root, "secret")
    base2 = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    (root / "tests/test_core.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    full, _, _ = review._final_patch(root, base2, "M", "tests/test_core.py", None, 100_000)
    cut_at = full.index(secret.encode()) + 10
    monkeypatch.setattr(review, "MAX_TOTAL_BYTES", cut_at)
    result = review.weakening_signals(Context(root, base2, secrets=[secret]))
    shown = json.dumps(result)
    assert secret[:10] not in shown and result["complete"] is False


def test_a_test_name_added_once_hides_only_one_removal():
    duplicate = signals(
        [
            change("tests/test_a.py", removed=["def test_x():"]),
            change("tests/test_b.py", removed=["def test_x():"]),
            change("tests/test_c.py", added=["def test_x():"]),
        ]
    )
    reindented = signals(
        [
            change("tests/test_a.py", removed=["def test_x():"], added=["    def test_x():"]),
            change("tests/test_b.py", removed=["def test_x():"]),
        ]
    )
    assert warnings(duplicate) == ["tests_removed"]
    assert kinds(reindented) == [("tests_removed", "tests/test_b.py")]


def test_new_test_names_are_masked(repo):
    root, base = repo
    secret = "weakening-name-secret-123456"
    (root / "tests/test_core.py").write_text(f"def test_{secret.replace('-', '_')}():\n    assert one() == 1\n    assert two() == 2\n", encoding="utf-8")
    result = review.weakening_signals(Context(root, base, secrets=[secret.replace("-", "_")]))
    shown = json.dumps(result)
    assert "added_names" in shown and secret.replace("-", "_") not in shown


def test_name_lists_cut_by_the_read_limit_keep_only_whole_records():
    raw = b"M\0tests/test_a.py\0R100\0tests/old.py\0tests/new.py\0A\0tests/fixtures/secret-pre"
    assert list(review._name_status(raw)) == [
        ("M", None, b"tests/test_a.py"),
        ("R", b"tests/old.py", b"tests/new.py"),
    ]
    assert list(review._name_status(b"M\0a.py\0R100\0old.py\0")) == [("M", None, b"a.py")]


# --- regressions from the third Codex review -------------------------------------------


def test_multi_line_secrets_and_key_blocks_never_show_in_examples(repo):
    root, base = repo
    secret = "line-one-of-the-secret\nline-two-of-the-secret\nline-three-secret"
    body = "-----BEGIN RSA PRIVATE KEY-----\n" + "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZn\n" * 3
    (root / "playwright.config.ts").write_text(
        "export default {\n  // pytest addopts\n  key: `" + secret + "`,\n}\n" + body, encoding="utf-8"
    )
    result = review.weakening_signals(Context(root, base, allowed=("src", "tests", "playwright.config.ts"), secrets=[secret]))
    shown = json.dumps(result)
    for part in secret.splitlines() + ["QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVph", "PRIVATE KEY"]:
        assert part not in shown


def test_mask_lines_hides_every_line_of_a_cut_key_block():
    lines = [(1, "x = 1"), (2, "-----BEGIN PRIVATE KEY-----"), (3, "short"), (4, "tail")]
    masked = review._mask_lines(Context(None, None), lines)
    assert masked == [(1, "x = 1"), (2, "****"), (3, "****"), (4, "****")]


def symlink_or_skip(link, target, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")


def test_test_file_replaced_by_a_symlink_warns(repo):
    root, base = repo
    (root / "src/empty.py").write_text("", encoding="utf-8")
    (root / "tests/test_core.py").unlink()
    symlink_or_skip(root / "tests/test_core.py", "../src/empty.py")
    result = review.weakening_signals(Context(root, base))
    assert warnings(result) == ["test_file_type_changed"]
    assert result["complete"] is False


def test_test_folder_replaced_by_a_symlink_still_reports_deleted_tests(repo, tmp_path):
    root, base = repo
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (root / "tests/test_core.py").unlink()
    (root / "tests").rmdir()
    symlink_or_skip(root / "tests", elsewhere, directory=True)
    result = review.weakening_signals(Context(root, base))
    assert "test_file_deleted" in warnings(result)


LINEAR_CHILD = Path(__file__).with_name("linear_child.py")
CHILD_EXITS = {3: "감시 스레드가 CPU 한도 초과로 끊음(선형이 아님)", 4: "작업 결과가 틀림"}


def linear_ratio(workload, n):
    """CPU time of K-times-larger input over K small runs, measured in an untraced child (T-106).

    A ratio, not seconds: coverage tracing and a slow runner scale both sides alike, while a
    quadratic regression doubles it at least. See tests/linear_child.py."""
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL") if key in os.environ}
    command = [sys.executable, "-I", str(LINEAR_CHILD), str(LINEAR_CHILD.parent.parent), workload, str(n)]
    try:
        done = subprocess.run(command, env=env, capture_output=True, encoding="utf-8", timeout=90, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{workload}: 90초 안에 끝나지 않음(선형이 아님)")
    report = done.stdout.strip().splitlines()[-1:] or [""]
    why = CHILD_EXITS.get(done.returncode, "CPU 시간 상한(RLIMIT_CPU)이나 다른 이유로 끝남")
    assert done.returncode == 0, f"{workload}: {why}(종료 코드 {done.returncode}) {report[0]} {done.stderr[-2000:]}"
    data = json.loads(report[0])
    assert not data["traced"], "coverage가 자식 프로세스를 추적합니다. 측정 방식을 다시 보세요."
    return data


@pytest.mark.parametrize("workload,n", [("moved_assertions", 3000), ("moved_names", 3000)])
def test_many_identical_moved_assertions_and_names_stay_linear(workload, n):
    data = linear_ratio(workload, n)
    assert data["ratio"] < 2, data


# --- regressions from the fourth Codex review ------------------------------------------


def test_short_line_of_a_multi_line_secret_is_hidden():
    context = Context(None, None, secrets=["1234567\n2345678"])
    assert review._mask_lines(context, [(3, "  key: `1234567"), (9, "other")]) == [(3, "****"), (9, "other")]


@pytest.mark.parametrize("workload,n", [("multi_line_secret", 16000), ("key_headers", 3000)])
def test_masking_many_secret_lines_and_unterminated_key_headers_stays_linear(workload, n):
    data = linear_ratio(workload, n)
    assert data["ratio"] < 2, data


def test_cut_configuration_patch_is_not_reported_complete():
    result = signals([change("pyproject.toml", added=['name = "app"'], incomplete=True)])
    assert result["complete"] is False
    assert [i["kind"] for i in result["items"]] == ["incomplete"]


# --- regressions from the fifth Codex review -------------------------------------------


def test_masking_never_hides_a_signal_only_its_text(repo):
    root, _base = repo
    secret = "first-secret-line\nsecond-secret-line"
    base_text = "def test_one():\n    assert one() == 1\n    assert two() == 'second-secret-line'\n"
    (root / "tests/test_core.py").write_text(base_text, encoding="utf-8")
    commit(root, "base with secret")
    base2 = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    (root / "tests/test_core.py").write_text("def test_one():\n    assert one() == 1\n", encoding="utf-8")
    (root / "tests/test_more.py").write_text(
        '@pytest.mark.skip(reason="-----BEGIN PRIVATE KEY-----")\ndef test_more():\n    pass\n', encoding="utf-8"
    )
    result = review.weakening_signals(Context(root, base2, secrets=[secret]))
    assert warnings(result) == ["assertions_reduced", "skip_added"]
    shown = json.dumps(result)
    assert "second-secret-line" not in shown and "PRIVATE KEY" not in shown


def test_pytest_collection_settings_inside_the_section_are_noticed(repo):
    root, _base = repo
    (root / "pyproject.toml").write_text(
        '[project]\nname = "app"\n\n[tool.pytest.ini_options]\npython_functions = [\n    "test_*",\n]\n',
        encoding="utf-8",
    )
    commit(root, "pyproject")
    base2 = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "app2"\n\n[tool.pytest.ini_options]\npython_functions = [\n    "never_collect_*",\n]\n',
        encoding="utf-8",
    )
    allowed = ("src", "tests", "pyproject.toml")
    result = review.weakening_signals(Context(root, base2, allowed=allowed))
    [item] = result["items"]
    assert item["kind"] == "test_config_changed"
    assert [e["text"] for e in item["examples"]] == ['    "test_*",', '    "never_collect_*",']
    assert result["complete"] is True


# --- regressions from the sixth Codex review -------------------------------------------


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("tests/test_a.py", "    assert amount == 5", "    pass  # assert amount == 5"),
        ("src/a.test.ts", "  expect(amount).toBe(5);", "  void 0; // expect(amount).toBe(5);"),
        ("src/a.test.ts", "  expect(amount).toBe(5);", "  void 0; /* expect(amount).toBe(5); */"),
    ],
)
def test_assertion_moved_into_a_trailing_comment_warns(path, old, new):
    result = signals([change(path, removed=[old], added=[new])])
    assert warnings(result) == ["assertions_reduced"]


def test_comment_markers_inside_strings_keep_the_code():
    result = signals([change("tests/test_a.py", added=['    assert url == "http://x#frag"  # note'])])
    assert result["items"] == []  # an added assertion is not a warning


@pytest.mark.parametrize("line", ['    [Fact(Skip = @"later")]', "    [Fact(Skip = Reasons.Later)]"])
def test_csharp_skip_with_any_value_warns(line):
    assert warnings(signals([change("src/RefundTests.cs", added=[line])])) == ["skip_added"]


def test_deleted_test_folder_code_file_without_recognized_tests_still_warns():
    result = signals(
        [change("tests/Payment.cs", status="D", removed=["    [Fact]", "    public void Refund() { payment.Refund(); }"])]
    )
    assert warnings(result) == ["test_file_deleted"]


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("tests/test_a.py", "    assert amount == 5", '    print("assert amount == 5", amount)'),
        ("tests/test_a.py", "    assert amount == 5", "    logging.info('assert amount == 5')"),
        ("src/a.test.ts", "  expect(amount).toBe(5);", "  console.log(`expect(amount).toBe(5)`);"),
    ],
)
def test_assertion_turned_into_a_string_warns(path, old, new):
    assert warnings(signals([change(path, removed=[old], added=[new])])) == ["assertions_reduced"]


def test_quotes_in_js_regex_literals_never_hide_a_skip_or_a_removed_assertion():
    skip = signals([change("src/a.test.ts", added=['if (/"/.test(input)) test.skip("handles quotes", () => {});'])])
    removed = signals([change("src/a.test.ts", removed=['if (/"/.test(value)) expect(value).toContain("quote");'])])
    assert warnings(skip) == ["skip_added"]
    assert warnings(removed) == ["assertions_reduced"]


def test_code_after_a_closed_leading_block_comment_is_checked():
    skip = signals([change("src/a.test.ts", added=['/* flaky on CI */ describe.skip("payments", () => {'])])
    removed = signals([change("src/a.test.ts", removed=["/* main case */ expect(total).toBe(5);"])])
    open_comment = signals([change("src/a.test.ts", added=["/* describe.skip('x') still open"])])
    assert warnings(skip) == ["skip_added"]
    assert warnings(removed) == ["assertions_reduced"]
    # An unclosed opener is a boundary change (it may comment out what follows), not a skip.
    assert warnings(open_comment) == ["code_wrapped_in_comment"]


@pytest.mark.parametrize(
    "line",
    ['test.concurrent.skip.each(cases)("refund %s", async () => {', 'test.concurrent.only.each(cases)("refund %s", () => {'],
)
def test_jest_modifier_chains_with_skip_or_only_warn(line):
    assert warnings(signals([change("src/a.test.ts", added=[line])])) == ["skip_added"]


def test_existing_tests_wrapped_in_a_block_comment_warn():
    js = FileChange("app", "src/a.test.ts", "M", None, [], [(10, "/*"), (25, "*/")])
    py = FileChange("app", "tests/test_a.py", "M", None, [], [(4, '"""'), (9, '"""')])
    new_doc = FileChange("app", "src/b.test.ts", "M", None, [], [(1, "/**"), (2, " * Helper."), (3, " */")])
    new_docstring = FileChange("app", "tests/test_b.py", "M", None, [], [(2, '    """Summary.'), (3, "    More."), (4, '    """')])
    assert warnings(signals([js])) == ["code_wrapped_in_comment"]
    assert warnings(signals([py])) == ["code_wrapped_in_comment"]
    assert signals([new_doc])["items"] == [] and signals([new_docstring])["items"] == []


def test_moving_an_existing_comment_end_below_a_test_warns():
    moved = FileChange("app", "src/a.test.ts", "M", None, [(3, " */")], [(12, " */")])
    single_line = FileChange("app", "src/b.test.ts", "M", None, [], [(5, "/* note */ const x = 1;")])
    assert warnings(signals([moved])) == ["code_wrapped_in_comment"]
    assert signals([single_line])["items"] == []


def test_existing_test_reindented_into_a_comment_warns():
    old = ["test('refund', () => {", "  expect(refund()).toBe(0);", "});"]
    new = ["/*", "  test('refund', () => {", "    expect(refund()).toBe(0);", "  });", "*/"]
    js = FileChange("app", "src/a.test.ts", "M", None, list(enumerate(old, 3)), list(enumerate(new, 3)))
    py_old = ["def test_refund():", "    assert refund() == 0"]
    py_new = ['"""', "    def test_refund():", "        assert refund() == 0", '"""']
    py = FileChange("app", "tests/test_a.py", "M", None, list(enumerate(py_old, 3)), list(enumerate(py_new, 3)))
    assert "code_wrapped_in_comment" in warnings(signals([js]))
    assert "code_wrapped_in_comment" in warnings(signals([py]))


def test_removing_comment_boundaries_around_a_test_warns():
    js = FileChange("app", "src/a.test.ts", "M", None, [(3, "*/"), (9, "/* Footer")], [])
    py = FileChange("app", "tests/test_a.py", "M", None, [(3, '"""'), (9, '"""Footer')], [])
    whole_doc_removed = FileChange("app", "src/b.test.ts", "M", None, [(1, "/**"), (2, " * Old."), (3, " */")], [])
    assert warnings(signals([js])) == ["code_wrapped_in_comment"]
    assert warnings(signals([py])) == ["code_wrapped_in_comment"]
    assert signals([whole_doc_removed])["items"] == []


def test_removing_boundaries_and_reindenting_the_test_into_the_string_warns():
    removed = [(3, '"""'), (4, "def test_refund():"), (5, "    assert refund() == 0"), (6, '"""Footer')]
    added = [(3, "    def test_refund():"), (4, "        assert refund() == 0")]
    py = FileChange("app", "tests/test_a.py", "M", None, removed, added)
    assert "code_wrapped_in_comment" in warnings(signals([py]))


def test_ruby_begin_end_around_an_existing_spec_warns():
    rb = FileChange("app", "spec/pay_spec.rb", "M", None, [], [(3, "=begin"), (12, "=end")])
    assert warnings(signals([rb])) == ["code_wrapped_in_comment"]


def test_quoted_and_joined_key_body_lines_are_hidden():
    body = "MHcCAQEEIBkg4LVWM9nuwNSk3yByxZpYRTBnVJk5oU9Zvl4kd7kRoAoGCCqGSM49"
    lines = [(4, f'    "{body}\\n" +'), (5, f"  KEY: '{body[:44]}',"), (6, "  port: 3000,")]
    masked = review._mask_lines(Context(None, None), lines)
    assert [t for _, t in masked] == ["****", "****", "  port: 3000,"]


def test_short_last_line_of_a_key_body_is_hidden_with_it():
    lines = [
        (7, '    "MEcCAQAwBQYDK2VxBDsEOXqJmS5Y2vF1o3w8wQyYx0WQh1v2jV8kPq3n9cT7aB4uS" +'),
        (8, '    "Z3vR8tW1yE6pL0kH2gJ9fD4sA7=\\n" +'),
        (9, "  port: 3000,"),
    ]
    masked = review._mask_lines(Context(None, None), lines)
    assert [t for _, t in masked] == ["****", "****", "  port: 3000,"]
