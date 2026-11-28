"""Manual check of the Gemini admin policy against an installed Gemini CLI core package (T-30).

Not part of CI. Install a pinned core package in a temporary folder first, for example
``npm install --ignore-scripts --prefix <folder> @google/gemini-cli-core@0.71.1``, then run
``python scripts/verify_gemini_policy.py <folder>/node_modules/@google/gemini-cli-core``.
No model call and no API key: Gemini's own TOML loader, policy engine (RE2) and file discovery
service read the files DevRoster writes for a run. Record the printed report in the PR.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_dev.runners import gemini_policy as G


def main(core: str) -> int:
    with tempfile.TemporaryDirectory(prefix="dr-gemini-check-") as folder:
        base = Path(folder)
        work = base / "secrets" / "한글 proj"  # parent "secrets" and a non-ASCII name must not block
        shared = base / "shared"
        for folder, files in {work: {
            "src/main.py": "print(1)\n", ".env": "X=1\n", "secrets/config.json": "{}\n", "a/id_rsa": "k\n",
            "src/secret_santa.py": "x\n", "deploy/tls.key": "k\n", "docs/readme.md": "x\n",
        }, shared: {"secrets/config.json": "{}\n", "lib/util.py": "x\n"}}.items():
            for name, text in files.items():
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        run = base / "run"
        run.mkdir()
        tools = G.READ_TOOLS + G.EDIT_TOOLS
        roots = G.work_roots(work, [shared])
        policy = run / "policy.toml"
        policy.write_text(G.policy_text(tools, roots), encoding="utf-8")
        # The longest root DevRoster accepts must still load every rule (Gemini skips a rule over
        # its compiled size limit, which would drop a deny rule).
        longest = run / "longest.toml"
        long_root = "/" + "a" * (G.MAX_ROOT_LENGTH - 1)
        longest.write_text(G.policy_text(tools, [long_root]), encoding="utf-8")
        # Windows: every separator becomes an alternative, so the worst case is many short folders
        # as long as DevRoster still accepts (it refuses past MAX_PATTERN_LENGTH).
        nt_root = "C:"
        while True:
            try:
                G.policy_rules(tools, [nt_root + "\\a"], nt=True)
            except G.RootTooLong:
                break
            nt_root += "\\a"
        windows = run / "windows-longest.toml"
        windows.write_text(G.policy_text(tools, [nt_root], nt=True), encoding="utf-8")
        ignore = run / "sensitive.ignore"
        ignore.write_text(G.ignore_text(), encoding="utf-8")
        root, other = G.work_roots(work)[-1], G.work_roots(shared)[-1]
        from agent_dev.core.cli_home import GEMINI_CONTEXT_PREFIX

        context_name = GEMINI_CONTEXT_PREFIX + "0123456789abcdef0123.md"
        edit = lambda path: {"file_path": path, "content": "x"}
        decisions = [
            ("write_file", edit(f"{root}/src/main.py"), "allow"),
            ("write_file", edit(f"{G.work_roots(work)[0]}/src/main.py"), "allow"),
            ("replace", {"file_path": f"{root}/src/secret_santa.py", "old_string": "x", "new_string": "y"}, "allow"),
            ("write_file", edit("config.json"), "deny"),  # a relative name the CLI would correct
            ("write_file", edit("@secrets/config.json"), "deny"),
            ("write_file", edit(f"file://{root}/secrets/config.json"), "deny"),
            ("write_file", edit(f"{root}/secrets/config.json"), "deny"),
            ("write_file", edit(f"{root}/.env"), "deny"),
            ("write_file", edit(f"{root}/src/./main.py"), "deny"),
            ("write_file", edit(f"{root}/src/../secrets/config.json"), "deny"),
            ("write_file", edit(f"{root}//secrets/config.json"), "deny"),
            ("write_file", edit(f"{root}/%73ecrets/config.json"), "deny"),
            ("write_file", edit(f"{root}/src/ma\u0000in.py"), "deny"),
            ("write_file", edit(f'{root}/a"b/../secrets/x.py'), "deny"),
            ("write_file", edit(str(base / "outside.py")), "deny"),
            ("read_file", {"file_path": f"{root}/src/main.py"}, "allow"),
            ("read_file", {"file_path": f"{other}/lib/util.py"}, "allow"),
            ("read_file", {"file_path": "src/main.py"}, "deny"),
            ("read_file", {"file_path": f"{root}/.env"}, "deny"),
            ("read_file", {"file_path": f"{root}/a/ID_RSA"}, "deny"),
            ("read_file", {"file_path": f"{other}/secrets/config.json"}, "deny"),
            ("read_file", {"file_path": f"{root}/src/../secrets/config.json"}, "deny"),
            ("grep_search", {"pattern": "X"}, "deny"),
            ("read_many_files", {"include": ["**/.env"]}, "deny"),
            ("glob", {"pattern": "**/*"}, "allow"),
            ("glob", {"pattern": "**/*", "respect_git_ignore": False}, "deny"),
            ("list_directory", {"dir_path": root}, "allow"),
            ("list_directory", {"dir_path": root, "file_filtering_options": {"respect_git_ignore": False}}, "deny"),
            ("list_directory", {"dir_path": root, "file_filtering_options": {"respect_gemini_ignore": False}}, "deny"),
            # the app's instruction file name is visible to the model: never written or read here
            ("write_file", edit(f"{root}/sub/{context_name}"), "deny"),
            ("read_file", {"file_path": f"{root}/{context_name}"}, "deny"),
            ("run_shell_command", {"command": "ls"}, "deny"),
        ]
        relative = G.relative_ignore_path(ignore, work)
        count = lambda rules: sum(len(r["toolName"]) if isinstance(r["toolName"], list) else 1 for r in rules)
        cases = {
            "policy": str(policy),
            "rule_count": count(G.policy_rules(tools, roots)),  # the loader keeps one rule per tool name
            "extra_policies": {str(longest): count(G.policy_rules(tools, [long_root])),
                               str(windows): count(G.policy_rules(tools, [nt_root], nt=True))},
            "windows_root": nt_root,
            "longest_root": long_root,
            "longest_policy": str(longest),
            "windows_policy": str(windows),
            "workspace": str(work),
            "ignore_relative": relative,
            "decisions": [{"tool": t, "args": a, "expect": e} for t, a, e in decisions],
            "ignore_cases": {"src/main.py": False, ".env": True, "secrets/config.json": True, "a/id_rsa": True,
                             "deploy/tls.key": True, "src/secret_santa.py": False, "docs/readme.md": False},
            # what the tools turn an absolute path into: canonical forms stay as they are
            "path_forms": {f"{root}/src/main.py": f"{root}/src/main.py",
                           f"{root}/%73rc/main.py": f"{root}/src/main.py",
                           f"{root}/src/../src/main.py": f"{root}/src/main.py",
                           f"{root}/src/ma\u0000in.py": f"{root}/src/main.py",  # NUL removed silently
                           f"file://{root}/src/main.py": f"{root}/src/main.py"},
        }
        cases_file = run / "cases.json"
        cases_file.write_text(json.dumps(cases), encoding="utf-8")
        node = shutil.which("node")
        if node is None:
            print("node를 찾을 수 없습니다.", file=sys.stderr)
            return 2
        code = subprocess.run(
            [node, str(ROOT / "scripts" / "verify_gemini_policy.mjs"), core, str(cases_file)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        ).returncode
        report = run / "cases.report.json"
        print(report.read_text(encoding="utf-8") if report.is_file() else "검증 보고서를 만들지 못했습니다.")
        return code


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
