"""实时链路：抓屏 -> 特征 -> 计数器。

和离线链路（capture.py + cli.py）共用 features / state / geometry，唯一区别是帧从
屏幕来。这样「读条逻辑」只有一份，离线验证过的结论可以直接用到实时上。

一个采样周期做四件事：
    1. 找到游戏窗口，取客户区矩形（窗口动了/缩放了要重新取）
    2. 一次 BitBlt 抓「三个 ROI 的外接矩形」
    3. 在内存里切出三个 ROI、转灰度、提特征
    4. 喂给 state.Counter 得到这一拍的逻辑帧增量

读不到画面时（窗口最小化、找不到、太小）**不猜测**：调 Counter.resync() 重新起锚，
并且把这段时间单独记在 stats.unreadable_s 里，让用户知道总帧数是不完整的。
"""

from __future__ import annotations

import csv
import ctypes
import os
import threading
import time
import traceback
from dataclasses import dataclass, replace

import numpy as np

from .features import (RoiMemo, fill_run, read_bar, read_pause, read_sign,
                       read_speed)
from .geometry import UI_SCALER_DEFAULT, Layout, Rect, layout_for, union_rect
from .cost_rate import RateEstimator
from .engine import ClockFirstCounter
from .log import get_logger
from .settings import DEFAULT_FRAMES_PER_COST, negative_override, parse_negative
from .state import CSV_HEADER, LOGICAL_FPS, Counter, FrameResult
from .win32 import (ScreenGrabber, WindowInfo, arknights_ui_scaler, client_rect,
                    find_window, is_minimized, to_gray)

_log = get_logger(__name__)


def _default_build_layout(w: int, h: int) -> Layout:
    """没显式传 build_layout 时的兜底：按注册表里的「UI 缩放」算 ROI。"""
    return layout_for(w, h, arknights_ui_scaler())


# ---- 费用条 ROI 左端吸附（在线） ----
# 为什么必须有：read_bar 的 fill 是「ROI 左端起、到最右那个白像素」的宽度，而合成模型
# （synthesis.synthesized_width）认的是「条槽左端起」。规则推出来的 ROI 左端（layout_for）
# 实测比条槽左端偏几个像素 —— 实测一段 1440p 录像偏 5px，120 帧/费那一档就是 2.5 帧：
# 起锚相位、每个周期的帧数全跟着偏，用户报的「119 帧只有 117 帧」「第 6 帧开始识别却
# 记成第 4 帧」「一费 61~62 帧」都是它。录像链路早在 capture.snap_bar_left 里吸过，
# 实时（PC）链路一直是规则直接给的 —— 这里补上同一套判据。
SNAP_LPAD = 40      # 往左多看这么多列（= 允许的最大回移量）
SNAP_MAX = 24       # 偏移超过这么多像素就不敢吸（多半框错地方了）
SNAP_MIN_RUN = 6    # 白块短于这么多列当噪声
SNAP_FRAMES = 6     # 一次吸附最多抓几拍等白块出现
SNAP_EVERY = 8      # 采样循环里每隔多少拍试一次（没读到白块就下拍再来）

# 采样线程优先级：正常优先级。避免在游戏/录屏高负载时因 below-normal 遭遇
# Windows 调度饥饿，产生 50~80ms 抓屏抖动而整段跨过 16.7ms/33.3ms 单帧步进。
THREAD_PRIORITY_NORMAL = 0


@dataclass
class LiveUpdate:
    """一次采样的结果快照，供界面显示。"""
    t: float                                  # 相对开始时刻的秒数
    result: FrameResult | None                # 读到画面时才有
    bar_img: np.ndarray | None                # 三个 ROI 的灰度图（界面预览用）
    pause_img: np.ndarray | None
    speed_img: np.ndarray | None
    grab_ms: float
    note: str
    readable: bool


@dataclass
class LiveStats:
    samples: int = 0
    hz: float = 0.0
    grab_ms: float = 0.0
    unreadable_s: float = 0.0
    resyncs: int = 0
    rows: int = 0
    # 相邻两次「抓屏那一刻」的间隔。1 倍速下一个逻辑帧只有 33.3ms，采样间隔一旦超过它，
    # 就有可能整帧没被采到 —— 表现是「某一帧不读、下一帧一次 +2」（用户报的
    # 「第 0 帧不读、第一帧补了两帧」）。所以这个数必须露出来，漏帧才有据可查。
    gap_ms: float = 0.0
    gap_max_ms: float = 0.0
    # 采样循环的心跳：每转一圈 +1，**不管这一拍读没读到画面**。界面靠它区分
    # 「游戏暂停所以数字不动」和「采样线程已经死了」——后者以前是看不出来的。
    ticks: int = 0
    # 循环里被兜住的异常（见 run）。有控制台时会打完整调用栈，这里留最近一条给界面，
    # 因为打包后用 pythonw.exe 跑**根本没有控制台**，不给界面看就彻底静默了。
    errors: int = 0
    last_error: str = ''
    last_error_t: float = 0.0


def _set_normal_thread_priority() -> None:
    """保持采样线程为正常优先级，避免高负载下调度饥饿；失败就算了（不是致命问题）。"""
    try:
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.GetCurrentThread.restype = ctypes.c_void_p
        k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        k32.SetThreadPriority.restype = ctypes.c_int
        k32.SetThreadPriority(k32.GetCurrentThread(), THREAD_PRIORITY_NORMAL)
    except Exception:                        # noqa: BLE001
        pass


def _manual_cost_rate(spec):
    """把 cost_rate 的取值解析成「一费几个逻辑帧」；auto / 空 -> None（= 自动识别）。"""
    if spec is None:
        return None
    if isinstance(spec, (int, float)):
        return float(spec) if spec > 0 else None
    text = str(spec).strip().lower()
    if text in ('', 'auto', 'off', 'none'):
        return None
    try:
        v = float(text)
    except ValueError:
        return None
    return v if v > 0 else None


class LiveMonitor:
    """实时监视一个游戏窗口，维护全局逻辑帧计数。

    线程模型：run() 在后台线程里跑采样循环，latest / stats 随时可读（GIL 下赋值是原子的，
    只做「读最新值」的界面不需要加锁）。
    """

    # 采样线程多久没有心跳就判「停了」（界面读这个值，见 ui.STALL_WARN_S 的说明）。
    # 实时链路 120Hz，1 秒足够；录像链路一拍可能喂很久（全速 / 大跨度倒带），
    # 覆盖成更大的值，否则「全速跑完整段」那一下会被当成采样线程死了。
    stall_warn_s = 1.0

    def __init__(self, layout: Layout = None, *, exe: str = 'Arknights.exe',
                 title: str = None, pid: int = None, rate: float = 120.0,
                 templates=(), csv_path: str = None, build_layout=None,
                 cost_rate=DEFAULT_FRAMES_PER_COST, ui_scaler: float = None,
                 negative: str = 'auto', engine: str = 'clock_first'):
        self.exe = exe
        self.title = title
        self.pid = pid
        self.rate = float(rate)
        self.engine = str(engine or 'clock_first')
        self.templates = list(templates)
        self.build_layout = build_layout or _default_build_layout
        # None = 用注册表里的游戏 UI 缩放（和 _default_build_layout 同一个来源）
        if ui_scaler is None:
            try:
                ui_scaler = arknights_ui_scaler()
            except Exception:
                ui_scaler = UI_SCALER_DEFAULT
        self.ui_scaler = ui_scaler
        self.window: WindowInfo | None = None
        self.layout: Layout | None = None
        self.counter: Counter | None = None
        self.latest: LiveUpdate = LiveUpdate(0.0, None, None, None, None, 0.0, '未开始', False)
        self.stats = LiveStats()
        self.rows: list = []
        self.keep_rows = False     # True 时把每帧结果留在内存里（导出用）
        self.manual_pause = False  # 「暂停计数」开关（手动，给测试用）
        # 回费速率：默认为手工档「一费几个逻辑帧」（30 = 1 秒 1 费，60 = 回费 -50%，
        # 120 = -75%）。给 'auto' 才开自动识别（见 cost_rate.py），那是可选功能：
        # 认错档会让绝对帧号整段漂移，所以默认不认。
        self.cost_rate = cost_rate
        # 局内负费：'auto' 按画面判（费用数字左边的减号），'on' / 'off' 强制。
        # 默认 auto —— 这一档错了整段就是 2 倍偏差，所以手动档只当兜底（见 settings）。
        self.negative_mode = parse_negative(negative)
        self.rate_est = None       # 自动识别器（手工指定速率时是 None）
        self.rate_estimate = None  # 最近一次识别结果（界面显示用）
        self._rate_locked = False  # 已经认准过速率就不再改（防两段样本来回翻）
        self._csv_path = csv_path
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._t0 = time.perf_counter()
        self._idx = 0
        self._hz_window = []
        self._gap_window = []          # 最近 1 秒左右的采样间隔（毫秒）
        self._last_grab_t = None
        self._grabber = None
        self._union = None
        self._last_window_scan = 0.0
        self._unreadable_since = None
        # 费用条 ROI 左端还没吸附过：规则算出来的布局在被采样循环用起来之前，
        # 会先按画面里的白块起点校一次左端（见 snap_bar_left）。
        self._snap_pending = True
        self._snap_try = 0
        self.snap_note = ''
        # 暂停键 / 倍速键是**离散分类**：同一块像素没变就沿用上一拍结论（见
        # features.RoiMemo）。费用条不缓存 —— 它的 fill 是连续量。
        self._pause_memo = RoiMemo()
        self._speed_memo = RoiMemo()
        for lay in ([layout] if layout is not None else []):
            self.set_layout(lay)

    # ---------- 布局 / 计数 ----------

    def set_layout(self, layout: Layout, keep_elapsed: bool = True) -> None:
        """换布局（窗口缩放、人工校准后）。会重建外接矩形和计数器。"""
        with self._lock:
            layout.validate()
            # 只留引用，最后一并 adopt 过去：**不能只搬 elapsed**，理由见 Counter.adopt
            old = self.counter if keep_elapsed else None
            manual = _manual_cost_rate(self.cost_rate)
            self.layout = layout
            # 减号扫描框也一起框进外接矩形：它落在「条到按钮」这条竖直带里，
            # 实测（1905x1085）外接矩形一点没变，等于白捡（见 geometry.sign_rect）。
            self._union = union_rect([layout.bar, layout.pause, layout.speed, layout.sign])
            counter_cls = ClockFirstCounter if self.engine == 'clock_first' else Counter
            self.counter = counter_cls(layout.model_bar_w, fps=max(1.0, self.rate or 60.0),
                                       frames_per_cost=manual or DEFAULT_FRAMES_PER_COST,
                                       bar_width_frac=layout.bar_width_f, visible_w=layout.bar.w)
            if old is not None:
                self.counter.adopt(old)
            self.counter.resync()
            self.counter.set_manual_pause(self.manual_pause)
            self.counter.set_negative_override(negative_override(self.negative_mode))
            self._apply_cost_rate()
            # 外接矩形变了，之前按尺寸缓存的 DIB 不再需要（ScreenGrabber 自己按尺寸复用）。
            # 必须 close，不能只把引用置 None：DIB / GDI 句柄不是 Python 管的，丢了引用
            # 也不会自己还给系统（实测一个抓屏器漏 3 个 GDI + 约 2 MB）。
            self._close_grabber()
            # 换 ROI = 旧结论作废（像素虽然会变，但形状/尺寸也可能变，直接清掉更稳）
            for memo in (getattr(self, '_pause_memo', None),
                         getattr(self, '_speed_memo', None)):
                if memo is not None:
                    memo.clear()

    def snap_bar_left(self, layout: Layout, win: WindowInfo,
                      tries: int = SNAP_FRAMES) -> tuple:
        """把费用条 ROI 的左端吸到白块起点，返回 (新 layout, 说明)。

        判据和 read_bar / features.fill_run 完全一致（逐列中位数 + 最长连续白），量到的
        那一列就是读数以后会用的那一列。条这一拍没画出来（空条 / 满费 / 不在关卡里）时
        返回原 layout 和空说明 —— 调用方下一拍再试。

        只挪左端：条的右端（= x + w）保持不动；挪完不足模型宽度时按模型宽度补足，
        这样 visible_w 不会小于合成模型的满值、尾部那几帧不会因为裁剪而分不出来。
        bar_width_frac（模型里那个「条槽多宽」）一个字都不改 —— 误差是整块平移，
        不是条被切窄。
        """
        if self._grabber is None:
            self._grabber = ScreenGrabber()
        band0, band1 = layout.bar_band
        h = band1 - band0 + 1
        x0 = max(0, layout.bar.x - SNAP_LPAD)
        lpad = layout.bar.x - x0
        w = min(layout.width - x0, layout.bar.w + lpad)
        cx, cy = win.client[0], win.client[1]
        left = None
        for _ in range(max(1, int(tries))):
            bgra = self._grabber.grab_bgra(cx + x0, cy + layout.bar.y + band0, w, h)
            row = np.median(to_gray(bgra), axis=0).astype(np.int16)
            run = fill_run(row)
            if run is not None and (run[1] - run[0] + 1) >= SNAP_MIN_RUN:
                left = x0 + int(run[0])
                break
        if left is None:
            return layout, ''
        shift = left - layout.bar.x
        if shift == 0:
            return layout, '费用条 ROI 左端已对齐白块起点'
        if abs(shift) > SNAP_MAX:
            return layout, ('费用条 ROI 左端离白块起点 %dpx（太大，不敢吸）' % shift)
        x_new = layout.bar.x + shift
        w_new = max(layout.bar.w - shift, layout.model_bar_w)
        if x_new < 0 or x_new + w_new > layout.width or w_new < 4:
            return layout, ''
        bar = Rect(x_new, layout.bar.y, w_new, layout.bar.h)
        return (replace(layout, bar=bar),
                '费用条 ROI 左端按白块起点吸附 %+dpx（x %d -> %d，宽 %d -> %d）'
                % (shift, layout.bar.x, x_new, layout.bar.w, w_new))

    def set_cost_rate(self, spec) -> float:
        """改回费速率：数字 = 手工档（一费几个逻辑帧）；'auto' = 开自动识别。

        已经数出来的像素帧会按新旧速率比例换算（见 Counter.set_frames_per_cost），
        所以中途改档不会让绝对帧号从头偏掉。返回此刻生效的「一费几个逻辑帧」。
        """
        self.cost_rate = spec
        self._apply_cost_rate()
        if self.counter is not None:
            return self.counter.frames_per_cost
        return _manual_cost_rate(spec) or DEFAULT_FRAMES_PER_COST

    @property
    def rate_locked(self) -> bool:
        """速率是不是已经定下来了（手工档恒为 True；auto 认准后变 True）。"""
        return bool(self._rate_locked)

    def _apply_cost_rate(self) -> None:
        """把 self.cost_rate 落到 Counter 上（换布局、改设置都走这里）。"""
        manual = _manual_cost_rate(self.cost_rate)
        if manual:
            # 手工档：没有可认的，直接换档
            if self.counter is not None:
                self.counter.set_frames_per_cost(manual)
                if hasattr(self.counter, 'set_calibration_enabled'):
                    self.counter.set_calibration_enabled(True)
            self.rate_est = None
            self._rate_locked = True
        else:
            # 'auto'：认出来之前先按 30 占位，且禁用费用条校准以纯挂钟运行，
            # 防止 60/120 帧慢档在锁定前被默认 30 档的相位模型错误刹车。
            if self.counter is not None:
                self.counter.set_frames_per_cost(DEFAULT_FRAMES_PER_COST)
                if hasattr(self.counter, 'set_calibration_enabled'):
                    self.counter.set_calibration_enabled(False)
            lay = self.layout
            self.rate_est = (None if lay is None else
                             RateEstimator(lay.model_bar_w, lay.bar_width_f, lay.bar.w))
            self._rate_locked = False
        self.rate_estimate = None

    def set_manual_pause(self, on: bool) -> None:
        """开关「暂停计数」：数字按住不动，方便对着游戏逐段核对。"""
        with self._lock:
            self.manual_pause = bool(on)
            if self.counter is not None:
                self.counter.set_manual_pause(self.manual_pause)

    def _track_cost_rate(self, bar, *, neg: bool = False) -> None:
        """顺手认回费速率：认准了就换 Counter 的 required（并把已数的帧按比例换算）。

        为什么认准了才换、而且只换一次：认错档位比不认更糟 —— 差一档会让绝对帧号
        整段漂移，打轴器要的正是绝对帧号。所以只在置信度 high 时换，换过就锁住
        （两段样本可能给出略有出入的估计，来回翻会毁掉帧号）。
        """
        if self.rate_est is None or self._rate_locked:
            return
        est = self.rate_est.feed(bar.fill, bar.state, neg=neg, occluded=bar.occluded)
        self.rate_estimate = est
        if est.conf == 'high' and est.frames_per_cost:
            if abs(est.frames_per_cost - self.counter.frames_per_cost) > 1e-9:
                self.counter.set_frames_per_cost(est.frames_per_cost)
            if hasattr(self.counter, 'set_calibration_enabled'):
                self.counter.set_calibration_enabled(True)
            self._rate_locked = True

    def toggle_manual_pause(self) -> bool:
        self.set_manual_pause(not self.manual_pause)
        return self.manual_pause

    def reset(self) -> None:
        """清零计数（不清空已写出的 CSV）。"""
        with self._lock:
            if self.rate_est is not None:
                self.rate_est.reset()
            self.rate_estimate = None
            if not _manual_cost_rate(self.cost_rate):
                self._rate_locked = False
            self._t0 = time.perf_counter()
            self._idx = 0
            self._hz_window.clear()
            self.stats.unreadable_s = 0.0
            self.stats.resyncs = 0
            if self.layout:
                self.set_layout(self.layout, keep_elapsed=False)
            if self.counter is not None:
                # 清零 = 「从这一刻起从 0 开始数」。下一次起锚只补清零**之后**才走的帧，
                # 所以要把「清零这一刻条画到第几帧」交给计数器：万一清零时条还是空的
                # （本费第 0 帧），清零之后走到「第一个像素」那 1 帧就必须记，
                # 否则整段帧号从此差 1（用户报的「第零帧到第一帧记不到」）。
                last = self.latest.result
                fill = int(last.fill) if last is not None else None
                self.counter.mark_zero_start(fill)
                # 清零后「满条次数 / 上一个条空位置」也从 0 重新算。
                self.counter.reset_cycle_stats()
            self.rezero_latest()

    def rezero_latest(self) -> None:
        """把缓存读数（latest.result）里的帧号按回 0。

        为什么清零必须连这一份一起改：面板上那个大数字读的是 `latest.result.elapsed`，
        而 `latest` **只在「这一拍真读到画面」时才刷新**（video.py 暂停那一拍、窗口链路
        还没点开始计数、点了停止计数 —— 这三种情况下这一拍永远不来）。于是清零只改了
        计数器，面板还挂着清零前的数字，用户看到的就是「清零没用 / 要等开始计数才生效」。

        只动帧号（idx / delta / elapsed / elapsed_f），条宽 / 状态 / 模式照旧 ——
        那些是"这一刻画面长什么样"，与第几帧无关。
        """
        upd = self.latest
        if upd is None or upd.result is None:
            return
        res = upd.result
        if not (res.idx or res.delta or res.elapsed or res.elapsed_f):
            return
        self.latest = replace(upd, result=replace(res, idx=0, delta=0, elapsed=0,
                                                 elapsed_f=0.0))

    # ---------- 采样 ----------

    def _resolve_window(self) -> WindowInfo | None:
        w = self.window
        if w is not None:
            x, y, cw, ch = client_rect(w.hwnd)
            if cw > 0 and ch > 0:
                w = WindowInfo(w.hwnd, w.pid, w.exe, w.title, (x, y, cw, ch), is_minimized(w.hwnd))
                self.window = w
                return w
        now = time.perf_counter()
        if now - self._last_window_scan < 1.0:
            return None
        self._last_window_scan = now
        self.window = find_window(exe=self.exe, title=self.title, pid=self.pid)
        return self.window

    def _sample(self) -> LiveUpdate:
        with self._lock:
            return self._sample_locked()

    def _sample_locked(self) -> LiveUpdate:
        self._idx += 1
        # 时间戳先算好：下面几条「读不到画面」的早退分支也要用它
        # （之前这里是未定义变量，窗口一最小化就 NameError，采样线程直接死掉）
        t = time.perf_counter() - self._t0

        win = self._resolve_window()
        if win is None:
            return self._unreadable(t, '找不到游戏窗口')
        if win.minimized:
            return self._unreadable(t, '窗口已最小化')
        x, y, w, h = win.client
        if w < 320 or h < 240:
            return self._unreadable(t, '窗口太小 (%dx%d)' % (w, h))

        if self.layout is None or (w, h) != (self.layout.width, self.layout.height):
            self.set_layout(self.build_layout(w, h))
            self._snap_pending = True
        if self._snap_pending:
            last_res = self.latest.result if self.latest is not None else None
            last_bar_state = last_res.bar_state if last_res is not None else ''
            # 满费态或未进关待机态（黑屏/加载）无白条可吸，避免无效同步 BitBlt
            if (last_res is None or last_res.mode != 'idle') and last_bar_state not in ('MAX', 'MAX_FADE'):
                snap_interval = SNAP_EVERY * 4 if last_bar_state == 'EMPTY' else SNAP_EVERY
                self._snap_try += 1
                if self._snap_try >= snap_interval:
                    self._snap_try = 0
                    # 在线采样路径单拍只试 1 帧，避免同步连抓多帧造成 30~50ms 抖动
                    snapped, why = self.snap_bar_left(self.layout, win, tries=1)
                    if why:
                        self.snap_note = why
                        self._snap_pending = False
                    if snapped is not self.layout:
                        self.set_layout(snapped)

        if self._grabber is None:
            self._grabber = ScreenGrabber()
        lay = self.layout
        u = self._union
        t_grab = time.perf_counter()
        rel_rects = [
            (r.x - u.x, r.y - u.y, r.w, r.h)
            for r in (lay.bar, lay.pause, lay.speed, lay.sign)
        ]
        if hasattr(self._grabber, 'grab_rois'):
            bar_bgra, pause_bgra, speed_bgra, sign_bgra = self._grabber.grab_rois(
                x + u.x, y + u.y, u.w, u.h, rel_rects, bgra=True
            )
            bar_img = to_gray(bar_bgra)
            pause_img = to_gray(pause_bgra)
            speed_img = to_gray(speed_bgra)
            sign_img = to_gray(sign_bgra)
            bar_input = bar_bgra[:, :, :3]
        else:
            full = self._grabber.grab_bgra(x + u.x, y + u.y, u.w, u.h)

            def cut(r) -> np.ndarray:
                oy, ox = r.y - u.y, r.x - u.x
                return full[oy:oy + r.h, ox:ox + r.w]

            bar_patch = cut(lay.bar)
            bar_img = to_gray(bar_patch)
            pause_img = to_gray(cut(lay.pause))
            speed_img = to_gray(cut(lay.speed))
            sign_img = to_gray(cut(lay.sign))
            bar_input = bar_patch[:, :, :3] if bar_patch.ndim == 3 else bar_img
        grab_ms = (time.perf_counter() - t_grab) * 1000.0
        # 时间戳取在抓屏之后：这一拍的像素内容就是这一刻左右从屏幕上取的
        now = time.perf_counter()
        t = now - self._t0
        if self._last_grab_t is not None:
            gap_ms = (now - self._last_grab_t) * 1000.0
            self.stats.gap_ms = gap_ms
            self._gap_window.append(gap_ms)
            if len(self._gap_window) > 120:
                self._gap_window.pop(0)
            self.stats.gap_max_ms = max(self._gap_window)
        self._last_grab_t = now

        bar = read_bar(bar_input, lay)
        # 这两行是「像素没变就复用」：静止画面 / 重复采样时不再重算，也避免
        # 阈值边上的某一拍翻结论（见 features.RoiMemo）。
        pause = self._pause_memo.read(pause_img, read_pause, lay)
        speed = self._speed_memo.read(speed_img, read_speed, lay, self.templates)
        # 局内负费：费用数字左边的减号。负费期间每逻辑帧只攒一半（一费 30 -> 60 帧），
        # 不认出来这一段会被数成一半，见 features.read_sign / state._pixel。
        sign = read_sign(sign_img, lay)
        res = self.counter.step(self._idx, t, bar, pause, speed, sign)
        self._track_cost_rate(bar, neg=res.negative)

        note = ''
        if res.mode == 'manual-pause':
            note = '计数已暂停（手动，数字按住不动）'
        elif res.mode == 'idle':
            note = '等待进入战斗（战斗开始后自动计数）'
        elif res.mode == 'pause':
            note = '已暂停（不计数）'
        elif not res.running:
            # 帧操：采样这一瞬图标是「暂停」，但两次采样之间游戏跑过了、条动过了
            note = '暂停键=暂停，但费用条在动 —— 按费用条计数'
        elif res.negative:
            fpc = float(self.counter.frames_per_cost) if self.counter is not None else DEFAULT_FRAMES_PER_COST
            note = '局内负费：每逻辑帧只攒一半，一费 %d 逻辑帧' % int(round(fpc * 2.0))
        elif res.mode.startswith('clock'):
            note = '满费中，按挂钟 × 倍速估算（小数 = 不足一帧的余量）'
        elif res.warn == 'speed-unknown':
            note = '满费中，但倍速键上没有数字 —— 冻结不猜（从没读到过倍速数字）'
        elif res.warn == 'bullet-assumed':
            note = '满费中，倍速键整块空白 —— 按子弹时间 6 帧/秒估（拖干员）'

        self.stats.samples += 1
        self._hz_window.append(t)
        if len(self._hz_window) > 60:
            self._hz_window.pop(0)
        if len(self._hz_window) >= 2:
            span = self._hz_window[-1] - self._hz_window[0]
            self.stats.hz = (len(self._hz_window) - 1) / span if span > 0 else 0.0
        self.stats.grab_ms = grab_ms
        self._unreadable_since = None
        upd = LiveUpdate(t, res, bar_img, pause_img, speed_img, grab_ms, note, True)
        self.latest = upd
        row = res.as_row()
        if self.keep_rows:
            self.rows.append(row)
        self._write_row(row)
        return upd

    def _unreadable(self, t: float, note: str) -> LiveUpdate:
        now = time.perf_counter()
        if self._unreadable_since is None:
            self._unreadable_since = now
        else:
            self.stats.unreadable_s += now - self._unreadable_since
            self._unreadable_since = now
        if self.counter is not None:
            self.counter.resync()
        self.stats.resyncs += 1
        self.latest = LiveUpdate(t, None, None, None, None, 0.0, note, False)
        return self.latest

    def perf_line(self, ui_hz: float, cur_m: float = 1.0) -> tuple:
        """面板「性能」那一行的文本 + 要不要标黄。

        为什么放在这里而不是界面里：录像监视器（video.VideoMonitor）要把它换成
        「播放到哪一帧了」，界面只管显示、不用自己判类型。
        """
        st = self.stats
        # 「最大间隔」的告警门限必须跟着当前倍速走：采样间隔一旦超过「一个逻辑帧在
        # 屏幕上停留的时长」就会整帧漏采。停留时长 = 1000 / (30 x 倍速)：
        # 1X -> 33.3ms、2X -> 16.7ms。门限写死 33.3ms 的话，2 倍速下明明在漏采
        # 也不会报警。倍速读不到时按 1X 算（保守，宁可多报也不漏报）。
        jam_thr = 1000.0 / (LOGICAL_FPS * max(1.0, cur_m))
        jam = st.gap_max_ms >= jam_thr
        text = ('采样 %.1f Hz ｜ 最大间隔 %s%.1f ms%s ｜ 面板 %.0f Hz ｜ 抓屏 %.1f ms '
                '｜ 采样 %d 次 ｜ 心跳 %d ｜ 读不到累计 %.2f s'
                % (st.hz, '⚠ ' if jam else '', st.gap_max_ms,
                   '（超过 %.1f ms，可能漏采）' % jam_thr if jam else '',
                   ui_hz, st.grab_ms, st.samples, st.ticks, st.unreadable_s))
        return text, jam

    def _on_error(self, exc: BaseException, misses: int) -> None:
        """一次采样抛异常之后的收尾：记账 + 自愈 + 让界面看得见。

        为什么要丢掉 window / _grabber：采样里的异常绝大多数都是「窗口动了、被最小化、
        换了进程、分辨率变了」这一类，缓存下来的窗口句柄和 DIB 全都不作数了。全部丢掉，
        下一拍 _resolve_window 会重新找一次窗口 —— 多数情况下不用人管就自己好了。
        """
        with self._lock:
            self.stats.errors += 1
            self.stats.last_error = '%s: %s' % (type(exc).__name__, exc)
            self.stats.last_error_t = time.perf_counter() - self._t0
            if misses == 1:
                _log.exception('实时采样异常（首次）: %s', self.stats.last_error)
                traceback.print_exc()
            elif misses in (10, 50, 200):
                _log.warning('实时采样连续异常第 %d 次: %s', misses, self.stats.last_error)
            self.window = None
            self._close_grabber()
            self._last_window_scan = 0.0
            if self.counter is not None:
                self.counter.resync()          # 相位不可信了，重新起锚，不猜
            self.stats.resyncs += 1
            self._unreadable_since = None
        t = self.latest.t if self.latest is not None else 0.0
        self.latest = LiveUpdate(t, None, None, None, None, 0.0,
                                 '采样异常（连续第 %d 次）：%s' % (misses, self.stats.last_error),
                                 False)

    # ---------- 循环 ----------

    def run(self, stop: threading.Event = None) -> None:
        """采样主循环。**一次异常都不许让它退出。**

        实测踩过这个坑（2026-10-07，用户报「有些时候会莫名卡死」）：原来这里没有兜异常，
        _sample() 只要抛一次（窗口被拖走/最小化时 BitBlt 失败、ROI 切出空数组、
        counter 里的断言……）这个 daemon 线程就**静默退出**了。而面板是另一个
        root.after 循环在跑，看起来一切正常 —— 「面板 64 Hz」还在跳、ROI 预览还挂着
        最后一帧，只有数字和「采样 N 次」一起冻住。于是就成了「莫名卡死」：界面上没有
        任何一处告诉你采样已经停了。

        更糟的是打包后用 pythonw.exe 跑**没有控制台**，traceback 连个地方都去不了。

        所以现在：每一拍都兜住异常、记进 stats、**丢掉窗口和抓屏器的缓存**（绝大多数
        异常都是「窗口动了 / 换了个进程」这一类，下一拍重新找一次就好了），然后继续。
        连续失败时稍微让出 CPU，别把核心烧在必然失败的循环上。
        """
        stop = stop or self._stop
        _set_normal_thread_priority()
        period = 1.0 / self.rate if self.rate > 0 else 0.0
        misses = 0
        while not stop.is_set():
            t_start = time.perf_counter()
            self.stats.ticks += 1
            try:
                self._sync_csv()
                self._sample()
                misses = 0
            except Exception as exc:                     # noqa: BLE001
                misses += 1
                self._on_error(exc, misses)
            if period > 0:
                # 注意：Windows 上 threading.Event.wait 的时间粒度是 15.6ms（系统时钟节拍），
                # 用它配速只能跑到 ~33Hz。Python 3.11+ 的 time.sleep 走的是高精度等待定时器
                # （~1ms），所以这里用 sleep 循环、顺带检查 stop。
                deadline = t_start + period
                remain = deadline - time.perf_counter()
                while remain > 0 and not stop.is_set():
                    time.sleep(min(remain, 0.05))
                    remain = deadline - time.perf_counter()
            elif misses:
                time.sleep(0.001)      # rate=0（不限速）时才需要，正常配速自带等待
        self._close_csv()

    def _probe_bar_fill(self) -> int | None:
        """同步读一次「此刻」的费用条宽度，给启动起锚当相位基线。

        为什么启动非读不可：条在费用周期第 0 帧和第 1 帧都是 0 像素宽，光看第一拍
        画面分不出「刚归零」和「已经走过 1 帧」。如果启动时不留下基线，起锚只能
        保守地记 0 帧 —— 点开始后条从空走到第一个像素的那一帧就被吞掉，整局从
        第一次计数起就少 1 帧（用户 2026-10-19 反复报的「启动后第一次计数少一帧」）。

        读失败（窗口没找到、正在最小化、尺寸刚变、抓屏异常）返回 None：
        语义退回「不猜」，由 Counter.mark_zero_start(None) 保守处理。
        """
        try:
            win = self._resolve_window()
            if win is None or win.minimized:
                return None
            x, y, w, h = win.client
            if w < 320 or h < 240:
                return None
            if self.layout is None or (w, h) != (self.layout.width, self.layout.height):
                self.set_layout(self.build_layout(w, h))
                self._snap_pending = True
            lay = self.layout
            if lay is None:
                return None
            if self._grabber is None:
                self._grabber = ScreenGrabber()
            bgra = self._grabber.grab_bgra(x + lay.bar.x, y + lay.bar.y,
                                           lay.bar.w, lay.bar.h)
            bar = read_bar(to_gray(bgra), lay)
            # EMPTY 也要把 fill 交出去：fill=0 是第 0 帧；fill=1 仍是早期帧（模型
            # 反推会落到相位 0）。MAX_COVER 是部署遮罩，左端白条仍在，fill 就是
            # 本费已经走到的位置；MAX / MAX_FADE 时条上没有相位信息，按 0 起算。
            return (int(bar.fill)
                    if bar.state in ('TRACK', 'EMPTY', 'MAX_COVER') else 0)
        except Exception:                    # noqa: BLE001
            return None

    def begin_counting(self, bar_fill: int = None) -> None:
        """把「现在」定成计数起点：重新起锚，并禁止把启动前的费用条相位补进来。

        bar_fill 是启动这一刻读到的条宽。None 时这里会自己同步读一次
        （见 _probe_bar_fill）；仍然读不到才退回「不补帧」。
        单独抽出来是为了测试 / 以后别的启动入口也能复用（见 start 的说明）。
        """
        if self.counter is None:
            return
        if bar_fill is None:
            bar_fill = self._probe_bar_fill()
        self.counter.resync()
        self.counter.mark_zero_start(bar_fill)

    def start(self, reset_clock: bool = True, bar_fill: int = None) -> None:
        """启动采样线程。

        reset_clock=False 时**保留原来的时间基准 _t0**：重新校准会把一个已经死掉的线程
        拉起来，那时候 t 已经走到几百秒了，重置 _t0 会让 t 倒退回 0 —— Counter 的挂钟
        通道拿到一个倒退的时间戳，会算出一个负的 dt。

        启动采样 = 「从这一刻开始数」：先 resync，再用 mark_zero_start(bar_fill) 把
        起锚基线钉在**点开始这一刻**的条宽上。否则第一拍会把点开始之前已经走过的那一段
        费用条相位补进来（条正好走到本费第 2 帧就多记 2 帧，用户 2026-10-18 实测报的
        就是这个）；反过来，bar_fill=None 又会把启动后第一帧吞掉（2026-10-19 报的
        「第一次计数少一帧」）。已经数出来的帧数不受影响；停止期间画面走过的帧则不会
        事后补进来。
        """
        if self._thread and self._thread.is_alive():
            return
        self.begin_counting(bar_fill)
        self._stop.clear()
        if reset_clock:
            self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self.run, name='akframe-live', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        # 停计数时把 DIB / GDI 也还回去（2 MB 左右）；再点开始会重新建。
        self._close_grabber()

    def _close_grabber(self) -> None:
        """关掉当前抓屏器并清空缓存。幂等，异常不外抛（关不掉也不能拦住退出）。"""
        with self._lock:
            g = getattr(self, '_grabber', None)
            self._grabber = None
            if g is not None:
                try:
                    g.close()
                except Exception:                # noqa: BLE001
                    pass

    @property
    def alive(self) -> bool:
        """采样线程还活着吗。

        界面靠它 + stats.ticks 区分两件以前长得一模一样的事：「游戏暂停所以数字不动」
        和「采样线程已经死了」。分不开的话，用户看到的就只有「莫名卡死」。
        """
        th = self._thread
        return bool(th is not None and th.is_alive())

    def recalibrate(self) -> str:
        """重新校准：重找窗口 -> 按当前客户区重算 ROI -> 重启采样线程 -> 重新起锚。

        什么时候用：游戏窗口被拖走 / 改了大小、换了分辨率、切了全屏，或者采样线程因为
        某次异常停了（见 run 的注释）。全程**保留已经数出来的帧数** —— 只是把「从屏幕
        哪块读、当前相位对到哪一帧」重新对一遍；要归零请用清零那个按钮。

        返回一句给界面显示的结果。
        """
        with self._lock:
            before = self.counter.elapsed if self.counter is not None else 0
            # 1) 丢掉缓存，强制重新找窗口（理由同 _on_error）
            self.window = None
            self._close_grabber()
            self._last_window_scan = 0.0
            win = self._resolve_window()
            if win is None:
                note = '重新校准：没找到窗口（%s）—— 采样线程会继续等它回来' % self.exe
            else:
                try:
                    self.set_layout(self.build_layout(*win.client_size), keep_elapsed=True)
                    self._snap_pending = True
                    self._snap_try = SNAP_EVERY - 1     # 下一拍就试着按白块起点吸左端
                except Exception as exc:                 # noqa: BLE001
                    note = '重新校准：按 %dx%d 重算 ROI 失败（%s: %s）' % (
                        win.client[2], win.client[3], type(exc).__name__, exc)
                else:
                    x, y, w, h = win.client
                    note = ('重新校准完成：客户区 %dx%d @(%d,%d)，已数的 %d 帧不变'
                            % (w, h, x, y, before))
            if self.counter is not None:
                self.counter.resync()
            # 2) 线程死了就拉起来 —— 这是「卡死之后点一下就活」的关键那一下
            if not self.alive:
                self.start(reset_clock=False)
                note += '；采样线程已重启'
            # 3) 清掉上一次的异常记录，界面回到干净状态
            self.stats.errors = 0
            self.stats.last_error = ''
            self.stats.last_error_t = 0.0
            _log.info(note)
            return note

    # ---------- CSV 记录 ----------

    def set_csv_path(self, path: str | None) -> None:
        self.rows = [] if self.keep_rows else self.rows
        self._csv_path = path

    def _sync_csv(self) -> None:
        want = self._csv_path
        cur = getattr(self, '_csv_fh', None)
        cur_path = getattr(self, '_csv_open_path', None)
        if want == cur_path:
            return
        if cur:
            cur.close()
            self._csv_fh = None
            self._csv_open_path = None
        if want:
            d = os.path.dirname(os.path.abspath(want))
            if d:
                os.makedirs(d, exist_ok=True)
            new_file = not os.path.isfile(want)
            fh = open(want, 'a', newline='', encoding='utf-8')
            if new_file:
                # 在线 CSV 比离线多一列 wall（绝对时间戳），方便和别的日志对齐
                csv.writer(fh).writerow(list(CSV_HEADER) + ['wall'])
            self._csv_fh = fh
            self._csv_open_path = want
            self._csv_writer = csv.writer(fh)

    def _write_row(self, row) -> None:
        fh = getattr(self, '_csv_fh', None)
        if fh is None:
            return
        self._csv_writer.writerow(list(row) + ['%.4f' % time.time()])
        self.stats.rows += 1
        if self.stats.rows % 60 == 0:
            fh.flush()

    def _close_csv(self) -> None:
        fh = getattr(self, '_csv_fh', None)
        if fh:
            fh.close()
            self._csv_fh = None
            self._csv_open_path = None

    def __del__(self):
        try:
            self._close_csv()
        except Exception:
            pass
