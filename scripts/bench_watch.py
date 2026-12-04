"""Measure the change watch on a large synthetic repository (T-43). Not part of the test suite.

Builds a Git repository with ``--files`` tracked files (1–8 KiB, about 100 per folder) and an
ignored ``node_modules`` with ``--ignored`` small files, then times the watch steps DevRoster runs
around a role and before review/publishing:

- ``capture``: every tracked and untracked file read and hashed (before and after each role)
- ``ignored_snapshot``: the Git-ignored part (T-31 fingerprints; recent files hashed)
- ``capture_with_ignored``: both, as a role's "before" capture
- ``evidence_digest``: verification evidence (review approval, gates, publishing)
- ``worktree_tree``: the per-attempt baseline (``git hash-object`` of every file)

Each step runs twice (first/repeat) on files older than RACY_SECONDS, then again after 1% of
the files changed, then with every file recent (the worst case: recent files are hashed). With
``--over-limit`` an extra ignored folder pushes the walk over its item limit and the time to the
refusal is measured. Every value is wall and CPU seconds; ``max_rss_mb`` is the process peak at
the end (POSIX). No product code is changed and nothing is cached: DevRoster has no stat cache in
these paths on purpose (T-43 D8, security and run-control decisions use them).

Usage:
    python scripts/bench_watch.py [--files 100000] [--ignored 100000] [--over-limit] [--out result.json]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if os.name != "nt":
    import resource

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_dev.adapters import ignored_common, ignored_watch, role_execution, worktrees

PER_FOLDER = 100


def git_env(home: Path) -> dict:
    return {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"}  # fmt: skip


@contextlib.contextmanager
def isolated_git(home: Path):
    """The measured steps run git with this process's environment: for the whole run, no Git
    variable from outside (GIT_DIR, GIT_OBJECT_DIRECTORY, ...) and no user or system Git config,
    so ``hash-object -w`` and ``write-tree`` only ever reach the synthetic repository."""
    saved = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        del os.environ[name]
    os.environ.update({key: value for key, value in git_env(home).items() if key != "PATH"})
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def git(repo: Path, env: dict, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=bench", "-c", "user.email=bench@localhost", *args], cwd=repo, env=env,
                   check=True, capture_output=True, text=True, encoding="utf-8")  # fmt: skip


def write_files(base: Path, count: int, sizes: tuple[int, int], rng: random.Random, prefix: str) -> int:
    total = 0
    for index in range(count):
        folder = base / f"{prefix}{index // PER_FOLDER:05d}"
        if index % PER_FOLDER == 0:
            folder.mkdir(parents=True, exist_ok=True)
        size = rng.randint(*sizes)
        (folder / f"f{index:06d}.txt").write_bytes(rng.randbytes(size))
        total += size
    return total


def build(root: Path, files: int, ignored: int, seed: int) -> dict:
    rng = random.Random(seed)
    repo = root / "repo"
    repo.mkdir()
    env = git_env(root)
    git(repo, env, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("node_modules/\nbig_cache/\n", encoding="utf-8")
    started = time.perf_counter()
    tracked_bytes = write_files(repo / "src", files, (1024, 8192), rng, "d")
    ignored_bytes = write_files(repo / "node_modules", ignored, (64, 256), rng, "p")
    git(repo, env, "add", "-A")
    git(repo, env, "commit", "-q", "-m", "bench")
    return {"repo": repo, "build_seconds": round(time.perf_counter() - started, 2),
            "tracked_bytes": tracked_bytes, "ignored_bytes": ignored_bytes}  # fmt: skip


def timed(step) -> dict:
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        step()
        outcome = "ok"
    except ignored_common.IgnoredWalkTooLarge:
        outcome = "refused (item or byte limit)"
    return {"wall_s": round(time.perf_counter() - wall, 3), "cpu_s": round(time.process_time() - cpu, 3), "outcome": outcome}


def steps(bindings: dict, binding: dict) -> dict:
    return {
        "capture": lambda: role_execution.capture(bindings),
        "ignored_snapshot": lambda: ignored_watch.snapshot(bindings),
        "capture_with_ignored": lambda: role_execution.capture(bindings, ignored=True),
        "evidence_digest": lambda: worktrees.evidence_digest(bindings),
        "worktree_tree": lambda: role_execution.worktree_tree(binding),
    }


def round_of(bindings: dict, binding: dict, names=None) -> dict:
    return {name: timed(step) for name, step in steps(bindings, binding).items() if names is None or name in names}


def touch(paths: list[Path], when: float) -> None:
    for path in paths:
        os.utime(path, (when, when))


def max_rss_mb() -> float | None:
    if os.name == "nt":
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def run(root: Path, files: int, ignored: int, over_limit: bool, wait: bool, seed: int = 43) -> dict:
    built = build(root, files, ignored, seed=seed)
    repo = built.pop("repo")
    binding = {"worktree": str(repo), "path": str(repo)}
    bindings = {"source": binding}
    if wait:
        time.sleep(ignored_common.RACY_SECONDS + 0.5)  # every file older than the racy window
    result = {
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "files": files, "ignored": ignored, **built,
        "racy_seconds": ignored_common.RACY_SECONDS, "item_limit": ignored_common.LIMIT,
        "old_first": round_of(bindings, binding),
        "old_repeat": round_of(bindings, binding),
    }  # fmt: skip
    tracked = sorted((repo / "src").rglob("*.txt"))
    changed = tracked[:: max(1, len(tracked) // max(1, files // 100))]
    for path in changed:
        path.write_bytes(path.read_bytes()[::-1])
    if wait:
        time.sleep(ignored_common.RACY_SECONDS + 0.5)
    result["one_percent_changed"] = {"changed_files": len(changed), **round_of(bindings, binding)}
    # Every file stays "recent" for each step however long the steps take: a modification time an
    # hour ahead is inside the racy window of any clock reading taken during the run.
    touch(tracked + sorted((repo / "node_modules").rglob("*.txt")), time.time() + 3600)
    result["all_recent"] = round_of(bindings, binding, names=("ignored_snapshot", "capture_with_ignored"))
    if over_limit:
        write_files(repo / "big_cache", ignored_common.LIMIT + 1, (16, 16), random.Random(seed + 1), "c")
        result["over_item_limit"] = round_of(bindings, binding, names=("ignored_snapshot",))
    result["max_rss_mb"] = max_rss_mb()
    return result


def remove(folder: Path) -> bool:
    """Delete the synthetic repository; Git's read-only object files (Windows) are made writable first."""

    def writable_again(function, path, *_):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        function(path)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(folder, onexc=writable_again)
        else:
            shutil.rmtree(folder, onerror=writable_again)
    except OSError:
        pass
    return not folder.exists()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="변경 감시 벤치마크(T-43): 합성 저장소에서 감시 단계별 시간을 잽니다.")
    parser.add_argument("--files", type=int, default=100_000, help="추적 파일 수(기본 100000)")
    parser.add_argument("--ignored", type=int, default=100_000, help="무시 폴더(node_modules) 파일 수(기본 100000)")
    parser.add_argument("--over-limit", action="store_true", help="감시 항목 상한을 넘겨 거부까지의 시간도 잽니다")
    parser.add_argument("--no-wait", action="store_true", help="오래된 파일 조건을 위한 대기를 건너뜁니다(시험용)")
    parser.add_argument("--out", type=Path, help="결과 JSON을 이 파일에도 씁니다")
    parser.add_argument("--work", type=Path, help="합성 저장소를 만들 폴더(기본: 임시 폴더, 끝나면 지움)")
    args = parser.parse_args(argv)
    if shutil.which("git") is None:
        print("git을 찾을 수 없습니다.", file=sys.stderr)
        return 2
    work = args.work or Path(tempfile.mkdtemp(prefix="devroster-bench-"))
    try:
        work.mkdir(parents=True, exist_ok=True)
        with isolated_git(work.resolve()):
            result = run(work.resolve(), args.files, args.ignored, args.over_limit, wait=not args.no_wait)
    finally:
        if args.work is None and not remove(work):
            print(f"임시 저장소를 다 지우지 못했습니다: {work}", file=sys.stderr)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
