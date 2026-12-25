"""Windows 平台底层能力：DPI 感知 / 找窗口 / 抓屏 / 点击穿透。

只依赖 ctypes 和 numpy，不需要额外装库。

抓屏走 GDI BitBlt（从屏幕 DC 取像素）。注意两点：
1. 每次 BitBlt 有约 3ms 的固定开销（要等 DWM 合成回读），所以不要一个 ROI 抓一次，
   而是**一次抓「三个 ROI 的外接矩形」**，再在内存里切三块。
2. 只能抓到「屏幕上真实显示的内容」，被别的窗口盖住 / 最小化时读不到，这点和视频输入
   不同，实时链路必须自己发现并停下来（见 live.py）。

坐标系约定：全部是**物理像素**，需要先调 enable_dpi_awareness()。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
from dataclasses import dataclass

import numpy as np

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SPI_GETWORKAREA = 0x0030              # SystemParametersInfoW：主屏可用区（扣掉任务栏）

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008              # 这个窗口现在是不是「置顶」的标记

# SetWindowPos：只改 Z 序那三个标志（见 set_topmost）
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020             # 改完样式要让系统重算一次非客户区（见 add_taskbar_button）

WS_EX_APPWINDOW = 0x00040000          # 有这一位的顶层窗口才会出现在任务栏
SW_MINIMIZE = 6                       # ShowWindow（见 minimize_window）
GCLP_HBRBACKGROUND = -10            # 窗口类的背景画刷（SetClassLongPtr 的 index）
_ERASE_BRUSHES = {}                 # color -> 刷子句柄（见 set_erase_brush）
GA_ROOT = 2                           # GetAncestor：一直往上找到所在的那个顶层窗口
GW_HWNDNEXT = 2                       # GetWindow：Z 序里的下一个窗（见 is_above）


def enable_dpi_awareness() -> str:
    """让进程按物理像素工作。必须在建立任何窗口之前调用。

    不调用的话，本机 150% 缩放下 GetSystemMetrics 会返回 1707x1067（被系统缩放后的
    逻辑尺寸），抓屏坐标随之整体偏小 1/3，ROI 全错。
    """
    if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
        return 'per-monitor-v2'
    if _user32.SetProcessDPIAware():                                 # 老接口兜底
        return 'system'
    return 'none'


@dataclass
class WindowInfo:
    """一个可见的顶层窗口。client 是客户区（不含标题栏/边框）在屏幕上的位置与大小。"""
    hwnd: int
    pid: int
    exe: str
    title: str
    client: tuple          # (x, y, w, h)
    minimized: bool

    @property
    def client_size(self) -> tuple:
        return (self.client[2], self.client[3])

    def __str__(self) -> str:
        return '%s [pid=%d] %dx%d @(%d,%d) %s%s' % (
            self.exe, self.pid, self.client[2], self.client[3], self.client[0],
            self.client[1], self.title, ' (最小化)' if self.minimized else '')


def client_rect(hwnd: int) -> tuple:
    """客户区在屏幕上的 (x, y, w, h)。窗口移动/缩放后要重新取。"""
    r = wt.RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(r)):
        return (0, 0, 0, 0)
    pt = wt.POINT(0, 0)
    _user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return (pt.x, pt.y, r.right - r.left, r.bottom - r.top)


def is_minimized(hwnd: int) -> bool:
    return bool(_user32.IsIconic(hwnd))


def toplevel_hwnd(widget_root) -> int:
    """Tk 根窗口对应的那个**顶层窗口句柄**。

    为什么不用 winfo_id()：它给的是里面那个 TkChild，改 WS_EX_* 样式要改在外层窗口上
    才生效。主面板现在走 overrideredirect（没有系统标题栏），frame() 返回的就是顶层
    窗口自己，所以这一条够用（有 wrapper 的普通窗口返回 wrapper，同样是对的）。
    """
    return int(str(widget_root.frame()), 16)


def _get_long_ptr():
    '''拿 GetWindowLongPtrW，并把 ctypes 原型设成「指针宽度」的整数。

    为什么非要设：64 位下这两个 API 收发的是 LONG_PTR（跟指针一样宽）。不设原型
    ctypes 会按 C 的 int（32 位）解析，样式里高位的标记会被截掉 —— 而
    WS_EX_APPWINDOW / WS_EX_TOPMOST / WS_EX_LAYERED 恰好全在高位。
    设置是幂等的，抄几遍没有副作用，抽出来只为少抄几遍。
    '''
    fn = _user32.GetWindowLongPtrW
    fn.restype = ctypes.c_ssize_t
    fn.argtypes = [wt.HWND, ctypes.c_int]
    return fn


def _set_long_ptr():
    '''拿 SetWindowLongPtrW 并设好 ctypes 原型（理由同 _get_long_ptr）。'''
    fn = _user32.SetWindowLongPtrW
    fn.restype = ctypes.c_ssize_t
    fn.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    return fn


def add_taskbar_button(widget_root) -> bool:
    """给顶层窗口补上「出现在任务栏」这一位，返回最后是不是真的带上了。

    背景（2026-10-16 主面板去掉系统标题栏那一条）：overrideredirect 的窗口 Tk 会给它
    打上 WS_EX_TOOLWINDOW —— 代号是「工具窗口」，**不进任务栏**。于是「−」（最小化）
    就成了一条不归路：缩下去之后屏幕上没有任何东西可以点回来。补上 APPWINDOW 之后
    任务栏里有按钮，点一下就能恢复。

    每拍调也没关系：这一位已经在就一个系统调用都不发（Tk 重新映射窗口时可能把它清掉，
    所以调用方会反复核）。
    """
    try:
        hwnd = toplevel_hwnd(widget_root)
        get = _get_long_ptr()
        setl = _set_long_ptr()
        ex = get(hwnd, GWL_EXSTYLE)
        if ex & WS_EX_APPWINDOW:
            return True
        setl(hwnd, GWL_EXSTYLE, ex | WS_EX_APPWINDOW)
        _user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED)
        return bool(get(hwnd, GWL_EXSTYLE) & WS_EX_APPWINDOW)
    except Exception:                      # noqa: BLE001  窗口还没建出来 / 已经被销毁
        return False


# 用户 2026-10-17：「把所有面板的直角换成经典的圆角」。
# 走 DWM 的 DWMWA_WINDOW_CORNER_PREFERENCE（Win11 / build 22000+），不走
# SetWindowRgn —— 理由见 set_round_corners 的说明。
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_DEFAULT = 0        # 跟着系统「圆角 / 直角」那项设置
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2          # 大圆角（资源管理器 / 设置那一档，默认用它）
DWMWCP_ROUNDSMALL = 3     # 小圆角
_dwmapi = ctypes.WinDLL('dwmapi', use_last_error=True)
_dwmapi.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p,
                                          wt.DWORD]
_dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
_dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p,
                                          wt.DWORD]
_dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
try:
    _winmm = ctypes.WinDLL('winmm', use_last_error=True)
except OSError:
    _winmm = None


def get_round_corners(widget_root):
    """读回系统**真的**记在这个窗口上的圆角偏好（读不到返回 None）。

    为什么要有这一条：`set_round_corners` 只按 DwmSetWindowAttribute 的返回值记账 ——
    万一属性号写错、或系统悄悄不认，自己这边一点异常都看不出来。读回来才是真凭据
    （自检第 22 组就是这么钉的）。
    窗口还 withdraw 着 / 已经销毁时系统不认这个句柄（E_HANDLE 0x80070006），
    Win10 上没有这个属性 —— 两种都算「读不到」，返回 None，不当失败。
    """
    try:
        hwnd = toplevel_hwnd(widget_root)
        if not hwnd:
            return None
        out = ctypes.c_int(-1)
        hr = _dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd),
                                           DWMWA_WINDOW_CORNER_PREFERENCE,
                                           ctypes.byref(out), ctypes.sizeof(out))
        if hr != 0:
            return None
        return out.value
    except Exception:                      # noqa: BLE001  Win10 / 窗口还没建出来
        return None


def set_round_corners(widget_root, pref: int = DWMWCP_ROUND) -> bool:
    """把顶层窗口换成 Win11 的 DWM 圆角，返回系统接没接受。

    为什么不走 SetWindowRgn + CreateRoundRectRgn（更老、更常见的做法）：那是按区域
    **裁剪**，边缘不抗锯齿。同一块左上角实测（本机 150% DPI，把角裁下来放大 12 倍）：
        DWM  圆角 -> 86 个过渡像素（平滑）
        区域裁剪  -> 0 个（一格一格的台阶，肉眼能看出锯齿）
    所以圆角用 DWM，锯齿那套只留作参考 —— 见 docs 第 57 节。

    **得等窗口映射出来再设**（实测踩到的坑）：窗口还没映射时调用会返回成功，可
    DwmGetWindowAttribute 读回来还是 0 —— 系统把这一次设的偏好丢了（映射前后
    toplevel_hwnd() 给的句柄也确实不是同一个：本机实测 2233758 -> 映射后 1709512）。
    所以除了建窗那一拍设一次，还要 set_round_corners_on_map() 挂个钩子在映射之后再补
    一次；已经映射着的窗口随时设都行（换尺寸不用重设，这点和 SetWindowRgn 正相反）。

    为什么不像 add_taskbar_button 那样记「设过了」的账：句柄会被系统回收再发出去，按
    句柄记账迟早把「刚建好、复用了老句柄」的新窗口漏掉（DWM 属性跟着窗口走，老窗口
    销毁时一起没了）。一次 DwmSetWindowAttribute 是微秒级的、反复设幂等，不记账更省心。

    实测过：进程用过 -alpha / -transparentcolor 之后窗口是分层的（WS_EX_LAYERED），
    DWM 圆角照样有效（主面板就是这么用的）。
    Win10 上没有这个属性：调用会失败，这里返回 False —— 调用方忽略即可，退回直角，
    其余一切不变。
    """
    try:
        hwnd = toplevel_hwnd(widget_root)
        if not hwnd:
            return False
        want = ctypes.c_int(pref)
        hr = _dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                                          DWMWA_WINDOW_CORNER_PREFERENCE,
                                          ctypes.byref(want), ctypes.sizeof(want))
        return hr == 0
    except Exception:                      # noqa: BLE001  Win10 / 窗口还没建出来
        return False


def set_round_corners_on_map(widget_root, pref: int = DWMWCP_ROUND):
    """挂一个 <Map> 钩子：窗口每被映射出来一次就补设一次圆角（理由见上）。

    Tk 的 <Map> 事件连子控件的那些也会冒到顶层窗口的绑定上（本机实测建一个二级窗口会
    来 6 次），所以只认「事件源就是顶层窗口自己」那一拍 —— 不然一次白白多好几个系统
    调用。
    """
    def _on_map(ev):
        if ev.widget is widget_root:
            set_round_corners(widget_root, pref)
    try:
        widget_root.bind('<Map>', _on_map, add='+')
    except Exception:                      # noqa: BLE001  窗口已经没了
        pass


def set_frosted_glass(widget_root, *, border_color: str = '#3d424d',
                      dark_mode: bool = True) -> bool:
    """开启 Win11 DWM 暗色磨砂外框（暗色沉浸属性 + 1px 灰银冷光描边）。"""
    try:
        hwnd = toplevel_hwnd(widget_root)
        if not hwnd:
            return False
        ok = False
        dark = ctypes.c_int(1 if dark_mode else 0)
        hr_d = _dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark), ctypes.sizeof(dark),
        )
        ok = ok or (hr_d == 0)
        if border_color and isinstance(border_color, str) and border_color.startswith('#') and len(border_color) == 7:
            r = int(border_color[1:3], 16)
            g = int(border_color[3:5], 16)
            b = int(border_color[5:7], 16)
            colorref = ctypes.c_uint32((b << 16) | (g << 8) | r)
            hr_b = _dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), DWMWA_BORDER_COLOR,
                ctypes.byref(colorref), ctypes.sizeof(colorref),
            )
            ok = ok or (hr_b == 0)
        return ok
    except Exception:                      # noqa: BLE001
        return False


def set_timer_resolution(ms: int = 1) -> bool:
    """提升 Windows 多媒体定时器精度，让 Tk 刷新循环不再卡在 15.6ms 节拍。"""
    if _winmm is None:
        return False
    try:
        return _winmm.timeBeginPeriod(ctypes.c_uint(max(1, int(ms)))) == 0
    except Exception:                      # noqa: BLE001
        return False


def clear_timer_resolution(ms: int = 1) -> bool:
    """退出时释放由 set_timer_resolution 申请的系统定时器精度。"""
    if _winmm is None:
        return False
    try:
        return _winmm.timeEndPeriod(ctypes.c_uint(max(1, int(ms)))) == 0
    except Exception:                      # noqa: BLE001
        return False


def set_erase_brush(widget_root, color: str) -> bool:
    """把顶层窗口的**类背景画刷**换成面板底色，返回系统接没接受。

    为什么需要这一条（2026-10-16 用户第二次报「展开收起还是会闪」，连拍 300 帧/秒
    抓出来的）：展开 / 收起要改窗口尺寸，系统会先把整块客户区按**类背景画刷**擦一遍、
    再让子控件各自重画。Tk 给窗口类配的那把刷子在建窗时就定成黑色了（实测擦完那一帧
    是 #000000，而面板底色是 #151517），于是中间这一帧是一整块**纯黑** —— 面板越暗
    越扎眼。换成同色刷子之后，那一帧变成「底色在、字晚一帧」，肉眼基本看不出来。

    每色只建一把刷子、且**类上已经是它就不发系统调用**（_place 每次换尺寸都会调到这里，
    无条件重建就是拿 GDI 对象换内存，一个进程只有 1 万个额度）。

    CreateSolidBrush 收的是 COLORREF = 0x00BBGGRR（**BGR**，不是 RGB），传反了会变成
    另一种颜色。刷子按类共享、系统可能不拷贝它，所以建出来就**不能删**。
    """
    try:
        hwnd = int(widget_root.frame() and toplevel_hwnd(widget_root))
    except Exception:                      # noqa: BLE001  窗口还没建出来 / 已经被销毁
        return False
    brush = _ERASE_BRUSHES.get(color)
    if brush is None:
        try:
            r = int(color[1:3], 16)
            g = int(color[3:5], 16)
            b = int(color[5:7], 16)
            brush = _gdi32.CreateSolidBrush((b << 16) | (g << 8) | r)
        except (ValueError, AttributeError):
            return False
        if not brush:
            return False
        _ERASE_BRUSHES[color] = brush
    try:
        if _get_class_long(hwnd, GCLP_HBRBACKGROUND) == brush:
            return True                    # 已经是它了
        _set_class_long(hwnd, GCLP_HBRBACKGROUND, brush)
        return _get_class_long(hwnd, GCLP_HBRBACKGROUND) == brush
    except Exception:                      # noqa: BLE001
        return False


def _class_long_fn(name_ptr: str, name32: str):
    """取 Set/GetClassLongPtrW（32 位 Python 上这两个 API 不存在，退回 ...LongW）。"""
    fn = getattr(_user32, name_ptr, None) or getattr(_user32, name32)
    fn.restype = ctypes.c_ssize_t
    fn.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    return fn


def _get_class_long(hwnd: int, index: int):
    """读窗口**类**的一个 LONG_PTR（返回值可能是画刷句柄，所以按有符号量返回）。"""
    fn = _class_long_fn('GetClassLongPtrW', 'GetClassLongW')
    if fn is _user32.GetClassLongW:        # 32 位版没有第三个参数
        fn.argtypes = [wt.HWND, ctypes.c_int]
        return fn(ctypes.c_void_p(int(hwnd)), index)
    return fn(ctypes.c_void_p(int(hwnd)), index, 0)


def _set_class_long(hwnd: int, index: int, value: int) -> None:
    """写窗口**类**的一个 LONG_PTR。"""
    fn = _class_long_fn('SetClassLongPtrW', 'SetClassLongW')
    fn(ctypes.c_void_p(int(hwnd)), index, value)


def minimize_window(widget_root) -> bool:
    """把一个 Tk 顶层窗最小化（走 Win32 的 SW_MINIMIZE，不走 Tk 的 iconify）。

    为什么不能用 Tk 的 iconify()：无边框（overrideredirect）的窗口 Tk 直接拒绝 ——
    `TclError: can't iconify ".": override-redirect flag is set`，按钮会变成死的。
    Win32 的 SW_MINIMIZE 照样好使，配合 add_taskbar_button 就能从任务栏点回来。
    """
    try:
        hwnd = toplevel_hwnd(widget_root)
    except Exception:                      # noqa: BLE001
        return False
    return bool(_user32.ShowWindow(ctypes.c_void_p(hwnd), SW_MINIMIZE))


def _exe_name(pid: int) -> str:
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit('\\', 1)[-1]
        return ''
    finally:
        _kernel32.CloseHandle(h)


_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def list_windows() -> list:
    """列出所有可见、有标题的顶层窗口（按面积从大到小）。"""
    out = []

    def _cb(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        x, y, w, h = client_rect(hwnd)
        if w <= 0 or h <= 0:
            return True
        out.append(WindowInfo(int(hwnd), int(pid.value), _exe_name(pid.value),
                              buf.value, (x, y, w, h), is_minimized(int(hwnd))))
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    out.sort(key=lambda w: w.client[2] * w.client[3], reverse=True)
    return out


def find_window(exe: str = None, title: str = None, pid: int = None,
                min_size: tuple = (320, 240)) -> WindowInfo | None:
    """按 进程名 / 标题子串 / pid 找窗口，返回面积最大的那个。

    exe 和 title 都是「包含」匹配，大小写不敏感；exe 的 `.exe` 后缀可写可不写
    （进程名是 `Arknights`，写 `Arknights.exe` 也要能找到）。找不到返回 None。
    """
    best = None
    for w in list_windows():
        if w.minimized:
            continue
        if pid is not None:
            # 明确给了 pid 就只认 pid：这时 exe/title 不该再把窗口过滤掉
            # （比如用 tools/fake_screen.py 造的假窗口是 python.exe）
            if w.pid != int(pid):
                continue
        else:
            if exe:
                # 进程名不带 .exe（任务管理器里是 Arknights），所以两边都剥掉后缀再比
                want = os.path.splitext(exe.lower())[0]
                have = os.path.splitext(w.exe.lower())[0]
                if want and want not in have:
                    continue
            if title and title.lower() not in w.title.lower():
                continue
        if w.client[2] < min_size[0] or w.client[3] < min_size[1]:
            continue
        if best is None or w.client[2] * w.client[3] > best.client[2] * best.client[3]:
            best = w
    return best


def virtual_screen_bounds() -> tuple:
    """多显示器下的虚拟桌面范围 (x, y, w, h)。"""
    gsm = _user32.GetSystemMetrics
    x = gsm(76)   # SM_XVIRTUALSCREEN
    y = gsm(77)
    w = gsm(78)
    h = gsm(79)
    if w <= 0 or h <= 0:
        w, h = gsm(0), gsm(1)
        x = y = 0
    return (x, y, w, h)


def work_area() -> tuple:
    """桌面**可用**区域 (x, y, w, h)：屏幕减去任务栏 / 停靠窗口。

    为什么不用 tk 的 winfo_screenheight：它报的是整块屏幕，任务栏那几十像素也算在
    里面 —— 面板贴底就会被任务栏压住（实测展开态底边落在 1592，屏幕 1600）。
    多显示器时这里返回的是**主屏**的可用区（SPI_GETWORKAREA 的语义）。
    """
    r = wt.RECT()
    ok = _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
    if not ok or r.right <= r.left or r.bottom <= r.top:
        return virtual_screen_bounds()
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def set_click_through(hwnd: int) -> None:
    """给窗口加上「鼠标穿透 + 分层」样式，让它只显示不挡鼠标。"""
    get = _get_long_ptr()
    setl = _set_long_ptr()
    ex = get(hwnd, GWL_EXSTYLE)
    setl(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW)


def is_window(hwnd: int) -> bool:
    """这个句柄现在还是一个活着的窗口吗？

    为什么置顶那条链路需要它：播放器切全屏 / 换下一段视频时会**重建窗口**，旧句柄
    当场失效（SetWindowPos 会失败，或者更糟 —— 句柄被系统回收给了别的窗口）。
    每拍先问一句，就能把「窗口换了」和「窗口被别人盖住了」分开报。
    """
    return bool(_user32.IsWindow(ctypes.c_void_p(int(hwnd))))


def is_topmost(hwnd: int) -> bool:
    """这个窗口现在**还是**置顶的吗（读 WS_EX_TOPMOST 标记）。

    为什么置顶那条链路要问这一句：SetWindowPos(HWND_TOPMOST) 除了「打上标记」，还会
    顺手把窗口抬到**置顶层的最上面**。每 0.7 秒无条件来一次（旧写法），全屏播放器就
    会盖住我们的面板一下、再被我们抢回来 —— 用户看到的就是「窗口会闪」。
    先问一句：标记还在就一个系统调用都不发（稳态零闪烁）；只有播放器切全屏 / 换视频
    **重建了窗口**（新窗口不带这个标记）才真去钉一次。
    """
    get = _get_long_ptr()
    return bool(get(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)


def set_topmost(hwnd: int, on: bool = True) -> bool:
    """把一个窗口钉到最上层（on=False 恢复原样）。返回系统有没有接受。

    为什么「读窗口」这条链路需要它：抓屏只能取到**屏幕上真实显示**的像素（见模块开头
    第 2 条）—— 目标窗口一旦被别的窗口盖住一角，盖住的那块读到的就是别人的画面。
    费用条在右下角、按钮在右上角，被盖住就等于整条链路瞎了。

    只改 Z 序、不挪窗口、不改大小、也不抢焦点（SWP_NOACTIVATE）：用户把录屏窗口摆在
    哪儿就还在哪儿，只是压在最上面。HWND_TOPMOST = -1、HWND_NOTOPMOST = -2，
    在 64 位下必须按**全宽 -1/-2** 传（c_void_p(-1)），传成 32 位的 0xFFFFFFFF 不是同一个值。
    """
    flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    return bool(_user32.SetWindowPos(ctypes.c_void_p(int(hwnd)),
                                     ctypes.c_void_p(-1 if on else -2),
                                     0, 0, 0, 0, flags))


def top_level(hwnd: int) -> int:
    """把任意窗口句柄换成它所在的那个**顶层窗口**。

    为什么需要：Tk 的 winfo_id() 给的是里面的 TkChild 客户窗口（实测 class=TkChild），
    真正带标题栏 / 边框、也在窗口管理器里排 Z 序的是它父窗口（class=TkTopLevel）。
    要动 Z 序就得动顶层那一个 —— 动 TkChild 只会把客户区从边框里挪开。
    """
    _user32.GetAncestor.restype = ctypes.c_void_p
    _user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    return int(_user32.GetAncestor(ctypes.c_void_p(int(hwnd)), GA_ROOT) or 0)


def raise_window(hwnd: int) -> bool:
    """把窗口抬到**它所在那一层**的最上面（不动大小 / 位置，也不抢焦点）。

    为什么「读窗口」这条链路要用它抬**自己**：置顶是一个「层」的概念，同一层里最后被
    抬起来的那个在最上面。我们每 0.7 秒把目标窗口 SetWindowPos(HWND_TOPMOST) 一次
    抬起来的那个在最上面。目标窗口一旦被重新钉上置顶（那一下会把它抬到置顶层最上面），
    就会顺势压到我们面板上面 —— 面板被盖住，用户根本读不到数。所以钉完目标要顺手把
    面板再抬一次：目标在最上层（不会被动地窗盖住），面板在目标之上（用户看得见）。
    2026-10-11 起这一步只在「目标真的丢了置顶标记」时才走（见 ui.MonitorApp._keep_pin），
    平时一次都不发 —— 那一抬一抢本身就是用户报的「窗口会闪」。

    HWND_TOP = 0：放在自己那一层的最上面，**不改变**「是不是置顶」。
    """
    flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    return bool(_user32.SetWindowPos(ctypes.c_void_p(int(hwnd)),
                                     ctypes.c_void_p(0), 0, 0, 0, 0, flags))


def is_above(a: int, b: int) -> bool:
    """窗口 a 在窗口 b **上面**吗（沿桌面 Z 序走，先撞到谁就是谁在上面）。

    为什么置顶那条链路要问这一句（第 44 轮的真 bug）：把目标钉成置顶层之后，**目标自己**
    再被激活一次（用户点一下播放器 = 它切前台），系统就把它抬到**置顶层的最上面** ——
    那一刻我们自己的面板 / 取景器被压到视频下面去了。而「WS_EX_TOPMOST 标记还在」这条
    判据看不见这件事（标记确实还在），于是 _keep_pin 一个动作都不做，面板再也回不来：
    用户看到的就是「置顶没用」。实测（真 VLC 窗口 1378x844，见 docs 第 44 节）：

        钉完      VLC rank=17、面板 rank=13   （面板在上面，对的）
        点一下 VLC  VLC rank=14、面板 rank=17   （面板被压下去了）
        之后 189 拍  set_topmost 一次都没发     （标记还在，没人发现面板被压住）

    实现为什么不是 GetWindow(GW_HWNDPREV) 一个个往上数：那要沿链表走很多步，而这里
    只要「谁先出现」。从最顶上那个窗往下走，撞到 a 就是 a 在上面、撞到 b 就是 b 在上面；
    两边都没撞到（句柄已经不在列表里）返回 False（和「查不到」一个口径）。

    注：GW_HWNDNEXT 这条链表是**整个窗口管理器**的 Z 序（顶层窗后面紧跟着它的子窗），
    所以拿两个顶层窗的句柄来比是对的。
    """
    want_a, want_b = int(a), int(b)
    _user32.GetTopWindow.restype = ctypes.c_void_p
    _user32.GetTopWindow.argtypes = [ctypes.c_void_p]
    _user32.GetWindow.restype = ctypes.c_void_p
    _user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    h = _user32.GetTopWindow(None)
    n = 0
    while h and n < 40000:                     # 兜个底，别在坏掉的环境里转圈
        v = int(h)
        if v == want_a:
            return True
        if v == want_b:
            return False
        h = _user32.GetWindow(ctypes.c_void_p(v), GW_HWNDNEXT)
        n += 1
    return False


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wt.DWORD), ('biWidth', ctypes.c_long), ('biHeight', ctypes.c_long),
        ('biPlanes', wt.WORD), ('biBitCount', wt.WORD), ('biCompression', wt.DWORD),
        ('biSizeImage', wt.DWORD), ('biXPelsPerMeter', ctypes.c_long),
        ('biYPelsPerMeter', ctypes.c_long), ('biClrUsed', wt.DWORD),
        ('biClrImportant', wt.DWORD),
    ]


class _RGBQUAD(ctypes.Structure):
    _fields_ = [('rgbBlue', ctypes.c_ubyte), ('rgbGreen', ctypes.c_ubyte),
                ('rgbRed', ctypes.c_ubyte), ('rgbReserved', ctypes.c_ubyte)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', _BITMAPINFOHEADER), ('bmiColors', _RGBQUAD * 1)]


class _Surface:
    """一块 32bpp、自上而下的 DIB（内存位图），绑定到一块内存 DC。"""

    def __init__(self, screen_dc, w: int, h: int):
        bi = _BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h          # 负号 = 自上而下，行序和 numpy 一致
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0      # BI_RGB
        bits = ctypes.c_void_p()
        self.dc = _gdi32.CreateCompatibleDC(screen_dc)
        self.bmp = _gdi32.CreateDIBSection(self.dc, ctypes.byref(bi), DIB_RGB_COLORS,
                                           ctypes.byref(bits), None, 0)
        if not self.bmp:
            _gdi32.DeleteDC(self.dc)
            raise OSError('CreateDIBSection 失败')
        self._old = _gdi32.SelectObject(self.dc, self.bmp)
        self._buf = (ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)
        self.arr = np.frombuffer(self._buf, dtype=np.uint8).reshape(h, w, 4)  # BGRA
        self.w, self.h = w, h

    def free(self) -> None:
        # 幂等：close() 和 __del__ 可能先后都走到这里，重复 DeleteObject 会踩坏
        # 别的 GDI 对象（句柄回收后可能被系统复用）。
        if getattr(self, '_freed', False):
            return
        self._freed = True
        _gdi32.SelectObject(self.dc, self._old)
        _gdi32.DeleteObject(self.bmp)
        _gdi32.DeleteDC(self.dc)
        self.arr = None
        self._buf = None


class ScreenGrabber:
    """按矩形抓屏。相同尺寸复用同一块 DIB，避免每帧分配内存。

    典型开销（本机 2560x1600 @150% 缩放，实测）：
        240x17    3.3ms      420x1212   5.5ms
    可以看出开销几乎与面积无关、主要是每次调用的固定成本 —— 所以要**合并成一次抓取**。
    """

    def __init__(self):
        self._screen = _user32.GetDC(None)
        if not self._screen:
            raise OSError('GetDC(NULL) 失败')
        self._surfaces = {}

    def _surface(self, w: int, h: int) -> _Surface:
        s = self._surfaces.get((w, h))
        if s is None:
            s = _Surface(self._screen, w, h)
            self._surfaces[(w, h)] = s
        return s

    def grab_bgra(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        """抓屏幕矩形，返回 (h, w, 4) 的 BGRA 数组（拷贝，调用方可以留着）。"""
        s = self._surface(w, h)
        if not _gdi32.BitBlt(s.dc, 0, 0, w, h, self._screen, x, y, SRCCOPY):
            raise OSError('BitBlt 失败：%dx%d @(%d,%d)' % (w, h, x, y))
        return s.arr.copy()

    def grab_rois(self, x: int, y: int, w: int, h: int, rel_rects, *,
                  bgra: bool = False) -> list:
        """一次 BitBlt 后直接从 DIB 视图切出多个相对 ROI，避免拷贝整块外接矩形。

        rel_rects: 列表，每项为 (rx, ry, rw, rh)，相对于 (x, y) 的偏移。
        bgra=False 时直接转灰度返回；bgra=True 时返回各 ROI 的 BGRA 独立拷贝。
        """
        s = self._surface(w, h)
        if not _gdi32.BitBlt(s.dc, 0, 0, w, h, self._screen, x, y, SRCCOPY):
            raise OSError('BitBlt 失败：%dx%d @(%d,%d)' % (w, h, x, y))
        out = []
        arr = s.arr
        for rx, ry, rw, rh in rel_rects:
            patch = arr[ry:ry + rh, rx:rx + rw]
            out.append(patch.copy() if bgra else to_gray(patch))
        return out

    def close(self) -> None:
        surfaces = getattr(self, '_surfaces', {})
        self._surfaces = {}
        for s in surfaces.values():
            s.free()
        screen = getattr(self, '_screen', None)
        self._screen = None
        if screen:
            _user32.ReleaseDC(None, screen)

    def __del__(self):
        # 兜底：LiveMonitor.set_layout / _on_error 会把旧抓屏器直接换成 None。
        # 以前没有这一步，那些 DIB（2560x1600 下约 2 MB）和 GDI 句柄就永久漏掉；
        # 抓屏连续失败时每拍换一个，几十秒就能把 GDI 句柄吃光。
        try:
            self.close()
        except Exception:                    # noqa: BLE001  解释器退出时 DLL 可能已卸载
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def to_gray(bgra: np.ndarray) -> np.ndarray:
    """BGRA -> 灰度，权重和 ffmpeg 的 format=gray（BT.601）对齐。

    离线链路（ffmpeg）和实时链路（抓屏）必须用同一套灰度定义，否则
    特征模块里的灰度阈值（填充 255 / 满费 146 / 过渡 88）就对不上。
    """
    b = bgra[:, :, 0].astype(np.uint16)
    g = bgra[:, :, 1].astype(np.uint16)
    r = bgra[:, :, 2].astype(np.uint16)
    return ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)


# ---- 给 ctypes 补上 64 位下容易出错的函数签名 ----
_user32.GetDC.restype = wt.HDC
_user32.GetDC.argtypes = [wt.HWND]
_user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
_user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.GetWindowTextLengthW.argtypes = [wt.HWND]
_user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_user32.IsIconic.argtypes = [wt.HWND]
_user32.EnumWindows.argtypes = [_WNDENUMPROC, wt.LPARAM]
_gdi32.CreateCompatibleDC.restype = wt.HDC
_gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi32.CreateDIBSection.restype = wt.HANDLE
_gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(_BITMAPINFO), wt.UINT,
                                    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
_gdi32.SelectObject.restype = wt.HANDLE
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
_gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
_gdi32.DeleteObject.argtypes = [wt.HANDLE]
_gdi32.DeleteDC.argtypes = [wt.HDC]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR,
                                                 ctypes.POINTER(wt.DWORD)]
_kernel32.CloseHandle.argtypes = [wt.HANDLE]


# ---- 游戏设置（注册表）----
#
# 明日方舟 PC 端把画质设置存成注册表里的一个 UTF-8 JSON 字节数组，键名固定前缀是
# common_setting，后面跟一个随安装变化的哈希 —— 所以只能按前缀找，不能写死键名。
# 里面有两个我们关心的字段：
#     resolutionSetting.{width,height,isFullScreen,isBorderless}   窗口/分辨率
#     uiScaler                                                     游戏内「UI 缩放」0..1

ARK_REG_PATH = r'Software\Hypergryph\Arknights'
ARK_REG_PATHS = (
    ARK_REG_PATH,
    r'Software\Hypergryph\ArknightsBilibili',
    r'Software\YoStarEN\Arknights',
    r'Software\YoStarJP\Arknights',
    r'Software\YoStarKR\Arknights',
)
ARK_SETTING_PREFIX = 'common_setting'


def arknights_settings() -> dict:
    """读游戏设置 JSON。读不到（没装、换机器、无权限）返回空 dict，调用方必须容错。"""
    import json
    import winreg
    for reg_path in ARK_REG_PATHS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
                index = 0
                while True:
                    try:
                        name, value, _ = winreg.EnumValue(key, index)
                    except OSError:
                        break
                    index += 1
                    if not name.startswith(ARK_SETTING_PREFIX):
                        continue
                    if isinstance(value, bytes):
                        text = value.decode('utf-8', 'ignore').rstrip('\x00')
                    elif isinstance(value, str):
                        text = value
                    else:
                        continue
                    try:
                        data = json.loads(text)
                    except ValueError:
                        continue
                    if isinstance(data, dict) and 'resolutionSetting' in data:
                        return data
        except OSError:
            continue
    return {}


def arknights_ui_scaler() -> float:
    """游戏内「UI 缩放」（0..1）。读不到就按 1.0（= 不影响 ROI 距离）。

    为什么需要它：UI 缩放只改变 HUD 元素到右边缘/下边缘的距离，元素本身大小不变，
    所以它只该乘在「距右/距底」上（见 geometry.ui_edge_scale）。
    """
    value = arknights_settings().get('uiScaler')
    try:
        scaler = float(value)
    except (TypeError, ValueError):
        return 1.0
    if scaler != scaler:      # nan
        return 1.0
    return min(1.0, max(0.0, scaler))
