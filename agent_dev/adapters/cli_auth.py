"""Whether a local AI CLI is logged in, asked without generating anything.

Call it as ``cli_auth.auth_probe(...)`` so tests can replace it in one place.
"""

import json
import subprocess

from agent_dev.adapters.windows_launch import windows_command


def auth_probe(provider, command):
    if provider == "gemini_cli":
        # No non-generating login-status command; do not infer auth from --version.
        # Local files only (gemini_login); the environment a run gets, with the shared key.
        from agent_dev.adapters.ai_providers import gemini_auth_ready
        from agent_dev.adapters.gemini_login import probe_environment

        return gemini_auth_ready(probe_environment())
    args = (
        [command, "login", "status"]
        if provider == "codex_cli"
        else [command, "auth", "status", "--json"]
    )
    from agent_dev.core.cli_home import isolated_environment

    try:
        result = subprocess.run(
            windows_command(args),
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
            env=isolated_environment(),
        )
        if provider == "claude_cli":
            return result.returncode == 0 and json.loads(result.stdout).get("loggedIn") is True
        return result.returncode == 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
