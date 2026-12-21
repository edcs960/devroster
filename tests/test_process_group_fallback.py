"""The libc waitid fallback (macOS before Python 3.13) with a stand-in libc call, on every OS.

tests/test_bounded_process_waitid.py runs the real fallback on macOS only. Here the decoding,
the retry on EINTR and the error mapping run everywhere, so the Linux CI measures them too (the
coverage floor of process_group.py is set from macOS runs, T-101).
"""

import ctypes
import errno
import os
import struct
from types import SimpleNamespace

import pytest

from agent_dev.adapters import process_group


class FakeWaitid:
    """libc waitid: each call takes the next outcome — a PID written into siginfo, or an errno."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def __call__(self, p_type, pid, info, options):
        self.calls.append((p_type, pid, options))
        kind, value = self.outcomes.pop(0)
        if kind == "errno":
            ctypes.set_errno(value)
            return -1
        struct.pack_into("=i", info, 12, value)  # siginfo_t.si_pid
        return 0


@pytest.fixture
def libc(monkeypatch):
    monkeypatch.delattr(os, "waitid", raising=False)

    def use(*outcomes):
        fake = FakeWaitid(*outcomes)
        monkeypatch.setattr(process_group, "_LIBC_WAITID", fake)
        return fake

    return use


def test_the_exited_pid_is_read_from_siginfo(libc):
    fake = libc(("pid", 4321))
    assert process_group._exited_pid(4321) == 4321
    assert fake.calls == [(process_group._DARWIN_P_PID, 4321, process_group._DARWIN_WAIT_OPTIONS)]


def test_a_running_child_reads_as_zero(libc):
    libc(("pid", 0))
    assert process_group._exited_pid(99) == 0


def test_an_interrupted_call_is_retried(libc):
    fake = libc(("errno", errno.EINTR), ("errno", errno.EINTR), ("pid", 7))
    assert process_group._exited_pid(7) == 7 and len(fake.calls) == 3


def test_a_reaped_child_is_child_process_error(libc):
    libc(("errno", errno.ECHILD))
    with pytest.raises(ChildProcessError):
        process_group._exited_pid(7)


def test_another_error_is_raised_as_is(libc):
    libc(("errno", errno.EINVAL))
    with pytest.raises(OSError) as raised:
        process_group._exited_pid(7)
    assert raised.value.errno == errno.EINVAL and not isinstance(raised.value, ChildProcessError)


def test_pin_check_uses_the_fallback_options(libc):
    libc()
    assert process_group.pin_check() == process_group._DARWIN_WAIT_OPTIONS


def test_no_waitid_at_all_cannot_pin(monkeypatch):
    monkeypatch.delattr(os, "waitid", raising=False)
    monkeypatch.setattr(process_group, "_LIBC_WAITID", None)
    with pytest.raises(process_group.GroupPinUnavailable):
        process_group.pin_check()


def test_the_libc_function_is_looked_up_on_macos_without_os_waitid(monkeypatch):
    function = SimpleNamespace()
    monkeypatch.delattr(os, "waitid", raising=False)
    monkeypatch.setattr(process_group.sys, "platform", "darwin")
    monkeypatch.setattr(process_group.ctypes, "CDLL", lambda name, use_errno: SimpleNamespace(waitid=function))
    assert process_group._libc_waitid() is function
    assert function.restype is ctypes.c_int and len(function.argtypes) == 4


def test_no_libc_lookup_elsewhere_or_with_os_waitid(monkeypatch):
    monkeypatch.setattr(process_group.ctypes, "CDLL", lambda *a, **k: pytest.fail("looked up libc"))
    monkeypatch.setattr(process_group.sys, "platform", "linux")
    monkeypatch.delattr(os, "waitid", raising=False)
    assert process_group._libc_waitid() is None
    monkeypatch.setattr(process_group.sys, "platform", "darwin")
    monkeypatch.setattr(os, "waitid", lambda *a: None, raising=False)
    assert process_group._libc_waitid() is None


def test_a_libc_without_waitid_gives_no_fallback(monkeypatch):
    monkeypatch.delattr(os, "waitid", raising=False)
    monkeypatch.setattr(process_group.sys, "platform", "darwin")
    monkeypatch.setattr(process_group.ctypes, "CDLL", lambda name, use_errno: SimpleNamespace())
    assert process_group._libc_waitid() is None


def owned(returncode=None, pid=7):
    import threading

    return SimpleNamespace(_waitpid_lock=threading.Lock(), returncode=returncode, pid=pid)


@pytest.fixture(params=["here", "win32"])
def platform(request, monkeypatch):
    """Reaped children stay a no-op on Windows too: the Windows refusal comes after those checks."""
    if request.param == "win32":
        monkeypatch.setattr(process_group.sys, "platform", "win32")


def test_an_already_reaped_child_has_exited_and_is_never_signalled(monkeypatch, platform):
    monkeypatch.setattr(process_group, "_exited_pid", lambda pid: pytest.fail("looked at a reaped PID"))
    monkeypatch.setattr(process_group.os, "killpg", lambda *a: pytest.fail("signalled a reaped PID"), raising=False)
    assert process_group.exited_unreaped(owned(returncode=0)) is True
    process_group.signal_owned_group(owned(returncode=0), 15)


def test_a_child_reaped_elsewhere_counts_as_exited_and_is_not_signalled(libc, monkeypatch, platform):
    libc(("errno", errno.ECHILD), ("errno", errno.ECHILD))
    monkeypatch.setattr(process_group.os, "killpg", lambda *a: pytest.fail("signalled a reaped PID"), raising=False)
    assert process_group.exited_unreaped(owned()) is True
    process_group.signal_owned_group(owned(), 15)


def test_a_live_child_is_never_group_signalled_on_windows(monkeypatch):
    monkeypatch.setattr(process_group, "_exited_pid", lambda pid: 0)
    monkeypatch.setattr(process_group.os, "killpg", lambda *a: pytest.fail("killpg on Windows"), raising=False)
    monkeypatch.setattr(process_group.sys, "platform", "win32")
    with pytest.raises(process_group.GroupPinUnavailable):
        process_group.signal_owned_group(owned(), 15)


def test_windows_cannot_pin_without_the_libc_fallback(monkeypatch):
    monkeypatch.setattr(process_group.sys, "platform", "win32")
    monkeypatch.setattr(process_group, "_LIBC_WAITID", None)
    with pytest.raises(process_group.GroupPinUnavailable):
        process_group.pin_check()


@pytest.mark.skipif(os.name == "nt", reason="POSIX re-parenting")
def test_the_parent_is_gone_once_we_were_re_parented():
    assert process_group.parent_gone(os.getppid()) is False
    assert process_group.parent_gone(os.getppid() + 1_000_000) is True
