"""Measure whether a review workload grows linearly, in an untraced child process (T-106).

Run as ``python -I tests/linear_child.py <repo root> <workload> <n>``. The child runs the workload on
``n`` items ``K`` times and on ``K * n`` items once, compares the CPU times, and prints one JSON line.

Why a child: coverage traces the test process line by line (Python 3.11 settrace), which inflates
the linear work around a quadratic C-level regression until the ratio hides it. Children are not
traced: the parent starts it with ``-I`` and a minimal environment, so no coverage setting reaches
it (and pytest-cov 7 does not measure subprocesses anyway); the child reports it if that changes.

Two limits stop a quadratic regression early: a watchdog thread (for regressions in Python code or
in short C calls such as list ``in``, between which the thread gets its turn) and, on POSIX,
RLIMIT_CPU (for one long C call such as a regex search; the kernel ends the child). The parent's
wall-clock timeout is the last resort on Windows.
"""

import json
import os
import sys
import threading
import time

K = 8
ROUNDS = 5  # extra rounds run only while the ratio is 2 or more (e.g. on a slow core)
CPU_LIMIT = 30  # seconds of CPU for the whole child (POSIX)


def limit_cpu():
    try:
        import resource
    except ImportError:  # Windows
        return
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT, CPU_LIMIT + 5))
    except (ValueError, OSError):
        pass  # an existing lower hard limit still ends a runaway child


def traced():
    if sys.gettrace() is not None:
        return True
    monitoring = getattr(sys, "monitoring", None)
    return monitoring is not None and monitoring.get_tool(monitoring.COVERAGE_ID) is not None


def workloads():
    from agent_dev.adapters import development_review as review
    from agent_dev.domain.content import redact
    from agent_dev.domain.weakening_signals import FileChange, signals

    def change(path, removed=(), added=(), status="M"):
        numbered = [list(enumerate(lines, 1)) for lines in (removed, added)]
        return FileChange("app", path, status, None, numbered[0], numbered[1], False)

    def warnings(result):
        return [item["kind"] for item in result["items"] if item["level"] == "warning"]

    class Context:  # what _mask_lines reads from a ReviewContext
        def __init__(self, secrets=()):
            self.root, self.secrets = None, tuple(secrets)
            self.bindings, self.pins = {}, {}

        def public(self, text):
            return redact(text, self.secrets)

    def moved_assertions(n):
        lines = ["    assert ok"] * n
        return warnings(signals([change("tests/test_a.py", removed=lines),
                                 change("tests/test_b.py", added=lines, status="A")])) == []  # fmt: skip

    def moved_names(n):
        names = ["def test_x():"] * n
        return warnings(signals([change("tests/test_c.py", removed=names),
                                 change("tests/test_d.py", added=names)])) == []  # fmt: skip

    def multi_line_secret(n):
        lines = [(i + 1, "alpha123" if i % 2 == 0 else "beta4567") for i in range(n)]
        masked = review._mask_lines(Context(secrets=["alpha123\nbeta4567"]), lines)
        return {text for _, text in masked} == {"****"}

    def key_headers(n):
        lines = [(i + 1, "-----BEGIN " + "A" * 30 + " x") for i in range(n)]
        return len(review._mask_lines(Context(), lines)) == n

    return {"moved_assertions": moved_assertions, "moved_names": moved_names,
            "multi_line_secret": multi_line_secret, "key_headers": key_headers}  # fmt: skip


class Watchdog(threading.Thread):
    """Ends the child once the armed measurement used more CPU than allowed."""

    def __init__(self):
        super().__init__(daemon=True)
        self.armed = None  # (start CPU time, allowed CPU seconds, what)

    def run(self):
        while True:
            armed = self.armed
            if armed is not None and time.process_time() - armed[0] > armed[1]:
                print(json.dumps({"over": armed[2], "allowed": round(armed[1], 3)}), flush=True)
                os._exit(3)
            time.sleep(0.05)


def measure(work, n, watchdog, allowed, what, times=1):
    watchdog.armed = (time.process_time(), allowed, what)
    started = time.process_time()
    results = [work(n) for _ in range(times)]  # every run, even after a wrong result
    used = time.process_time() - started
    ok = all(results)
    watchdog.armed = None
    if not ok:
        print(json.dumps({"wrong_result": what}), flush=True)
        os._exit(4)
    return used


def main():
    root, name, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
    limit_cpu()
    sys.path.insert(0, root)
    work = workloads()[name]
    watchdog = Watchdog()
    watchdog.start()
    small, big = [], []
    for _ in range(ROUNDS):
        # All K small runs in one span: Windows process_time() ticks every 15.6 ms, so K separate
        # spans would add K rounding errors. The watchdog limit is for the whole span too.
        small.append(measure(work, n, watchdog, 10, "small", times=K))
        # 6x, not 2x: one round a little over 2 under load must reach the next round; load does not
        # make CPU time 6x. List regressions (ratio 3.4-5.6) finish and fail on the ratio.
        big.append(measure(work, K * n, watchdog, 6 * min(small) + 0.5, "big"))
        if min(big) / min(small) < 2:
            break
    # Unrounded: 1.9996 passed the loop's check above and must pass the parent's `< 2` too.
    print(json.dumps({"ratio": min(big) / min(small), "small": [round(t, 3) for t in small],
                      "big": [round(t, 3) for t in big], "traced": traced()}), flush=True)  # fmt: skip


if __name__ == "__main__":
    main()
