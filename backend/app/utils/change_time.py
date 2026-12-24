"""When a file last changed in any way, which a restored modification time hides."""

import sys
import time
from pathlib import Path
from typing import Any


def change_time_ns(path: Path) -> int:
    """The time of the last change to *path*, or 0 where none can be read.

    Tools such as ``exiftool -P`` rewrite a photo and put its old modification time
    back. The file system still records the change itself. ``st_ctime`` is that record
    everywhere except on Windows, where it is the creation time.
    """
    if sys.platform != "win32":
        return path.stat().st_ctime_ns
    return _windows_change_time(path)


def is_settled(changed_ns: int) -> bool:
    """Whether another change since then would show in the change time.

    Clocks of file systems tick up to every two seconds, so two changes in quick
    succession can carry the same time.
    """
    return 0 < changed_ns < time.time_ns() - 2_000_000_000


def _windows_change_time(path: Path) -> int:
    import ctypes
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 - the form ctypes requires
            ("creation", ctypes.c_longlong),
            ("access", ctypes.c_longlong),
            ("write", ctypes.c_longlong),
            ("change", ctypes.c_longlong),
            ("attributes", wintypes.DWORD),
        ]

    read_attributes = 0x0080
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    backup_semantics = 0x02000000  # needed to open a folder, without effect on a file

    namespace: Any = ctypes
    kernel32 = namespace.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetFileInformationByHandleEx.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.CreateFileW(
        str(path), read_attributes, share_all, None, open_existing, backup_semantics, None
    )
    if handle == ctypes.c_void_p(-1).value:
        return 0
    try:
        info = FileBasicInfo()
        known = kernel32.GetFileInformationByHandleEx(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info)
        )
        # Windows counts steps of 100 ns since 1601; everything else here counts since 1970.
        return int(info.change) * 100 - 11_644_473_600 * 10**9 if known and info.change else 0
    finally:
        kernel32.CloseHandle(handle)
