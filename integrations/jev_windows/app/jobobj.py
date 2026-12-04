# -*- coding: utf-8 -*-
"""把采集子进程绑进 Job Object，父进程怎么死都不会留孤儿。

真实场景：用户在任务管理器里「结束任务」、或者悬浮窗崩了。没有这层保护时，
用 multiprocessing spawn 出来的采集子进程会继续活着，还在后台截屏、还在写日志，
用户以为程序已经关了 —— 这种后台残留是最伤信任的一类问题。

Windows 的 Job Object 在最后一个句柄关闭时自动结束组内所有进程，由内核保证，
比「父进程退出前记得 terminate」可靠得多（后者在崩溃时根本没有机会执行）。

这里全程 best-effort：任何一步失败都只是没有这层保护，绝不影响采集本身。
"""
from __future__ import annotations

import sys

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


def _enabled() -> bool:
    return sys.platform == "win32"


def create():
    """建一个「句柄关掉就杀掉组内所有进程」的 Job，返回句柄；不支持就返回 None。

    句柄必须一直活着（挂在模块级），GC 掉就等于提前把所有子进程杀掉。
    """
    if not _enabled():
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in
                    ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _Basic),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _Extended()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = kernel32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                          ctypes.byref(info), ctypes.sizeof(info))
    if not ok:
        kernel32.CloseHandle(job)
        return None
    return job


def assign(job, pid: int) -> bool:
    """把进程号为 pid 的进程放进 Job；失败返回 False（不影响主流程）。"""
    if not _enabled() or not job or not pid:
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
    if not handle:
        return False
    try:
        return bool(kernel32.AssignProcessToJobObject(job, handle))
    finally:
        kernel32.CloseHandle(handle)


def close(job) -> None:
    """显式关掉 Job（会连带杀掉组内进程）。只在确定要一起收掉子进程时调。"""
    if not _enabled() or not job:
        return
    import ctypes

    try:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)
    except OSError:
        pass
