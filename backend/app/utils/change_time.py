"""When a file last changed in any way, which a restored modification time hides."""

import sys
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
        str(path), read_attributes, share_all, None, open_existing, 0, None
    )
    if handle == ctypes.c_void_p(-1).value:
        return 0
    try:
        info = FileBasicInfo()
        known = kernel32.GetFileInformationByHandleEx(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info)
        )
        return int(info.change) if known else 0
    finally:
        kernel32.CloseHandle(handle)
