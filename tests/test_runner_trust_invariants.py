"""Claude and Codex never take settings or `.env` values from the repository side (T-58 §3.6)."""

import re
from pathlib import Path

from agent_dev.adapters import diagnostics
from agent_dev.core.cli_home import cli_homes

ROOT = Path(__file__).resolve().parents[1]


def sources():
    for path in (ROOT / "agent_dev").rglob("*.py"):
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def test_only_the_cli_adapter_builds_claude_and_codex_runners_without_env_files():
    users = {path for path, text in sources() if re.search(r"\b(ClaudeCliRunner|CodexCliRunner)\b", text)}
    assert users == {"agent_dev/adapters/cli_runner.py", "agent_dev/runners/claude_cli.py", "agent_dev/runners/codex_cli.py"}
    adapter = (ROOT / "agent_dev/adapters/cli_runner.py").read_text(encoding="utf-8")
    assert "load_env_files=False" in adapter


def test_devroster_never_writes_a_codex_project_trust_entry():
    for path, text in sources():
        if path == "agent_dev/adapters/diagnostics.py":
            continue  # reads it for the warning below
        assert "trust_level" not in text and "[projects" not in text, path


def test_diagnosis_warns_about_trusted_codex_projects(tmp_path):
    home = cli_homes()["CODEX_HOME"]
    home.mkdir(parents=True, exist_ok=True)
    assert diagnostics.codex_trusted_projects() == 0
    (home / "config.toml").write_text('[projects."/somewhere"]\ntrust_level = "trusted"\n', encoding="utf-8")
    assert diagnostics.codex_trusted_projects() == 1
    rows = diagnostics.diagnose(tmp_path)["checks"]
    assert any(row["check"] == "codex_project_trust" and row["status"] == "warn" for row in rows)
    (home / "config.toml").write_text("not = [toml", encoding="utf-8")
    assert diagnostics.codex_trusted_projects() == 0
