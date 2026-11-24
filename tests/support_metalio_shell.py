"""Metalio 的 shell 資料（firmware/ew_system/metalio/metalio_shell.c）：編成 build/libmetalio_shell.so，用 tests/support_shell.py 的 ctypes 對照讀。"""
import ctypes

from tests.support import build
from tests.support_shell import Shell


def metalio_shell():
    """EW_METALIO_SHELL。"""
    return Shell.in_dll(ctypes.CDLL(str(build("build/libmetalio_shell.so"))), "EW_METALIO_SHELL")
