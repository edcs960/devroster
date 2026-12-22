"""T-114: MCP launches are confirmed by content; install-on-run, shells and wrappers refused;
server tool marks only make a custom connection stricter; other AI tools' settings are shown."""

import json
import os
import sys
import typing

import pytest

from agent_dev.adapters import launch_identity, tool_configs, trust_review, workspace_trust
from agent_dev.adapters.integrations import Integrations
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError
from agent_dev.domain.launch_policy import blocked
from agent_dev.domain.mcp_protocol import annotation_conflict

SHA = "a" * 64


@pytest.mark.parametrize("argv", [
    ["npx", "-y", "pkg"], ["NPX.CMD", "pkg@1.2.3"], ["/usr/bin/uvx", "pkg==1"], ["pipx", "run", "x"],
    ["env", "server"], ["/usr/bin/env", "-i", "A=1", "server"], ["timeout", "5", "server"], ["sudo", "server"],
    ["bash", "-c", "x"], ["pwsh.exe"], ["curl", "x"], ["python3.12", "-m", "pip", "install", "x"],
    ["python", "-I", "-mpip"], ["node", "/opt/lib/npx-cli.js", "x"], ["uv", "tool", "run", "x"],
    ["uv", "run", "--with", "x", "y"], ["pnpm", "dlx", "x"], ["yarn", "dlx", "x"], ["bun", "x", "y"],
    ["deno", "run", "npm:x"], ["go", "run", "example.com/x@v1"], ["node", "-r", "git+https://example.com/x", "s.js"],
    ["docker", "run", "-i", "img"], ["docker", "run", "img:latest", f"x@sha256:{SHA}"],
    ["docker", "run", "--privileged", f"img@sha256:{SHA}"], ["podman", "pull", "x"],
    ["python", "-W", "ignore", "-m", "pip", "x"], ["python", "-Im", "pip"], ["python", "-Wignore", "-mpip.__main__"],
    ["node", "--require", "./preload.js", "/opt/npm/bin/npx-cli.js", "x"], ["node", "--require=/opt/npx-cli.js", "s.js"],
    ["uv", "--directory", ".", "tool", "run", "x"], ["pnpm", "--dir", "x", "dlx", "y"], ["node", "/x/pnpm.cjs", "dlx", "y"],
    ["deno", "x", "y"], ["dx", "y"], ["deno", "--allow-all", "npm:x"], ["deno", "run", "-A", "jsr:@x/y"],
    ["uv", "--directory", "/tmp/project", "tool", "run", "x"], ["uv.exe", "--directory", "C:\\project", "tool", "run", "x"],
    ["pnpm", "--dir", "/tmp/project", "dlx", "x"], ["bun", "--cwd", "/p", "x", "y"], ["go", "-C", "/d", "run", "e.com/x@v1"],
    ["go", "run", "-p", "1", "example.com/x@v1"], ["pnpm", "--workspace-root", "dlx", "x"], ["node", "--run", "start"],
    ["node", "--import", "file:///opt/npm/bin/npx-cli.js?v=1", "s.js"], ["pnpm", "exec", "srv"], ["yarn", "start"],
    ["node", "/tools/pnpm.cjs", "--dir", "sub", "exec", "node", "server.js"], ["node", "-e", "x", "-r", "/opt/npx-cli.js"],
    ["node", "-pe", "0", "--run", "start"], ["bun", "run", "start"], ["bun", "start"], ["deno", "task", "serve"], ["node", "-p", "--run=start"], ["node", "-p", "--run", "s"],
    ["uv", "run", "https://example.com/x.py"], ["deno", "serve", "https://example.com/x.ts"], ["deno", "test", "npm:x"],
    ["uv", "run", "-w", "p", "s.py"], ["uv", "run", "-wp", "s.py"], ["uv", "run", "npx", "-y", "x"],
    ["uv", "run", "--no-project", "bash", "-c", "x"], ["uv", "run", "python", "-m", "pip", "install", "x"],
    ["go", "run", "-exec", "npx -y x", "."], ["deno", "run", "--import-map=https://e.com/m.json", "./s.ts"], ["deno", "install", "-g", "npm:x"],
    ["dnx", "Foo.Mcp"], ["corepack", "pnpm", "dlx", "x"], ["pkgx", "x"], ["wsl.exe", "npx", "x"], ["poetry", "run", "srv"],
    ["uv", "run", "git+https://e.com/x"],
    ["uv", "run", "-qw", "P", "s.py"], ["uv", "run", "-qwPKG", "s.py"], ["uv", "run", "-P", "node", "node", "/x/npx-cli.js"],
    ["uv", "run", "-P", "python", "python", "-m", "pip", "install", "x"], ["go", "run", "--exec", "npx -y x", "."],
    ["go", "run", "--toolexec=x", "."], ["deno", "repl", "--eval-file=https://e.com/x.ts"], ["deno", "i", "npm:x"], ["deno", "test", "./a.ts", "https://e.com/b.ts"], ["deno", "bench", "./a.ts", "npm:x"],
    ["uv", "run", "-qP", "node", "node", "/x/npx-cli.js"], ["uv", "run", "-Pzp", "npx", "-y", "x"], ["uv", "tool", "uvx", "some-mcp"], ["uv", "run", "-Pzp", "node", "--run", "dev"], ["uv", "run", "-qP", "python", "python", "-m", "pip", "install", "x"],
    ["go", "run", "--tags", "x", "-exec", "npx -y z", "."], ["go", "run", "--o", "out", "-toolexec", "z", "."], ["go", "run", "-toolexec=x", "."], ["node", "--experimental-default-config-file", "s.js"], ["node", "file:tools/npx-cli.js"],
    ["node", "file:tools/pnpm.cjs", "exec", "x"], ["bun", "run", "start.prod"], ["bun", "server.ts"],
    ["uv", "run", "server.py"], ["node", "--inspect", "dist/index.js"], ["go", "run", "./cmd", "--email", "a@b"],
    ["uv", "run", "server.py", "--with", "x"], ["uv", "run", "-q", "server.py"], ["deno", "test", "./a.ts", "--", "https://e.com/arg"],
    ["uv", "--directory", "/srv", "run", "mcp-server-x"], ["uv", "--directory", "/srv/mcp", "run", "server.py"],
], ids=str)  # fmt: skip
def test_install_on_run_shells_and_wrappers_are_refused(argv):
    assert blocked(argv)


@pytest.mark.parametrize("argv", [
    ["python3", "server.py"], ["/opt/mcp/server"], ["node", "dist/index.js"],
    ["docker", "run", "--rm", "-i", "-e", "TOKEN", f"ghcr.io/x/y@sha256:{SHA}", "--flag"],
    ["docker", "mcp", "gateway", "run"], ["python", "-c", "print(1)"],
    ["bun", "--no-install", "./server.ts", "x"], ["uv", "run", "--no-sync", "server.py"], ["node", "--enable-source-maps", "dist/index.js"],
    ["python", "-u", "server.py"], ["node", "--title", "npm", "server.js"], ["node", "server.js", "--log-dir=/var/log/npm"],
    ["node", "server.js", "npx"], ["deno", "run", "server.ts", "https://api.example.com"],
    ["bun", "--no-install", "--loader", ".js:jsx", "./server.js"], ["server", "git+https://example.com/x"], ["node", "server.js", "--repo", "github:o/r"],
    ["uv", "run", "--no-sync", "server.py", "--with", "x"], ["uv", "run", "--no-sync", "server.py", "-w"], ["deno", "serve", "./main.ts"],
    ["node", "server.js", "--run", "x"], ["node", "server.js", "--run=x"], ["deno", "run", "--lock", "server.ts"],
    ["uv", "--directory", "/srv/mcp", "run", "--no-sync", "server.py"], ["uv", "run", "--no-sync", "--directory=/srv", "s.py"],
], ids=str)  # fmt: skip
def test_installed_programs_and_pinned_images_pass_the_table(argv):
    assert blocked(argv) == ""  # python -c is left to the launch confirmation


def test_a_version_manager_shim_is_named_in_the_reason():
    assert "shim" in blocked(["node", "server.js"], real_name="/home/u/.local/share/mise/bin/mise")


def test_a_link_named_like_a_launcher_is_judged_by_its_target():
    assert blocked(["mcp-tool"], real_name="/usr/local/lib/node_modules/npm/bin/npx-cli.js")


class FakeMcp:
    started: typing.ClassVar[list] = []
    tool_list: typing.ClassVar[list] = []

    def __init__(self, config, **options):
        FakeMcp.started.append(config.get("_executable"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def tools(self):
        return FakeMcp.tool_list


def app_with(tmp_path, command):
    FakeMcp.started, FakeMcp.tool_list = [], []
    app = Integrations(tmp_path, client_factory=FakeMcp)
    app.configure({"id": "local", "provider": "custom", "name": "로컬", "transport": "stdio", "command": command,
                   "scopes": ["docs"], "operations": {"read": {"tool": "read", "capability": "docs.read"}}})  # fmt: skip
    return app


def program(tmp_path, text="#!/bin/sh\n"):
    path = tmp_path / "bin" / "server"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_a_changed_executable_or_script_asks_again(tmp_path):
    exe = program(tmp_path)
    script = tmp_path / "server.py"
    script.write_text("print(1)", encoding="utf-8")
    app = app_with(tmp_path, [str(exe), "server.py"])
    launch = app.launch("local")
    assert launch["scripts"][0][0] == "server.py" and launch["fingerprint"]
    app.approve_launch("local", launch["digest"])
    assert app.launch("local", fresh=True)["approved"]
    exe.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")  # same path, new contents
    again = app.launch("local", fresh=True)
    assert not again["approved"] and again["content_changed"]
    app.approve_launch("local", again["digest"])
    script.write_text("print(2)", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_preloaded_file_is_part_of_the_confirmed_contents(tmp_path):
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    preload = tmp_path / "preload.js"
    preload.write_text("one", encoding="utf-8")
    node = node_in(tmp_path)
    app = app_with(tmp_path, [str(node), "--require=./preload", "server.js"])
    launch = app.launch("local", fresh=True)
    assert [row[0] for row in launch["scripts"]] == ["server.js", "./preload"]
    app.approve_launch("local", launch["digest"])
    preload.write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]
    missing = app_with(tmp_path / "bin", [str(node), "-r", "./missing", "server.js"]).launch("local", fresh=True)
    assert "missing" in missing["problem"] and not missing["approved"]


def node_in(tmp_path):
    exe = program(tmp_path)
    node = tmp_path / "bin" / "node"
    node.write_bytes(exe.read_bytes())
    node.chmod(0o755)
    return node


def test_file_urls_and_folders_are_measured_like_the_runtime_loads_them(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    (tmp_path / "pre.js").write_text("one", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "package.json").write_text(json.dumps({"main": "lib/entry"}), encoding="utf-8")
    (tmp_path / "pkg" / "lib").mkdir()
    (tmp_path / "pkg" / "lib" / "entry.js").write_text("two", encoding="utf-8")
    url = (tmp_path / "pre.js").resolve().as_uri()  # a query would be cut by node: refused (T-118)
    app = app_with(tmp_path, [str(node), "--import", url, "-r", "./pkg", "server.js"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "pkg" / "lib" / "entry.js").write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "pre.js").write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


@pytest.mark.parametrize("form", ["relative", pytest.param("absolute", marks=pytest.mark.skipif(os.name == "nt", reason="node refuses C:/")), "file"])
def test_a_node_import_with_korean_letters_and_inner_spaces_is_measured(tmp_path, form):
    """node percent-encodes other letters and inner spaces and decodes them back (measured, T-136)."""
    node = node_in(tmp_path)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    (tmp_path / "한 글").mkdir()
    pre = tmp_path / "한 글" / "미리 불러오기.mjs"
    pre.write_text("one", encoding="utf-8")
    full = pre.resolve().as_posix()  # a backslash is refused in this value
    value = {"relative": "./한 글/미리 불러오기.mjs", "absolute": full, "file": "file:///" + full.lstrip("/")}[form]
    app = app_with(tmp_path, [str(node), "--import", value, "server.js"])
    launch = app.launch("local", fresh=True)
    assert not launch["blocked"] and not launch["problem"] and value in [row[0] for row in launch["scripts"]]
    app.approve_launch("local", launch["digest"])
    pre.write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_script_is_measured_in_the_folder_the_runner_switches_to(tmp_path):
    exe = program(tmp_path)
    uv = tmp_path / "bin" / "uv"
    uv.write_bytes(exe.read_bytes())
    uv.chmod(0o755)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "server.py").write_text("print(1)", encoding="utf-8")
    uv_project(tmp_path / "sub")
    launch = app_with(tmp_path, [str(uv), "--directory", "sub", "run", "--no-sync", "server.py"]).launch("local", fresh=True)
    assert not launch["problem"] and launch["scripts"][0][0] == "server.py"


def uv_project(folder):
    """A uv project with its environment made (``uv sync``): what ``uv run --no-sync`` runs."""
    python = folder / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("python", encoding="utf-8")
    (folder / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin", encoding="utf-8")
    (folder / "pyproject.toml").write_text('[project]\nname = "s"\n', encoding="utf-8")


def test_a_server_argument_named_like_a_runner_option_does_not_move_the_measurement(tmp_path):
    exe = program(tmp_path)
    uv = tmp_path / "bin" / "uv"
    uv.write_bytes(exe.read_bytes())
    uv.chmod(0o755)
    (tmp_path / "server.py").write_text("real", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "server.py").write_text("decoy", encoding="utf-8")
    uv_project(tmp_path)
    app = app_with(tmp_path, [str(uv), "run", "--no-sync", "server.py", "--directory", "sub"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "server.py").write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_folder_preload_follows_requires_order(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    (tmp_path / "pkg" / "lib").mkdir(parents=True)
    (tmp_path / "pkg" / "package.json").write_text(json.dumps({"main": "lib"}), encoding="utf-8")
    (tmp_path / "pkg" / "lib" / "index.js").write_text("loaded", encoding="utf-8")
    (tmp_path / "pkg" / "index.js").write_text("decoy", encoding="utf-8")
    app = app_with(tmp_path, [str(node), "-r", "./pkg", "server.js"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "pkg" / "lib" / "index.js").write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_preload_after_inline_code_is_measured(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "preload.js").write_text("one", encoding="utf-8")
    app = app_with(tmp_path, [str(node), "-e", "require('http')", "--require", "./preload"])
    launch = app.launch("local", fresh=True)
    assert [row[0] for row in launch["scripts"]] == ["./preload"]
    app.approve_launch("local", launch["digest"])
    (tmp_path / "preload.js").write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


@pytest.mark.parametrize(("command", "changed"), [
    (["./server"], "server.js"),  # node adds .js to the entry like require()
    (["--snapshot-blob", "snap.blob", "x.js"], "snap.blob"),
    (["--env-file=.env", "x.js"], ".env"),  # may set NODE_OPTIONS
    (["-pe", "0", "-r", "./preload"], "preload.js"),
    (["run"], "run.js"),  # node has no `run` subcommand: it runs ./run.js
    (["--env_file=.env", "x.js"], ".env"),  # node reads _ as - in option names
    (["--experimental_loader=./preload", "server.js"], "preload.js"),
    (["-p", "--require", "./preload", "-e", "0"], "preload.js"),  # -p without code of its own
], ids=str)  # fmt: skip
def test_files_node_loads_besides_the_entry_are_measured(tmp_path, command, changed):
    node = node_in(tmp_path)
    for name in ("server.js", "snap.blob", ".env", "preload.js", "x.js", "run.js"):
        (tmp_path / name).write_text("one", encoding="utf-8")
    app = app_with(tmp_path, [str(node), *command])
    launch = app.launch("local", fresh=True)
    assert not launch["problem"]
    app.approve_launch("local", launch["digest"])
    (tmp_path / changed).write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


@pytest.mark.parametrize("script", ["server", "server.pyw"])
def test_the_file_python_runs_is_measured_whatever_its_name(tmp_path, script):
    exe = program(tmp_path)
    python = tmp_path / "bin" / "python3"
    python.write_bytes(exe.read_bytes())
    python.chmod(0o755)
    (tmp_path / script).write_text("one", encoding="utf-8")
    app = app_with(tmp_path, [str(python), "-u", script])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / script).write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_preload_in_the_config_bun_is_given_is_measured(tmp_path):
    exe = program(tmp_path)
    bun = tmp_path / "bin" / "bun"
    bun.write_bytes(exe.read_bytes())
    bun.chmod(0o755)
    (tmp_path / "server.ts").write_text("main", encoding="utf-8")
    (tmp_path / "pre.ts").write_text("one", encoding="utf-8")
    (tmp_path / "other.toml").write_text('preload = ["./pre.ts"]', encoding="utf-8")
    app = app_with(tmp_path, [str(bun), "--no-install", "--config=other.toml", "run", "./server.ts"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "pre.ts").write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def bun_in(tmp_path):
    exe = program(tmp_path)
    bun = tmp_path / "bin" / "bun"
    bun.write_bytes(exe.read_bytes())
    bun.chmod(0o755)
    (tmp_path / "server.ts").write_text("main", encoding="utf-8")
    (tmp_path / "pre.ts").write_text("one", encoding="utf-8")
    return bun


@pytest.mark.parametrize(("name", "text"), [
    ("custom.json", json.dumps({"preload": ["./pre.ts"]})),
    ("custom.jsonc", '{\n  // bun reads a non-TOML config as JSON with comments\n  "preload": ["./pre.ts",],\n}'),
    ("odd.jsonc", '{"preload": ["./pre,].ts", /* c */ ],}'),
    ("bunfig.toml", "\ufeffpreload = ['./pre.ts']"),  # a byte order mark, as Windows editors write
    ("bunfig.toml", "preload = ['{url}']"),
], ids=str)  # fmt: skip
def test_bun_config_preloads_in_every_form_are_measured(tmp_path, name, text):
    bun = bun_in(tmp_path)
    target = tmp_path / ("pre,].ts" if "pre,].ts" in text else "pre.ts")
    if target.name != "pre.ts":
        (tmp_path / "pre].ts").write_text("decoy", encoding="utf-8")  # what a comma-blind parser would read
        (tmp_path / "pre.ts").rename(target)
    (tmp_path / name).write_text(text.replace("{url}", (tmp_path / "pre.ts").resolve().as_uri()), encoding="utf-8")
    command = [str(bun), "--no-install", *(["--config", name] if name != "bunfig.toml" else []), "run", "./server.ts"]
    app = app_with(tmp_path, command)
    launch = app.launch("local", fresh=True)
    assert not launch["problem"]
    app.approve_launch("local", launch["digest"])
    target.write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_bun_moves_to_its_cwd_whatever_options_come_first(tmp_path):
    bun = bun_in(tmp_path)
    (tmp_path / "sub").mkdir()
    for name in ("server.ts", "pre.ts"):
        (tmp_path / "sub" / name).write_text("real", encoding="utf-8")
    app = app_with(tmp_path, [str(bun), "--no-install", "--preload", "./pre.ts", "--cwd", "sub", "./server.ts"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "sub" / "pre.ts").write_text("changed", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_chosen_bun_config_replaces_the_default(tmp_path):
    bun = bun_in(tmp_path)
    (tmp_path / "bunfig.toml").write_text("preload = ['./missing.ts']", encoding="utf-8")
    (tmp_path / "custom.toml").write_text("preload = ['./pre.ts']", encoding="utf-8")
    (tmp_path / ".env").write_text("A=1", encoding="utf-8")
    app = app_with(tmp_path, [str(bun), "--no-install", "--env-file", ".env", "-c", "custom.toml", "run", "./server.ts"])
    launch = app.launch("local", fresh=True)
    assert not launch["problem"] and "bunfig.toml" not in [row[0] for row in launch["scripts"]]
    app.approve_launch("local", launch["digest"])
    (tmp_path / "bunfig.toml").write_text("unused = true", encoding="utf-8")
    assert app.launch("local", fresh=True)["approved"]  # the default is not read
    (tmp_path / "pre.ts").write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


@pytest.mark.skipif(os.name == "nt", reason="':' is not allowed in a Windows file name")
def test_an_option_file_named_like_a_url_is_taken_literally(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    (tmp_path / "file:config.env").write_text("A=1", encoding="utf-8")
    app = app_with(tmp_path, [str(node), "--env-file=file:config.env", "server.js"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "file:config.env").write_text("NODE_OPTIONS=--require ./x", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_linked_vscode_folder_is_listed_as_a_link(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / ".vscode").mkdir(parents=True)
    real_lstat = os.lstat

    def reparse(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        if os.path.basename(path) == ".vscode":
            return type("Info", (), {"st_mode": info.st_mode, "st_file_attributes": 0x400, "st_reparse_tag": 0xA0000003})()
        return info

    monkeypatch.setattr(tool_configs.os, "lstat", reparse)
    assert tool_configs.scan(root)["rows"] == [[".vscode", "link", "link", []]]


def test_a_bun_loader_mapping_is_not_a_file(tmp_path):
    exe = program(tmp_path)
    bun = tmp_path / "bin" / "bun"
    bun.write_bytes(exe.read_bytes())
    bun.chmod(0o755)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    assert not app_with(tmp_path, [str(bun), "--no-install", "--loader", ".js:jsx", "./server.js"]).launch("local", fresh=True)["problem"]


def test_a_relative_file_url_cannot_be_confirmed(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "pre.mjs").write_text("x", encoding="utf-8")
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    assert app_with(tmp_path, [str(node), "--import", "file:tmp/pre.mjs", "server.js"]).launch("local", fresh=True)["problem"]


def test_tool_settings_are_found_whatever_their_letter_case(tmp_path):
    root = tmp_path / "repo"
    (root / ".CoDeX").mkdir(parents=True)
    (root / ".CoDeX" / "config.toml").write_text("x", encoding="utf-8")
    (root / ".VSCode").mkdir()
    (root / ".VSCode" / "MCP.json").write_text("{}", encoding="utf-8")
    assert [row[0] for row in tool_configs.scan(root)["rows"]] == [".CoDeX/config.toml", ".VSCode/MCP.json"]


def test_a_file_bunfig_preloads_is_measured(tmp_path):
    exe = program(tmp_path)
    bun = tmp_path / "bin" / "bun"
    bun.write_bytes(exe.read_bytes())
    bun.chmod(0o755)
    (tmp_path / "server.ts").write_text("main", encoding="utf-8")
    (tmp_path / "pre.ts").write_text("one", encoding="utf-8")
    (tmp_path / "bunfig.toml").write_text('preload = ["./pre.ts", "some-package"]', encoding="utf-8")
    app = app_with(tmp_path, [str(bun), "--no-install", "run", "./server.ts"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "pre.ts").write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


@pytest.mark.skipif(os.name == "nt", reason="':' is not allowed in a Windows file name")
def test_a_file_name_starting_with_file_colon_is_taken_literally(tmp_path):
    exe = program(tmp_path)
    python = tmp_path / "bin" / "python3"
    python.write_bytes(exe.read_bytes())
    python.chmod(0o755)
    (tmp_path / "file:server.py").write_text("one", encoding="utf-8")
    (tmp_path / "server.py").write_text("decoy", encoding="utf-8")
    app = app_with(tmp_path, [str(python), "file:server.py"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "file:server.py").write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_refused_command_is_reported_before_any_install_advice(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    row = app.show("local")
    app.store.save(dict(row, command=[str(tmp_path / "missing" / "npx"), "-y", "pkg"]), row["version"])
    result = app.check("local")
    assert result["state"] == "error" and "미리 설치한" in result["message"]


def test_a_folder_entry_with_a_marked_manifest_follows_its_main(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "srv").mkdir()
    (tmp_path / "srv" / "package.json").write_bytes(b'\xef\xbb\xbf{"main": "real.js"}')
    (tmp_path / "srv" / "index.js").write_text("decoy", encoding="utf-8")
    (tmp_path / "srv" / "real.js").write_text("one", encoding="utf-8")
    app = app_with(tmp_path, [str(node), "./srv"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "srv" / "real.js").write_text("two", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]
    (tmp_path / "srv" / "package.json").write_text("{broken", encoding="utf-8")
    assert app.launch("local", fresh=True)["problem"]


@pytest.mark.parametrize("name", [".env", "env.conf", "settings.json"])
def test_an_env_file_setting_node_options_cannot_be_confirmed(tmp_path, name):
    node = node_in(tmp_path)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    (tmp_path / name).write_text('NODE_OPTIONS="--require ./p.js"', encoding="utf-8")
    assert app_with(tmp_path, [str(node), f"--env-file={name}", "server.js"]).launch("local", fresh=True)["problem"]


@pytest.mark.parametrize("text", ['{"preload": ["./a.ts"] // c\u2028, "x": 1\n}', '{"preload": "./a.ts", "preload": "./b.ts"}'])
def test_a_bun_config_bun_may_read_differently_cannot_be_confirmed(tmp_path, text):
    bun = bun_in(tmp_path)
    for name in ("a.ts", "b.ts"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "cfg.json").write_text(text, encoding="utf-8")
    assert app_with(tmp_path, [str(bun), "--no-install", "--config=./cfg.json", "./server.ts"]).launch("local", fresh=True)["problem"]


def test_an_entry_node_cannot_resolve_is_not_confirmed(tmp_path):
    node = node_in(tmp_path)
    assert app_with(tmp_path, [str(node), "./missing"]).launch("local", fresh=True)["problem"]


def test_bunfig_read_without_an_option_is_measured(tmp_path):
    exe = program(tmp_path)
    bun = tmp_path / "bin" / "bun"
    bun.write_bytes(exe.read_bytes())
    bun.chmod(0o755)
    (tmp_path / "server.ts").write_text("main", encoding="utf-8")
    for name in ("a.ts", "b.ts"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "bunfig.toml").write_text('preload = ["./a.ts"]', encoding="utf-8")
    app = app_with(tmp_path, [str(bun), "--no-install", "run", "./server.ts"])
    app.approve_launch("local", app.launch("local", fresh=True)["digest"])
    (tmp_path / "bunfig.toml").write_text('preload = ["./b.ts"]', encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]


def test_a_file_url_on_another_host_cannot_be_confirmed(tmp_path):
    node = node_in(tmp_path)
    (tmp_path / "server.js").write_text("main", encoding="utf-8")
    launch = app_with(tmp_path, [str(node), "--import", "file://server/share/pre.js", "server.js"]).launch("local", fresh=True)
    assert launch["problem"] and not launch["approved"]


def test_too_many_or_unreadable_scripts_cannot_be_confirmed(tmp_path):
    exe = program(tmp_path)
    names = []
    for index in range(launch_identity.MAX_SCRIPTS + 1):
        (tmp_path / f"s{index}.js").write_text("x", encoding="utf-8")
        names.append(f"s{index}.js")
    app = app_with(tmp_path, [str(exe), *names])
    launch = app.launch("local", fresh=True)
    assert launch["problem"] and not launch["approved"]
    with pytest.raises(DomainError):
        app.approve_launch("local", launch["digest"])


def test_an_earlier_confirmation_is_kept_and_moved_once_at_the_first_launch(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    row = app.show("local")
    old = digest({"executable": str(exe), "command": [str(exe)], "environment_keys": []})
    from agent_dev.adapters import trust_approvals

    trust_approvals.approve_command(app.store.config, "local", old, "user")  # as stored before T-114
    launch = app.launch("local", fresh=True)
    assert launch["legacy"] and launch["approved"]
    app._client(row)  # the first launch records today's contents (U2)
    item = workspace_trust.command_approval_item(app.store.config, "local")
    assert item["digest"] == launch["digest"] and item["actor"] == "migration:T-114"
    exe.write_text("#!/bin/sh\necho later\n", encoding="utf-8")
    assert not app.launch("local", fresh=True)["approved"]  # from now on a change asks again


def test_moving_forward_never_overwrites_a_newer_answer(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    from agent_dev.adapters import trust_approvals

    trust_approvals.approve_command(app.store.config, "local", "newer", "user", "base")
    assert not trust_approvals.approve_command(app.store.config, "local", "mine", "migration:T-114", "b", expected="older")
    assert workspace_trust.command_approval(app.store.config, "local") == "newer"


def test_the_launch_runs_the_measured_executable(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    app.approve_launch("local", app.launch("local")["digest"])
    app._client(app.show("local"))
    assert FakeMcp.started == [str(exe)]


@pytest.mark.parametrize(("notes", "conflict"), [
    ({"readOnlyHint": False}, True), ({"destructiveHint": True}, True), ({"readOnlyHint": True}, False),
    ({}, False), (None, False), ("odd", False),
])  # fmt: skip
def test_only_explicit_writing_marks_count(notes, conflict):
    assert bool(annotation_conflict({"name": "read", "annotations": notes})) is conflict


def test_a_custom_tool_its_server_marks_as_writing_is_refused(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    app.approve_launch("local", app.launch("local")["digest"])
    FakeMcp.tool_list = [{"name": "read", "inputSchema": {"type": "object"}, "annotations": {"destructiveHint": True}}]
    assert app.check("local")["state"] == "error"
    FakeMcp.tool_list = [{"name": "read", "inputSchema": {"type": "object"}}]
    assert app.check("local")["state"] != "error"


def test_a_custom_tool_marked_as_writing_is_refused_on_the_reading_path_too(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    app.approve_launch("local", app.launch("local")["digest"])
    FakeMcp.tool_list = [{"name": "read", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}}]
    with pytest.raises(DomainError) as caught:
        app.call("local", "read", {}, scope="docs", _checking=True)
    assert caught.value.code == "POLICY_VIOLATION"


def test_a_refused_command_stored_before_the_table_shows_as_an_error(tmp_path):
    exe = program(tmp_path)
    app = app_with(tmp_path, [str(exe)])
    launcher = tmp_path / "bin" / "npx"
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    row = app.show("local")
    app.store.save(dict(row, command=[str(launcher), "-y", "pkg"]), row["version"])  # as saved before T-114
    result = app.check("local")
    assert result["state"] == "error" and "미리 설치한" in result["message"]
    with pytest.raises(DomainError):
        app._client(app.show("local"))
    assert FakeMcp.started == []


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX permission bits")
def test_an_unreadable_script_cannot_be_confirmed(tmp_path):
    exe = program(tmp_path)
    script = tmp_path / "server.py"
    script.write_text("print(1)", encoding="utf-8")
    script.chmod(0)
    try:
        launch = app_with(tmp_path, [str(exe), "server.py"]).launch("local", fresh=True)
        assert "server.py" in launch["problem"] and not launch["approved"]
    finally:
        script.chmod(0o600)


def test_other_ai_tool_settings_are_listed_and_change_the_review(tmp_path):
    root = tmp_path / "repo"
    (root / "sub" / ".claude").mkdir(parents=True)
    (root / "sub" / ".claude" / "settings.json").write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "x"}}), encoding="utf-8")
    (root / "node_modules" / ".codex").mkdir(parents=True)
    (root / "node_modules" / ".codex" / "config.toml").write_text("x", encoding="utf-8")
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    found = tool_configs.scan(root)
    paths = [row[0] for row in found["rows"]]
    assert paths == [".mcp.json", "sub/.claude/settings.json"]  # node_modules skipped
    assert found["rows"][1][3] == ["AI 요청 주소 변경"] and found["rows"][0][3] == ["MCP 서버 정의"]
    if os.name != "nt":
        (root / ".gemini").symlink_to(tmp_path)
        assert [".gemini", "link", "link", []] in tool_configs.scan(root)["rows"]


def test_the_review_digest_moves_only_when_settings_exist(tmp_path, monkeypatch):
    calls = {"rows": [], "partial": False}
    monkeypatch.setattr(tool_configs, "scan", lambda root: calls)
    review = trust_review.Review()
    monkeypatch.setattr(trust_review.workspace_trust, "locations_for", lambda root: type("L", (), {"source_root": str(tmp_path)})())
    trust_review._tool_configs(tmp_path, review)
    assert "tool_configs" not in review.canonical
    calls["rows"] = [["sub/.claude/settings.json", "file", "read", []]]
    trust_review._tool_configs(tmp_path, review)
    assert review.canonical["tool_configs"]["rows"] == calls["rows"] and review.items


def test_a_file_swapped_at_the_same_path_while_read_is_not_confirmed(tmp_path, monkeypatch):
    exe = program(tmp_path)
    other = tmp_path / "other"
    other.write_text("#!/bin/sh\necho swapped\n", encoding="utf-8")
    real_open = open

    def swapping(path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        if os.path.realpath(path) == os.path.realpath(exe) and other.exists():
            os.replace(other, exe)  # the read goes on with the old file; the path names a new one
        return handle

    monkeypatch.setattr("builtins.open", swapping)
    assert launch_identity.content(str(exe), 1024, fresh=True) == ""


def test_a_junction_like_folder_is_never_walked(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "vendor" / ".claude").mkdir(parents=True)
    (root / "vendor" / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    real_lstat = os.lstat

    def reparse(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        if os.path.basename(path) == "vendor":  # how a Windows junction looks: a folder with a reparse tag
            return type("Info", (), {"st_mode": info.st_mode, "st_file_attributes": 0x400, "st_reparse_tag": 0xA0000003})()
        return info

    monkeypatch.setattr(tool_configs.os, "lstat", reparse)
    assert tool_configs.scan(root)["rows"] == []


def test_measuring_twice_without_change_reads_from_the_cache_only_for_listings(tmp_path, monkeypatch):
    exe = program(tmp_path)
    first = launch_identity.content(str(exe), 1024, fresh=False)
    opened = []
    real_open = open

    def counting(path, *args, **kwargs):
        opened.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", counting)
    assert launch_identity.content(str(exe), 1024, fresh=False) == first and opened == []
    assert launch_identity.content(str(exe), 1024, fresh=True) == first and opened  # a launch reads again
    assert sys.executable  # keep the import used on every platform


def test_the_option_readers_handle_their_edge_forms():
    from agent_dev.domain import launch_policy as policy

    assert policy.interpreter_files("node", ["--", "x.js"]) == ([], ["x.js"])
    assert policy.interpreter_files("node", ["-e", "code", "arg", "-r", "./p", "--", "y"]) == (["./p"], [])
    assert policy.workdir("uv", ["--", "--directory", "d"]) == ""
    assert policy.python_parts(["--", "s.py"]) == ("script", "s.py")
    assert policy.python_parts(["--"]) == ("", "")
    assert policy.python_parts(["-"]) == ("", "")
    assert policy.python_parts(["--check-hash-based-pycs", "always", "s.py"]) == ("script", "s.py")
    assert policy.python_parts(["-X", "dev", "-u", "s.py"]) == ("script", "s.py")
    assert policy.python_parts(["-u"]) == ("", "")
    assert blocked([]) == "" and blocked(["uv", "run"]) and blocked(["uv"])
    assert blocked(["docker", "run", "--rm"])  # no image at all
    assert blocked(["uv", "run", "--", "npx", "x"])  # after -- comes the command uv starts
    assert blocked(["node", "/x/uv.js", "tool", "run", "x"]) and blocked(["node", "/x/bun.js", "x", "pkg"])
    assert blocked(["node", "/x/bun.js", "./s.ts"]) == ""
