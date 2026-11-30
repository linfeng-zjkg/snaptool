"""全局热键 Alt+A（Windows RegisterHotKey + Qt 原生事件过滤）。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter

DEBUG_LOG = Path(__file__).with_name("hotkey.log")


def _debug(message: str) -> None:
    try:
        with DEBUG_LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now():%H:%M:%S}] {message}\n")
    except Exception:
        pass

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_NOREPEAT = 0x4000
VK_A = 0x41
HOTKEY_ID = 0xA1A


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, hwnd: int, callback):
        super().__init__()
        self.hwnd = hwnd
        self.callback = callback
        self.registered = False

    def nativeEvent(self, eventType, message):
        if eventType != b"windows_generic_MSG":
            return False, 0
        try:
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
        except Exception:
            try:
                msg = ctypes.cast(message, ctypes.POINTER(wintypes.MSG)).contents
            except Exception as exc:
                _debug(f"cast failed: {exc}")
                return False, 0
        if msg.message == WM_HOTKEY:
            _debug(f"WM_HOTKEY wParam={msg.wParam} id={HOTKEY_ID}")
            if msg.wParam == HOTKEY_ID:
                self.callback()
                return True, 0
        return False, 0

    def register(self) -> bool:
        ok = bool(
            ctypes.windll.user32.RegisterHotKey(
                wintypes.HWND(self.hwnd),
                HOTKEY_ID,
                MOD_ALT | MOD_NOREPEAT,
                VK_A,
            )
        )
        self.registered = ok
        _debug(f"register hwnd={self.hwnd} ok={ok}")
        return ok

    def unregister(self) -> None:
        if self.registered:
            ctypes.windll.user32.UnregisterHotKey(wintypes.HWND(self.hwnd), HOTKEY_ID)
            self.registered = False
