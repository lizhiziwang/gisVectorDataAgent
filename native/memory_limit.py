"""Windows 桌面进程驻留内存上限。"""
from __future__ import annotations

import os
import sys

# 留出页对齐和瞬时计数误差的余量，红线按十进制 MB 计算。
RESIDENT_LIMIT_BYTES = 448_000_000


def apply_desktop_memory_limit() -> bool:
    """在启动时应用当前进程的上限，并读回确认。"""
    # 地图投影、几何与绘制不依赖多线程 BLAS；空闲线程池会预留大量提交内存。
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    if sys.platform != "win32":
        return False

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    process_handle = kernel.GetCurrentProcess
    process_handle.restype = wintypes.HANDLE
    handle = process_handle()
    sizes = kernel.GetProcessWorkingSetSizeEx
    sizes.argtypes = (wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
                      ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(wintypes.DWORD))
    sizes.restype = wintypes.BOOL
    limit = kernel.SetProcessWorkingSetSizeEx
    limit.argtypes = (wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD)
    limit.restype = wintypes.BOOL

    minimum, maximum, flags = ctypes.c_size_t(), ctypes.c_size_t(), wintypes.DWORD()
    if not sizes(handle, ctypes.byref(minimum), ctypes.byref(maximum), ctypes.byref(flags)):
        return False
    hard_max = 0x00000004
    soft_min = 0x00000002
    if flags.value & hard_max and maximum.value <= RESIDENT_LIMIT_BYTES:
        return True
    if not limit(handle, min(minimum.value, RESIDENT_LIMIT_BYTES // 4),
                 RESIDENT_LIMIT_BYTES, soft_min | hard_max):
        return False
    return bool(sizes(handle, ctypes.byref(minimum), ctypes.byref(maximum), ctypes.byref(flags))
                and flags.value & hard_max and maximum.value <= RESIDENT_LIMIT_BYTES)
