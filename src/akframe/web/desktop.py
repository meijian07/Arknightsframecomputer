"""Windows 桌面 WebView 应用窗宿主：基于本机 Edge / Chrome `--app` 独立进程拉起。

支持无边框圆角主面板 + 独立二级窗口（轴库与编辑器 / 设置与校准）：
  - 主面板通过纯 Win32 无边框圆角宿主窗口 `SetParent` 嵌入 Edge `--app` 并精准裁掉顶部原生标题栏，
    支持顶部拖拽移动、8 方向边缘缩放、任务栏显示、最小化/最大化还原/关闭、置顶与透明度；
  - 独立 `--user-data-dir`，不污染用户日常浏览器进程，能可靠捕获窗口句柄与关闭状态；
  - 用 `_ever_found_hwnd` 区分「正在启动或已转交 IPC」与「用户关闭了窗口」，避免 Edge 进程复用秒退；
  - 二级窗口捕获 HWND 后强制设置 Win32 尺寸与坐标并同步置顶/抬前，防止被置顶主窗盖住。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.parse
import webbrowser

from ..paths import data_path
from ..win32 import (
    GWL_EXSTYLE,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    SWP_NOZORDER,
    WS_EX_APPWINDOW,
    WS_EX_LAYERED,
    WS_EX_TOPMOST,
    _dwmapi,
    _get_long_ptr,
    _kernel32,
    _set_long_ptr,
    _user32,
    is_above,
    is_topmost,
    is_window,
    list_windows,
    raise_window,
    set_topmost as win32_set_topmost,
    virtual_screen_bounds,
    work_area,
)

LWA_ALPHA = 0x00000002
GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_CLIPCHILDREN = 0x02000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_SIZE = 0x0005
WM_NCCALCSIZE = 0x0083
WM_TIMER = 0x0113
WM_APP_DRAG_START = 0x8002
WM_APP_DRAG_END = 0x8003
VK_LBUTTON = 0x01
DRAG_TIMER_ID = 2

SW_MAXIMIZE = 3
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2

APP_TITLE_MARKER = 'AFC · 帧数计数器'
CHILD_TITLE_MARKERS = {
    'editor': 'AFC · 轴库与编辑器',
    'settings': 'AFC · 设置与校准',
}

# 主面板逻辑尺寸（CSS px，实际 Win32 物理尺寸按 DPI 缩放换算）
MAIN_COLLAPSED_CSS = (380, 228)
MAIN_EXPANDED_CSS = (380, 528)
COMPACT_COLLAPSED_CSS = (292, 74)
COMPACT_EXPANDED_CSS = (292, 276)
MIN_CSS_SIZE = (220, 48)

MAIN_SIZE = MAIN_COLLAPSED_CSS
CHILD_SIZES = {
    'editor': (1140, 720),
    'settings': (960, 660),
}
MODE_SIZES = {
    'main': MAIN_COLLAPSED_CSS,
    'hud': COMPACT_COLLAPSED_CSS,
    'tactical': MAIN_EXPANDED_CSS,
    'studio': (1140, 720),
}

_HOST_CLASS_NAME = 'AFCBorderlessMainHost'
_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

# 补齐 64 位安全的 Win32 函数签名
_user32.DefWindowProcW.restype = _LRESULT
_user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.SetParent.restype = wt.HWND
_user32.SetParent.argtypes = [wt.HWND, wt.HWND]
_user32.CreateWindowExW.restype = wt.HWND
_user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.IsZoomed.argtypes = [wt.HWND]
_user32.IsIconic.argtypes = [wt.HWND]
_user32.GetForegroundWindow.restype = wt.HWND
_user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
_user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
_user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.EnumChildWindows.argtypes = [wt.HWND, _WNDENUMPROC, wt.LPARAM]
_user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_user32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT,
]
_kernel32.GetModuleHandleW.restype = wt.HMODULE
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wt.UINT),
        ('style', wt.UINT),
        ('lpfnWndProc', _WNDPROC),
        ('cbClsExtra', ctypes.c_int),
        ('cbWndExtra', ctypes.c_int),
        ('hInstance', wt.HINSTANCE),
        ('hIcon', wt.HICON),
        ('hCursor', wt.HANDLE),
        ('hbrBackground', wt.HBRUSH),
        ('lpszMenuName', wt.LPCWSTR),
        ('lpszClassName', wt.LPCWSTR),
        ('hIconSm', wt.HICON),
    ]


_CLASS_REGISTERED = False
_CLASS_LOCK = threading.Lock()
_ACTIVE_HOSTS: dict[int, 'DesktopWindowHost'] = {}
_GLOBAL_WNDPROC_REF = None


def _dispatch_host_wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    owner = _ACTIVE_HOSTS.get(int(hwnd or 0))
    if owner is not None:
        handled, ret = owner._handle_host_msg(int(hwnd), int(msg), int(wparam), int(lparam))
        if handled:
            return ret
    return int(_user32.DefWindowProcW(ctypes.c_void_p(hwnd), msg, wparam, lparam))


def _ensure_host_class() -> int:
    """幂等注册无边框主窗口宿主类。"""
    global _CLASS_REGISTERED, _GLOBAL_WNDPROC_REF
    hinst = _kernel32.GetModuleHandleW(None)
    with _CLASS_LOCK:
        if _CLASS_REGISTERED:
            return hinst
        _GLOBAL_WNDPROC_REF = _WNDPROC(_dispatch_host_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = _GLOBAL_WNDPROC_REF
        wc.hInstance = hinst
        wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        wc.hbrBackground = None
        wc.lpszClassName = _HOST_CLASS_NAME
        _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        _user32.RegisterClassExW.restype = wt.ATOM
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if atom or ctypes.get_last_error() == 1410:  # ERROR_CLASS_ALREADY_EXISTS
            _CLASS_REGISTERED = True
    return hinst


def find_app_browser() -> str | None:
    """按优先级探测本机 Edge / Chrome 可执行文件路径。"""
    candidates = [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        shutil.which('msedge'),
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        shutil.which('chrome'),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _get_dpi_scale(hwnd: int = 0) -> float:
    try:
        if hwnd and hasattr(_user32, 'GetDpiForWindow'):
            _user32.GetDpiForWindow.argtypes = [wt.HWND]
            _user32.GetDpiForWindow.restype = wt.UINT
            dpi = int(_user32.GetDpiForWindow(ctypes.c_void_p(int(hwnd))))
            if dpi > 0:
                return dpi / 96.0
        if hasattr(_user32, 'GetDpiForSystem'):
            _user32.GetDpiForSystem.restype = wt.UINT
            dpi = int(_user32.GetDpiForSystem())
            if dpi > 0:
                return dpi / 96.0
    except Exception:  # noqa: BLE001
        pass
    return 1.0


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wt.RECT()
    if not _user32.GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
        return None
    return (int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top))


def _get_client_size(hwnd: int) -> tuple[int, int]:
    rect = wt.RECT()
    if not _user32.GetClientRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
        return (0, 0)
    return (max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top)))


def _set_window_bounds(hwnd: int, x: int, y: int, w: int, h: int, *, activate: bool = False) -> bool:
    if not hwnd or not is_window(hwnd):
        return False
    flags = SWP_NOZORDER | (0 if activate else SWP_NOACTIVATE)
    return bool(_user32.SetWindowPos(ctypes.c_void_p(int(hwnd)), None, int(x), int(y), int(w), int(h), flags))


def _apply_dwm_frame(hwnd: int, dark: bool, border_hex: str = '#2a303d') -> bool:
    """设置 DWM 暗色沉浸、Win11 圆角及 1px 冷光描边。"""
    if not hwnd or not is_window(hwnd):
        return False
    ok = False
    val = ctypes.c_int(1 if dark else 0)
    for attr in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
        try:
            hr = _dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(int(hwnd)), attr, ctypes.byref(val), ctypes.sizeof(val)
            )
            if hr == 0:
                ok = True
                break
        except Exception:  # noqa: BLE001
            continue
    try:
        pref = ctypes.c_int(DWMWCP_ROUND)
        hr_c = _dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(int(hwnd)), DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(pref), ctypes.sizeof(pref),
        )
        ok = ok or (hr_c == 0)
    except Exception:  # noqa: BLE001
        pass
    if border_hex and border_hex.startswith('#') and len(border_hex) == 7:
        try:
            r = int(border_hex[1:3], 16)
            g = int(border_hex[3:5], 16)
            b = int(border_hex[5:7], 16)
            colorref = ctypes.c_uint32((b << 16) | (g << 8) | r)
            _dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(int(hwnd)), DWMWA_BORDER_COLOR,
                ctypes.byref(colorref), ctypes.sizeof(colorref),
            )
        except Exception:  # noqa: BLE001
            pass
    return ok


def _find_render_child(edge_hwnd: int) -> int:
    found = [0]

    def _cb(ch, _lp):
        buf = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(ctypes.c_void_p(ch), buf, 256)
        if buf.value == 'Chrome_RenderWidgetHostHWND':
            found[0] = int(ch)
            return False
        return True

    _user32.EnumChildWindows(ctypes.c_void_p(int(edge_hwnd)), _WNDENUMPROC(_cb), 0)
    return found[0]


def _measure_edge_pads(edge_hwnd: int, dpi_scale: float) -> tuple[int, int, int, int]:
    """测算 Edge `--app` 顶层窗口外框相对内部渲染区的 `(left, top, right, bottom)` 偏移。"""
    er = _get_window_rect(edge_hwnd)
    rc = _find_render_child(edge_hwnd)
    if er and rc:
        rr = _get_window_rect(rc)
        if rr and rr[2] >= 60 and rr[3] >= 40:
            left_p = max(0, rr[0] - er[0])
            top_p = max(0, rr[1] - er[1])
            right_p = max(0, (er[0] + er[2]) - (rr[0] + rr[2]))
            bottom_p = max(0, (er[1] + er[3]) - (rr[1] + rr[3]))
            if top_p >= 12 and left_p <= 40 and right_p <= 40 and bottom_p <= 40:
                return (left_p, top_p, right_p, bottom_p)
    s = max(1.0, float(dpi_scale))
    return (int(round(8 * s)), int(round(30 * s)), int(round(8 * s)), int(round(8 * s)))


_EDGE_DISABLE_FEATURES = ','.join((
    'msEdgeSidebarV2',
    'msImplicitSignIn',
    'msImplicitSignin',
    'msAccountConsistency',
    'msEdgeAccountConsistency',
    'msEdgeIdentityConsistency',
    'msEdgeOnRamp',
    'msEdgeFre',
    'EdgeFre',
))


def _prepare_profile_dir(profile_dir: str) -> None:
    """预置 Edge 独立配置目录，禁止首次运行/隐式账号登录/同步引导弹窗。"""
    default_dir = os.path.join(profile_dir, 'Default')
    os.makedirs(default_dir, exist_ok=True)

    first_run_file = os.path.join(profile_dir, 'First Run')
    if not os.path.exists(first_run_file):
        try:
            with open(first_run_file, 'w', encoding='utf-8'):
                pass
        except OSError:
            pass

    prefs_path = os.path.join(default_dir, 'Preferences')
    prefs_data: dict = {}
    if os.path.isfile(prefs_path):
        try:
            with open(prefs_path, encoding='utf-8') as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                prefs_data = loaded
        except (OSError, ValueError):
            prefs_data = {}

    signin = prefs_data.get('signin')
    if not isinstance(signin, dict):
        signin = {}
    signin['allowed'] = False
    signin['allowed_on_next_startup'] = False
    prefs_data['signin'] = signin

    browser_sec = prefs_data.get('browser')
    if not isinstance(browser_sec, dict):
        browser_sec = {}
    browser_sec.setdefault('has_seen_welcome_page', True)
    prefs_data['browser'] = browser_sec

    edge_sec = prefs_data.get('edge')
    if not isinstance(edge_sec, dict):
        edge_sec = {}
    edge_sec.setdefault('implicit_sign_in_enabled', False)
    edge_sec.setdefault('aad_auto_sign_in_enabled', False)
    fre_sec = edge_sec.get('fre')
    if not isinstance(fre_sec, dict):
        fre_sec = {}
    fre_sec.setdefault('has_completed_fre', True)
    edge_sec['fre'] = fre_sec
    prefs_data['edge'] = edge_sec

    try:
        with open(prefs_path, 'w', encoding='utf-8') as fh:
            json.dump(prefs_data, fh, ensure_ascii=False)
    except OSError:
        pass

    local_state_path = os.path.join(profile_dir, 'Local State')
    if not os.path.isfile(local_state_path):
        local_state = {
            'fre': {
                'has_user_completed_fre': True,
                'last_seen_fre': '999.0.0.0',
            },
        }
        try:
            with open(local_state_path, 'w', encoding='utf-8') as fh:
                json.dump(local_state, fh, ensure_ascii=False)
        except OSError:
            pass


def _bring_to_front(hwnd: int) -> None:
    if not hwnd or not is_window(hwnd):
        return
    try:
        if _user32.IsIconic(ctypes.c_void_p(int(hwnd))):
            _user32.ShowWindow(ctypes.c_void_p(int(hwnd)), SW_RESTORE)
        raise_window(int(hwnd))
        _user32.SetForegroundWindow(ctypes.c_void_p(int(hwnd)))
    except Exception:  # noqa: BLE001
        pass


class DesktopWindowHost:
    """管理无边框主面板宿主、内嵌 Edge `--app` 及独立二级窗口的生命周期。"""

    def __init__(self, *, profile_dir: str = None, title_marker: str = APP_TITLE_MARKER):
        self.profile_dir = profile_dir or data_path(os.path.join('out', '.afc_edge_profile'))
        self.title_marker = title_marker
        self.browser_path: str | None = find_app_browser()
        self.native_window: bool = False
        self.hwnd: int = 0
        self._host_hwnd: int = 0
        self._edge_hwnd: int = 0
        self._pads: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._pad_recal_done: bool = False
        self._host_start_t: float = 0.0
        self._host_thread: threading.Thread | None = None
        self._ever_found_hwnd: bool = False
        self._launch_time: float = 0.0
        self._launch_url: str = ''
        self._proc: subprocess.Popen | None = None
        self._children: dict[str, int] = {}
        self._child_procs: list[subprocess.Popen] = []
        self._topmost: bool = True
        self._opacity: float = 0.96
        self._dark_mode: bool = True
        self._mode: str = 'main'
        self._compact: bool = False
        self._prompter_open: bool = False
        self._saved_prompter_h_css: dict[bool, int] = {
            False: MAIN_EXPANDED_CSS[1] - MAIN_COLLAPSED_CSS[1],
            True: COMPACT_EXPANDED_CSS[1] - COMPACT_COLLAPSED_CSS[1],
        }
        self._drag: dict | None = None
        self._timer_ticks: int = 0
        self._on_state_change = None
        self._on_geometry_save = None
        self._lock = threading.RLock()
        self._probe_done = False

    def set_state_callback(self, cb) -> None:
        with self._lock:
            self._on_state_change = cb

    def set_geometry_callback(self, cb) -> None:
        with self._lock:
            self._on_geometry_save = cb

    def _persist_geometry(self) -> None:
        with self._lock:
            cb = self._on_geometry_save
            hwnd = self.hwnd
            compact = self._compact
            prompter_open = self._prompter_open
        if not hwnd or not is_window(hwnd):
            return
        if _user32.IsIconic(ctypes.c_void_p(hwnd)) or _user32.IsZoomed(ctypes.c_void_p(hwnd)):
            return
        rect = _get_window_rect(hwnd)
        if not rect:
            return
        if prompter_open:
            scale = _get_dpi_scale(hwnd)
            base_h = COMPACT_COLLAPSED_CSS[1] if compact else MAIN_COLLAPSED_CSS[1]
            cur_css_h = int(round(rect[3] / max(1.0, scale)))
            inc = cur_css_h - base_h
            if inc >= 32:
                max_inc = 620 if compact else 820
                with self._lock:
                    self._saved_prompter_h_css[compact] = min(inc, max_inc)
        with self._lock:
            geo = {
                'win_x': int(rect[0]),
                'win_y': int(rect[1]),
                'compact': bool(compact),
                'prompter_open': bool(prompter_open),
                'prompter_h': int(self._saved_prompter_h_css.get(False, 300)),
                'compact_prompter_h': int(self._saved_prompter_h_css.get(True, 202)),
            }
        if cb is not None:
            try:
                cb(geo)
            except Exception:  # noqa: BLE001
                pass

    def _notify_state_change(self) -> None:
        with self._lock:
            cb = self._on_state_change
        if cb is not None:
            try:
                cb(self.capabilities())
            except Exception:  # noqa: BLE001
                pass

    def capabilities(self) -> dict:
        return {
            'native_window': bool(self.browser_path),
            'borderless': bool(self._host_hwnd and is_window(self._host_hwnd)),
            'maximized': self.is_maximized(),
            'compact': bool(self._compact),
            'prompter_open': bool(self._prompter_open),
            'browser': os.path.basename(self.browser_path) if self.browser_path else 'default-browser',
            'has_hwnd': bool(self.hwnd and is_window(self.hwnd)),
        }

    def _browser_app_cmd(self, url: str, width: int, height: int, pos_x: int, pos_y: int) -> list[str]:
        return [
            self.browser_path,
            f'--app={url}',
            f'--window-size={width},{height}',
            f'--window-position={pos_x},{pos_y}',
            f'--user-data-dir={self.profile_dir}',
            '--no-first-run',
            '--no-default-browser-check',
            '--disable-fre',
            '--disable-sync',
            '--disable-signin-promo',
            '--disable-background-mode',
            '--disable-extensions',
            '--disable-component-extensions-with-background-pages',
            f'--disable-features={_EDGE_DISABLE_FEATURES}',
            '--edge-skip-compat-layer-relaunch',
        ]

    def launch(self, url: str, *, mode: str = 'main', topmost: bool = True,
               opacity: float = 0.96, dark_mode: bool = True, open_mode: str = 'app',
               compact: bool = False, prompter_open: bool = False,
               prompter_h: int = 300, compact_prompter_h: int = 202,
               win_x: int | None = None, win_y: int | None = None) -> bool:
        """启动主面板窗口。open_mode='app' 使用无边框 Win32 宿主嵌入独立 Edge/Chrome 窗。"""
        self._mode = 'main'
        self._compact = bool(compact)
        self._prompter_open = bool(prompter_open)
        self._saved_prompter_h_css = {
            False: max(32, min(820, int(prompter_h or 300))),
            True: max(32, min(620, int(compact_prompter_h or 202))),
        }
        self._topmost = bool(topmost)
        self._opacity = max(0.45, min(1.0, float(opacity)))
        self._dark_mode = bool(dark_mode)
        self._launch_url = url
        self._launch_time = time.perf_counter()
        self._ever_found_hwnd = False
        self._probe_done = False

        if open_mode == 'none':
            self.native_window = False
            return True

        if open_mode == 'browser' or not self.browser_path:
            self.native_window = False
            webbrowser.open(url, new=1)
            return True

        _prepare_profile_dir(self.profile_dir)
        scale = _get_dpi_scale()
        base_w, base_h = COMPACT_COLLAPSED_CSS if self._compact else MAIN_COLLAPSED_CSS
        if self._prompter_open:
            want_css = (base_w, base_h + self._saved_prompter_h_css[self._compact])
        else:
            want_css = (base_w, base_h)
        w = int(round(want_css[0] * scale))
        h = int(round(want_css[1] * scale))
        w, h = self._clamped_size((w, h))
        wx, wy, ww, wh = work_area()
        if win_x is not None and win_y is not None:
            vx, vy, vw, vh = virtual_screen_bounds()
            pos_x = max(vx - w + 80, min(int(win_x), vx + vw - 80))
            pos_y = max(vy, min(int(win_y), vy + vh - 36))
        else:
            pos_x = max(wx, wx + ww - w - int(round(36 * scale)))
            pos_y = max(wy, wy + int(round(wh * 0.24)))

        # Edge 初始先落在屏幕外，等嵌入无边框宿主后再显式贴到目标位置，避免原生标题栏闪现
        cmd = self._browser_app_cmd(url, want_css[0], want_css[1], -3200, -3200)
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.native_window = True
        except OSError:
            self.native_window = False
            webbrowser.open(url, new=1)
            return False

        th = threading.Thread(
            target=self._probe_and_apply,
            args=((pos_x, pos_y, w, h),),
            name='akframe-host-probe',
            daemon=True,
        )
        th.start()
        return True

    def open_child(self, kind: str, url: str) -> dict:
        """按需打开或置前独立二级窗口（'editor' 或 'settings'）。"""
        if kind not in CHILD_TITLE_MARKERS:
            raise ValueError(f'未知的二级窗口类型：{kind}')

        marker = CHILD_TITLE_MARKERS[kind]
        with self._lock:
            existing = self._children.get(kind, 0)
            if existing and not is_window(existing):
                existing = 0
                self._children.pop(kind, None)

        if not existing:
            for win in list_windows():
                if marker.lower() in (win.title or '').lower():
                    existing = int(win.hwnd)
                    with self._lock:
                        self._children[kind] = existing
                    break

        w, h = self._clamped_size(CHILD_SIZES[kind])
        pos_x, pos_y = self._child_target_pos(kind, w, h)

        if existing:
            if self._topmost:
                win32_set_topmost(existing, True)
            cur = _get_window_rect(existing)
            if cur is None or abs(cur[2] - w) > 80 or abs(cur[3] - h) > 80:
                _set_window_bounds(existing, pos_x, pos_y, w, h, activate=True)
            _bring_to_front(existing)
            return {'opened': True, 'reused': True, 'native': True, 'url': url}

        if not self.native_window or not self.browser_path:
            return {'opened': False, 'reused': False, 'native': False, 'url': url}

        _prepare_profile_dir(self.profile_dir)
        cmd = self._browser_app_cmd(url, w, h, pos_x, pos_y)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._lock:
                self._child_procs.append(proc)
        except OSError:
            return {'opened': False, 'reused': False, 'native': False, 'url': url}

        th = threading.Thread(
            target=self._probe_child_hwnd,
            args=(kind, marker, (pos_x, pos_y, w, h)),
            name=f'akframe-child-{kind}',
            daemon=True,
        )
        th.start()
        return {'opened': True, 'reused': False, 'native': True, 'url': url}

    def _child_target_pos(self, kind: str, w: int, h: int) -> tuple[int, int]:
        wx, wy, ww, wh = work_area()
        shift_x = -120 if kind == 'editor' else -180
        pos_x = max(wx + 12, min(wx + (ww - w) // 2 + shift_x, wx + ww - w - 12))
        pos_y = max(wy + 12, min(wy + (wh - h) // 2 + (20 if kind == 'settings' else 0), wy + wh - h - 12))
        return pos_x, pos_y

    def _clamped_size(self, want: tuple[int, int]) -> tuple[int, int]:
        want_w, want_h = want
        _, _, ww, wh = work_area()
        return min(want_w, max(200, ww - 16)), min(want_h, max(84, wh - 16))

    def _match_main_window(self, title: str, host_port: str) -> bool:
        low = (title or '').lower()
        if self.title_marker.lower() in low:
            return True
        if host_port and host_port in low and 'view=' not in low:
            return True
        return False

    def _probe_and_apply(self, want_rect: tuple[int, int, int, int]) -> None:
        deadline = time.perf_counter() + 15.0
        host_port = urllib.parse.urlparse(self._launch_url).netloc.lower()
        found_edge = 0
        while time.perf_counter() < deadline:
            for win in list_windows():
                if self._match_main_window(win.title, host_port):
                    found_edge = int(win.hwnd)
                    break
            if found_edge:
                break
            time.sleep(0.08)

        if not found_edge:
            with self._lock:
                self._probe_done = True
            return

        # 等 Edge 渲染子窗口挂出来，以实测准确的外框/标题栏厚度
        render_deadline = time.perf_counter() + 2.5
        while time.perf_counter() < render_deadline and is_window(found_edge):
            if _find_render_child(found_edge):
                break
            time.sleep(0.06)

        dpi_scale = _get_dpi_scale(found_edge)
        pads = _measure_edge_pads(found_edge, dpi_scale)

        with self._lock:
            self._edge_hwnd = found_edge
            self._pads = pads
            self._pad_recal_done = False

        # 启动专用消息泵线程承载纯 Win32 无边框宿主
        host_ready = threading.Event()
        host_ok = [False]

        def _runner():
            self._run_host_window_thread(found_edge, want_rect, pads, host_ready, host_ok)

        th = threading.Thread(target=_runner, name='akframe-borderless-host', daemon=True)
        self._host_thread = th
        th.start()
        host_ready.wait(timeout=3.0)

        if not host_ok[0]:
            # 安全降级：直接把 Edge 移回屏幕内显示
            with self._lock:
                self.hwnd = found_edge
                self._ever_found_hwnd = True
                self._probe_done = True
            _apply_dwm_frame(found_edge, self._dark_mode, '#2a303d' if self._dark_mode else '#cbd5e1')
            _set_window_bounds(found_edge, *want_rect, activate=True)
            self.set_topmost(self._topmost)
            self.set_opacity(self._opacity)
            _bring_to_front(found_edge)

    def _run_host_window_thread(
        self,
        edge_hwnd: int,
        want_rect: tuple[int, int, int, int],
        pads: tuple[int, int, int, int],
        ready_ev: threading.Event,
        ok_box: list[bool],
    ) -> None:
        hinst = _ensure_host_class()
        x, y, w, h = want_rect
        style = WS_POPUP | WS_CLIPCHILDREN | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU
        ex_style = WS_EX_APPWINDOW | (WS_EX_TOPMOST if self._topmost else 0)

        host_hwnd = _user32.CreateWindowExW(
            ex_style, _HOST_CLASS_NAME, self.title_marker, style,
            int(x), int(y), int(w), int(h),
            None, None, hinst, None,
        )
        if not host_hwnd:
            ready_ev.set()
            return

        host_int = int(host_hwnd)
        _ACTIVE_HOSTS[host_int] = self
        try:
            with self._lock:
                self._host_hwnd = host_int
                self.hwnd = host_int
                self._pads = pads
                self._host_start_t = time.perf_counter()
                self._ever_found_hwnd = True
                self._probe_done = True

            # 嵌入 Edge 并去掉其顶层标题栏与边框样式
            prev = _user32.SetParent(ctypes.c_void_p(edge_hwnd), ctypes.c_void_p(host_int))
            if not prev:
                _user32.DestroyWindow(ctypes.c_void_p(host_int))
                ready_ev.set()
                return

            get_ptr = _get_long_ptr()
            set_ptr = _set_long_ptr()
            st = get_ptr(edge_hwnd, GWL_STYLE)
            new_st = (st & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME)) | WS_CHILD
            set_ptr(edge_hwnd, GWL_STYLE, new_st)

            self._sync_embedded_edge()
            border_hex = '#2a303d' if self._dark_mode else '#cbd5e1'
            _apply_dwm_frame(host_int, self._dark_mode, border_hex)
            self.set_topmost(self._topmost)
            self.set_opacity(self._opacity)

            _user32.ShowWindow(ctypes.c_void_p(host_int), SW_SHOW)
            self.set_topmost(self._topmost)
            _bring_to_front(host_int)
            _user32.SetTimer(ctypes.c_void_p(host_int), 1, 200, None)

            ok_box[0] = True
            ready_ev.set()
            self._notify_state_change()

            msg = wt.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            _ACTIVE_HOSTS.pop(host_int, None)
            with self._lock:
                if self._host_hwnd == host_int:
                    self._host_hwnd = 0
                if self.hwnd == host_int:
                    self.hwnd = 0
            ready_ev.set()

    def _sync_embedded_edge(self) -> None:
        with self._lock:
            host_hwnd = self._host_hwnd
            edge_hwnd = self._edge_hwnd
            lp, tp, rp, bp = self._pads
        if not host_hwnd or not edge_hwnd or not is_window(host_hwnd) or not is_window(edge_hwnd):
            return
        cw, ch = _get_client_size(host_hwnd)
        if cw <= 0 or ch <= 0:
            return
        _user32.SetWindowPos(
            ctypes.c_void_p(edge_hwnd), None,
            -int(lp), -int(tp),
            int(cw + lp + rp), int(ch + tp + bp),
            SWP_NOZORDER | SWP_NOACTIVATE,
        )

    def _recalibrate_embedded_pads(self) -> None:
        """首次渲染完成后核对一次 Chrome_RenderWidgetHostHWND 与宿主客户区的偏差并微调。"""
        with self._lock:
            host_hwnd = self._host_hwnd
            edge_hwnd = self._edge_hwnd
            lp, tp, rp, bp = self._pads
        if not host_hwnd or not edge_hwnd or not is_window(host_hwnd) or not is_window(edge_hwnd):
            return
        rc = _find_render_child(edge_hwnd)
        if not rc:
            return
        hr = _get_window_rect(host_hwnd)
        rr = _get_window_rect(rc)
        if not hr or not rr or rr[2] < 60 or rr[3] < 40:
            return
        dx_l = rr[0] - hr[0]
        dy_t = rr[1] - hr[1]
        dx_r = (hr[0] + hr[2]) - (rr[0] + rr[2])
        dy_b = (hr[1] + hr[3]) - (rr[1] + rr[3])
        if abs(dx_l) <= 1 and abs(dy_t) <= 1 and abs(dx_r) <= 1 and abs(dy_b) <= 1:
            return
        new_pads = (
            max(0, lp + dx_l),
            max(0, tp + dy_t),
            max(0, rp + dx_r),
            max(0, bp + dy_b),
        )
        with self._lock:
            self._pads = new_pads
        self._sync_embedded_edge()

    def _enforce_topmost_guard(self, host_hwnd: int) -> None:
        """每 ~1s 校验主窗置顶与 Z 序，防止游戏切全屏/前景抢走置顶（绝不抢焦点或盖住二级窗）。"""
        with self._lock:
            want_top = self._topmost
            dragging = self._drag is not None
            edge_hwnd = self._edge_hwnd
            child_hwnds = [int(h) for h in self._children.values() if h and is_window(h)]
        if not want_top or dragging or not host_hwnd or not is_window(host_hwnd):
            return
        if _user32.IsIconic(ctypes.c_void_p(int(host_hwnd))):
            return
        fg = int(_user32.GetForegroundWindow() or 0)
        if fg and (fg == int(host_hwnd) or fg == int(edge_hwnd) or fg in child_hwnds):
            return
        need_repin = (not is_topmost(host_hwnd)) or (fg and not is_above(host_hwnd, fg))
        if need_repin:
            win32_set_topmost(host_hwnd, True)
            for ch in child_hwnds:
                if not _user32.IsIconic(ctypes.c_void_p(ch)):
                    win32_set_topmost(ch, True)

    def _handle_host_msg(self, hwnd: int, msg: int, wparam: int, lparam: int) -> tuple[bool, int]:
        if msg == WM_NCCALCSIZE and wparam:
            return (True, 0)
        if msg == WM_SIZE:
            self._sync_embedded_edge()
            return (True, 0)
        if msg == WM_APP_DRAG_START:
            _user32.SetTimer(ctypes.c_void_p(hwnd), DRAG_TIMER_ID, 8, None)
            return (True, 0)
        if msg == WM_APP_DRAG_END:
            _user32.KillTimer(ctypes.c_void_p(hwnd), DRAG_TIMER_ID)
            return (True, 0)
        if msg == WM_TIMER:
            if wparam == DRAG_TIMER_ID:
                with self._lock:
                    has_drag = self._drag is not None
                btn_down = bool(_user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
                if not has_drag or not btn_down:
                    with self._lock:
                        self._drag = None
                    _user32.KillTimer(ctypes.c_void_p(hwnd), DRAG_TIMER_ID)
                    if has_drag:
                        self._persist_geometry()
                else:
                    self.update_drag()
                return (True, 0)
            with self._lock:
                edge_hwnd = self._edge_hwnd
                start_t = self._host_start_t
                recal_done = self._pad_recal_done
            if edge_hwnd and not is_window(edge_hwnd):
                _user32.PostMessageW(ctypes.c_void_p(hwnd), WM_CLOSE, 0, 0)
                return (True, 0)
            if not recal_done and (time.perf_counter() - start_t) >= 0.45:
                with self._lock:
                    self._pad_recal_done = True
                self._recalibrate_embedded_pads()
            self._timer_ticks += 1
            if self._timer_ticks % 5 == 0:
                self._enforce_topmost_guard(hwnd)
            return (True, 0)
        if msg == WM_CLOSE:
            _user32.KillTimer(ctypes.c_void_p(hwnd), 1)
            _user32.KillTimer(ctypes.c_void_p(hwnd), DRAG_TIMER_ID)
            with self._lock:
                edge_hwnd = self._edge_hwnd
            if edge_hwnd and is_window(edge_hwnd):
                try:
                    _user32.PostMessageW(ctypes.c_void_p(edge_hwnd), WM_CLOSE, 0, 0)
                except Exception:  # noqa: BLE001
                    pass
            _user32.DestroyWindow(ctypes.c_void_p(hwnd))
            return (True, 0)
        if msg == WM_DESTROY:
            _user32.PostQuitMessage(0)
            return (True, 0)
        return (False, 0)

    def _probe_child_hwnd(self, kind: str, marker: str, want_rect: tuple[int, int, int, int]) -> None:
        deadline = time.perf_counter() + 10.0
        low = marker.lower()
        found = 0
        while time.perf_counter() < deadline:
            for win in list_windows():
                if low in (win.title or '').lower():
                    found = int(win.hwnd)
                    break
            if found:
                break
            time.sleep(0.10)
        if not found:
            return

        with self._lock:
            self._children[kind] = found
            dark = self._dark_mode
            top = self._topmost

        _apply_dwm_frame(found, dark, '#2a303d' if dark else '#cbd5e1')
        _set_window_bounds(found, *want_rect, activate=True)
        if top:
            win32_set_topmost(found, True)
        _bring_to_front(found)

        time.sleep(0.25)
        if is_window(found):
            _set_window_bounds(found, *want_rect, activate=True)
            if top:
                win32_set_topmost(found, True)
            _bring_to_front(found)

    # ---------- 无边框窗口交互控制 ----------

    def minimize(self) -> bool:
        with self._lock:
            hwnd = self.hwnd
        if not hwnd or not is_window(hwnd):
            return False
        return bool(_user32.ShowWindow(ctypes.c_void_p(hwnd), SW_MINIMIZE))

    def is_maximized(self) -> bool:
        with self._lock:
            hwnd = self.hwnd
        if not hwnd or not is_window(hwnd):
            return False
        return bool(_user32.IsZoomed(ctypes.c_void_p(hwnd)))

    def toggle_maximize(self) -> bool:
        with self._lock:
            hwnd = self.hwnd
        if not hwnd or not is_window(hwnd):
            return False
        if _user32.IsZoomed(ctypes.c_void_p(hwnd)):
            _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_RESTORE)
            return False
        _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_MAXIMIZE)
        return True

    def request_close(self) -> bool:
        self.close()
        return True

    def begin_drag(self, kind: str) -> None:
        with self._lock:
            hwnd = self.hwnd
        if not hwnd or not is_window(hwnd):
            return
        pt = wt.POINT()
        if not _user32.GetCursorPos(ctypes.byref(pt)):
            return
        if _user32.IsZoomed(ctypes.c_void_p(hwnd)):
            _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_RESTORE)
            if kind == 'move':
                rect = _get_window_rect(hwnd)
                if rect:
                    rw, rh = rect[2], rect[3]
                    nx = int(pt.x - rw // 2)
                    ny = int(pt.y - 14)
                    _set_window_bounds(hwnd, nx, ny, rw, rh, activate=True)
            self._notify_state_change()
        rect = _get_window_rect(hwnd)
        if not rect:
            return
        with self._lock:
            self._drag = {
                'kind': str(kind or 'move'),
                'start_pt': (int(pt.x), int(pt.y)),
                'start_rect': rect,
            }
            host_hwnd = self._host_hwnd
        if host_hwnd and is_window(host_hwnd):
            _user32.PostMessageW(ctypes.c_void_p(host_hwnd), WM_APP_DRAG_START, 0, 0)

    def update_drag(self) -> None:
        with self._lock:
            hwnd = self.hwnd
            drag = self._drag
        if not hwnd or not drag or not is_window(hwnd):
            return
        pt = wt.POINT()
        if not _user32.GetCursorPos(ctypes.byref(pt)):
            return
        dx = int(pt.x) - drag['start_pt'][0]
        dy = int(pt.y) - drag['start_pt'][1]
        x0, y0, w0, h0 = drag['start_rect']
        kind = drag['kind']

        if kind == 'move':
            vx, vy, vw, vh = virtual_screen_bounds()
            nx = max(vx - w0 + 80, min(x0 + dx, vx + vw - 80))
            ny = max(vy, min(y0 + dy, vy + vh - 36))
            _user32.SetWindowPos(
                ctypes.c_void_p(hwnd), None,
                int(nx), int(ny), 0, 0,
                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
            )
            return

        scale = _get_dpi_scale(hwnd)
        with self._lock:
            is_compact = self._compact
            is_open = self._prompter_open
        if is_open:
            min_css = (240, 108) if is_compact else (290, 250)
        else:
            min_css = (220, 48) if is_compact else (280, 168)
        min_w = int(round(min_css[0] * scale))
        min_h = int(round(min_css[1] * scale))
        left, top, right, bottom = x0, y0, x0 + w0, y0 + h0
        if 'w' in kind:
            left = min(right - min_w, x0 + dx)
        if 'e' in kind:
            right = max(left + min_w, x0 + w0 + dx)
        if 'n' in kind:
            top = min(bottom - min_h, y0 + dy)
        if 's' in kind:
            bottom = max(top + min_h, y0 + h0 + dy)

        _user32.SetWindowPos(
            ctypes.c_void_p(hwnd), None,
            int(left), int(top), int(right - left), int(bottom - top),
            SWP_NOZORDER | SWP_NOACTIVATE,
        )

    def end_drag(self) -> None:
        with self._lock:
            had_drag = self._drag is not None
            self._drag = None
            host_hwnd = self._host_hwnd
        if host_hwnd and is_window(host_hwnd):
            _user32.PostMessageW(ctypes.c_void_p(host_hwnd), WM_APP_DRAG_END, 0, 0)
        if had_drag:
            self._persist_geometry()

    def set_panel_layout(self, compact: bool, prompter_open: bool) -> dict:
        """切换标准/精简模式或展开/收起提词器时，同步调整无边框宿主窗口尺寸。"""
        with self._lock:
            hwnd = self.hwnd
            prev_compact = self._compact
            prev_open = self._prompter_open
        if not hwnd or not is_window(hwnd):
            with self._lock:
                self._compact = bool(compact)
                self._prompter_open = bool(prompter_open)
            return {'ok': True, 'compact': bool(compact), 'prompter_open': bool(prompter_open)}

        scale = _get_dpi_scale(hwnd)
        cur = _get_window_rect(hwnd)
        was_zoomed = bool(_user32.IsZoomed(ctypes.c_void_p(hwnd)))
        # 若此前处于展开态，记住用户手动拖出来的提词器增量高度（支持极矮单行模式）
        if prev_open and cur and not was_zoomed:
            base_h = COMPACT_COLLAPSED_CSS[1] if prev_compact else MAIN_COLLAPSED_CSS[1]
            cur_css_h = int(round(cur[3] / max(1.0, scale)))
            inc = cur_css_h - base_h
            if inc >= 32:
                max_inc = 620 if prev_compact else 820
                with self._lock:
                    self._saved_prompter_h_css[prev_compact] = min(inc, max_inc)

        base_w, base_h = COMPACT_COLLAPSED_CSS if compact else MAIN_COLLAPSED_CSS
        if prompter_open:
            with self._lock:
                inc = self._saved_prompter_h_css.get(bool(compact), 220)
            want_css = (base_w, base_h + max(40, inc))
        else:
            want_css = (base_w, base_h)

        w, h = self._clamped_size((int(round(want_css[0] * scale)), int(round(want_css[1] * scale))))
        if was_zoomed:
            _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_RESTORE)
        cur = _get_window_rect(hwnd)
        wx, wy, ww, wh = work_area()
        if cur is None:
            nx, ny = max(wx, wx + ww - w - 24), wy + 40
        else:
            nx = max(wx, min(cur[0] + (cur[2] - w), wx + ww - w))
            ny = max(wy, min(cur[1], wy + wh - h))

        _set_window_bounds(hwnd, nx, ny, w, h, activate=False)
        with self._lock:
            self._compact = bool(compact)
            self._prompter_open = bool(prompter_open)
        if was_zoomed:
            self._notify_state_change()
        self._persist_geometry()
        return {'ok': True, 'compact': bool(compact), 'prompter_open': bool(prompter_open), 'w': w, 'h': h}

    def set_topmost(self, on: bool) -> bool:
        with self._lock:
            self._topmost = bool(on)
            hwnd = self.hwnd
            children = [h for h in self._children.values() if h and is_window(h)]
        ok = False
        if hwnd and is_window(hwnd):
            ok = win32_set_topmost(hwnd, self._topmost)
        for ch in children:
            win32_set_topmost(ch, self._topmost)
            if self._topmost:
                _bring_to_front(ch)
        return ok

    def set_opacity(self, alpha: float) -> bool:
        val = max(0.45, min(1.0, float(alpha)))
        with self._lock:
            self._opacity = val
            hwnd = self.hwnd
        if not hwnd or not is_window(hwnd):
            return False
        try:
            get_ptr = _get_long_ptr()
            set_ptr = _set_long_ptr()
            ex = get_ptr(hwnd, GWL_EXSTYLE)
            if val >= 0.995:
                if ex & WS_EX_LAYERED:
                    _user32.SetLayeredWindowAttributes(ctypes.c_void_p(hwnd), 0, 255, LWA_ALPHA)
                    set_ptr(hwnd, GWL_EXSTYLE, ex & ~WS_EX_LAYERED)
                return True
            if not (ex & WS_EX_LAYERED):
                set_ptr(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
            byte_a = max(110, min(255, int(round(val * 255))))
            return bool(_user32.SetLayeredWindowAttributes(ctypes.c_void_p(hwnd), 0, byte_a, LWA_ALPHA))
        except Exception:  # noqa: BLE001
            return False

    def set_dark_titlebar(self, dark: bool) -> bool:
        border_hex = '#2a303d' if dark else '#cbd5e1'
        with self._lock:
            self._dark_mode = bool(dark)
            main_h = self.hwnd
            child_hs = list(self._children.values())
        ok = _apply_dwm_frame(main_h, dark, border_hex)
        for ch in child_hs:
            _apply_dwm_frame(ch, dark, border_hex)
        return ok

    def resize_for_mode(self, mode: str) -> bool:
        """保留兼容签名；按模式切换标准/精简尺寸。"""
        if mode == 'hud':
            return bool(self.set_panel_layout(compact=True, prompter_open=False).get('ok'))
        if mode == 'tactical':
            return bool(self.set_panel_layout(compact=False, prompter_open=True).get('ok'))
        return bool(self.set_panel_layout(compact=False, prompter_open=False).get('ok'))

    def is_alive(self) -> bool:
        """仅在真实捕获到窗口句柄且之后句柄失效时才判定关闭；绝不按子进程退出判定。"""
        with self._lock:
            hwnd = self.hwnd
            ever = self._ever_found_hwnd
            native = self.native_window
        if not native:
            return True
        if hwnd:
            return is_window(hwnd)
        if ever:
            return False
        return True

    def close(self) -> None:
        with self._lock:
            host_hwnd = self._host_hwnd
            edge_hwnd = self._edge_hwnd
            hwnd = self.hwnd
            proc = self._proc
            children = list(self._children.values())
            child_procs = list(self._child_procs)
            self._host_hwnd = 0
            self._edge_hwnd = 0
            self.hwnd = 0
            self._proc = None
            self._children.clear()
            self._child_procs.clear()
        for ch in children:
            if ch and is_window(ch):
                try:
                    _user32.PostMessageW(ctypes.c_void_p(ch), WM_CLOSE, 0, 0)
                except Exception:  # noqa: BLE001
                    pass
        for h in (host_hwnd, edge_hwnd, hwnd):
            if h and is_window(h):
                try:
                    _user32.PostMessageW(ctypes.c_void_p(h), WM_CLOSE, 0, 0)
                except Exception:  # noqa: BLE001
                    pass
        for p in child_procs + ([proc] if proc is not None else []):
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=1.2)
                except Exception:  # noqa: BLE001
                    pass
