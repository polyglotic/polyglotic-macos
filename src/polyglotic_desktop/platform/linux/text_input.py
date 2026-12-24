"""Read the X11 window that has keyboard focus."""

import ctypes as c
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache

_NO_FOCUS, _POINTER_ROOT = 0, 1  # X11's GetInputFocus special window IDs


@cache
def _xlib() -> c.CDLL:
    x = c.CDLL("libX11.so.6")
    x.XOpenDisplay.argtypes = [c.c_char_p]
    x.XOpenDisplay.restype = c.c_void_p
    x.XGetInputFocus.argtypes = [c.c_void_p, c.POINTER(c.c_ulong), c.POINTER(c.c_int)]
    x.XCloseDisplay.argtypes = [c.c_void_p]
    return x


@contextmanager
def _display() -> Iterator[tuple[c.CDLL, int]]:
    x = _xlib()
    display = x.XOpenDisplay(None)
    if not display:
        raise OSError("No X11 connection")
    try:
        yield x, display
    finally:
        x.XCloseDisplay(display)


def keyboard_window() -> int:
    try:
        with _display() as (x, display):
            window, revert = c.c_ulong(), c.c_int()
            x.XGetInputFocus(display, c.byref(window), c.byref(revert))
            return window.value if window.value not in (_NO_FOCUS, _POINTER_ROOT) else 0
    except OSError:
        return 0
