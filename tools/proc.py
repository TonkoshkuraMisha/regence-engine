"""Child processes that cannot outlive the match runner.

A match runs for hours. If the runner is killed (Ctrl+C in another console, a task manager, a memory
watchdog), fastchess and its engines must not keep playing unsupervised:

- Windows: the runner puts itself into a job object with KILL_ON_JOB_CLOSE before starting any child.
  Children inherit the job, so when the runner dies and its job handle closes, the whole tree is killed.
- Linux: each direct child gets PR_SET_PDEATHSIG = SIGKILL; engines started by fastchess then see EOF on
  stdin and exit.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any

_job_handle: int | None = None  # kept open for the lifetime of the process


def _enter_kill_on_close_job() -> None:
    global _job_handle
    if sys.platform == "win32" and _job_handle is None:
        _job_handle = _win32_kill_on_close_job()


if sys.platform == "win32":

    def _win32_kill_on_close_job() -> int:
        """Creates a KILL_ON_JOB_CLOSE job and puts the current process into it; returns the job handle."""
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _names = ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")
            _fields_ = [(name, ctypes.c_ulonglong) for name in _names]

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job_object_limit_kill_on_job_close = 0x2000
        job_object_extended_limit_information = 9

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close
        if not kernel32.SetInformationJobObject(
            job, job_object_extended_limit_information, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        return int(job)


def _linux_parent_death_signal() -> Callable[[], None] | None:
    return _pdeathsig_setter() if sys.platform == "linux" else None


def _pdeathsig_setter() -> Callable[[], None]:
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    pr_set_pdeathsig = 1
    sigkill = 9  # signal.SIGKILL on Linux; spelled out because the name does not exist on Windows

    def set_pdeathsig() -> None:
        libc.prctl(pr_set_pdeathsig, sigkill)

    return set_pdeathsig


def spawn_tied(cmd: Sequence[str], **kwargs: Any) -> subprocess.Popen[str]:
    """`subprocess.Popen(cmd, text=True, **kwargs)` whose process dies together with this one."""
    _enter_kill_on_close_job()
    preexec = _linux_parent_death_signal()
    if preexec is not None:
        kwargs["preexec_fn"] = preexec
    return subprocess.Popen(list(cmd), text=True, **kwargs)
