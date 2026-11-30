import ctypes
import os
import sys
import winreg
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# DWM attributes
DWMWA_NCRENDERING_POLICY = 2
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_SYSTEMBACKDROP_TYPE = 38

DWMNCRP_USEWINDOWSTYLE = 0
DWMWCP_DONOTROUND = 1
DWMSBT_NONE = 1
DWMWA_COLOR_NONE = 0xFFFFFFFE

# Window style constants
GCL_STYLE = -26
CS_DROPSHADOW = 0x00020000
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000

# Window messages & Z-order constants
WM_WINDOWPOSCHANGING = 0x0046
HWND_BOTTOM = 1
HWND_NOTOPMOST = -2

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0

VALID_POINTER_EDGES = frozenset({"move", "n", "s", "w", "e", "nw", "ne", "sw", "se"})

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "TokenGlassWidget"


class MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class WINDOWPOS(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("hwndInsertAfter", ctypes.c_void_p),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("cx", ctypes.c_int),
        ("cy", ctypes.c_int),
        ("flags", ctypes.c_uint),
    ]


# ---- Explicit 64-bit safe Win32 signatures ----
_LONG_PTR = ctypes.c_ssize_t

dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(MARGINS)]
dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long

user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
user32.SetWindowRgn.restype = ctypes.c_int

_GetWindowLongPtrW = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
_GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_GetWindowLongPtrW.restype = _LONG_PTR

_SetWindowLongPtrW = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
_SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
_SetWindowLongPtrW.restype = _LONG_PTR

_GetClassLongPtrW = getattr(user32, "GetClassLongPtrW", user32.GetClassLongW)
_GetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_GetClassLongPtrW.restype = ctypes.c_size_t

_SetClassLongPtrW = getattr(user32, "SetClassLongPtrW", user32.SetClassLongW)
_SetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_size_t]
_SetClassLongPtrW.restype = ctypes.c_size_t

user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL

user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL

user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL

user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL

user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR

user32.MonitorFromPoint.argtypes = [POINT, wintypes.DWORD]
user32.MonitorFromPoint.restype = wintypes.HMONITOR

user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL

user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

try:
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.restype = wintypes.UINT
except AttributeError:
    pass

try:
    user32.SetWindowCompositionAttribute.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWCOMPOSITIONATTRIBDATA)]
    user32.SetWindowCompositionAttribute.restype = wintypes.BOOL
except AttributeError:
    pass

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def _hwnd_ptr(val: int) -> wintypes.HWND:
    if val < 0:
        return wintypes.HWND(ctypes.c_void_p(val).value)
    return wintypes.HWND(val)


def _dwm_set_int(hwnd: int, attr: int, value: int) -> int:
    val = ctypes.c_int(value)
    return dwmapi.DwmSetWindowAttribute(
        _hwnd_ptr(hwnd),
        wintypes.DWORD(attr),
        ctypes.byref(val),
        ctypes.sizeof(val),
    )


def _dwm_set_uint(hwnd: int, attr: int, value: int) -> int:
    val = ctypes.c_uint32(value)
    return dwmapi.DwmSetWindowAttribute(
        _hwnd_ptr(hwnd),
        wintypes.DWORD(attr),
        ctypes.byref(val),
        ctypes.sizeof(val),
    )


def is_windows_dark_mode() -> bool:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0,
            winreg.KEY_READ,
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return val == 0
    except Exception:
        return True


def apply_per_pixel_glass(hwnd: int) -> dict:
    """Configure true Per-Pixel Alpha frameless transparency with ZERO external drop shadow."""
    result = {"per_pixel_alpha": False, "shadow_disabled": False}
    if not hwnd:
        return result

    user32.SetWindowRgn(_hwnd_ptr(hwnd), None, False)

    try:
        cls_style = _GetClassLongPtrW(_hwnd_ptr(hwnd), GCL_STYLE)
        if cls_style & CS_DROPSHADOW:
            _SetClassLongPtrW(_hwnd_ptr(hwnd), GCL_STYLE, cls_style & (~CS_DROPSHADOW))
    except Exception:
        pass

    if hasattr(user32, "SetWindowCompositionAttribute"):
        try:
            accent = ACCENT_POLICY()
            accent.AccentState = ACCENT_DISABLED
            accent.AccentFlags = 0
            accent.GradientColor = 0
            data = WINDOWCOMPOSITIONATTRIBDATA()
            data.Attribute = WCA_ACCENT_POLICY
            data.Data = ctypes.addressof(accent)
            data.SizeOfData = ctypes.sizeof(accent)
            user32.SetWindowCompositionAttribute(_hwnd_ptr(hwnd), ctypes.byref(data))
        except Exception:
            pass

    _dwm_set_int(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
    _dwm_set_int(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND)
    _dwm_set_uint(hwnd, DWMWA_BORDER_COLOR, DWMWA_COLOR_NONE)
    hr_nc = int(_dwm_set_int(hwnd, DWMWA_NCRENDERING_POLICY, DWMNCRP_USEWINDOWSTYLE))
    result["shadow_disabled"] = hr_nc == 0

    margins = MARGINS(-1, -1, -1, -1)
    hr_ext = int(dwmapi.DwmExtendFrameIntoClientArea(_hwnd_ptr(hwnd), ctypes.byref(margins)))
    result["per_pixel_alpha"] = hr_ext == 0
    return result


def hide_from_taskbar_and_alttab(hwnd: int) -> None:
    if not hwnd:
        return
    ex_style = _GetWindowLongPtrW(_hwnd_ptr(hwnd), GWL_EXSTYLE)
    new_style = (ex_style | WS_EX_TOOLWINDOW) & (~WS_EX_APPWINDOW)
    if new_style != ex_style:
        _SetWindowLongPtrW(_hwnd_ptr(hwnd), GWL_EXSTYLE, new_style)
        user32.SetWindowPos(
            _hwnd_ptr(hwnd),
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )


def pin_to_desktop_bottom(hwnd: int) -> None:
    if not hwnd:
        return
    user32.SetWindowPos(
        _hwnd_ptr(hwnd),
        _hwnd_ptr(HWND_NOTOPMOST),
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )
    user32.SetWindowPos(
        _hwnd_ptr(hwnd),
        _hwnd_ptr(HWND_BOTTOM),
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )


def show_window_at_bottom(hwnd: int) -> None:
    """Reveal a hidden window directly on the desktop bottom layer without activating or flashing on top."""
    if not hwnd:
        return
    SW_SHOWNOACTIVATE = 4
    pin_to_desktop_bottom(hwnd)
    user32.ShowWindow(_hwnd_ptr(hwnd), SW_SHOWNOACTIVATE)
    pin_to_desktop_bottom(hwnd)


def get_cursor_pos():
    pt = POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def get_window_rect(hwnd: int):
    r = RECT()
    if hwnd and user32.GetWindowRect(_hwnd_ptr(hwnd), ctypes.byref(r)):
        return int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)
    return 0, 0, 0, 0


def set_window_bounds(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    if not hwnd:
        return False
    return bool(
        user32.SetWindowPos(
            _hwnd_ptr(hwnd),
            _hwnd_ptr(HWND_BOTTOM),
            int(x),
            int(y),
            int(w),
            int(h),
            SWP_NOACTIVATE,
        )
    )


def get_primary_work_area():
    rect = RECT()
    SPI_GETWORKAREA = 0x0030
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def get_monitor_work_area_for_point(x: int, y: int):
    """Return (left, top, right, bottom) physical work area of the monitor nearest to (x, y)."""
    MONITOR_DEFAULTTONEAREST = 2
    hmon = user32.MonitorFromPoint(POINT(int(x), int(y)), MONITOR_DEFAULTTONEAREST)
    if hmon:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
    return get_primary_work_area()


def get_monitor_work_area_for_window(hwnd: int):
    """Return (left, top, right, bottom) physical work area of the monitor containing hwnd."""
    if hwnd:
        MONITOR_DEFAULTTONEAREST = 2
        hmon = user32.MonitorFromWindow(_hwnd_ptr(hwnd), MONITOR_DEFAULTTONEAREST)
        if hmon:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                return int(r.left), int(r.top), int(r.right), int(r.bottom)
    return get_primary_work_area()


def get_virtual_screen_bounds():
    x = user32.GetSystemMetrics(76)
    y = user32.GetSystemMetrics(77)
    w = user32.GetSystemMetrics(78)
    h = user32.GetSystemMetrics(79)
    return x, y, x + w, y + h


def get_dpi_scale(hwnd: int) -> float:
    try:
        dpi = user32.GetDpiForWindow(_hwnd_ptr(hwnd))
        if dpi and dpi > 0:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def clamp_position_to_work_area(x: int, y: int, width: int, height: int, work_area=None):
    """Ensure the entire widget stays comfortably visible inside the target work area."""
    if work_area is None:
        ml, mt, mr, mb = get_primary_work_area()
    else:
        ml, mt, mr, mb = work_area
    max_x = max(ml, mr - width)
    max_y = max(mt, mb - height)
    cx = max(ml, min(int(x), max_x))
    cy = max(mt, min(int(y), max_y))
    return int(cx), int(cy)


def get_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart_enabled(enabled: bool, script_path: str) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                py_dir = os.path.dirname(sys.executable)
                pythonw = os.path.join(py_dir, "pythonw.exe")
                exe = pythonw if os.path.isfile(pythonw) else sys.executable
                cmd = f'"{exe}" "{os.path.abspath(script_path)}"'
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


class SingleInstanceLock:
    """Prevent duplicate widget processes."""

    def __init__(self, name="Local\\TokenGlassWidget_SingleInstance_v1"):
        self.name = name
        self.handle = None

    def acquire(self) -> bool:
        ctypes.set_last_error(0)
        self.handle = kernel32.CreateMutexW(None, False, self.name)
        err = ctypes.get_last_error()
        ERROR_ACCESS_DENIED = 5
        ERROR_ALREADY_EXISTS = 183
        if not self.handle:
            return err != ERROR_ACCESS_DENIED
        if err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(self.handle)
            self.handle = None
            return False
        return True

    def release(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None
