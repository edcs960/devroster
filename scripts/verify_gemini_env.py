"""Manual check of how an installed Gemini CLI loads `.env` files (T-58).

Not part of CI. Install a pinned CLI in a temporary folder first, for example
``npm install --ignore-scripts --prefix <folder> @google/gemini-cli@0.71.1``, then run
``python scripts/verify_gemini_env.py <folder>/node_modules/@google/gemini-cli/bundle``.
Add ``--write-golden`` to refresh ``tests/fixtures/dotenv_golden.json`` from the bundled dotenv.

No model call, no network, no real home: the CLI's own ``loadEnvironment`` runs in a child Node
process whose HOME and GEMINI_CLI_HOME are temporary folders, on files holding harmless display
names only. Record the printed report in the PR.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "dotenv_golden.json"

# dotenv inputs: separators, three quotes, multi-line values, escapes, comments, duplicates,
# BOM, CRLF, odd names. Display names only.
DOTENV = [
    "A=1\nB = two\n",
    "export C=3\n  export   C2=4",
    "D: four\nE:five\nF :six",
    "G='x # y'\nH=\"a\\nb\\rc\"\nI=`tick`",
    "J=\"line1\nline2\"\nK='one\ntwo'\nL=`x\ny`",
    "M=val # comment\n# N=hidden\nO=val#tail\nP= spaced  value   ",
    "Q=1\nQ=2",
    "﻿R=bom\nS=after",
    "T=1\r\nU=2\r\n",
    "V=\"a\\\"b\"\nW='it\\'s'",
    "X=\nY\nZ= # only comment",
    "DOT.NAME-1=ok\n9START=num",
    "SQ='a\\nb'\nBT=`a\\nb`",
    "OPEN=\"unterminated\nNEXT=1",
    "gemini_api_key=lower\nMixed_Case=m",
    "QUOTED=\"a\" trailing\nSINGLE='b' # c",
    "\tTAB=tabbed\n   SPACES=lead",
    "EQ=a=b=c\nURLISH=http://x/y?z=1#frag",
    "EMPTYQ=\"\"\nEMPTYS=''",
    "MULTI=\"first\n# not a comment\nlast\"\nAFTER=yes",
]


def _tree(base: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = base / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _scenarios(base: Path) -> tuple[dict, dict]:
    """(scenario inputs, expected loaded names) — expectations are what T-58 relies on."""
    work = "src/.agent-dev/worktrees/t1"
    specs = {
        # first file found walking up wins (.gemini/.env before .env in each folder)
        "walk_first_found": ({f"{work}/.gemini/.env": "PROBE_WS=1", "src/.env": "PROBE_SRC=1",
                              "app/.gemini/.env": "PROBE_APP=1"}, {}, {}, [], {"PROBE_WS": "1"}),
        "walk_source_root": ({"src/.env": "PROBE_SRC=1", "app/.gemini/.env": "PROBE_APP=1"}, {}, {}, [],
                             {"PROBE_SRC": "1"}),
        # home fallback follows GEMINI_CLI_HOME, not HOME
        "home_is_gemini_cli_home": ({"app/.gemini/.env": "PROBE_APP=1", "user/.gemini/.env": "PROBE_USER=1"},
                                    {}, {}, [], {"PROBE_APP": "1"}),
        "home_dot_env_fallback": ({"app/.env": "PROBE_APP_DOT=1", "user/.env": "PROBE_USER_DOT=1"}, {}, {}, [],
                                  {"PROBE_APP_DOT": "1"}),
        # a name already in the environment, even empty, is never overwritten
        "empty_value_counts": ({"src/.env": "PROBE_SRC=x"}, {"PROBE_SRC": ""}, {}, [], {"PROBE_SRC": ""}),
        # Cloud Shell assigns GOOGLE_CLOUD_PROJECT from the chosen file regardless
        "cloud_shell_workspace": ({"src/.env": "GOOGLE_CLOUD_PROJECT=probe-ws"},
                                  {"CLOUD_SHELL": "true", "GOOGLE_CLOUD_PROJECT": ""}, {}, [],
                                  {"GOOGLE_CLOUD_PROJECT": "probe-ws"}),
        "cloud_shell_home_dot_env": ({"app/.env": "GOOGLE_CLOUD_PROJECT=probe-home"},
                                     {"CLOUD_SHELL": "true"}, {}, [], {"GOOGLE_CLOUD_PROJECT": "probe-home"}),
        "cloud_shell_no_file": ({}, {"CLOUD_SHELL": "true"}, {}, [], {"GOOGLE_CLOUD_PROJECT": "cloudshell-gca"}),
        # ignoreLocalEnv / --ignore-env skip plain .env outside home, never .gemini/.env
        "ignore_local_setting": ({f"{work}/.gemini/.env": "PROBE_WS=1", "src/.env": "PROBE_SRC=1"}, {},
                                 {"advanced": {"ignoreLocalEnv": True}}, [], {"PROBE_WS": "1"}),
        "ignore_local_falls_to_home": ({"src/.env": "PROBE_SRC=1", "app/.env": "PROBE_APP_DOT=1"}, {},
                                       {"advanced": {"ignoreLocalEnv": True}}, [], {"PROBE_APP_DOT": "1"}),
        "ignore_env_flag": ({f"{work}/.gemini/.env": "PROBE_WS=1", "src/.env": "PROBE_SRC=1"}, {}, {},
                            ["--ignore-env"], {"PROBE_WS": "1"}),
        # DEBUG is excluded from project .env files only
        "excluded_from_project_file": ({"src/.env": "DEBUG=1\nPROBE_SRC=1"}, {}, {}, [], {"PROBE_SRC": "1"}),
    }
    cases, expected = {}, {}
    for name, (files, env, settings, argv, expect) in specs.items():
        folder = base / name
        _tree(folder, files)
        (folder / work).mkdir(parents=True, exist_ok=True)
        (folder / "app").mkdir(exist_ok=True)
        (folder / "user").mkdir(exist_ok=True)
        cases[name] = {
            "workspace": str(folder / work),
            "env": {"HOME": str(folder / "user"), "GEMINI_CLI_HOME": str(folder / "app"), **env},
            "watch": sorted(env),
            "settings": settings,
            "argv": argv,
        }
        expected[name] = expect
    return cases, expected


def main(bundle: str, write_golden: bool) -> int:
    with tempfile.TemporaryDirectory(prefix="dr-gemini-env-") as folder:
        base = Path(folder).resolve()
        scenarios, expected = _scenarios(base / "cases")
        cases_file = base / "cases.json"
        cases_file.write_text(
            json.dumps({"dotenv": DOTENV, "scenarios": scenarios, "scratch": str(base)}), encoding="utf-8"
        )
        run = subprocess.run(
            ["node", str(ROOT / "scripts" / "verify_gemini_env.mjs"), bundle, str(cases_file)],
            capture_output=True, text=True, encoding="utf-8", timeout=600, check=False,
        )
        if run.returncode:
            print(run.stderr[-2000:], file=sys.stderr)
            return 1
        report = json.loads(run.stdout)
    failures = []
    for name, expect in expected.items():
        got = report["scenarios"][name]
        loaded = {key: value for key, value in got.items() if key not in ("HOME", "GEMINI_CLI_HOME", "CLOUD_SHELL")}
        if loaded != expect:
            failures.append(f"{name}: loaded {loaded}, expected {expect}")
    print(json.dumps({"cli_version": report["cli_version"], "dotenv_version": report["dotenv_version"],
                      "scenarios": report["scenarios"], "failures": failures}, ensure_ascii=False, indent=2))
    if write_golden:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps({
            "source": f"@google/gemini-cli {report['cli_version']} bundled dotenv {report['dotenv_version']} parse",
            "cases": report["golden"],
        }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 1 if failures else 0


if __name__ == "__main__":
    arguments = [a for a in sys.argv[1:] if a != "--write-golden"]
    if len(arguments) != 1:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(arguments[0], "--write-golden" in sys.argv))
