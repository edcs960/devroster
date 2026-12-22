"""T-161: every gh call of a publish names its repository (``--repo HOST/OWNER/REPO``).

The repository is the one the push URLs name (read under the publish lock with the worktree's own
Git folders), or the project setting ``github_repository``; it is recorded before the first gh
call and the review reads only that record, never the checkout's ``gh-resolved`` or today's URL.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_git_pinned import write_dotgit
from test_repository_hooks import _approved, _trusted, runtime  # noqa: F401  (fixture)
from test_workflow_runtime import git

from agent_dev.adapters import git_store, git_trust, own_commits, publishing, repository_trust
from agent_dev.adapters.publishing import PublishAdapter, _github_repo, _push_urls
from agent_dev.domain.errors import DomainError
from agent_dev.scm import github_target
from agent_dev.scm.github_target import choose, parse_github_remote, parse_profile_value

R = "github.com/o/r"


# --- parsing (pure) -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/o/r", R),
        ("https://github.com/o/r.git", R),
        ("https://github.com/o/r/", R),
        ("git@github.com:o/r.git", R),
        ("git@github.com:/o/r.git", R),
        ("github.com:o/r", R),
        ("ssh://git@github.com/o/r.git", R),
        ("ssh://git@ssh.github.com:443/o/r.git", R),
        ("git+ssh://git@github.com/o/r.git", R),
        ("ssh+git://git@github.com/o/r.git", R),
        ("https://github.com:443/o/r.git", R),
        ("https://www.github.com/o/r", R),
        ("https://GitHub.com./o/r", R),
        ("https://GHE.Example.com/o/r", "ghe.example.com/o/r"),
        ("https://github.com/o/r.git.git", "github.com/o/r.git"),
        ("https://github.com/o_short/r", "github.com/o_short/r"),
        ("https://github.com/O/R.git", "github.com/O/R"),
        ("git@github-work:o/r.git", "github-work/o/r"),
    ],
)
def test_push_urls_that_name_a_github_repository(url, expected):
    assert parse_github_remote(url) == expected


def test_user_information_never_reaches_the_result():
    assert parse_github_remote("https://user:tok@github.com/o/r.git") == R


@pytest.mark.parametrize(
    "url",
    [
        "", "/abs/r.git", "./r", "../r", "r", "C:/x/r.git", "C:\\x\\r.git", "c:o/r",
        "file:///x/r.git", "git://github.com/o/r", "http://github.com/o/r", "ext::sh -c x", "fd::3",
        "https://github.com/o", "https://github.com/o/r/x", "https://h.example:8443/o/r",
        "-oProxyCommand=x", "https://github.com/o/%72", "https://github.com/o/r?x", "https://github.com/o/r#x",
        "https://github.com/o/..", "https://github.com/o/.", "https://github.com/-o/r", "https://github.com/o/-r",
        "https://github.com/o/.r", "https://github.com/o/r\n", "https://github.com/o/r\r", "https://github.com/o /r",
        "https://github.com/o/r\x1chttps://github.com/e/r", "https://h_x.example/o/r", "https://bücher.example/o/r",
        "https://github.com/ö/r", "https://[::1]/o/r", "https://github.com//o/r", "https://-h.example/o/r",
        "git@:o/r", "user@h/x:o/r", "https://github.com:x/o/r",
    ],
)  # fmt: skip
def test_push_urls_that_name_none(url):
    assert parse_github_remote(url) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("github.com/o/r", R), ("GitHub.com/o/r", R), ("ghe.example.com/o/r", "ghe.example.com/o/r"),
     ("o/r", None), ("a/b/c/d", None), ("-h/o/r", None), ("github.com/o/r.git", R), ("", None), (None, None),
     (["github.com/o/r"], None), ("user@github.com/o/r", None), ("github.com:443/o/r", None),
     ("github.com/o /r", None), ("github.com/o/..", None), ("github.com/{owner}/{repo}", None),
     ("github.com/:owner/:repo", None), ("github.com/o/r?x", None), ("github.com/o/r#x", None),
     ("github.com/o/%72", None), ("github.com/o/r..x", "github.com/o/r..x")],
)  # fmt: skip
def test_the_project_setting_names_host_owner_and_repository(value, expected):
    assert parse_profile_value(value) == expected


def test_a_profile_or_a_task_override_with_a_wrong_setting_is_refused():
    good = {"repositories": {"source": {"path": ".", "github_repository": R}}}
    github_target.check_profile(good)
    github_target.check_profile({"repositories": {"source": {"path": "."}}})
    github_target.check_profile({})
    for bad in ("o/r", None, 3, "https://github.com/o/r"):
        with pytest.raises(DomainError, match="호스트/소유자/저장소"):
            github_target.check_profile({"repositories": {"source": {"github_repository": bad}}})
        with pytest.raises(DomainError, match="호스트/소유자/저장소"):
            repository_trust.check_profile({"repositories": {"source": {"github_repository": bad}}})
        with pytest.raises(DomainError, match="호스트/소유자/저장소"):
            repository_trust.check_snapshot_inputs({}, {"repositories": {"source": {"github_repository": bad}}})


@pytest.mark.parametrize(
    ("urls", "setting", "expected"),
    [
        (["https://github.com/o/r.git"], None, R),
        (["https://github.com/o/r.git", "git@github.com:o/r.git"], None, R),
        (["https://github.com/O/R.git", "git@github.com:o/r.git"], None, "github.com/O/R"),
        (["git@github-work:o/r.git"], R, R),  # an ssh alias host: the setting names the host
        (["/srv/r.git"], R, R),  # a local path names no repository: allowed with the setting
        (["https://github.com/O/R.git"], R, R),
        (["https://ghe.example.com/o/r"], R, R),  # host not compared with the setting
        (["https://github.com/o/r.git", "/srv/mirror.git"], R, R),
    ],
)
def test_the_repository_chosen(urls, setting, expected):
    assert choose(urls, setting, "origin", "source") == expected


@pytest.mark.parametrize(
    ("urls", "setting", "message"),
    [
        (["/srv/r.git"], None, "알 수 없어"),
        ([], None, "빈 주소"),
        ([], R, "빈 주소"),
        ([""], None, "빈 주소"),
        (["https://github.com/o/r.git", ""], R, "빈 주소"),
        (["/srv/r.git\r"], R, "빈 주소"),
        (["/srv/my r.git"], R, "빈 주소"),
        (["https://github.com/o/r.git", "/srv/r.git"], None, "알 수 없어"),
        (["https://github.com/o/r.git", "https://github.com/b/r.git"], None, "서로 다른"),
        (["https://github.com/o/r.git", "https://ghe.example.com/o/r.git"], None, "서로 다른"),
        (["https://github.com/fork/r.git"], R, "fork"),
        (["https://github.com/o/r.git", "https://github.com/fork/r.git"], R, "fork"),
        (["https://github.com/o/r.git"], "o/r", "호스트/소유자/저장소"),
    ],
)
def test_a_repository_that_cannot_be_chosen_stops(urls, setting, message):
    with pytest.raises(DomainError, match=message):
        choose(urls, setting, "origin", "source")


def test_a_remote_name_read_as_an_option_stops():
    with pytest.raises(DomainError, match="'-'로 시작"):
        choose(["https://github.com/o/r.git"], None, "-x", "source")


# --- the push URLs as git prints them -----------------------------------------------------


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    return path


def test_every_push_url_is_read_and_push_urls_come_before_the_fetch_url(repo):
    git(repo, "remote", "add", "origin", "https://github.com/a/r.git")
    assert _push_urls(repo, "origin") == ["https://github.com/a/r.git"]
    git(repo, "config", "--add", "remote.origin.pushurl", "https://github.com/b/r.git")
    git(repo, "config", "--add", "remote.origin.pushurl", "git@github.com:b/r.git")
    assert _push_urls(repo, "origin") == ["https://github.com/b/r.git", "git@github.com:b/r.git"]
    assert _github_repo({}, repo, None, "source") == "github.com/b/r"  # the push target, not the fetch one
    git(repo, "config", "--add", "remote.origin.pushurl", "https://github.com/c/r.git")
    with pytest.raises(DomainError, match="서로 다른"):  # never the first one alone
        _github_repo({}, repo, None, "source")


def test_push_urls_are_read_after_insteadof_and_kept_whole(repo):
    git(repo, "remote", "add", "origin", "gh:o/r.git")
    git(repo, "config", "url.https://github.com/.insteadOf", "gh:")
    assert _github_repo({}, repo, None, "source") == R
    git(repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
    git(repo, "config", "url.https://github.com/evil/.pushInsteadOf", "https://github.com/o/")
    assert _github_repo({}, repo, None, "source") == "github.com/evil/r"
    git(repo, "config", "remote.origin.pushurl", "https://github.com/o/r\x1chttps://github.com/o/r")
    assert len(_push_urls(repo, "origin")) == 1  # one URL, never split on other line breaks
    with pytest.raises(DomainError, match="빈 주소"):
        _github_repo({}, repo, None, "source")


@pytest.mark.parametrize("pushurl", [" ", " https://github.com/o/r.git", "https://github.com/o/r.git ", "https://github.com/o/r.git\r"])
def test_push_urls_are_read_as_printed_not_stripped(repo, pushurl):
    git(repo, "remote", "add", "origin", "https://github.com/o/r.git")
    git(repo, "config", "remote.origin.pushurl", pushurl)
    assert _push_urls(repo, "origin") == [pushurl]
    for setting in (None, R):
        with pytest.raises(DomainError, match="빈 주소"):
            _github_repo({"github_repository": setting} if setting else {}, repo, None, "source")


def test_a_remote_or_push_url_read_as_an_option_stops(repo):
    git(repo, "remote", "add", "origin", "https://github.com/o/r.git")
    with pytest.raises(DomainError, match="원격 이름"):
        _push_urls(repo, "-x")
    with pytest.raises(DomainError, match="원격 이름"):
        _github_repo({"remote": "--upload-pack=x"}, repo, None, "source")
    git(repo, "config", "remote.origin.pushurl", "-oProxyCommand=x")
    with pytest.raises(DomainError, match="푸시 주소가 '-'"):
        _github_repo({}, repo, None, "source")


# --- the publish, the review and the completion -------------------------------------------


def _bare(tmp_path, source):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(source, "remote", "add", "origin", str(bare))
    return bare


def _gh(source, binding, asked, *, existing=None, merged=True):
    """A fake gh: every call's arguments recorded; ``existing``: the commit of the branch's PR
    made before (the worktree's HEAD: the publish then commits and pushes nothing)."""

    def external(arguments):
        asked.append(list(arguments))
        if arguments[:2] == ["pr", "create"]:
            return "https://example.test/pull/1"
        sha = existing or git(source, "rev-parse", binding["branch"])
        if arguments[:2] == ["pr", "view"]:
            checks = [{"name": "unit", "conclusion": "SUCCESS"}]
            return json.dumps({"headRefOid": sha, "state": "MERGED" if merged else "OPEN", "statusCheckRollup": checks})
        created = existing or any(a[:2] == ["pr", "create"] for a in asked)
        return json.dumps([{"number": 1, "headRefOid": sha}] if created else [])

    return external


def _repos(asked):
    """The repository each gh call named; ``--repo`` exactly once, last."""
    for arguments in asked:
        assert arguments.count("--repo") == 1 and arguments[-2] == "--repo", arguments
    return [arguments[-1] for arguments in asked]


def _payloads(workflow, kind):
    rows = workflow.store.db.rows("SELECT payload_json FROM events WHERE kind=? ORDER BY version", (kind,))
    return [json.loads(row["payload_json"]) for row in rows]


def test_every_gh_call_of_a_publish_review_and_completion_names_the_set_repository(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    asked = []
    adapter = PublishAdapter(runtime, external=_gh(source, binding, asked))
    assert adapter.publish("PUB", "source", "dry", dry_run=True)["github_repository"] == R
    assert asked == []
    record = adapter.publish("PUB", "source", "publish-1")
    assert [a[:2] for a in asked] == [["pr", "list"], ["pr", "create"], ["pr", "list"]]
    adapter.review("PUB")
    adapter.complete("PUB", record["id"], "user", clean_worktree=False)
    assert [a[:2] for a in asked][3:] == [["pr", "view"], ["pr", "view"]]
    assert _repos(asked) == [R] * 5
    assert [p["github_repository"] for p in _payloads(runtime, "PublishTargetChosen")] == [R]
    assert _payloads(runtime, "PullRequestCreated")[-1]["github_repository"] == R


def test_a_checkout_setting_naming_another_base_repository_is_not_followed(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    git(source, "config", "remote.origin.gh-resolved", "evil/x")  # ignored by the settings check
    asked = []
    adapter = PublishAdapter(runtime, external=_gh(source, binding, asked))
    adapter.publish("PUB", "source", "publish-1")
    adapter.review("PUB")
    assert _repos(asked) == [R] * 4


def test_without_the_setting_a_local_remote_stops_before_any_commit_push_or_gh(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True, repo=None)
    source = Path(binding["path"])
    bare = _bare(tmp_path, source)
    _trusted(source)
    asked = []
    adapter = PublishAdapter(runtime, external=_gh(source, binding, asked))
    with pytest.raises(DomainError, match="알 수 없어"):
        adapter.publish("PUB", "source", "dry", dry_run=True)
    with pytest.raises(DomainError, match="알 수 없어"):
        adapter.publish("PUB", "source", "publish-1")
    assert asked == []
    assert _payloads(runtime, "PublishCommitStarted") == [] and _payloads(runtime, "PublishTargetChosen") == []
    assert git(bare, "for-each-ref") == ""
    assert git(source, "rev-parse", binding["branch"]) == binding["base_commit"]


def test_a_preview_names_the_repository_its_push_url_names(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True, repo=None)
    source = Path(binding["path"])
    git(source, "remote", "add", "origin", "https://github.com/o/r.git")
    _trusted(source)
    asked = []
    preview = PublishAdapter(runtime, external=_gh(source, binding, asked)).publish("PUB", "source", "d", dry_run=True)
    assert preview["github_repository"] == R and asked == []


@pytest.mark.parametrize(
    ("pushurl", "message"),
    [("https://github.com/fork/r.git", "fork"), ("git@github-work:o/r.git", None), ("https://github.com/O/R.git", None)],
)
def test_the_setting_and_the_push_url_must_name_the_same_repository(runtime, tmp_path, pushurl, message):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    git(source, "remote", "add", "origin", "https://github.com/o/r.git")
    git(source, "config", "remote.origin.pushurl", pushurl)
    _trusted(source)
    adapter = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    if message:
        with pytest.raises(DomainError, match=message):
            adapter.publish("PUB", "source", "d", dry_run=True)
    else:
        assert adapter.publish("PUB", "source", "d", dry_run=True)["github_repository"] == R


def test_the_review_uses_the_recorded_repository_not_todays_push_url(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    asked = []
    adapter = PublishAdapter(runtime, external=_gh(source, binding, asked))
    adapter.publish("PUB", "source", "publish-1")
    git(source, "remote", "set-url", "origin", "https://github.com/evil/r.git")
    _trusted(source)
    asked.clear()
    adapter.review("PUB")
    assert _repos(asked) == [R]


def test_the_same_number_and_commit_in_two_repositories_reads_only_the_recorded_one(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    asked, opened = [], _gh(source, binding, [], merged=False)
    merged = _gh(source, binding, asked)

    def two(arguments):  # github.com/o/r: open; github.com/evil/r: merged, same number and commit
        return opened(arguments) if arguments[-1] == R else merged(arguments)

    adapter = PublishAdapter(runtime, external=two)
    adapter.publish("PUB", "source", "publish-1")
    git(source, "remote", "set-url", "origin", "https://github.com/evil/r.git")
    _trusted(source)
    assert adapter.review("PUB")["merged"] is False
    assert asked == []


def test_a_pull_request_without_a_recorded_repository_stops_without_gh(runtime, tmp_path, monkeypatch):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    asked = []
    adapter = PublishAdapter(runtime, external=_gh(source, binding, asked))
    record = adapter.publish("PUB", "source", "publish-1")
    monkeypatch.setattr(own_commits, "TARGET", "NotRecorded")  # a publish made before T-161 recorded none
    git(source, "remote", "set-url", "origin", "https://github.com/o/r.git")  # today's URL is not used
    _trusted(source)
    asked.clear()
    with pytest.raises(DomainError, match="기록이 없는 이전 게시"):
        adapter.review("PUB")
    with pytest.raises(DomainError, match="기록이 없는 이전 게시"):
        adapter.complete("PUB", record["id"], "user", clean_worktree=False)
    shutil.rmtree(binding["worktree"])
    with pytest.raises(DomainError, match="기록이 없는 이전 게시"):
        adapter.review("PUB")
    assert asked == []


def _recorded_target(workflow):
    return [p["github_repository"] for p in _payloads(workflow, "PublishTargetChosen")]


def test_a_retry_keeps_the_repository_recorded_before_the_first_gh_call(runtime, tmp_path, monkeypatch):  # noqa: F811
    """The first run ended at its first gh call (after the record): a retry asks the same
    repository, and stops before any gh call when the push URL now names another one."""
    _no_unpushed_check(monkeypatch)
    binding = _approved(runtime, "PUB", github=True, repo=None)
    source = Path(binding["path"])
    git(source, "remote", "add", "origin", "https://github.com/o/r.git")
    _trusted(source)
    asked = []

    def crashed(arguments):
        asked.append(list(arguments))
        if arguments[:2] == ["pr", "list"]:  # the branch's PR made by the run that ended
            return json.dumps([{"number": 1, "headRefOid": git(Path(binding["worktree"]), "rev-parse", "HEAD")}])
        raise RuntimeError("ended")

    def first(arguments):
        asked.append(list(arguments))
        raise RuntimeError("ended after pr create")

    adapter = PublishAdapter(runtime, external=first)
    with pytest.raises(RuntimeError):
        adapter.publish("PUB", "source", "publish-1")
    assert _recorded_target(runtime) == [R] and _repos(asked) == [R]
    git(source, "remote", "set-url", "origin", "https://github.com/evil/r.git")
    _trusted(source)
    with pytest.raises(DomainError, match="처음 게시할 때 정한"):
        PublishAdapter(runtime, external=crashed).publish("PUB", "source", "publish-2")
    assert len(asked) == 1  # stopped before any gh call
    git(source, "remote", "set-url", "origin", "git@github.com:O/R.git")  # the same repository
    _trusted(source)
    record = PublishAdapter(runtime, external=crashed).publish("PUB", "source", "publish-3")
    assert record["pr_number"] == "1" and _repos(asked) == [R, R]
    assert _recorded_target(runtime) == [R]


def _no_unpushed_check(monkeypatch):
    """No ls-remote to a github.com URL: the secret check of unpushed messages is not under test."""
    monkeypatch.setattr(publishing, "_unpushed_messages", lambda *arguments: "")


def test_the_repository_used_is_the_one_read_under_the_publish_lock(runtime, tmp_path, monkeypatch):  # noqa: F811
    """Read as A before the lock, B under it (the user trusted the change in between): every gh
    call and the records name B."""
    _no_unpushed_check(monkeypatch)
    binding = _approved(runtime, "PUB", github=True, repo=None)
    source = Path(binding["path"])
    git(source, "remote", "add", "origin", "https://github.com/o/a.git")
    _trusted(source)
    real, calls = git_trust.require, []

    def require(*arguments, **options):
        calls.append(1)
        if len(calls) == 2:  # the check under the lock
            git(source, "remote", "set-url", "origin", "https://github.com/o/b.git")
            _trusted(source)
        return real(*arguments, **options)

    monkeypatch.setattr(git_trust, "require", require)
    asked = []
    record = PublishAdapter(runtime, external=_gh(source, binding, asked, existing=binding["base_commit"])).publish("PUB", "source", "p-1")
    assert len(calls) == 2 and record["pr_number"] == "1"
    assert _repos(asked) == ["github.com/o/b"]
    assert _recorded_target(runtime) == ["github.com/o/b"]
    assert _payloads(runtime, "PullRequestCreated")[-1]["github_repository"] == "github.com/o/b"


def test_the_push_url_is_read_from_the_pinned_git_folders_under_the_lock(runtime, tmp_path, monkeypatch):  # noqa: F811
    """``.git`` replaced right after the lock's pin, before the push URL is read: the URL still
    comes from the task's own Git folders."""
    _no_unpushed_check(monkeypatch)
    binding = _approved(runtime, "PUB", github=True, repo=None)
    source, worktree = Path(binding["path"]), Path(binding["worktree"])
    git(source, "remote", "add", "origin", "https://github.com/o/r.git")
    _trusted(source)
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    git(other, "remote", "add", "origin", "https://github.com/evil/r.git")
    real, calls = git_store.refuse_nested, []

    def refuse_nested(*arguments, **options):
        result = real(*arguments, **options)
        calls.append(1)
        if len(calls) == 2:  # under the lock, after its pin
            write_dotgit(worktree, f"gitdir: {other / '.git'}\n")
        return result

    monkeypatch.setattr(git_store, "refuse_nested", refuse_nested)
    asked = []
    PublishAdapter(runtime, external=_gh(source, binding, asked, existing=binding["base_commit"])).publish("PUB", "source", "p-1")
    assert len(calls) == 2 and _repos(asked) == [R]


def test_a_review_after_cleanup_runs_gh_in_an_empty_folder_that_exists(runtime, tmp_path, monkeypatch):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source, worktree = Path(binding["path"]), Path(binding["worktree"])
    _bare(tmp_path, source)
    _trusted(source)
    pinned = git_store.pin(binding, "source")
    PublishAdapter(runtime, external=_gh(source, binding, [])).publish("PUB", "source", "publish-1")
    sha = git(source, "rev-parse", binding["branch"])
    asked = []

    class Gh:
        def __init__(self, argv, cwd, env):
            asked.append((argv, cwd, Path(cwd).is_dir() and not any(Path(cwd).iterdir()), env))

        def execute(self, timeout):
            return json.dumps({"headRefOid": sha, "state": "OPEN", "statusCheckRollup": []})

    monkeypatch.setattr(publishing, "ProcessOperation", Gh)
    PublishAdapter(runtime).review("PUB")
    (argv, cwd, empty, env), = asked
    assert argv[-2:] == ["--repo", R] and Path(cwd) == worktree and env["GIT_DIR"] == str(pinned.admin)
    asked.clear()
    shutil.rmtree(worktree)
    PublishAdapter(runtime).review("PUB")
    (argv, cwd, empty, env), = asked
    assert argv[-2:] == ["--repo", R] and empty and "GIT_DIR" not in env
    assert not Path(cwd).exists()  # removed afterwards


def test_a_profile_with_a_wrong_setting_is_refused_on_save_and_approval(runtime):  # noqa: F811
    rows = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC")
    profile = json.loads(rows[0]["content_json"])
    profile["repositories"]["source"]["github_repository"] = "o/r"
    with pytest.raises(DomainError, match="호스트/소유자/저장소"):
        repository_trust.check_profile(profile)
    runtime.store.revise_profile("P", profile, len(rows) - 1)  # stored past the command's check
    runtime.store.create_plan("P", "PLAN-W", "D", 1, [{"id": "W", "title": "Publish"}])
    runtime.store.approve("plan", "PLAN-W", 1, "user")
    with pytest.raises(DomainError, match="호스트/소유자/저장소"):
        runtime.resolve_snapshot("W")


def test_the_recorded_repository_is_read_per_publish_key(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    PublishAdapter(runtime, external=_gh(source, binding, [])).publish("PUB", "source", "publish-1")
    (key,) = [row["idempotency_key"] for row in runtime.store.db.rows("SELECT idempotency_key FROM publish_records")]
    with runtime.store.db.transaction() as sql:  # another publish of the same task chose another repository
        payload = {"key": "other", "repository": "source", "github_repository": "github.com/b/r"}
        runtime.store._event(sql, "PUB", "PublishTargetChosen", payload)
    assert own_commits.chosen_target(runtime.store.db, "PUB", key) == R
    assert own_commits.chosen_target(runtime.store.db, "PUB", "other") == "github.com/b/r"
    assert own_commits.chosen_target(runtime.store.db, "PUB", "missing") is None
    assert own_commits.chosen_target(runtime.store.db, "NONE", key) is None


def _target_reads(monkeypatch, value):
    """The push URL's repository as the publish reads it (the reading itself is tested above)."""
    monkeypatch.setattr(publishing, "_github_repo", lambda *arguments: value[0])


def test_a_retry_after_the_pull_request_was_made_stops_when_the_repository_changed(runtime, tmp_path, monkeypatch):  # noqa: F811
    """Ended right after ``pr create`` (before its record): a retry naming another repository makes
    no gh call; the same repository finds the PR made and records it."""
    binding = _approved(runtime, "PUB", github=True, repo=None)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    value = [R]
    _target_reads(monkeypatch, value)
    asked, made = [], _gh(source, binding, [])

    def ended(arguments):
        asked.append(list(arguments))
        if arguments[:2] == ["pr", "list"] and any(a[:2] == ["pr", "create"] for a in asked):
            raise RuntimeError("ended after pr create")
        return made(arguments)

    with pytest.raises(RuntimeError):
        PublishAdapter(runtime, external=ended).publish("PUB", "source", "publish-1")
    assert [a[:2] for a in asked] == [["pr", "list"], ["pr", "create"], ["pr", "list"]]
    value[0] = "github.com/evil/r"
    asked.clear()
    with pytest.raises(DomainError, match="처음 게시할 때 정한"):
        PublishAdapter(runtime, external=ended).publish("PUB", "source", "publish-2")
    assert asked == []
    value[0] = R
    sha = git(source, "rev-parse", binding["branch"])

    def found(arguments):
        asked.append(list(arguments))
        return json.dumps([{"number": 7, "headRefOid": sha}])

    assert PublishAdapter(runtime, external=found).publish("PUB", "source", "publish-3")["pr_number"] == "7"
    assert _repos(asked) == [R] and _recorded_target(runtime) == [R]


def test_a_publish_already_recorded_is_returned_only_for_the_same_repository(runtime, tmp_path, monkeypatch):  # noqa: F811
    binding = _approved(runtime, "PUB", github=True)
    source = Path(binding["path"])
    _bare(tmp_path, source)
    _trusted(source)
    record = PublishAdapter(runtime, external=_gh(source, binding, [])).publish("PUB", "source", "publish-1")
    value = ["github.com/evil/r"]
    _target_reads(monkeypatch, value)
    adapter = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    with pytest.raises(DomainError, match="처음 게시할 때 정한"):
        adapter.publish("PUB", "source", "publish-2")
    value[0] = "github.com/O/R"
    assert adapter.publish("PUB", "source", "publish-3")["id"] == record["id"]
    assert _recorded_target(runtime) == [R]
