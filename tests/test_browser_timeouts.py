"""Every node browser test leaves room for the wait for a browser slot (T-106 §2-4).

A browser test waits for one of the shared browser slots inside its node process
(browser_session_preload.cjs, up to DEVROSTER_TEST_BROWSER_SLOT_WAIT seconds). A process timeout
written as a plain number can cut it off while it still waits, and the failure then says
"timed out" instead of the preload's own message. So in a test file that reads the installed
browser, a node process is run with ``timeout=browser_timeout(<its own seconds>)``, and a node
process driven line by line goes through ``conftest.NodeSession`` (one deadline from its start,
no blocking read of a live process).
"""

import ast
from pathlib import Path

TESTS = Path(__file__).parent
# Their own slot settings: test_browser_slots.py sets a 1 s slot wait. (test_web_session.py leaves
# only the test session out; the preload and its slot wait still run, so it is checked like the rest.)
OWN_SLOT_SETTINGS = {"test_browser_slots.py"}
RUNS = {"run", "check_output", "check_call", "call"}
STARTS = RUNS | {"Popen"}


def _browser_test_files():
    for path in sorted(TESTS.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if "AGENT_DEV_TEST_BROWSER_EXECUTABLE" in source and path.name not in OWN_SLOT_SETTINGS:
            yield path, ast.parse(source)


def _name(call):
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _subprocess_calls(tree):
    """(call, function name) for every subprocess start, also through ``import subprocess as sp``
    and ``from subprocess import Popen as spawn``."""
    modules, functions = {"subprocess"}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "subprocess" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            functions |= {a.asname or a.name: a.name for a in node.names if a.name in STARTS}
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in modules and func.attr in STARTS:
            yield call, func.attr
        elif isinstance(func, ast.Name) and func.id in functions:
            yield call, functions[func.id]


def _program(call):
    """'node', another program name, or None when the argv is not written out where it is used
    (a variable, a call): the audit cannot tell what runs, so it asks for a written-out list."""
    argv = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "args"), None)
    if not isinstance(argv, (ast.List, ast.Tuple)) or not argv.elts:
        return None
    first = argv.elts[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        name = Path(first.value).name.lower()
        return "node" if name in {"node", "node.exe"} else name
    if ast.unparse(first) == "sys.executable":
        return "python"
    return None


def _check(tree, file):
    """(node runs checked, problems) for one test file."""
    checked, wrong = 0, []
    for call, function in _subprocess_calls(tree):
        where = f"{file}:{call.lineno}"
        program = _program(call)
        if program is None:
            wrong.append(f"{where}: 실행할 명령을 목록으로 바로 적으세요 — 감사가 node인지 확인할 수 없습니다")
            continue
        if program != "node":
            continue
        if function == "Popen":
            wrong.append(f"{where}: node를 Popen으로 직접 띄움 — conftest.NodeSession을 쓰세요")
            continue
        checked += 1
        timeout = next((k.value for k in call.keywords if k.arg == "timeout"), None)
        if not (isinstance(timeout, ast.Call) and _name(timeout) == "browser_timeout"):
            wrong.append(f"{where}: timeout={ast.unparse(timeout) if timeout else '없음'} — browser_timeout(<초>)를 쓰세요")
    return checked, wrong


def test_node_processes_in_browser_tests_leave_room_for_the_slot_wait():
    checked, wrong = 0, []
    for path, tree in _browser_test_files():
        count, problems = _check(tree, path.name)
        checked += count
        wrong += problems
    assert not wrong, "\n".join(wrong)
    # The scan must keep finding the browser tests: an empty pass would check nothing.
    assert checked >= 30, checked


def test_the_audit_sees_every_way_of_starting_node():
    """Keyword or tuple argv, module and function aliases, and argv it cannot read all count."""
    tree = ast.parse(
        "import subprocess as sp\n"
        "from subprocess import Popen as spawn, run\n"
        "sp.run(args=('node', 'a.cjs'), timeout=1)\n"
        "run(['node', 'b.cjs'], timeout=browser_timeout(60))\n"
        "spawn(['node', 'c.cjs'])\n"
        "sp.check_output(argv)\n"
        "sp.run(['git', 'status'])\n"
    )
    checked, wrong = _check(tree, "x.py")
    assert checked == 2, checked
    assert [w.split(" ")[0] for w in wrong] == ["x.py:3:", "x.py:5:", "x.py:6:"], wrong


def test_the_line_by_line_browser_session_is_still_checked():
    sessions = [
        f"{path.name}:{call.lineno}"
        for path, tree in _browser_test_files()
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and _name(call) == "NodeSession"
    ]
    assert sessions, "NodeSession을 쓰는 시험이 없어졌습니다 — 대화형 node 시험이 기한 없이 기다리지 않는지 다시 보세요"


def test_a_session_fails_when_its_output_never_closes(tmp_path, monkeypatch):
    """The script ended but a child it left holds the output open: finish() fails within the
    deadline instead of returning a success with output that may be cut short."""
    import sys
    import time

    import pytest
    from conftest import NodeSession
    from process_helpers import cleanup_record, identity_source, recorded_pid, wait_gone

    monkeypatch.setenv("DEVROSTER_TEST_BROWSER_SLOT_WAIT", "0")
    record = tmp_path / "holder.json"
    holder = f"{identity_source(record)}\nimport time; time.sleep(30)"
    # "ready" only once the holder recorded itself, so the cleanup below always finds it.
    script = (f"import pathlib, subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {holder!r}])\n"
              f"while not pathlib.Path({str(record)!r}).exists(): time.sleep(0.02)\nprint('ready', flush=True)")  # fmt: skip
    session = NodeSession([sys.executable, "-c", script], seconds=60)
    try:
        session.expect("ready")  # a slow start uses the long limit; the short one is for the end
        started = time.monotonic()
        session.deadline = started + 3
        with pytest.raises(pytest.fail.Exception, match="출력이 기한 안에 닫히지 않음"):
            session.finish()
        assert time.monotonic() - started < 10
    finally:
        session.close()
        if record.exists():
            cleanup_record(record)
            assert wait_gone([recorded_pid(record)])
