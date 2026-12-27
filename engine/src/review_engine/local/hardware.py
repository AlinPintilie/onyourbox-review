"""This computer's memory and chip, and the model recommended for it."""

from __future__ import annotations

import ctypes
import platform
import subprocess
import sys

from .catalog import CHAT, ModelFile


def total_ram_gb() -> float:
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout
            return int(out.strip()) / 2**30
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", encoding="ascii") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) / 2**20
        if sys.platform == "win32":
            class MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            st = MemStatus()
            st.dwLength = ctypes.sizeof(MemStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))  # type: ignore[attr-defined]
            return st.ullTotalPhys / 2**30
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0.0


def chip() -> str:
    if sys.platform == "darwin":
        try:
            return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                  timeout=5).stdout.strip() or platform.machine()
        except (OSError, subprocess.SubprocessError):
            pass
    return platform.processor() or platform.machine()


def info() -> dict:
    ram = total_ram_gb()
    return {"ram_gb": round(ram), "chip": chip(), "os": sys.platform,
            "apple_silicon": sys.platform == "darwin" and platform.machine() == "arm64"}


def recommended(ram_gb: float | None = None) -> ModelFile | None:
    """The largest offered model meant for this much memory; None below 8 GB (the checks then run without AI)."""
    ram = total_ram_gb() if ram_gb is None else ram_gb
    # "16 GB" machines report a little less than 16 GiB of usable memory: round to the marketed size
    ram = round(ram)
    fits = [m for m in CHAT if ram >= m.min_ram_gb]
    return max(fits, key=lambda m: m.min_ram_gb) if fits else None
