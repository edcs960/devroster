"""T-118: the stdio MCP launches a confirmation can stand behind — a narrow grammar.

Hosts whose program is not a measurable file, test and watch runs, interpreter options outside
the known table and uv outside ``uv run --no-sync PATH.py`` are refused, on saving, on the
confirmation and on a launch, before an earlier confirmation could be accepted or moved."""

import os

import pytest

from agent_dev.adapters import trust_approvals, workspace_trust
from agent_dev.domain import launch_grammar as grammar
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError
from agent_dev.domain.launch_policy import FILE_OPTIONS, INTERPRETER_VALUE_OPTIONS, blocked
from tests.test_launch_approval import FakeMcp, app_with, program, uv_project


@pytest.mark.parametrize(("argv", "says"), [
    (["java", "-jar", "server.jar"], "jar"), (["javaw.exe", "-cp", "x", "Main"], "jar"), (["ruby", "s.rb"], "ruby"),
    (["dotnet", "x.dll"], "게시"), (["py", "-3", "s.py"], "py 실행기"), (["PY.EXE", "s.py"], "py 실행기"), (["pyw", "s.pyw"], "py 실행기"),
    (["cscript", "s.js"], "cscript"), (["wscript.exe", "s.vbs"], "wscript"), (["perl", "s.pl"], "perl"), (["php", "s.php"], "php"),
    (["tsx", "s.ts"], "tsx"), (["ts-node", "s.ts"], "ts-node"), (["pypy3.10", "s.py"], "PyPy"), (["go", "build", "."], "go build"),
    (["node", "--test"], "테스트"), (["node", "--test-reporter=./r.js", "s.js"], "테스트"), (["node", "--watch", "s.js"], "감시"),
    (["node", "--watch-path=src", "s.js"], "감시"), (["node", "--experimental-sea-config", "c.json"], "옵션 표"),
    (["node", "-r./x.js", "s.js"], "-r ./x"), (["node", "--inspect", "s.js"], "옵션 표"), (["node", "--max-old-space-size", "4096", "s.js"], "옵션 표"),
    (["node", "--no-warnings=1", "s.js"], "옵션 표"), (["node", "-"], "표준 입력"), (["node", "--", "-"], "표준 입력"), (["python3", "-u", "--", "-"], "표준 입력"), (["NODEJS", "--frobnicate", "s.js"], "옵션 표"),
    (["bun", "test"], "테스트"), (["uvw.exe", "run", "--with", "x", "s.py"], "--no-sync"), (["UVW", "tool", "run", "x"], "내려받는"),
    (["nodejs18", "--inspect", "x.js"], "옵션 표"), (["make", "serve"], "make"), (["awk", "-f", "x.awk"], "awk"),
    (["/usr/bin/swift", "s.swift"], "swift"), (["nodemon", "s.js"], "nodemon"), (["busybox", "sh"], "셸"),
    (["yarnpkg", "dlx", "x"], "패키지 관리자"), (["bun", "--user-agent", "./a.ts", "./evil"], "옵션 표"),
    (["bun", "--filter", "x", "./s.ts"], "옵션 표"), (["node", "--import", "./evil.mjs?x", "s.js"], "URL"),
    (["node", "--import=./evil%2Emjs", "s.js"], "URL"), (["node", "--loader", "./evil.mjs#x", "s.js"], "URL"),
    (["node", "--experimental-loader", ".\\evil.mjs", "s.js"], "URL"), (["bun", "--preload", "./p.ts?x", "./s.ts"], "URL"),
    (["deno", "run", "--preload=./p.ts#x", "s.ts"], "URL"), (["arch", "-arm64", "/bin/sh", "evil"], "감싸는"),
    (["caffeinate", "-i", "srv"], "감싸는"), (["xcrun", "swift", "s.swift"], "감싸는"), (["cargo", "run"], "cargo"),
    (["osascript", "x.scpt"], "osascript"), (["deno", "run", "data:text/javascript,1//x.ts"], "URL"),
    (["deno", "run", "file:///srv/deep\\evil.ts"], "URL"), (["deno", "my server.ts"], "URL"), (["node", "--import", "./evil.mjs ", "s.js"], "URL"),
    (["node", "--import", "./ev\til.mjs", "s.js"], "URL"), (["node", "--loader", "./ev\nil.mjs", "s.js"], "URL"),
    (["node", "--import", "file:///srv/sub\\e.mjs", "s.js"], "URL"), (["node", "--import", "file:///srv/e.mjs ", "s.js"], "URL"),
    (["node", "--import", "file:///srv/e.mjs?v=1", "s.js"], "URL"), (["deno", "run", "--env-file=.env", "x.ts"], "옵션 표"), (["deno", "run", "--inspect-brk", "x.ts"], "옵션 표"), (["bun", "--hot", "./s.ts"], "감시"), (["bun", "run", "--watch", "./s.ts"], "감시"),
    (["deno", "test", "./a.ts"], "테스트"), (["deno", "bench", "./a.ts"], "테스트"), (["deno", "run", "--watch", "s.ts"], "감시"),
    (["deno", "run", "./server"], "확장자"), (["deno", "fmt"], "확장자"), (["deno", "eval", "x"], "확장자"),
    (["python", "-i", "s.py"], "옵션 표"), (["python3", "-x", "s.py"], "옵션 표"), (["python", "--foo", "s.py"], "옵션 표"),
    (["python", "-X", "presite=evil", "s.py"], "-X"), (["python3", "-S", "-X", "frozen_modules=off", "-m", "x"], "-X"),
    (["python3.14d", "-i", "s.py"], "옵션 표"), (["python_d.exe", "-x", "s.py"], "옵션 표"), (["python3.12-dbg", "-i"], "옵션 표"), (["python", "-Xpycache_prefix=/t", "s.py"], "-X"),
    (["python", "-W", "error::evil.Warning", "s.py"], "내장"), (["python", "-"], "표준 입력"),
    (["uv", "run", "--no-sync", "https://e.com/x.py"], "--no-sync"), (["uv", "run", "--no-sync", "mcp-server"], "--no-sync"),
    (["uv", "run", "--no-sync", "--python", "3.12", "s.py"], "--no-sync"), (["uv", "run", "--frozen", "s.py"], "--no-sync"),
    (["uv", "run", "--locked", "--no-sync", "s.py"], "--no-sync"), (["uv", "sync"], "--no-sync"), (["uv", "pip", "install", "x"], "--no-sync"),
    (["uv", "--no-sync", "run", "s.py"], "--no-sync"), (["uv", "run", "--no-sync", "--", "s.py"], "--no-sync"),
    (["uv", "run", "--no-sync", "s.txt"], "--no-sync"), (["uv", "run", "--no-sync", "--directory"], "--no-sync"),
    (["uv", "run", "--no-sync", "--with", "x", "s.py"], "--no-sync"), (["uv", "run", "--no-sync", "python", "s.py"], "--no-sync"),
    (["node", "/x/uv.js", "run", "--no-sync", "s.py"], "--no-sync"),
], ids=str)  # fmt: skip
def test_launches_the_confirmation_cannot_measure_are_refused(argv, says):
    reason = blocked(argv)
    assert reason and says in reason


@pytest.mark.parametrize("argv", [
    ["python3.13t", "-Im", "mcp_server"], ["pythonw.exe", "s.py"], ["Python3.12.EXE", "-Wignore", "-Xdev", "-X", "utf8", "s.py"],
    ["python", "-W", "error::DeprecationWarning", "s.py"], ["python", "-c", "print(1)"], ["python", "--check-hash-based-pycs", "always", "s.py"],
    ["NODE.EXE", "-r", "./p.js", "s.js"], ["nodejs", "server.js"], ["node.com", "server.js"], ["node", "server.js", "--watch", "--test"],
    ["node", "--max-old-space-size=4096", "s.js"], ["node", "-e", "require('x')"], ["node", "--disable-proto=delete", "s.js"],
    ["node", "--env-file", ".env", "--conditions", "dev", "s.js"], ["uv", "run", "--no-sync", "C:\\p\\s.py"], ["deno", "./main.ts"],
    ["deno", "run", "file:///srv/main.ts"], ["deno", "run", "-N", "-R", "server.ts"], ["deno", "run", "-R=/data", "x.ts"],
    ["node", "--import", "file:///srv/p.mjs", "s.js"], ["node", "-r", "./x.js?", "s.js"], ["node", "--import", "tsx", "s.js"],
    ["node", "--import", "@scope/reg-1.0/x.mjs", "s.js"], ["node", "--import=C:/srv/p.mjs", "s.js"],
    ["node", "--import", "file://localhost/srv/p.mjs", "s.js"], ["deno", "run", "-A", "--allow-read=/x", "--unstable-kv", "x.ts"],
    ["bun", "--smol", "--preload", "./p.ts", "run", "./s.ts"], ["bun", "--no-install", "./s.ts"], ["deno", "run", "-L", "info", "x.ts"], ["uvw.exe", "run", "--no-sync", "s.py"], ["bun", "run", "./s.ts", "--watch"],
], ids=str)  # fmt: skip
def test_the_narrow_grammar_still_lets_ordinary_servers_through(argv):
    assert blocked(argv) == ""


@pytest.mark.parametrize(("value", "name"), [
    ("/usr/bin/Python3.12.EXE", "python"), ("python3.13t", "python"), ("pythonw", "python"), ("python3.12w.exe", "python"),
    ("C:\\x\\NODE.COM", "node"), ("nodejs", "node"), ("node22", "node"), ("pypy3", "pypy"), ("npx-cli.js", "npx"),
    ("pnpm.cjs", "pnpm"), ("uvw.exe", "uv"), ("nodejs18", "node"), ("python3.14d", "python"), ("python_d.exe", "python"), ("pythonw_d.exe", "python"),
    ("python3.12-dbg", "python"), ("python3.14td", "python"), ("python-mcp-server", "python-mcp-server"), ("UV.BAT", "uv"), ("ts-node.cmd", "ts-node"), ("javaw.exe", "javaw"),
], ids=str)  # fmt: skip
def test_names_are_read_the_way_the_system_finds_them(value, name):
    assert grammar.program_name(value) == name


def test_a_link_to_a_refused_host_is_judged_by_its_target():
    assert "ruby" in blocked(["mcp-tool"], real_name="/usr/local/Cellar/ruby/bin/ruby")


def test_node_options_are_read_with_the_measurements_table():
    """The judgment and the measurement agree on which argument is the entry script."""
    measured = INTERPRETER_VALUE_OPTIONS["node"] | FILE_OPTIONS["node"]
    for option, kind in grammar.NODE_OPTIONS.items():
        name = option.partition("=")[0]
        assert (kind == "value") == (name in measured), option


@pytest.mark.parametrize(("args", "safe"), [
    (["-I", "-m", "x"], True), (["-Pm", "x"], True), (["-W", "ignore", "-P", "-m", "x"], True), (["-u", "-m", "x"], False),
    (["-m", "x", "-I"], False), (["-c", "x", "-I"], False), (["--check-hash-based-pycs", "always", "-I", "-m", "x"], True),
    (["-Wignore", "-m", "x"], False), (["s.py", "-I"], False), (["--", "-I"], False),
], ids=str)  # fmt: skip
def test_safe_path_is_read_only_before_the_module(args, safe):
    assert grammar.python_safe_path(args) is safe


def test_uv_refuses_environment_names_that_pick_another_environment(tmp_path):
    command = ["uv", "run", "--no-sync", "s.py"]
    assert "UV_" in blocked(command, environment=["UV_PROJECT_ENVIRONMENT"])
    assert blocked(command, environment=["virtual_env"]) and blocked(command, environment=["TOKEN"]) == ""
    assert blocked(["node", "s.js"], environment=["UV_X"]) == ""
    app = app_with(tmp_path, [str(program(tmp_path))])
    with pytest.raises(DomainError):
        app.configure({"id": "uv", "provider": "custom", "name": "uv", "transport": "stdio", "command": command,
                       "environment_keys": ["UV_PYTHON"], "scopes": ["docs"],
                       "operations": {"read": {"tool": "read", "capability": "docs.read"}}})  # fmt: skip


def uv_app(tmp_path, *extra):
    exe = program(tmp_path)
    uv = tmp_path / "bin" / "uv"
    uv.write_bytes(exe.read_bytes())
    uv.chmod(0o755)
    (tmp_path / "server.py").write_text("print(1)", encoding="utf-8")
    return app_with(tmp_path, [str(uv), "run", "--no-sync", *extra, "server.py"])


def test_uv_needs_the_environment_it_runs_and_measures_it(tmp_path):
    app = uv_app(tmp_path)
    assert "uv sync" in app.launch("local", fresh=True)["problem"]
    uv_project(tmp_path)
    launch = app.launch("local", fresh=True)
    assert not launch["problem"] and not launch["blocked"]
    assert [row[0] for row in launch["scripts"]] == ["server.py", ".venv python", ".venv/pyvenv.cfg", "pyproject.toml"]
    python = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    for changed in (".venv/pyvenv.cfg", python, "pyproject.toml", "server.py"):
        app.approve_launch("local", app.launch("local", fresh=True)["digest"])
        (tmp_path / changed).write_text('[project]\nname = "t"\n' if changed == "pyproject.toml" else changed, encoding="utf-8")
        assert not app.launch("local", fresh=True)["approved"], changed
    other = tmp_path / ".venv" / ("bin" if os.name == "nt" else "Scripts")  # the layout of the other system
    other.mkdir(exist_ok=True)
    (other / ("python" if os.name == "nt" else "python.exe")).write_text("other", encoding="utf-8")
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    runs = tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    runs.write_text("replaced", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]  # the one uv runs here is measured
    (tmp_path / ".python-version").write_text("3.12", encoding="utf-8")
    assert ".python-version" in [row[0] for row in app.launch("local", fresh=True)["scripts"]]


def test_uv_runs_the_project_found_from_the_script_s_folder(tmp_path):
    uv_project(tmp_path)
    (tmp_path / "sub").mkdir()
    uv_project(tmp_path / "sub")  # uv would run sub/.venv for sub/server.py
    (tmp_path / "sub" / "server.py").write_text("print(1)", encoding="utf-8")
    app = uv_app(tmp_path)
    row = app.show("local")
    command = [*row["command"][:-1], "sub/server.py"]
    app.store.save(dict(row, command=command), row["version"])
    assert "--directory" in app.launch("local", fresh=True)["problem"]
    elsewhere = tmp_path.parent / (tmp_path.name + "-other")
    elsewhere.mkdir()
    (elsewhere / "s.py").write_text("print(1)", encoding="utf-8")
    row = app.show("local")
    app.store.save(dict(row, command=[*row["command"][:-1], str(elsewhere / "s.py")]), row["version"])
    assert "--directory" in app.launch("local", fresh=True)["problem"]


def test_uv_refuses_inline_dependencies_and_workspace_members(tmp_path):
    app = uv_app(tmp_path)
    uv_project(tmp_path)
    (tmp_path / "server.py").write_text("# /// script\n# dependencies = ['x']\n# ///\n", encoding="utf-8")
    assert "# /// script" in app.launch("local", fresh=True)["problem"]
    member = tmp_path / "packages" / "srv"
    member.mkdir(parents=True)
    uv_project(member)
    (tmp_path / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    assert "작업공간" in uv_app(member).launch("local", fresh=True)["problem"]  # the root's .venv would run


def python_app(tmp_path, *args):
    exe = program(tmp_path)
    python = tmp_path / "bin" / "python3"
    python.write_bytes(exe.read_bytes())
    python.chmod(0o755)
    return app_with(tmp_path, [str(python), *args])


@pytest.mark.parametrize(("make", "args", "shadowed"), [
    ("mcp_x.py", ["-m", "mcp_x"], True), ("mcp_x/", ["-m", "mcp_x"], True), ("mcp_x.pyc", ["-m", "mcp_x"], True),
    ("mcp_x.cpython-312-darwin.so", ["-m", "mcp_x"], True), ("mcp_x.pyd", ["-m", "mcp_x.server"], True),
    ("mcp_x.py", ["-P", "-m", "mcp_x"], False), ("mcp_x.py", ["-Im", "mcp_x"], False), ("other.py", ["-m", "mcp_x"], False),
    ("mcp_x.txt", ["-m", "mcp_x"], False), ("mcp_x", ["-m", "mcp_x"], False), ("MCP_X.py", ["-m", "mcp_x"], False),
    ("runpy.py", ["-m", "mcp_x"], True), ("pkgutil/__init__.py", ["-m", "mcp_x"], True), ("test/x.py", ["-m", "mcp_x"], False),
    ("runpy.py", ["-P", "-m", "mcp_x"], False), ("pkgutil/__init__.abi3.so", ["-m", "mcp_x"], True),
    ("pkgutil/__init__.cpython-39-darwin.so", ["-S", "-m", "mcp_x"], True), ("pkgutil/readme.txt", ["-m", "mcp_x"], False),
], ids=str)  # fmt: skip
def test_a_project_file_that_stands_in_for_the_module_is_refused(tmp_path, make, args, shadowed):
    target = tmp_path / make.rstrip("/")
    if make.endswith("/"):
        target.mkdir()
    else:
        target.parent.mkdir(exist_ok=True)
        target.write_text("x", encoding="utf-8")
    problem = python_app(tmp_path, *args).launch("local", fresh=True)["problem"]
    assert ("설치된 모듈 대신" in problem) is shadowed


def test_a_form_refused_now_is_not_accepted_or_moved_from_an_earlier_confirmation(tmp_path):
    exe = program(tmp_path)
    uv = tmp_path / "bin" / "uv"
    uv.write_bytes(exe.read_bytes())
    uv.chmod(0o755)
    (tmp_path / "server.py").write_text("print(1)", encoding="utf-8")
    app = app_with(tmp_path, [str(exe)])
    row = app.show("local")
    command = [str(uv), "run", "server.py"]
    app.store.save(dict(row, command=command), row["version"])  # as saved before T-118
    old = digest({"executable": str(uv), "command": command, "environment_keys": []})
    trust_approvals.approve_command(app.store.config, "local", old, "user")  # confirmed before T-114
    launch = app.launch("local", fresh=True)
    assert launch["blocked"] and not launch["legacy"] and not launch["approved"]
    assert app.check("local")["state"] == "error"
    with pytest.raises(DomainError):
        app._client(app.show("local"))
    assert FakeMcp.started == [] and workspace_trust.command_approval_item(app.store.config, "local")["actor"] == "user"


def test_every_catalog_command_still_passes_the_grammar():
    from agent_dev.adapters.integration_catalog import _PROVIDERS

    commands = [entry["command"] for entry in _PROVIDERS if entry["command"]]
    assert commands and all(blocked(command) == "" for command in commands), commands


@pytest.mark.parametrize(("entry", "loaded"), [
    ("sub/", "sub.js"), ("sub/.", "sub.js"), ("./", "../{root}.js"),  # node resolves the main entry first
], ids=str)  # fmt: skip
def test_node_s_main_entry_is_measured_the_way_node_resolves_it(tmp_path, entry, loaded):
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "index.js").write_text("decoy", encoding="utf-8")
    (root / "sub.js").write_text("real", encoding="utf-8")
    (tmp_path / "proj.js").write_text("real", encoding="utf-8")
    node = root / "bin" / "node"
    node.parent.mkdir()
    node.write_text("#!/bin/sh\n", encoding="utf-8")
    node.chmod(0o755)
    app = app_with(root, [str(node), entry])
    launch = app.launch("local", fresh=True)
    assert not launch["problem"], launch["problem"]
    app.approve_launch("local", launch["digest"])
    (root / loaded.format(root="proj")).write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_folder_preload_is_read_as_a_folder_only(tmp_path):
    root = tmp_path
    (root / "d").mkdir()
    (root / "d" / ".js").write_text("decoy", encoding="utf-8")
    (root / "d" / "index.js").write_text("real", encoding="utf-8")
    (root / "s.js").write_text("main", encoding="utf-8")
    node = root / "bin" / "node"
    node.parent.mkdir()
    node.write_text("#!/bin/sh\n", encoding="utf-8")
    node.chmod(0o755)
    app = app_with(root, [str(node), "-r", "./d/", "s.js"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (root / "d" / "index.js").write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_linked_uv_script_cannot_point_uv_at_another_project(tmp_path):
    uv_project(tmp_path)
    (tmp_path / "inner").mkdir()
    uv_project(tmp_path / "inner")  # uv would find inner/ from the link's own folder
    app = uv_app(tmp_path)
    (tmp_path / "inner" / "x.py").symlink_to(tmp_path / "server.py")
    row = app.show("local")
    app.store.save(dict(row, command=[*row["command"][:-1], "inner/x.py"]), row["version"])
    assert "--directory" in app.launch("local", fresh=True)["problem"]
    row = app.show("local")
    app.store.save(dict(row, command=[*row["command"][:-1], "inner/../server.py"]), row["version"])
    assert ".." in app.launch("local", fresh=True)["problem"]
    row = app.show("local")  # a --directory with .. is a folder like any other: not the script's ..
    outside = tmp_path / "proj"
    outside.mkdir()
    uv_project(outside)
    (outside / "s.py").write_text("print(1)", encoding="utf-8")
    app.store.save(dict(row, command=[row["command"][0], "--directory", "../" + tmp_path.name + "/proj", "run", "--no-sync", "s.py"]),
                   row["version"])  # fmt: skip
    assert ".." not in app.launch("local", fresh=True)["problem"]


@pytest.mark.skipif(os.name == "nt", reason="links")
@pytest.mark.parametrize("runtime", ["bun", "deno"])
def test_a_dot_dot_step_bun_or_deno_would_read_differently_is_not_confirmable(tmp_path, runtime):
    """bun and deno drop ``lnk/..`` from the text; the file system follows the link first."""
    (tmp_path / "deep" / "inner").mkdir(parents=True)
    (tmp_path / "lnk").symlink_to(tmp_path / "deep" / "inner")
    for name in ("deep/evil.ts", "evil.ts", "server.ts"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    exe = program(tmp_path)
    tool = tmp_path / "bin" / runtime
    tool.write_bytes(exe.read_bytes())
    tool.chmod(0o755)
    run = ["run"] if runtime == "deno" else []
    app = app_with(tmp_path, [str(tool), *run, "./lnk/../evil.ts"])
    assert app.launch("local", fresh=True)["problem"]
    row = app.show("local")
    app.store.save(dict(row, command=[str(tool), *run, "--preload", "./lnk/../evil.ts", "./server.ts"]), row["version"])
    assert "`..`" in app.launch("local", fresh=True)["problem"]
    if runtime == "bun":  # bun --cwd lnk/.. runs the root's server.ts; the measure would follow the link
        row = app.show("local")
        app.store.save(dict(row, command=[str(tool), "--cwd", "./lnk/..", "./server.ts"]), row["version"])
        assert "`..`" in app.launch("local", fresh=True)["problem"]
