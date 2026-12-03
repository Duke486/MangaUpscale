"""Canonical Windows platform helpers: GPU mutex, sleep prevention, remote path detection, and source signatures."""

from __future__ import annotations

import ctypes
import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def single_gpu_mutex(name: str = "Local\\MangaUpscaleSingleGPU"):
    if os.name != "nt":
        yield
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.ReleaseMutex.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    lock = kernel.CreateMutexW(None, False, name)
    if not lock:
        raise OSError("gpu_mutex_create_failed")
    acquired = False
    try:
        if kernel.WaitForSingleObject(lock, 0) not in (0, 128):
            raise RuntimeError("another_janai_task_is_running")
        acquired = True
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(lock)
        kernel.CloseHandle(lock)


@contextmanager
def keep_awake():
    active = False
    if os.name == "nt":
        active = bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000001))
    try:
        yield
    finally:
        if active:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


def is_remote_path(path: str | Path) -> bool:
    """Detect UNC network shares or network/removable virtual drives where local snapshot helps."""
    text = str(path)
    if text.startswith("\\\\") or text.startswith("//"):
        return True
    if os.name == "nt":
        drive = os.path.splitdrive(os.path.abspath(text))[0]
        if drive:
            try:
                dtype = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")
                # DRIVE_REMOTE = 4
                if dtype == 4:
                    return True
            except Exception:
                pass
    return False


def source_signature(path: Path) -> dict[str, int]:
    p = Path(path)
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.is_file() and not f.is_symlink())
        stats = [f.stat() for f in files]
        return {
            "size": sum(s.st_size for s in stats),
            "mtime_ns": max((s.st_mtime_ns for s in stats), default=0),
        }
    s = p.stat()
    return {"size": s.st_size, "mtime_ns": s.st_mtime_ns}
