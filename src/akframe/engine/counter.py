"""v2.0 挂钟主驱动 + 费用条观测校准计数器（ClockFirstCounter）。

与原 state.Counter 保持完全一致的外部接口（step / elapsed / elapsed_f / adopt / resync /
set_frames_per_cost / set_negative_override / set_manual_pause / mark_zero_start / cycle_stats），
可直接在 LiveMonitor / 评测脚本中无缝替换或同场对比。
"""

from __future__ import annotations

from ..features import BarReading, PauseReading, SignReading, SpeedReading
from ..fp24 import frames_from_required
from ..state import FrameResult
from ..synthesis import MIN_DETECTABLE_WIDTH
from .bar_calibrator import BarCalibrator, MIN_CONFIDENCE
from .battle_gate import BattleGate
from .clock_integrator import ClockIntegrator

SIGN_ON_HOLD = 3
SIGN_OFF_HOLD = 3
# 切入真正暂停态后的短暂稳定观察窗口（秒）：用于捕获暂停键切回后延迟 1 帧才渲染出的费用条位移
POST_PAUSE_OBSERVE_S = 0.12
# pause -> run 上升沿单拍 dt 限幅（秒）：保证 60fps(16.7ms)/120Hz(8.3ms) 完全无偏，
# 同时防止实机 50~80ms 抓屏抖动在解暂停首拍凭空注入 +2.4 帧进而灌爆 _brake_f。
RESUME_EDGE_MAX_DT = 0.020
# 视作短步进突发段（单帧/双帧步进）的挂钟增量上限（逻辑帧）
SHORT_BURST_MAX_F = 2.2
# 持续暂停态下确认「被抖动跨过的单帧步进」所需连续稳定拍数（防止单帧光标闪过误触发）
PAUSE_STEP_HOLD = 2
# 短步进已被费用条确认前进、但挂钟因边界相位停在 .88~.999 未进位时的进位吸附下限
SNAP_CARRY_MIN_FRAC = 0.88
# 死区/合法像素平段单帧步进落定等待时长（秒）：
# 先给 40ms 延迟渲染观察窗，若期间出现 >=2px 费用条跳变则走正常起锚/校准；
# 若仍停在头帧死区（EMPTY / fill<2）或合法同宽平段，则将非子弹时间短步进落定到 1 逻辑帧。
DEADZONE_SETTLE_S = 0.040
# 满费态（无费用条像素锚点）非子弹时间单步落定的最短挂钟增量（逻辑帧，≈18ms）：
# 过滤极短空按/抖动毛刺，仅落定真实 1 帧单步（单次最多补齐 <=0.45f，杜绝 floor 滞后秒表 1 帧）。
MAX_SHORT_STEP_MIN_F = 0.55


class ClockFirstCounter:
    """挂钟预测主驱动 + 费用条观测校准计数器。"""

    def __init__(self, bar_w: int, fps: float = 60.0, bar_width_frac: float = None,
                 visible_w: int = None, required: int = None,
                 frames_per_cost: float = 30.0,
                 calibration_enabled: bool = True) -> None:
        self.bar_w = int(bar_w)
        self.visible_w = int(visible_w) if visible_w else self.bar_w
        self.bar_width_frac = float(bar_width_frac) if bar_width_frac else float(self.bar_w)
        self.fps = float(fps)
        fpc = float(frames_per_cost)
        if required is not None and abs(fpc - 30.0) <= 1e-9:
            derived = frames_from_required(int(required))
            if derived > 0.0:
                fpc = float(derived)
        self.frames_per_cost = fpc
        self._calibration_enabled: bool = bool(calibration_enabled)

        self.gate = BattleGate()
        self.clock = ClockIntegrator()
        self.calibrator = BarCalibrator(
            self.bar_w,
            bar_width_frac=self.bar_width_frac,
            visible_w=self.visible_w,
            frames_per_cost=self.frames_per_cost,
        )

        self.manual_pause: bool = False
        self._neg: bool = False
        self._neg_override: bool | None = None
        self._sign_on_run: int = 0
        self._sign_off_run: int = 0
        self._prev_t: float | None = None
        self._was_running: bool = False
        self._in_post_pause: bool = False
        self._post_pause_s: float = 0.0

        # 当前运行突发段追踪（用于短步进切回暂停时的精准补齐）
        self._burst_clock_df: float = 0.0
        self._burst_raw_df: float = 0.0
        self._burst_bar_moved: bool = False
        self._burst_wrapped: bool = False
        self._burst_just_anchored: bool = False
        self._burst_bullet: bool = False
        self._burst_start_fill: int | None = None
        self._burst_start_state: str = ''
        self._burst_start_elapsed: int = 0
        self._burst_post_checked: bool = False
        self._burst_empty_tap_checked: bool = False
        self._burst_start_cal_timing = None
        self._burst_start_cal_frac: float = 0.0

        # 开局空条死区起锚补齐追踪（区分开局周期 0 的 2 帧 EMPTY 与中盘周期 12+ 的 1 帧 EMPTY）
        self._zero_start_fill: int | None = None
        self._saw_initial_empty: bool = False
        self._saw_empty_after_burst: bool = False
        self._pre_anchor_empty_run_s: float = 0.0
        self._pre_anchor_rate_fps: float = 30.0
        # 空按在静止像素上跨过整数帧所挂的刹车债（用于后续正向补齐守恒抵消）
        self._empty_tap_brake_f: float = 0.0

        # 持续暂停态基线与抖动跨步候选（连续稳定 >= PAUSE_STEP_HOLD 拍后确认）
        self._pause_stable_fill: int | None = None
        self._pause_stable_state: str = ''
        self._pause_cand_fill: int | None = None
        self._pause_cand_state: str = ''
        self._pause_cand_count: int = 0

        # auto 未锁档期间的上一帧干净费用条状态（用于检测满条到空条回卷边界）
        self._auto_prev_state: str = ''
        self._auto_prev_fill: int | None = None

        self.bar_fill_count: int = 0
        self.bar_fill_frames: int = 0
        self.cycle_lengths: list[int] = []
        self._last_wrap_elapsed: int | None = None

    @property
    def elapsed(self) -> int:
        return self.clock.total_int

    @property
    def elapsed_f(self) -> float:
        return self.clock.total_f

    @property
    def last_m(self) -> float:
        return self.gate.last_m

    @property
    def calibration_enabled(self) -> bool:
        return self._calibration_enabled

    def set_calibration_enabled(self, enabled: bool) -> None:
        was = self._calibration_enabled
        self._calibration_enabled = bool(enabled)
        if self._calibration_enabled != was:
            self.calibrator.resync()
            self._reset_initial_empty_tracking(clear_zero_fill=True)
            self._auto_prev_state = ''
            self._auto_prev_fill = None

    def _reset_pause_tracking(self) -> None:
        self._pause_stable_fill = None
        self._pause_stable_state = ''
        self._pause_cand_fill = None
        self._pause_cand_state = ''
        self._pause_cand_count = 0

    def _reset_pause_cand(self) -> None:
        self._pause_cand_fill = None
        self._pause_cand_state = ''
        self._pause_cand_count = 0

    def _reset_burst_tracking(self) -> None:
        self._burst_clock_df = 0.0
        self._burst_raw_df = 0.0
        self._burst_bar_moved = False
        self._burst_wrapped = False
        self._burst_just_anchored = False
        self._burst_bullet = False
        self._burst_start_fill = None
        self._burst_start_state = ''
        self._burst_start_elapsed = self.elapsed
        self._burst_post_checked = False
        self._burst_empty_tap_checked = False
        self._burst_start_cal_timing = None
        self._burst_start_cal_frac = 0.0

    def _reset_initial_empty_tracking(self, *, clear_zero_fill: bool = False) -> None:
        if clear_zero_fill:
            self._zero_start_fill = None
        self._saw_initial_empty = False
        self._saw_empty_after_burst = False
        self._pre_anchor_empty_run_s = 0.0
        self._pre_anchor_rate_fps = 30.0

    def _is_deadzone_bar(self, bar: BarReading) -> bool:
        if bar.occluded or bar.confidence < MIN_CONFIDENCE:
            return False
        return bar.state == 'EMPTY' or (
            bar.state == 'TRACK' and bar.fill < MIN_DETECTABLE_WIDTH
        )

    def _maybe_credit_initial_deadzone_anchor(self) -> tuple[int, bool]:
        """首次起锚时，若确认自空条起点跨越了开局头帧死区，将挂钟精准补齐至起锚相位 k。

        仅当存在「空条起手」且满足以下之一时触发（避免误伤中盘第 12+ 费的 1 帧 EMPTY 单步）：
        1) 此前已实实在在跑过 >=1 个停在 EMPTY 的突发段（如开局 #1 死区单步）；
        2) 起锚前在死区累计运行挂钟时长 >= (k - 0.65) / rate_fps（连续运行经过死区）。
        返回 (新增整数帧, 是否已按开局死区补齐逻辑接管)。
        """
        if not self.calibrator._anchored:
            return 0, False
        if not (self._zero_start_fill == 0 or self._saw_initial_empty):
            return 0, False
        k = int(self.calibrator.timing.frames_since_cycle_start)
        if not (2 <= k <= 16):
            return 0, False
        # 仅适用于真正的「开局首费从 0 起锚」：若挂钟已走远超过 k + 2 帧（如 mid-battle 锁档重锚），绝不回拉
        if self.clock.total_f > float(k) + 2.0:
            self._reset_initial_empty_tracking(clear_zero_fill=True)
            return 0, False
        rate_fps = max(1.0, float(self._pre_anchor_rate_fps))
        min_run_s = (k - 0.65) / rate_fps
        if not (self._saw_empty_after_burst or self._pre_anchor_empty_run_s >= min_run_s):
            return 0, False

        self.clock.clear_brake()
        self._empty_tap_brake_f = 0.0
        self._reset_initial_empty_tracking(clear_zero_fill=True)
        need = float(k) - self.clock.total_f
        if need > 1e-6:
            self.calibrator._frac_phase_f = 0.0
            return self.clock.apply_correction(need), True
        ahead = self.clock.total_f - float(k)
        if ahead < 1.0:
            # 挂钟略微超前于整帧起锚点（<1 帧）：将校准器亚帧相位对齐至挂钟余数，保持严格同步
            self.calibrator._frac_phase_f = max(0.0, ahead)
            return 0, True
        self.calibrator._frac_phase_f = 0.0
        self.clock.apply_correction(-ahead)
        return 0, True

    def _apply_positive_calib(self, corr_f: float) -> int:
        """施加正向校准修正：先守恒抵消挂钟未消化刹车（维护 clock - brake == calibrator），再正向补齐余量。"""
        if corr_f <= 1e-6:
            return 0
        if self.clock._brake_f > 1e-6:
            absorb = min(self.clock._brake_f, corr_f)
            self.clock._brake_f = max(0.0, self.clock._brake_f - absorb)
            self._empty_tap_brake_f = max(0.0, self._empty_tap_brake_f - absorb)
            rem = corr_f - absorb
            if rem <= 1e-6:
                return 0
            return self.clock.apply_correction(rem)
        return self.clock.apply_correction(corr_f)

    def _record_wrap(self) -> None:
        self.bar_fill_count += 1
        if self._last_wrap_elapsed is not None:
            self.cycle_lengths.append(self.elapsed - self._last_wrap_elapsed)
        self._last_wrap_elapsed = self.elapsed
        self.bar_fill_frames = self.elapsed

    def _check_burst_bar_move(self, bar: BarReading, wrapped: bool) -> None:
        if bar.occluded or bar.confidence < MIN_CONFIDENCE:
            return
        if wrapped:
            self._burst_bar_moved = True
            self._burst_wrapped = True
            return
        if (bar.state == 'EMPTY' and self._burst_start_state == 'TRACK'
                and self._burst_start_fill is not None
                and self._burst_start_fill >= int(self.visible_w * 0.7)):
            self._burst_bar_moved = True
            self._burst_wrapped = True
            return
        if bar.state == 'TRACK' and bar.fill >= MIN_DETECTABLE_WIDTH:
            if (self._burst_start_state == 'TRACK'
                    and self._burst_start_fill is not None
                    and bar.fill > self._burst_start_fill):
                self._burst_bar_moved = True
            elif self._burst_start_state == 'EMPTY':
                self._burst_bar_moved = True

    def _snap_wrap_clock_boundary(self, bar: BarReading) -> int:
        """当费用条明确发生「满条 -> 空条」回卷时，若挂钟停在 .50~.999 未进位则直接向上落定至整帧。"""
        if bar.state != 'EMPTY' or bar.occluded or bar.confidence < MIN_CONFIDENCE:
            return 0
        if self._calibration_enabled:
            if (self.calibrator._anchored
                    and self.calibrator.timing.frames_since_cycle_start == 0
                    and self.calibrator._frac_phase_f < 1e-4
                    and self.clock.frac >= 0.50
                    and self.clock._brake_f <= 1e-6):
                return self.clock.apply_correction(1.0 - self.clock.frac)
        elif self.clock.frac >= 0.50 and self.clock._brake_f <= 1e-6:
            return self.clock.apply_correction(1.0 - self.clock.frac)
        return 0

    def _align_clock_to_cal_boundary(self, base_corr: float,
                                     start_elapsed: int) -> int:
        """当费用条确认已落定在整帧起点（cal._frac_phase_f ≈ 0）但因起锚相位差
        使挂钟卡在 .50~.999 未进位时，补齐剩余亚帧并使挂钟与校准器重新对齐（总补齐 <= 1.0）。
        """
        if (self.elapsed == start_elapsed
                and self.calibrator._frac_phase_f < 1e-4
                and self.clock.frac >= 0.50
                and self.clock._brake_f <= 1e-6):
            extra = 1.0 - self.clock.frac
            if 1e-6 < extra <= max(0.0, 1.0 - base_corr) + 1e-6:
                return self.clock.apply_correction(extra)
        return 0

    def _settle_unobservable_short_step(self, bar: BarReading, neg: bool) -> int:
        """当非子弹时间短步进切回暂停后处于头帧死区或合法同宽多帧平段时，落定到整帧。"""
        if (self._burst_post_checked
                or self._burst_bullet
                or self._burst_bar_moved
                or bar.occluded
                or bar.confidence < MIN_CONFIDENCE
                or not (0.15 <= self._burst_clock_df <= 1.05)
                or self.elapsed != self._burst_start_elapsed
                or self.clock._brake_f > 1e-6):
            return 0
        in_deadzone = self._is_deadzone_bar(bar)
        in_plateau = (
            self._calibration_enabled
            and not in_deadzone
            and bar.state == 'TRACK'
            and self._burst_start_state == 'TRACK'
            and self._burst_start_fill is not None
            and abs(bar.fill - self._burst_start_fill) <= 1
            and self.calibrator.is_plateau_frame(bar.fill, neg)
        )
        in_max = (
            bar.state in ('MAX', 'MAX_FADE')
            and self._burst_clock_df >= MAX_SHORT_STEP_MIN_F
        )
        if not (in_deadzone or in_plateau or in_max):
            return 0
        need = 1.0 - self.clock.frac
        if not (1e-6 < need <= 1.0):
            return 0
        d = self.clock.apply_correction(need)
        if self._calibration_enabled and self.calibrator._anchored:
            self.calibrator._shift_timing(need, neg)
        self._burst_post_checked = True
        return d

    def set_frames_per_cost(self, fpc: float, rescale: bool = False) -> None:
        self.frames_per_cost = float(fpc)
        self.calibrator.set_frames_per_cost(self.frames_per_cost)
        self._reset_pause_tracking()
        self._reset_burst_tracking()
        self._reset_initial_empty_tracking(clear_zero_fill=False)
        self._empty_tap_brake_f = 0.0
        self._auto_prev_state = ''
        self._auto_prev_fill = None

    def set_negative_override(self, override: bool | None) -> None:
        self._neg_override = override
        if override is not None:
            self._neg = bool(override)

    def set_manual_pause(self, on: bool) -> None:
        was = self.manual_pause
        self.manual_pause = bool(on)
        if was and not self.manual_pause:
            # 退出手动暂停时重新对齐时间基线与相位参考，避免把暂停期间的挂钟/像素差补进来
            self._prev_t = None
            self.calibrator.resync()
            self._reset_pause_tracking()
            self._reset_burst_tracking()

    def resync(self) -> None:
        self._prev_t = None
        self.calibrator.resync()
        self._reset_pause_tracking()
        self._reset_burst_tracking()
        self._auto_prev_state = ''
        self._auto_prev_fill = None

    def mark_zero_start(self, fill: int = None) -> None:
        self._prev_t = None
        self.calibrator.resync()
        self._reset_pause_tracking()
        self._reset_burst_tracking()
        self._reset_initial_empty_tracking(clear_zero_fill=False)
        self._zero_start_fill = None if fill is None else int(fill)
        self._empty_tap_brake_f = 0.0
        self._auto_prev_state = ''
        self._auto_prev_fill = None

    def reset_cycle_stats(self) -> None:
        self.bar_fill_count = 0
        self.bar_fill_frames = 0
        self.cycle_lengths.clear()
        self._last_wrap_elapsed = None

    def adopt(self, other) -> None:
        self.clock.adopt(getattr(other, 'elapsed', 0), getattr(other, 'elapsed_f', None))
        self.bar_fill_count = int(getattr(other, 'bar_fill_count', 0))
        self.bar_fill_frames = int(getattr(other, 'bar_fill_frames', 0))
        other_cycles = getattr(other, 'cycle_lengths', None)
        if other_cycles is not None:
            self.cycle_lengths = list(other_cycles)
        self._last_wrap_elapsed = getattr(other, '_last_wrap_elapsed', self._last_wrap_elapsed)
        other_gate = getattr(other, 'gate', None)
        if other_gate is not None:
            self.gate.last_m = float(getattr(other_gate, 'last_m', self.gate.last_m))
            self.gate._digit_seen = bool(getattr(other_gate, '_digit_seen', self.gate._digit_seen))
        else:
            self.gate.last_m = float(getattr(other, 'last_m', self.gate.last_m))
            self.gate._digit_seen = bool(getattr(other, '_digit_seen', self.gate._digit_seen))
        self._neg = bool(getattr(other, '_neg', self._neg))
        self._calibration_enabled = bool(
            getattr(other, '_calibration_enabled', self._calibration_enabled)
        )

    def cycle_stats(self) -> tuple[int, float, int, int]:
        if not self.cycle_lengths:
            return 0, 0.0, 0, 0
        s = sorted(self.cycle_lengths)
        mid = len(s) // 2
        med = float(s[mid]) if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0
        return len(s), med, s[0], s[-1]

    def probe(self) -> tuple[float, float]:
        return 0.0, 0.0

    def _update_negative(self, sign: SignReading | None, *,
                         in_battle: bool = True, paused: bool = False,
                         occluded: bool = False) -> bool:
        if self._neg_override is not None:
            self._neg = bool(self._neg_override)
            return self._neg
        if sign is None:
            return self._neg
        if not in_battle or occluded:
            return self._neg
        if paused:
            # 暂停态冻结负费状态，防止暂停遮罩/弹窗干扰误翻转；
            # 若刚入场即处于暂停态且 _neg 尚未激活，持续稳定检测到负号时仍允许初始化置 True。
            if not self._neg:
                if sign.negative:
                    self._sign_on_run += 1
                    self._sign_off_run = 0
                    if self._sign_on_run >= SIGN_ON_HOLD:
                        self._neg = True
                else:
                    self._sign_on_run = 0
            return self._neg
        if sign.negative:
            self._sign_on_run += 1
            self._sign_off_run = 0
            if self._sign_on_run >= SIGN_ON_HOLD:
                self._neg = True
        else:
            self._sign_off_run += 1
            self._sign_on_run = 0
            if self._sign_off_run >= SIGN_OFF_HOLD:
                self._neg = False
        return self._neg

    def step(self, idx: int, t: float, bar: BarReading, pause: PauseReading,
             speed: SpeedReading, sign: SignReading | None = None) -> FrameResult:
        dt = 0.0 if self._prev_t is None else max(0.0, float(t) - self._prev_t)
        self._prev_t = float(t)
        # 防长时间挂起/断点导致单拍 dt 异常巨大
        if dt > 0.5:
            dt = 0.0

        sign_run = sign.run if sign is not None else 0
        sign_thr = sign.thr if sign is not None else 0

        if self.manual_pause:
            neg = bool(self._neg_override) if self._neg_override is not None else self._neg
            return FrameResult(
                idx=idx, t=t, fill=bar.fill, bar_state=bar.state,
                grey146=bar.grey146, grey88=bar.grey88,
                pause_ratio=pause.ratio, running=pause.running,
                digit_ratio=speed.digit_ratio, corr_2x=speed.corr_2x,
                has_digit=speed.has_digit, m=self.gate.last_m, bullet=speed.bullet,
                mode='manual-pause', delta=0,
                elapsed=self.elapsed, elapsed_f=self.elapsed_f, warn='',
                phase=self.calibrator.timing.phase(), err=0,
                pause_drawn=pause.drawn, pause_solid=pause.solid,
                negative=neg, sign_run=sign_run, sign_thr=sign_thr,
                glyph=speed.glyph, bar_fill_count=self.bar_fill_count,
                bar_fill_frames=self.bar_fill_frames,
            )

        gs = self.gate.update(
            bar, pause, speed, dt=dt,
            frames_per_cost=self.frames_per_cost, neg=self._neg,
            bar_w=self.bar_width_frac, visible_w=self.visible_w,
        )
        neg = self._update_negative(
            sign, in_battle=gs.in_battle, paused=gs.paused,
            occluded=bool(bar.occluded or bar.state == 'OCCLUDED'),
        )

        if not gs.in_battle:
            self.calibrator.resync()
            self._was_running = False
            self._in_post_pause = False
            self._post_pause_s = 0.0
            self._reset_pause_tracking()
            self._reset_burst_tracking()
            self._reset_initial_empty_tracking(clear_zero_fill=False)
            if self.elapsed == 0:
                # 黑屏/加载阶段点「开始」时，丢弃待机前探测到的杂像素起点，确保进关首费从 0 精确起锚
                self._zero_start_fill = 0
            self._empty_tap_brake_f = 0.0
            self._auto_prev_state = ''
            self._auto_prev_fill = None
            mode = 'idle'
            delta = 0
            pix_err = 0
            warn = gs.warn
        elif gs.paused:
            if (self._calibration_enabled and not self.calibrator._anchored
                    and self.elapsed == 0 and self._is_deadzone_bar(bar)):
                self._saw_initial_empty = True
            mode = 'pause'
            delta = 0
            pix_err = 0
            warn = gs.warn
            if gs.warn in ('bar-still-freeze', 'modal-occluded'):
                self._was_running = False
                self._in_post_pause = False
                self._post_pause_s = 0.0
                self._reset_pause_cand()
            else:
                if self._was_running:
                    self._was_running = False
                    self._in_post_pause = True
                    self._post_pause_s = 0.0
                    self._burst_post_checked = False
                    self._burst_empty_tap_checked = False
                    self._reset_pause_cand()
                if self._in_post_pause:
                    self._post_pause_s += dt
                    if self._post_pause_s <= POST_PAUSE_OBSERVE_S:
                        if self._calibration_enabled and not bar.occluded:
                            clean = bar.confidence >= MIN_CONFIDENCE
                            short_burst = self._burst_clock_df <= SHORT_BURST_MAX_F
                            allow_same = bool(
                                short_burst and self._burst_bar_moved
                                and not self._burst_post_checked and clean
                            )
                            b_wrap = bool(
                                short_burst and self._burst_wrapped
                                and not self._burst_post_checked and clean
                            )
                            was_anchored = self.calibrator._anchored
                            cal = self.calibrator.observe(
                                bar, 0.0, neg, post_pause=True, dt=dt,
                                allow_same_fill=allow_same, burst_wrapped=b_wrap,
                            )
                            deadzone_credited = False
                            if not was_anchored and self.calibrator._anchored:
                                self._burst_just_anchored = True
                                dz_delta, deadzone_credited = (
                                    self._maybe_credit_initial_deadzone_anchor()
                                )
                                delta += dz_delta
                                if deadzone_credited:
                                    self._burst_post_checked = True
                            self._check_burst_bar_move(bar, cal.wrapped)
                            if deadzone_credited:
                                pass
                            elif cal.correction_f > 0.0:
                                delta += self._apply_positive_calib(cal.correction_f)
                                if short_burst and self._empty_tap_brake_f <= 1e-6:
                                    delta += self._align_clock_to_cal_boundary(
                                        cal.correction_f, self._burst_start_elapsed
                                    )
                                if (self.clock.frac < 1e-4
                                        and self._empty_tap_brake_f <= 1e-6):
                                    self.calibrator._frac_phase_f = 0.0
                                self._burst_post_checked = True
                            elif (short_burst and self._burst_bar_moved
                                  and clean and not self._burst_post_checked):
                                # 费用条确认本次短步进已推进，但校准器返回 0（首次起锚、贴边未进位或轻微超前）
                                eff_period = max(30.0, float(self.frames_per_cost)) * (2.0 if neg else 1.0)
                                min_step_px = max(1, int(round(0.45 * self.bar_width_frac / eff_period)))
                                track_step_fwd = (
                                    not self._burst_bullet
                                    and self._burst_start_state == 'TRACK'
                                    and self._burst_start_fill is not None
                                    and self._burst_start_fill >= MIN_DETECTABLE_WIDTH
                                    and bar.state == 'TRACK'
                                    and bar.fill >= self._burst_start_fill + min_step_px
                                )
                                if self.elapsed == self._burst_start_elapsed:
                                    need = 1.0 - self.clock.frac
                                    if track_step_fwd and self.clock._brake_f <= 1e-6:
                                        if need <= 1e-6:
                                            need = 1.0
                                        delta += self.clock.apply_correction(need)
                                        if (self.calibrator._anchored
                                                and self._burst_start_cal_timing is not None
                                                and self.calibrator.timing.frames_since_cycle_start
                                                == self._burst_start_cal_timing.frames_since_cycle_start):
                                            self.calibrator._shift_timing(need, neg)
                                        else:
                                            self.calibrator._frac_phase_f = 0.0
                                    elif (0.0 < need <= 1.0
                                          and self.clock._brake_f <= 1e-6):
                                        if (self._burst_just_anchored
                                                and self._burst_clock_df >= 0.20):
                                            delta += self.clock.apply_correction(need)
                                            self.calibrator._frac_phase_f = 0.0
                                        elif (self.clock.frac >= SNAP_CARRY_MIN_FRAC
                                              and self.calibrator._frac_phase_f < 0.25):
                                            delta += self.clock.apply_correction(need)
                                            self.calibrator._frac_phase_f = 0.0
                                if (self._burst_just_anchored
                                        and self.clock.frac < 0.5
                                        and self.calibrator._frac_phase_f < 0.5):
                                    # 消除首次中段起锚产生的亚帧相位差，使后续单步与挂钟完全对齐
                                    self.calibrator._frac_phase_f = self.clock.frac
                                self._burst_post_checked = True
                            elif (short_burst and not self._burst_bar_moved
                                  and not self._burst_bullet
                                  and not self._burst_post_checked
                                  and clean and self._post_pause_s >= DEADZONE_SETTLE_S
                                  and (self._is_deadzone_bar(bar)
                                       or bar.state in ('MAX', 'MAX_FADE')
                                       or (self._burst_start_state == 'TRACK'
                                           and self._burst_start_fill is not None
                                           and bar.state == 'TRACK'
                                           and abs(bar.fill - self._burst_start_fill) <= 1
                                           and self.calibrator.is_plateau_frame(bar.fill, neg)))):
                                delta += self._settle_unobservable_short_step(bar, neg)
                            elif (short_burst and not self._burst_bar_moved
                                  and not self._burst_bullet
                                  and not self._burst_empty_tap_checked
                                  and clean and self._post_pause_s >= 0.045
                                  and self.calibrator._anchored
                                  and self._burst_start_state == 'TRACK'
                                  and self._burst_start_fill is not None
                                  and bar.state == 'TRACK'
                                  and abs(bar.fill - self._burst_start_fill) <= 1):
                                # 确认本突发段为纯空按（延迟渲染窗口已过且费用条纹丝未动）：
                                # 若处于不可能存在多帧平台的像素台阶，将校准器恢复至突发段起点
                                # 并把本段白走的未刹车挂钟增量记入刹车债，供后续真步进守恒抵消。
                                if (self._burst_raw_df > 1e-6
                                        and self.calibrator.next_frame_exceeds(bar.fill, neg)):
                                    if self._burst_start_cal_timing is not None:
                                        self.calibrator.timing = self._burst_start_cal_timing.copy()
                                        self.calibrator._frac_phase_f = self._burst_start_cal_frac
                                    else:
                                        self.calibrator.clamp_stationary_fill(
                                            bar.fill, neg, reset_frac=True
                                        )
                                    excess = min(float(self._burst_raw_df), 2.0)
                                    self.clock.apply_correction(-excess)
                                    self._empty_tap_brake_f = min(
                                        self.clock._brake_f,
                                        self._empty_tap_brake_f + excess,
                                    )
                                self._burst_empty_tap_checked = True
                            if cal.wrapped:
                                delta += self._snap_wrap_clock_boundary(bar)
                                self._record_wrap()
                            pix_err = cal.pixel_err
                            if clean:
                                self._pause_stable_state = bar.state
                                self._pause_stable_fill = bar.fill
                        elif not self._calibration_enabled and not bar.occluded:
                            # auto 未锁档（纯挂钟）期间的速率无关物理下界：
                            # 非子弹时间短步进（< 1 帧）若费用条明确正向推进 >=2px 或满条回卷，
                            # 则必然至少经过了 1 个完整逻辑帧，补齐至整帧（与 fpc 档位无关）。
                            clean = bar.confidence >= MIN_CONFIDENCE
                            if clean:
                                auto_wrapped = (
                                    bar.state == 'EMPTY'
                                    and self._auto_prev_state == 'TRACK'
                                    and self._auto_prev_fill is not None
                                    and self._auto_prev_fill >= int(self.visible_w * 0.7)
                                )
                                self._auto_prev_state = bar.state
                                self._auto_prev_fill = bar.fill
                                if auto_wrapped:
                                    delta += self._snap_wrap_clock_boundary(bar)
                                    self._record_wrap()
                                self._check_burst_bar_move(bar, auto_wrapped)
                                moved_strong = (
                                    self._burst_wrapped
                                    or (bar.state == 'TRACK'
                                        and self._burst_start_state == 'TRACK'
                                        and self._burst_start_fill is not None
                                        and bar.fill >= self._burst_start_fill + 2)
                                    or (bar.state == 'TRACK'
                                        and bar.fill >= MIN_DETECTABLE_WIDTH
                                        and self._burst_start_state == 'EMPTY')
                                )
                                if (not self._burst_post_checked
                                        and not self._burst_bullet
                                        and 0.15 <= self._burst_clock_df <= 1.05
                                        and moved_strong
                                        and self.elapsed == self._burst_start_elapsed
                                        and self.clock._brake_f <= 1e-6):
                                    need = 1.0 - self.clock.frac
                                    if 1e-6 < need <= 1.0:
                                        delta += self.clock.apply_correction(need)
                                    self._burst_post_checked = True
                                elif not self._burst_post_checked and self._post_pause_s >= DEADZONE_SETTLE_S:
                                    delta += self._settle_unobservable_short_step(bar, neg)
                                self._pause_stable_state = bar.state
                                self._pause_stable_fill = bar.fill
                    else:
                        if not self._burst_post_checked:
                            delta += self._settle_unobservable_short_step(bar, neg)
                        self._in_post_pause = False
                        if (not self.calibrator._anchored
                                and self._burst_clock_df > 0.0
                                and self._is_deadzone_bar(bar)):
                            self._saw_empty_after_burst = True
                        if not bar.occluded and bar.confidence >= MIN_CONFIDENCE:
                            self._pause_stable_state = bar.state
                            self._pause_stable_fill = bar.fill
                elif not self._calibration_enabled:
                    if not bar.occluded and bar.confidence >= MIN_CONFIDENCE:
                        self._pause_stable_state = bar.state
                        self._pause_stable_fill = bar.fill
                        self._auto_prev_state = bar.state
                        self._auto_prev_fill = bar.fill
                elif self._calibration_enabled:
                    if not self.calibrator._anchored:
                        # 战斗内暂停起始阶段静默起锚；若开局死区后因抖动跨过 #2 首次见到可见白条，同步补齐 k 帧
                        if self.calibrator.anchor_if_needed(bar, neg):
                            dz_delta, _ = self._maybe_credit_initial_deadzone_anchor()
                            delta += dz_delta
                        if not bar.occluded and bar.confidence >= MIN_CONFIDENCE:
                            self._pause_stable_state = bar.state
                            self._pause_stable_fill = bar.fill
                    elif bar.occluded or bar.confidence < MIN_CONFIDENCE:
                        self._reset_pause_cand()
                    else:
                        if not self._pause_stable_state:
                            self._pause_stable_state = bar.state
                            self._pause_stable_fill = bar.fill
                        else:
                            eff_period = max(30.0, float(self.frames_per_cost)) * (2.0 if neg else 1.0)
                            min_jump_px = max(2, int(round(0.45 * self.bar_width_frac / eff_period)))
                            is_track_fwd = (
                                self._pause_stable_state == 'TRACK'
                                and self._pause_stable_fill is not None
                                and bar.state == 'TRACK'
                                and bar.fill >= self._pause_stable_fill + min_jump_px
                            )
                            is_wrap_empty = (
                                self._pause_stable_state == 'TRACK'
                                and self._pause_stable_fill is not None
                                and self._pause_stable_fill >= int(self.visible_w * 0.7)
                                and bar.state == 'EMPTY'
                            )
                            if not getattr(pause, 'occluded', False) and (is_track_fwd or is_wrap_empty):
                                same_cand = (
                                    self._pause_cand_state == bar.state
                                    and (
                                        bar.state == 'EMPTY'
                                        or (self._pause_cand_fill is not None
                                            and abs(bar.fill - self._pause_cand_fill) <= 1)
                                    )
                                )
                                if same_cand:
                                    self._pause_cand_count += 1
                                else:
                                    self._pause_cand_state = bar.state
                                    self._pause_cand_fill = bar.fill
                                    self._pause_cand_count = 1
                                if self._pause_cand_count >= PAUSE_STEP_HOLD:
                                    pre_el = self.elapsed
                                    cal = self.calibrator.observe_pause_step(
                                        bar, neg,
                                        base_fill=self._pause_stable_fill,
                                        base_state=self._pause_stable_state,
                                    )
                                    if cal.correction_f > 0.0:
                                        delta += self._apply_positive_calib(cal.correction_f)
                                        if self._empty_tap_brake_f <= 1e-6:
                                            delta += self._align_clock_to_cal_boundary(
                                                cal.correction_f, pre_el
                                            )
                                        if (self.clock.frac < 1e-4
                                                and self._empty_tap_brake_f <= 1e-6):
                                            self.calibrator._frac_phase_f = 0.0
                                    if cal.wrapped:
                                        delta += self._snap_wrap_clock_boundary(bar)
                                        self._record_wrap()
                                    pix_err = cal.pixel_err
                                    if cal.used_obs or cal.wrapped:
                                        self._pause_stable_state = bar.state
                                        self._pause_stable_fill = bar.fill
                                    self._reset_pause_cand()
                            else:
                                self._reset_pause_cand()
        else:
            rising_edge = not self._was_running
            pre_settle = 0
            if rising_edge and self._in_post_pause and not self._burst_post_checked:
                if self._is_deadzone_bar(bar) or bar.state in ('MAX', 'MAX_FADE'):
                    pre_settle = self._settle_unobservable_short_step(bar, neg)
            self._was_running = True
            self._in_post_pause = False
            self._post_pause_s = 0.0
            self._reset_pause_cand()
            if rising_edge:
                if (self._calibration_enabled and not self.calibrator._anchored
                        and self._pre_anchor_empty_run_s > 0.0
                        and (self._pause_stable_state == 'EMPTY'
                             or (self._pause_stable_state == 'TRACK'
                                 and self._pause_stable_fill is not None
                                 and self._pause_stable_fill < MIN_DETECTABLE_WIDTH))):
                    self._saw_empty_after_burst = True
                self._burst_clock_df = 0.0
                self._burst_raw_df = 0.0
                self._burst_bar_moved = False
                self._burst_wrapped = False
                self._burst_just_anchored = False
                self._burst_bullet = bool(gs.bullet)
                self._burst_start_fill = self._pause_stable_fill
                self._burst_start_state = self._pause_stable_state
                self._burst_start_elapsed = self.elapsed
                self._burst_post_checked = False
                self._burst_empty_tap_checked = False
                if self.calibrator._anchored:
                    self._burst_start_cal_timing = self.calibrator.timing.copy()
                    self._burst_start_cal_frac = self.calibrator._frac_phase_f
                else:
                    self._burst_start_cal_timing = None
                    self._burst_start_cal_frac = 0.0
                eff_dt = min(dt, RESUME_EDGE_MAX_DT)
            else:
                if gs.bullet:
                    self._burst_bullet = True
                eff_dt = dt
            if (self._calibration_enabled and not self.calibrator._anchored
                    and self._is_deadzone_bar(bar)):
                if self.elapsed == 0:
                    self._saw_initial_empty = True
                self._pre_anchor_empty_run_s += eff_dt
                if gs.rate_fps > 0.0:
                    self._pre_anchor_rate_fps = gs.rate_fps
            # 1) 挂钟主驱动连续积分（彻底解决头几帧死区与低回费像素平段漏帧）
            delta, braked_df = self.clock.step(gs.rate_fps, eff_dt)
            delta += pre_settle
            self._empty_tap_brake_f = min(self._empty_tap_brake_f, self.clock._brake_f)
            self._burst_clock_df += braked_df
            # 传入未刹车原始增量给校准器，因为负修正已通过 _shift_timing 同步回拨参考相位，
            # 避免刹车消化期间把同一负修正对参考相位重复扣减两次。
            unbraked_df = gs.rate_fps * eff_dt
            self._burst_raw_df += unbraked_df
            # 2) 费用条作为辅助绝对标尺做轻量观测校准（auto 未锁档前禁用校准以纯挂钟运行）
            used_obs = False
            pix_err = 0
            if self._calibration_enabled:
                was_anchored = self.calibrator._anchored
                cal = self.calibrator.observe(bar, unbraked_df, neg, dt=eff_dt)
                if not was_anchored and self.calibrator._anchored:
                    self._burst_just_anchored = True
                    dz_delta, _ = self._maybe_credit_initial_deadzone_anchor()
                    delta += dz_delta
                self._check_burst_bar_move(bar, cal.wrapped)
                if cal.correction_f > 0.0:
                    delta += self._apply_positive_calib(cal.correction_f)
                elif cal.correction_f < 0.0:
                    delta += self.clock.apply_correction(cal.correction_f)
                if cal.wrapped:
                    delta += self._snap_wrap_clock_boundary(bar)
                    self._record_wrap()
                used_obs = cal.used_obs
                pix_err = cal.pixel_err
            else:
                auto_wrapped = False
                if not bar.occluded and bar.confidence >= MIN_CONFIDENCE:
                    auto_wrapped = (
                        bar.state == 'EMPTY'
                        and self._auto_prev_state == 'TRACK'
                        and self._auto_prev_fill is not None
                        and self._auto_prev_fill >= int(self.visible_w * 0.7)
                    )
                    self._auto_prev_state = bar.state
                    self._auto_prev_fill = bar.fill
                if auto_wrapped:
                    delta += self._snap_wrap_clock_boundary(bar)
                    self._record_wrap()
                self._check_burst_bar_move(bar, auto_wrapped)
            warn = gs.warn
            if bar.state == 'OCCLUDED' or bar.occluded:
                mode = 'clock-occluded'
            elif bar.state in ('MAX', 'MAX_FADE'):
                mode = 'clock-bullet' if gs.bullet else 'clock'
            elif used_obs:
                mode = 'clock-calib'
            else:
                mode = 'clock-bullet' if gs.bullet else 'clock-pred'

        return FrameResult(
            idx=idx, t=t, fill=bar.fill, bar_state=bar.state,
            grey146=bar.grey146, grey88=bar.grey88,
            pause_ratio=pause.ratio, running=gs.running,
            digit_ratio=speed.digit_ratio, corr_2x=speed.corr_2x,
            has_digit=speed.has_digit, m=gs.m, bullet=gs.bullet,
            mode=mode, delta=delta,
            elapsed=self.elapsed, elapsed_f=self.elapsed_f, warn=warn,
            phase=self.calibrator.timing.phase(), err=pix_err,
            pause_drawn=pause.drawn, pause_solid=pause.solid,
            negative=neg, sign_run=sign_run, sign_thr=sign_thr,
            glyph=speed.glyph, bar_fill_count=self.bar_fill_count,
            bar_fill_frames=self.bar_fill_frames,
        )
