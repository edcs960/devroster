"""T-167: the GitHub read connection names its repository and host itself.

``gh api`` fills ``{owner}``/``{repo}``/``{branch}`` (and the older ``:owner`` form) from the
working folder's repository settings or GH_REPO, and picks the host from GH_HOST when no
``--hostname`` is given. The read takes ``HOST/OWNER/REPO`` only, refuses anything else before the
gateway (no ToolCall event), and always passes ``--hostname``. No real gh runs here."""

import pytest

from agent_dev.adapters import external_tools
from agent_dev.adapters.external_tools import ExternalToolAdapters, ProcessOperation
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.tool_gateway import ToolGateway
from agent_dev.domain.contracts import ToolConnection
from agent_dev.domain.errors import DomainError, ErrorCode

GH = "g" + "h"


class RecordingGateway:
    def __init__(self):
        self.calls = []

    def call(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return "ok"


def _read(tmp_path, repository, endpoint="pulls"):
    gateway = RecordingGateway()
    result = ExternalToolAdapters(gateway, tmp_path).github_read("conn", repository, endpoint)
    assert result == "ok"
    ((connection, capability, scope, operation), kwargs) = gateway.calls[0]
    assert (connection, capability, kwargs) == ("conn", "github.read", {})
    assert isinstance(operation, ProcessOperation)
    return scope, operation


def _refused(tmp_path, repository, endpoint="pulls"):
    gateway = RecordingGateway()
    with pytest.raises(DomainError) as error:
        ExternalToolAdapters(gateway, tmp_path).github_read("conn", repository, endpoint)
    assert error.value.code is ErrorCode.INVALID_INPUT
    assert gateway.calls == []  # refused before the gateway: no ToolCall event
    return str(error.value)


def test_the_command_names_host_owner_and_repository(tmp_path):
    scope, operation = _read(tmp_path, "github.com/o/r")
    assert operation.command == [GH, "api", "--hostname", "github.com", "repos/o/r/pulls"]
    assert operation.cwd == tmp_path
    assert scope == "github.com/o/r"


def test_an_enterprise_host_is_passed_and_names_keep_their_case(tmp_path):
    _, operation = _read(tmp_path, "ghe.example.com/Org/Repo")
    assert operation.command == [GH, "api", "--hostname", "ghe.example.com", "repos/Org/Repo/pulls"]


def test_the_runs_endpoint(tmp_path):
    _, operation = _read(tmp_path, "github.com/o/r", "actions/runs")
    assert operation.command[-1] == "repos/o/r/actions/runs"


@pytest.mark.parametrize("value", ["GitHub.com/o/r.git", "www.github.com/o/r"])
def test_the_command_is_normalised_but_the_scope_stays_as_registered(tmp_path, value):
    scope, operation = _read(tmp_path, value)
    assert operation.command == [GH, "api", "--hostname", "github.com", "repos/o/r/pulls"]
    assert scope == value  # the gateway compares the allowlist literally


@pytest.mark.parametrize(
    "value",
    [
        "{owner}/{repo}",
        "github.com/{owner}/{repo}",
        "github.com/o/{repo}",
        "github.com/o/{branch}",
        "github.com/:owner/:repo",
        "github.com/o/:repo",
        "{host}/o/r",
    ],
)
def test_placeholders_are_refused(tmp_path, value):
    assert "호스트/소유자/저장소" in _refused(tmp_path, value)


@pytest.mark.parametrize(
    "value",
    [
        "github.com/o/r/../x",
        "github.com/o/..",
        "github.com/o/.",
        "github.com/../r",
        "github.com/o/r?x=1",
        "github.com/o/r#",
        "github.com/o/%72",
        "github.com/o/r%2F..",
        "github.com/o /r",
        "github.com/o/r\n",
        "github.com/o/r\t",
        "github.com/o/r\x00",
        "github.com//o/r",
        "github.com/o",
        "o/r",  # two parts: the host would come from GH_HOST
        "a/b/c/d",
        "",
        None,
        ["github.com/o/r"],
        "-h/o/r",
        "https://github.com/o/r",
        "x/https://evil.example/",
        "github.com:443/o/r",
        "user@github.com/o/r",
        "bücher.example/o/r",
        "github.com/ö/r",
    ],
)
def test_paths_and_odd_values_are_refused(tmp_path, value):
    assert "호스트/소유자/저장소" in _refused(tmp_path, value)


@pytest.mark.parametrize("endpoint", ["issues", "pulls?state=all", "{branch}", "../pulls"])
def test_unsupported_reads_are_refused(tmp_path, endpoint):
    assert _refused(tmp_path, "github.com/o/r", endpoint) == external_tools.UNSUPPORTED_READ


def test_the_supported_reads_hold_no_placeholder_or_path_characters():
    for endpoint in external_tools.GITHUB_READS:
        assert not set("{}:?#% ") & set(endpoint) and ".." not in endpoint


def test_the_command_runs_with_the_gh_environment(tmp_path):
    _, operation = _read(tmp_path, "github.com/o/r")
    assert operation.env is not None
    count = int(operation.env["GIT_CONFIG_COUNT"])
    pairs = {
        (operation.env[f"GIT_CONFIG_KEY_{i}"], operation.env[f"GIT_CONFIG_VALUE_{i}"])
        for i in range(count)
    }
    assert ("core.fsmonitor", "false") in pairs


@pytest.fixture
def real(tmp_path, monkeypatch):
    """A real ToolGateway; ProcessOperation.execute only records what it would run."""
    repository = WorkflowRepository(Database(tmp_path / "state.db"))
    repository.register_project("P", "Project", {})
    ran = []
    monkeypatch.setattr(
        ProcessOperation, "execute", lambda self, timeout: ran.append(self.command) or {"ok": 1}
    )
    gateway = ToolGateway(repository)

    def connect(*allowlist):
        tool = ToolConnection(
            connection_id=f"github-{len(repository.db.rows('SELECT * FROM tool_connections'))}",
            project_id="P",
            capabilities=frozenset({"github.read"}),
            enabled=True,
            authenticated=True,
            healthy=True,
            allowlist=allowlist,
        )
        gateway.register(tool)
        return tool

    def events():
        return repository.db.rows("SELECT * FROM events WHERE kind='ToolCall'")

    return ExternalToolAdapters(gateway, tmp_path), connect, ran, events


def test_a_registered_placeholder_never_reaches_gh(real):
    tools, connect, ran, events = real
    tool = connect("{owner}/{repo}")
    with pytest.raises(DomainError) as error:
        tools.github_read(tool, "{owner}/{repo}")
    assert error.value.code is ErrorCode.INVALID_INPUT
    assert ran == [] and events() == []


def test_a_registered_repository_runs_once_with_its_scope(real):
    tools, connect, ran, events = real
    tool = connect("github.com/o/r")
    tools.github_read(tool, "github.com/o/r")
    assert ran == [[GH, "api", "--hostname", "github.com", "repos/o/r/pulls"]]
    (event,) = events()
    assert "github.com/o/r" in event["payload_json"]


@pytest.mark.parametrize("value", ["ghe.example.com/o/r", "github.com/x/r", "github.com/o/x"])
def test_a_well_formed_target_that_is_not_registered_is_refused(real, value):
    tools, connect, ran, events = real
    tool = connect("github.com/o/r")
    with pytest.raises(DomainError) as error:
        tools.github_read(tool, value)
    assert error.value.code is ErrorCode.POLICY_VIOLATION
    assert ran == [] and events() == []


def test_the_allowlist_is_compared_as_registered_not_normalised(real):
    tools, connect, ran, events = real
    raw = connect("GitHub.com/o/r.git")
    tools.github_read(raw, "GitHub.com/o/r.git")  # registered as typed: runs, normalised command
    assert ran == [[GH, "api", "--hostname", "github.com", "repos/o/r/pulls"]]
    normalised = connect("github.com/o/r")
    with pytest.raises(DomainError) as error:
        tools.github_read(normalised, "GitHub.com/o/r.git")
    assert error.value.code is ErrorCode.POLICY_VIOLATION
    assert len(ran) == 1 and len(events()) == 1
