"""关卡门控、暂停滞回与当前逻辑速率解析。

从 state.py 拆出，集中管理「现在在不在关卡里」「游戏有没有暂停」「当前每秒走多少逻辑帧」。
针对实机录屏反馈补齐三道防线：
1. 解除 _bullet 粘滞死锁：一旦倍速键重新显示数字（has_digit=True）或恢复常规绘制，
   立刻退出子弹时间，不再因为某拍 m=nan 卡死在 6 帧/秒；
2. 拖拽子弹时间防抖：连续多拍既无数字又无常规箭头（且非暂停）才切 6 帧/秒，
   避免瞬时遮挡/闪烁引起莫名减速；
3. 非满费「条静止防误跑保护」：鼠标遮挡暂停键或打开设置/放弃行动弹窗时，
   若费用条在 TRACK 态下连续静止超过自适应阈值，自动冻结挂钟，绝不继续凭空计时。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..features import BarReading, PauseReading, SpeedReading

LOGICAL_FPS = 30.0
BULLET_FPS = 6.0

PAUSE_RUN_HI = 0.20
PAUSE_RUN_LO = 0.11
BATTLE_HOLD_FRAMES = 120
BAR_MOVE_HOLD = 60
BAR_PRESENT_STATES = ('TRACK', 'MAX', 'MAX_FADE', 'MAX_COVER', 'OCCLUDED')
# 连续多少拍倍速键全空白才视为拖拽子弹时间（防单拍闪烁/遮挡误减速）
DRAG_BLANK_HOLD = 4
# 放弃/设置弹窗全条彩色遮挡占比门限（正常鼠标光标仅占局部若干列）
MODAL_OCC_FRAC = 0.60
# 半遮挡 >>> 子弹时间 glyph 形状分下限（实测 06_30_all_states 运行态 0.404..0.536）
PARTIAL_BULLET_GLYPH_MIN = 0.38


@dataclass(frozen=True)
class GateState:
    """本拍门控判定结论。"""
    in_battle: bool
    running: bool
    paused: bool
    rate_fps: float          # 0.0 表示暂停或未知速率冻结
    m: float                 # 最近已知倍速（1.0 / 2.0）
    bullet: bool             # 当前是否处于子弹时间或拖拽子弹时间
    warn: str = ''


class BattleGate:
    """有状态的关卡与速率门控器。"""

    def __init__(self) -> None:
        self._run_prev: bool | None = None
        self._battle_hold: int = 0
        self._move_hold: int = 0
        self._last_fill: int | None = None
        self._last_state: str = ''
        self._digit_seen: bool = False
        self.last_m: float = 1.0
        self._bullet: bool = False
        self._drag_blank_run: int = 0
        # 费用条在 TRACK 态下连续像素不变的累计秒数（防鼠标遮挡暂停键 / 弹窗误跑表）
        self._track_still_s: float = 0.0
        # 暂停态且暂停键被遮挡期间，费用条有效正向推进的连续次数（自动解锁恢复计数）
        self._occ_bar_adv: int = 0
        # 边界态（EMPTY / fill < 2 / fill >= visible_w - 2）费用条连续静止秒数
        self._edge_still_s: float = 0.0

    def reset_battle(self) -> None:
        self._run_prev = None
        self._battle_hold = 0
        self._move_hold = 0
        self._last_fill = None
        self._last_state = ''
        self._digit_seen = False
        self._bullet = False
        self._drag_blank_run = 0
        self._track_still_s = 0.0
        self._occ_bar_adv = 0
        self._edge_still_s = 0.0

    def update(self, bar: BarReading, pause: PauseReading,
               speed: SpeedReading, dt: float = 0.0,
               frames_per_cost: float = 30.0, neg: bool = False,
               bar_w: float = 180.0, visible_w: float = 180.0) -> GateState:
        # 1) 倍速数字与子弹时间状态
        if speed.has_digit:
            self._bullet = False
            self._drag_blank_run = 0
            if not math.isnan(speed.m) and speed.m > 0:
                self.last_m = float(speed.m)
                self._digit_seen = True
        elif speed.bullet:
            self._bullet = True
            self._drag_blank_run = 0
        elif not speed.drawn and self._digit_seen:
            self._drag_blank_run += 1
        else:
            # 按钮可见（drawn=True）但既无数字也非子弹时间（如过场/暗态）
            self._bullet = False
            self._drag_blank_run = 0

        # 2) 暂停键滞回与遮挡保持（先取上一拍费用条读数，供遮挡期间费用条推进解锁）
        prev_fill = self._last_fill
        prev_state = self._last_state
        pause_occluded = bool(getattr(pause, 'occluded', False))
        occ_bar_resumed = False
        bar_can_adv = (
            bar.state in ('TRACK', 'MAX_COVER')
            and prev_state in ('TRACK', 'MAX_COVER', 'EMPTY')
            and not bar.occluded
        )
        prev_fill_eff = 0 if prev_state == 'EMPTY' else prev_fill
        if (pause_occluded and self._run_prev is False
                and bar_can_adv and prev_fill_eff is not None
                and bar.fill > prev_fill_eff):
            self._occ_bar_adv += 1
            if (self._occ_bar_adv >= 2
                    or (prev_state in ('TRACK', 'MAX_COVER') and (bar.fill - prev_fill_eff) >= 3)):
                occ_bar_resumed = True
        elif not pause_occluded or self._run_prev is not False:
            self._occ_bar_adv = 0

        if not pause.drawn or pause_occluded:
            # 按钮被遮挡/压暗不可见时：保持上一拍状态（从未见过运行态则保守暂停）；
            # 若暂停中光标留在按钮上但费用条持续正向推进，自动解锁恢复运行。
            running = False if self._run_prev is None else self._run_prev
            if pause_occluded and not running and occ_bar_resumed:
                running = True
                self._occ_bar_adv = 0
        elif self._run_prev is None:
            running = bool(pause.running)
        elif self._run_prev:
            running = bool(pause.running) or pause.ratio >= PAUSE_RUN_LO
        else:
            running = bool(pause.running) and pause.ratio >= PAUSE_RUN_HI
        self._run_prev = running
        paused = not running

        # 3) 关卡内外判定（进关必见 HUD；关内放宽至 HUD 或费用条在动）
        hud_present = bool(pause.drawn or speed.drawn or speed.has_digit or speed.bullet)
        bar_present = bar.state in BAR_PRESENT_STATES
        bar_moved = (
            bar.state == 'TRACK'
            and prev_state == 'TRACK'
            and prev_fill is not None
            and bar.fill != prev_fill
        )
        self._last_fill = bar.fill
        self._last_state = bar.state

        if bar_moved:
            self._move_hold = BAR_MOVE_HOLD
        elif self._move_hold > 0:
            self._move_hold -= 1

        if self._battle_hold > 0:
            if hud_present or (bar_present and self._move_hold > 0):
                self._battle_hold = BATTLE_HOLD_FRAMES
            else:
                self._battle_hold -= 1
            in_battle = self._battle_hold > 0
        else:
            if hud_present and (bar_present or bar.state == 'EMPTY'):
                self._battle_hold = BATTLE_HOLD_FRAMES
                in_battle = True
            else:
                in_battle = False

        if not in_battle:
            self._digit_seen = False
            self._bullet = False
            self._drag_blank_run = 0
            self._track_still_s = 0.0
            self._occ_bar_adv = 0
            self._edge_still_s = 0.0
            return GateState(False, running, paused, 0.0, self.last_m, False)

        if paused:
            # 真正暂停态（暂停键显示 ▶）必须清零静止计时，并已同步 _last_fill，
            # 避免暂停 >=0.35s 后解暂停第 1 帧（费用条尚未跳像素）立即误触发 bar-still-freeze。
            self._track_still_s = 0.0
            self._edge_still_s = 0.0
            return GateState(True, False, True, 0.0, self.last_m, self._bullet)

        eff_bar_w = max(1.0, float(bar_w))
        eff_visible_w = max(1.0, float(visible_w))

        # 3.5) 放弃/设置弹窗全条彩色遮挡保护：
        #      弹窗同时盖住右上角按钮与大片费用条（>=60% 列彩色遮挡且无倍速数字/子弹图标），
        #      立即按暂停冻结；不影响正常战斗中鼠标光标局部遮挡费用条。
        if (bar.occluded and bar.occluded_cols >= MODAL_OCC_FRAC * eff_bar_w
                and not speed.has_digit and not speed.bullet):
            self._track_still_s = 0.0
            self._edge_still_s = 0.0
            return GateState(True, False, True, 0.0, self.last_m,
                             self._bullet, 'modal-occluded')

        # 4) 解析运行态逻辑帧率
        warn = ''
        explicit_bullet = bool(self._bullet or speed.bullet)
        partial_bullet = (
            not speed.has_digit
            and not speed.bullet
            and not math.isnan(speed.glyph)
            and speed.glyph >= PARTIAL_BULLET_GLYPH_MIN
        )
        if explicit_bullet:
            rate_fps = BULLET_FPS
        elif speed.has_digit and not math.isnan(speed.m) and speed.m > 0:
            rate_fps = LOGICAL_FPS * float(speed.m)
        elif partial_bullet:
            rate_fps = BULLET_FPS
            warn = 'bullet-assumed'
        elif self._drag_blank_run >= DRAG_BLANK_HOLD:
            rate_fps = BULLET_FPS
            warn = 'bullet-assumed'
        elif self._digit_seen:
            rate_fps = LOGICAL_FPS * self.last_m
        else:
            rate_fps = LOGICAL_FPS
            warn = 'speed-default-1x'

        # 5) 非满费条静止防误跑保护（仅在非暂停活跃态且非显式子弹时间、有效 TRACK 下累计）：
        #    - 条尾满宽 clamp 区（fill >= visible_w - 2）可能合法静止多帧，豁免累计；
        #    - 门限按真实 bar_w 与最坏平段时长自适应放宽，不设 2.0s 硬上限以兼容 240/300+ fpc 慢档。
        if (explicit_bullet or bar.state != 'TRACK' or bar.occluded
                or bar.fill < 2 or bar.fill >= eff_visible_w - 2):
            self._track_still_s = 0.0
        elif prev_state == 'TRACK' and prev_fill == bar.fill:
            self._track_still_s += max(0.0, dt)
        else:
            self._track_still_s = 0.0

        eff_period = max(30.0, float(frames_per_cost)) * (2.0 if neg else 1.0)
        eff_rate = max(1.0, float(rate_fps))
        px_per_sec = max(0.05, (eff_bar_w / eff_period) * eff_rate)
        worst_plateau_frames = math.ceil(eff_period / eff_bar_w) + 1
        worst_plateau_s = worst_plateau_frames / eff_rate
        still_limit_s = max(0.35, 3.5 / px_per_sec, worst_plateau_s * 2.5)

        # 5.5) 边界态（EMPTY / fill < 2 / fill >= visible_w - 2）静止保护：
        #      防止运行中在条空/满条末像素边界暂停且光标恰好挡住暂停键时无限跑表。
        any_bullet = explicit_bullet or (warn == 'bullet-assumed')
        is_edge_bar = (
            not any_bullet
            and not bar.occluded
            and bar.state in ('TRACK', 'EMPTY')
            and (bar.state == 'EMPTY' or bar.fill < 2 or bar.fill >= eff_visible_w - 2)
        )
        if is_edge_bar:
            if prev_state == bar.state and prev_fill == bar.fill:
                self._edge_still_s += max(0.0, dt)
            else:
                self._edge_still_s = 0.0
        else:
            self._edge_still_s = 0.0

        if pause_occluded:
            edge_limit_s = max(0.65, 16.0 / eff_rate, still_limit_s * 1.5)
        else:
            edge_limit_s = max(1.20, 20.0 / eff_rate, still_limit_s * 2.0)

        if self._track_still_s >= still_limit_s or self._edge_still_s >= edge_limit_s:
            # 触发静止冻结时不清零静止计时，保持持续冻结直到费用条移动或真正进入暂停态
            return GateState(True, False, True, 0.0, self.last_m,
                             self._bullet, 'bar-still-freeze')

        return GateState(True, True, False, rate_fps, self.last_m,
                         explicit_bullet or (warn == 'bullet-assumed'), warn)
