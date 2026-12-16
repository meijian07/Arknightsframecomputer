"""基于 fp24 定点模型的费用条观测校准器。

职责：在「挂钟主驱动」架构下，将费用条像素作为**辅助绝对标尺**：
1. 仅在 bar.state == 'TRACK'、confidence >= 0.75、fill >= MIN_DETECTABLE_WIDTH 时参与观测；
2. 遇到 OCCLUDED（鼠标光标遮挡）/ MAX_COVER / MAX / MAX_FADE / EMPTY 时直接返回 0 修正，
   完全交由挂钟平稳顶住；
3. 在像素发生清晰变化沿（或跨周期回卷）时，把 fp24 推算的观测相位与挂钟预测相位求残差：
   - 残差在死区（<= 0.5 帧）内不干预；
   - 小残差（<= max_err）以阻尼系数平滑拉齐；
   - 大跳变（> max_err）判定为异常干扰，直接拒收，绝不硬掰整周期（不变量 #6）。
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from ..features import BarReading
from ..fp24 import CostTiming, EPSILON_RAW, SPEED_NEGATIVE, SPEED_NORMAL, required_from_frames
from ..synthesis import MIN_DETECTABLE_WIDTH, synthesized_width

MIN_CONFIDENCE = 0.75
DEADBAND_FRAMES = 0.5
DAMPING = 0.45
MAX_PIX_ERR = 4
REJECT_REANCHOR_S = 0.25


@dataclass(frozen=True)
class CalibOutcome:
    """单拍观测校准结论。"""
    correction_f: float      # 建议施加给 ClockIntegrator 的修正量（帧）
    used_obs: bool           # 本拍是否采纳了费用条观测
    wrapped: bool            # 本拍是否检测到费用条回卷
    phase: float             # 当前参考相位 0..1
    pixel_err: int           # 观测宽度与模型宽度的像素差


class BarCalibrator:
    """费用条相位观测校准器。"""

    def __init__(self, bar_w: int, bar_width_frac: float = None,
                 visible_w: int = None, frames_per_cost: float = 30.0) -> None:
        self.bar_w = int(bar_w)
        self.bar_width_frac = float(bar_width_frac) if bar_width_frac else float(bar_w)
        self.visible_w = int(visible_w) if visible_w else self.bar_w
        self.frames_per_cost = float(frames_per_cost)
        self.timing = CostTiming(required=required_from_frames(self.frames_per_cost))
        self._anchored: bool = False
        self._frac_phase_f: float = 0.0
        self._last_fill: int | None = None
        self._last_state: str = ''
        self._reject_s: float = 0.0
        self.wrap_count: int = 0

    def set_frames_per_cost(self, fpc: float) -> None:
        self.frames_per_cost = float(fpc)
        self.timing = CostTiming(required=required_from_frames(self.frames_per_cost))
        self._anchored = False
        self._frac_phase_f = 0.0
        self._last_fill = None
        self._last_state = ''
        self._reject_s = 0.0

    def reset(self) -> None:
        self.timing = CostTiming(required=required_from_frames(self.frames_per_cost))
        self._anchored = False
        self._frac_phase_f = 0.0
        self._last_fill = None
        self._last_state = ''
        self._reject_s = 0.0
        self.wrap_count = 0

    def resync(self) -> None:
        self._anchored = False
        self._last_fill = None
        self._reject_s = 0.0

    def _speed_val(self, neg: bool) -> int:
        return SPEED_NEGATIVE if neg else SPEED_NORMAL

    def _model_width(self, timing: CostTiming) -> int:
        w = synthesized_width(self.bar_w, self.bar_width_frac, timing.phase())
        return min(w, self.visible_w)

    def _period_frames(self, neg: bool) -> int:
        base = max(1, int(round(self.frames_per_cost)))
        return base * 2 if neg else base

    def _max_wrap_snap(self, neg: bool) -> int:
        """满条到空条回卷交界处的最大直接吸附窗口（逻辑帧）。"""
        period = self._period_frames(neg)
        return max(3, min(6, period // 15))

    def _align_on_empty_wrap(self, neg: bool, *, post_pause: bool,
                             pred_df: float, is_edge: bool) -> float:
        """以「满条 -> 空条」事件作为最高优先级绝对锚点，直接消除周期交界残差。

        - 若挂钟偏慢（frames_since_cycle_start 仍在旧周期末尾 max_snap 帧内），
          直接一次性吸附补齐到新周期第 0 帧（绕过死区与阻尼/1.25 截断）；
        - 若连续运行边沿挂钟超前跨入新周期（1 <= cyc <= max_snap），
          回拨参考相位并向挂钟施加等量刹车，不让整数帧倒退且严格守恒。
        - 一旦已落定于 cyc == 0 则保持幂等返回 0.0。
        """
        if not self._anchored:
            return 0.0
        spd = self._speed_val(neg)
        max_snap = self._max_wrap_snap(neg)
        cyc = self.timing.frames_since_cycle_start
        if cyc != 0:
            rem_wrap = self.timing.frames_until_recovery(spd, limit=max_snap)
            if 1 <= rem_wrap <= max_snap:
                res = float(rem_wrap) - self._frac_phase_f
                if res > 1e-6:
                    self._shift_timing(res, neg)
                    return res
            if not post_pause and is_edge and 1 <= cyc <= max_snap:
                upper = max(0.5, float(pred_df))
                excess = (float(cyc) + self._frac_phase_f) - upper
                if excess > 0.25:
                    self._shift_timing(-excess, neg)
                    return -excess
        return 0.0

    def next_frame_exceeds(self, fill: int, neg: bool) -> bool:
        """检查当前参考相位再推进 1 逻辑帧后，模型宽度是否严格大于 fill + 1。

        用于区分 30/60fpc 独立像素台阶与 120/240fpc 合法双帧/多帧像素平台。
        """
        if not self._anchored:
            return False
        probe = self.timing.copy()
        probe.advance_one_frame(self._speed_val(neg))
        return self._model_width(probe) > fill + 1

    def is_plateau_frame(self, fill: int, neg: bool) -> bool:
        """判断当前参考相位是否处于合法的「同像素宽多帧平台」（如 240fpc 双帧平段）。

        要求当前模型宽度与观测 fill 吻合（差 <= 1px），且再推进 1 逻辑帧后模型宽度保持不变。
        30/60/120fpc（218px 宽）每帧模型宽度均严格递增，返回 False，避免误伤空按。
        """
        if not self._anchored:
            return False
        cur_w = self._model_width(self.timing)
        if abs(cur_w - fill) > 1:
            return False
        probe = self.timing.copy()
        probe.advance_one_frame(self._speed_val(neg))
        return self._model_width(probe) == cur_w

    def clamp_stationary_fill(self, fill: int, neg: bool,
                              *, reset_frac: bool = False) -> int:
        """当费用条确认静止于 fill 时，防止参考相位超前到模型宽度 > fill + 1 的后续帧。

        返回向前回退的整帧数（0..2）。
        """
        if not self._anchored:
            return 0
        spd = self._speed_val(neg)
        rewound = 0
        while rewound < 2 and self._model_width(self.timing) > fill + 1:
            self.timing.rewind_one_frame(spd)
            rewound += 1
        if reset_frac:
            self._frac_phase_f = 0.0
        elif rewound > 0:
            self._frac_phase_f = 0.999
        return rewound

    def _full_bar_timing(self, neg: bool) -> CostTiming:
        """构造 fp24 边界周期之后（第 12+ 费等）满条末帧的精确相位状态。

        在 fp24 累加器跨过首次边界周期（如 30fpc 第 11 费）后，每周期起点带约 +1 帧残余，
        周期末帧相位落在 ~0.99999（显示满槽宽如 218px），下一帧回卷为 EMPTY(0)。
        """
        period = self._period_frames(neg)
        return CostTiming(
            required=self.timing.required,
            accumulator=max(0, self.timing.required - EPSILON_RAW - 1),
            frames_since_cycle_start=max(0, period - 1),
            cycles=max(self.timing.cycles, 11),
        )

    def _try_upgrade_late_cycle(self, target_fill: int, neg: bool,
                                prev_fill: int | None, prev_state: str) -> bool:
        """当首周期模型未覆盖满条末帧（如 218px）时，将参考相位平滑升级到后期周期相位。"""
        if target_fill < self.visible_w - 2:
            return False
        spd = self._speed_val(neg)
        rem = self.timing.frames_until_recovery(spd, limit=2)
        if 1 <= rem <= 2:
            fb = self._full_bar_timing(neg)
            for _ in range(rem):
                fb.rewind_one_frame(spd)
            self.timing = fb
            return True
        if (prev_state == 'TRACK' and prev_fill is not None
                and prev_fill >= int(self.visible_w * 0.7)):
            if self.timing.frames_since_cycle_start == 0:
                self.timing = self._full_bar_timing(neg)
                return True
            if (self.timing.frames_since_cycle_start == 1
                    and self.timing.accumulator < int(spd * 1.5)):
                fb = self._full_bar_timing(neg)
                fb.advance_one_frame(spd)
                self.timing = fb
                return True
        return False

    def _anchor_from_fill(self, fill: int, neg: bool) -> tuple[CostTiming, int]:
        """在单个周期内寻找最匹配 fill 的 fp24 相位点。"""
        period = self._period_frames(neg)
        spd = self._speed_val(neg)
        probe = CostTiming(required=self.timing.required)
        best_t = probe.copy()
        best_err = abs(self._model_width(probe) - fill)
        for _ in range(period):
            probe.advance_one_frame(spd)
            err = abs(self._model_width(probe) - fill)
            if err < best_err:
                best_err = err
                best_t = probe.copy()
                if best_err == 0:
                    break
        if best_err > 1 and fill >= self.visible_w - 2:
            fb = self._full_bar_timing(neg)
            err_fb = abs(self._model_width(fb) - fill)
            if err_fb < best_err:
                best_err = err_fb
                best_t = fb
        return best_t, best_err

    def _shift_timing(self, df: float, neg: bool) -> None:
        """按帧数增量 df（可正可负）同步推进或回拨内部 fp24 相位参考。"""
        spd = self._speed_val(neg)
        acc = self._frac_phase_f + df
        whole = int(math.floor(acc + 1e-6))
        rem = acc - whole
        self._frac_phase_f = 0.0 if rem < 0.0 else rem
        if whole > 0:
            for _ in range(whole):
                self.timing.advance_one_frame(spd)
        elif whole < 0:
            for _ in range(-whole):
                self.timing.rewind_one_frame(spd)

    def _advance_timing(self, df: float, neg: bool) -> None:
        """按挂钟预测帧数 df 同步推进内部 fp24 相位参考。"""
        self._shift_timing(df, neg)

    def anchor_if_needed(self, bar: BarReading, neg: bool) -> bool:
        """在暂停态静默对齐初始参考相位（不产生任何挂钟修正）。"""
        if self._anchored:
            return False
        if bar.state != 'TRACK' or bar.occluded or bar.confidence < MIN_CONFIDENCE:
            return False
        if bar.fill < MIN_DETECTABLE_WIDTH:
            return False
        t_anc, err = self._anchor_from_fill(bar.fill, neg)
        if err <= MAX_PIX_ERR:
            self.timing = t_anc
            self._frac_phase_f = 0.0
            self._last_fill = bar.fill
            self._last_state = bar.state
            self._reject_s = 0.0
            self._anchored = True
            return True
        return False

    def _find_signed_residual(self, target_fill: int, neg: bool,
                              max_search: int,
                              allow_wrap: bool = True) -> tuple[int, int]:
        """在当前参考相位附近按 |k| = 1, 2, ... 对称交替由近及远寻找最接近 target_fill 的帧残差。

        allow_wrap=False 时禁止正向或负向搜索跨越周期边界，避免在周期头尾被误拉跨周期。
        返回 (best_shift_frames, best_pixel_err)。
        """
        spd = self._speed_val(neg)
        # 先检查 0 偏移
        cur_w = self._model_width(self.timing)
        best_shift = 0
        best_err = abs(cur_w - target_fill)
        if best_err == 0:
            return 0, 0

        fwd = self.timing.copy()
        bwd = self.timing.copy()
        fwd_alive = True
        bwd_alive = True

        for k in range(1, max_search + 1):
            if fwd_alive:
                wrapped_fwd = fwd.advance_one_frame(spd)
                if wrapped_fwd and not allow_wrap:
                    fwd_alive = False
                else:
                    err = abs(self._model_width(fwd) - target_fill)
                    if err < best_err:
                        best_err = err
                        best_shift = k
                        if best_err == 0:
                            break

            if bwd_alive:
                wrapped_bwd = bwd.rewind_one_frame(spd)
                if wrapped_bwd and not allow_wrap:
                    bwd_alive = False
                else:
                    err = abs(self._model_width(bwd) - target_fill)
                    if err < best_err:
                        best_err = err
                        best_shift = -k
                        if best_err == 0:
                            break

            if not fwd_alive and not bwd_alive:
                break

        return best_shift, best_err

    def observe(self, bar: BarReading, pred_df: float, neg: bool,
                *, post_pause: bool = False, dt: float = 0.0,
                allow_same_fill: bool = False,
                burst_wrapped: bool = False) -> CalibOutcome:
        """输入本拍费用条观测与挂钟预测增量，输出轻量校准修正量。

        post_pause=True：刚切入真正暂停态后的短暂稳定窗口，仅做正向补齐
        （捕获暂停键切回后延迟渲染的费用条推进，或补齐 run=1 极短步进的剩余亚帧），
        绝不产生负修正。
        """
        # 1) 推进参考相位
        if pred_df > 0.0 and self._anchored:
            self._shift_timing(pred_df, neg)

        step_s = float(dt) if dt > 0.0 else (max(0.0, float(pred_df)) / 30.0)
        prev_fill = self._last_fill
        prev_state = self._last_state
        self._last_fill = bar.fill
        self._last_state = bar.state

        # 2) 遮挡 / 满费 / 空条 / 低置信度：完全信任挂钟，不做像素拉扯
        if bar.state != 'TRACK' or bar.occluded or bar.confidence < MIN_CONFIDENCE:
            self._reject_s = 0.0
            wrapped = (
                bar.state == 'EMPTY'
                and prev_state == 'TRACK'
                and prev_fill is not None
                and prev_fill >= int(self.visible_w * 0.7)
            )
            if wrapped:
                self.wrap_count += 1
            if (self._anchored and bar.state == 'EMPTY'
                    and not bar.occluded and bar.confidence >= MIN_CONFIDENCE
                    and (wrapped or (post_pause and burst_wrapped))):
                # 满条 -> 空条是最清晰的周期完成边界，优先级高于挂钟连续计数：
                # 运行态边沿与暂停稳定窗统一走无阻尼回卷对齐，且一旦 cyc == 0 严格幂等。
                corr = self._align_on_empty_wrap(
                    neg, post_pause=post_pause, pred_df=pred_df, is_edge=wrapped,
                )
                if abs(corr) > 1e-6:
                    return CalibOutcome(corr, True, wrapped, self.timing.phase(), 0)
            return CalibOutcome(0.0, False, wrapped, self.timing.phase(), 0)

        # 3) 头几帧死区（fill < 2px）：挂钟已平稳走，不强行反查像素
        if bar.fill < MIN_DETECTABLE_WIDTH:
            self._reject_s = 0.0
            return CalibOutcome(0.0, False, False, self.timing.phase(), 0)

        # 4) 首次起锚（只对齐相位参考，不改写挂钟已数帧数）
        if not self._anchored:
            t_anc, err = self._anchor_from_fill(bar.fill, neg)
            if err <= MAX_PIX_ERR:
                self.timing = t_anc
                self._frac_phase_f = 0.0
                self._reject_s = 0.0
                self._anchored = True
            return CalibOutcome(0.0, False, False, self.timing.phase(), err)

        # 检测跨周期回卷（上一拍高位 -> 本拍低位）
        wrapped = (
            prev_state == 'TRACK'
            and prev_fill is not None
            and prev_fill >= int(self.visible_w * 0.7)
            and bar.fill <= int(self.visible_w * 0.25)
        )
        if wrapped:
            self.wrap_count += 1

        # 5) 低回费平段保护：如果本拍 fill 与上一拍完全没变，说明处于像素平段（如 240 帧/费）
        #    或空按静止态，没有新的边沿信息，直接信任挂钟推进，避免平段误把挂钟往回拉！
        #    普通非子弹空按的超前相位回滚与挂钟刹车已由上层 Counter.step 守恒处理，校准器内部绝不静默回拨。
        #    特例：短突发段内已观测到费用条跳变且刚切回暂停（post_pause & allow_same_fill）时，
        #    允许跳过此早退，一次性补齐 run=1 截断或死区/阻尼残留的正向亚帧余量。
        if (not wrapped and not (post_pause and allow_same_fill)
                and prev_state == 'TRACK' and prev_fill == bar.fill):
            if self._reject_s > 0.0 and not post_pause:
                self._reject_s += step_s
            return CalibOutcome(0.0, False, False, self.timing.phase(), 0)

        # 6) 仅在像素出现清晰跳变沿时计算残差并做阻尼拉齐
        period = self._period_frames(neg)
        max_err = max(4, min(10, period // 6))
        cur_phase = self.timing.phase()
        obs_frac = bar.fill / max(1.0, float(self.visible_w))
        across_boundary = (
            (cur_phase < 0.25 and obs_frac > 0.75)
            or (cur_phase > 0.75 and obs_frac < 0.25)
        )
        allow_wrap = bool(wrapped or prev_state != 'TRACK' or across_boundary)
        shift, pix_err = self._find_signed_residual(
            bar.fill, neg, max_search=max_err, allow_wrap=allow_wrap
        )

        if pix_err > MAX_PIX_ERR and bar.fill >= self.visible_w - 2:
            if self._try_upgrade_late_cycle(bar.fill, neg, prev_fill, prev_state):
                shift, pix_err = self._find_signed_residual(
                    bar.fill, neg, max_search=max_err, allow_wrap=allow_wrap
                )

        if pix_err > MAX_PIX_ERR:
            # 像素无法合理解释（疑似瞬间特效/杂色或长时间失步）：拒收；
            # 若连续拒收超过 REJECT_REANCHOR_S（0.25s），静默重锚参考相位（不改写挂钟已数帧数）
            if not post_pause:
                self._reject_s += step_s
                if self._reject_s >= REJECT_REANCHOR_S:
                    t_anc, anc_err = self._anchor_from_fill(bar.fill, neg)
                    if anc_err <= MAX_PIX_ERR:
                        self.timing = t_anc
                        self._frac_phase_f = 0.0
                        self._reject_s = 0.0
                        self._anchored = True
            return CalibOutcome(0.0, False, wrapped, self.timing.phase(), pix_err)

        self._reject_s = 0.0

        # 离散逻辑帧 m 对应连续时间区间 [m, m + 1)，计算连续参考相位到该区间的有向距离：
        # - shift == 0：当前连续参考已落在观测帧区间内，残差为 0（避免合法亚帧余量误触发刹车）
        # - shift > 0 ：挂钟落后于观测帧起点，距离为 shift - _frac_phase_f > 0
        # - shift < 0 ：挂钟超前于观测帧终点，距离为 (shift + 1) - _frac_phase_f <= 0
        if shift == 0:
            res = 0.0
        elif shift > 0:
            res = float(shift) - self._frac_phase_f
        else:
            res = float(shift + 1) - self._frac_phase_f

        if post_pause:
            # 暂停后稳定窗：只兑现明确的正向延迟推进或短步进剩余余量，且单次最多补齐 1.0 帧
            if res <= 1e-6:
                return CalibOutcome(0.0, True, wrapped, self.timing.phase(), pix_err)
            corr = min(1.0, res) if res <= 1.2 else min(1.0, res * DAMPING)
            self._shift_timing(corr, neg)
            return CalibOutcome(corr, True, wrapped, self.timing.phase(), pix_err)

        if wrapped and pix_err <= 2 and 0.0 < res <= 2.0:
            self._shift_timing(res, neg)
            return CalibOutcome(res, True, wrapped, self.timing.phase(), pix_err)

        if abs(res) <= DEADBAND_FRAMES:
            return CalibOutcome(0.0, True, wrapped, self.timing.phase(), pix_err)

        corr = res * DAMPING
        # 同步微调参考相位（正向推进 & 负向回拨），防止下一拍重复累加同一残差
        if abs(corr) > 1e-6:
            self._shift_timing(corr, neg)
        return CalibOutcome(corr, True, wrapped, self.timing.phase(), pix_err)

    def observe_pause_step(self, bar: BarReading, neg: bool, *,
                           base_fill: int | None = None,
                           base_state: str = '') -> CalibOutcome:
        """在持续暂停态下捕获被抓屏抖动整段跨过的单帧步进（仅正向补齐 <= 1.0 帧）。

        调用方须保证 bar 在暂停态下已连续稳定 >= 2 拍且无遮挡，避免白色光标闪过误判。
        """
        if not self._anchored or bar.occluded or bar.confidence < MIN_CONFIDENCE:
            return CalibOutcome(0.0, False, False, self.timing.phase(), 0)

        if (bar.state == 'EMPTY' and base_state == 'TRACK'
                and base_fill is not None and base_fill >= int(self.visible_w * 0.7)):
            self._last_fill = bar.fill
            self._last_state = bar.state
            self.wrap_count += 1
            corr = self._align_on_empty_wrap(
                neg, post_pause=True, pred_df=0.0, is_edge=True,
            )
            if corr > 1e-6:
                return CalibOutcome(corr, True, True, self.timing.phase(), 0)
            return CalibOutcome(0.0, False, True, self.timing.phase(), 0)

        if (bar.state == 'TRACK' and bar.fill >= MIN_DETECTABLE_WIDTH
                and base_state == 'TRACK' and base_fill is not None
                and bar.fill > base_fill):
            shift, pix_err = self._find_signed_residual(
                bar.fill, neg, max_search=2, allow_wrap=False
            )
            if pix_err > MAX_PIX_ERR and bar.fill >= self.visible_w - 2:
                if self._try_upgrade_late_cycle(bar.fill, neg, base_fill, base_state):
                    shift, pix_err = self._find_signed_residual(
                        bar.fill, neg, max_search=2, allow_wrap=False
                    )
            if pix_err > MAX_PIX_ERR or shift <= 0:
                return CalibOutcome(0.0, False, False, self.timing.phase(), pix_err)
            res = float(shift) - self._frac_phase_f
            if res <= 1e-6 or res > 1.25:
                return CalibOutcome(0.0, False, False, self.timing.phase(), pix_err)
            corr = min(1.0, res)
            self._shift_timing(corr, neg)
            self._last_fill = bar.fill
            self._last_state = bar.state
            self._reject_s = 0.0
            return CalibOutcome(corr, True, False, self.timing.phase(), pix_err)

        return CalibOutcome(0.0, False, False, self.timing.phase(), 0)
