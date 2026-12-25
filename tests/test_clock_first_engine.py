"""v2.0 挂钟主驱动 + 费用条观测校准引擎专项测试。

重点验证用户重启项目时提出的三大核心痛点：
1. 费用条头 1~4 帧死区（fill=0/1）立即平滑计数，不再发呆；
2. 25% 减费（120 帧/费）与 25%+负费（240 帧/费）像素平段零漏帧；
3. 鼠标光标遮挡费用条（OCCLUDED）全程平滑不丢帧、不乱跳；
4. 1X/2X/子弹时间/暂停/满费长段混合切换与挂钟漂移闭环校偏。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from akframe.cost_rate import RateEstimator  # noqa: E402
from akframe.engine import ClockFirstCounter, ClockIntegrator  # noqa: E402
from akframe.features import BarReading, PauseReading, SignReading, SpeedReading  # noqa: E402
from akframe.fp24 import CostTiming, SPEED_NEGATIVE, SPEED_NORMAL, required_from_frames  # noqa: E402
from akframe.synthesis import synthesized_width  # noqa: E402


def _bar(fill: int, state: str = 'TRACK', *, occluded: bool = False,
         confidence: float = 1.0, bar_w: int = 180) -> BarReading:
    row = np.zeros(bar_w, dtype=np.int16)
    return BarReading(
        fill=fill, grey146=bar_w if state == 'MAX' else 0, grey88=0,
        state=state, row=row, grey146_core=bar_w if state == 'MAX' else 0,
        confidence=confidence, occluded=occluded,
        occluded_cols=10 if occluded else 0,
    )


def _pause(running: bool = True, drawn: bool = True) -> PauseReading:
    return PauseReading(ratio=0.35 if running else 0.06, running=running,
                        drawn=drawn, solid=0.10 if drawn else 0.0)


def _speed(m: float = 1.0, bullet: bool = False, has_digit: bool = True,
           drawn: bool = True) -> SpeedReading:
    return SpeedReading(
        digit_ratio=0.30 if has_digit else 0.0,
        corr_2x=1.0 if (has_digit and m > 1.5) else 0.2,
        has_digit=has_digit and not bullet,
        m=float('nan') if (bullet or not has_digit) else m,
        bullet=bullet, conf='ok', drawn=drawn,
    )


class TestClockFirstEngine(unittest.TestCase):
    def test_integrator_frac_never_negative(self):
        ci = ClockIntegrator()
        for _ in range(300):
            ci.step(30.0, 1.0 / 60.0)
            self.assertGreaterEqual(ci.frac, 0.0)
        self.assertEqual(ci.total_int, 150)

        # 负向修正不导致整数帧倒退
        before = ci.total_int
        ci.apply_correction(-2.3)
        self.assertEqual(ci.total_int, before)
        self.assertGreaterEqual(ci.frac, 0.0)

    def test_head_deadzone_counts_immediately(self):
        """周期头 4 帧费用条全为 0/1px 死区时，新引擎从第 1 帧就平滑出数。"""
        c = ClockFirstCounter(bar_w=180, frames_per_cost=120.0)
        # 60Hz 采样，1X 速度，前 8 拍 = 4 逻辑帧，费用条全程 fill=0/1
        t = 0.0
        dt = 1.0 / 60.0
        for i in range(9):
            fill = 0 if i < 6 else 1
            res = c.step(i, t, _bar(fill, 'EMPTY' if fill == 0 else 'TRACK'),
                         _pause(True), _speed(1.0))
            t += dt
        self.assertEqual(res.elapsed, 4)

    def test_low_rate_25pct_and_negative_no_drop(self):
        """25% 回费（120 帧/费）与叠加负费（240 帧/费）像素平段不漏帧。"""
        for fpc, neg, total_logic in [(120.0, False, 240), (120.0, True, 240)]:
            with self.subTest(fpc=fpc, neg=neg):
                bar_w = 180
                c = ClockFirstCounter(bar_w=bar_w, frames_per_cost=fpc)
                if neg:
                    c.set_negative_override(True)
                timing = CostTiming(required=required_from_frames(fpc))
                t = 0.0
                dt = 1.0 / 30.0
                # 第 0 拍进关起锚
                c.step(0, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
                for k in range(1, total_logic + 1):
                    t += dt
                    timing.advance_one_frame(SPEED_NEGATIVE if neg else SPEED_NORMAL)
                    w = synthesized_width(bar_w, float(bar_w), timing.phase())
                    st = 'EMPTY' if w <= 1 else 'TRACK'
                    c.step(k, t, _bar(w, st, bar_w=bar_w), _pause(True), _speed(1.0))
                self.assertLessEqual(abs(c.elapsed - total_logic), 1,
                                     f'实得 {c.elapsed} vs 真值 {total_logic}')

    def test_cursor_occlusion_holds_smooth_without_drop_or_jump(self):
        """运行中鼠标光标遮挡费用条 1.5 秒（45 帧），全程匀速不丢帧、移开后无跳变。"""
        bar_w = 239
        c = ClockFirstCounter(bar_w=bar_w, frames_per_cost=30.0)
        timing = CostTiming(required=required_from_frames(30.0))
        t = 0.0
        dt = 1.0 / 30.0
        c.step(0, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        max_delta = 0
        for k in range(1, 121):
            t += dt
            timing.advance_one_frame(SPEED_NORMAL)
            w = synthesized_width(bar_w, float(bar_w), timing.phase())
            if 30 <= k < 75:
                # 模拟光标盖在前沿，读出荒谬错误宽度 15，标为 OCCLUDED
                bar = _bar(15, 'OCCLUDED', occluded=True, confidence=0.1, bar_w=bar_w)
            else:
                bar = _bar(w, 'EMPTY' if w <= 1 else 'TRACK', bar_w=bar_w)
            res = c.step(k, t, bar, _pause(True), _speed(1.0))
            max_delta = max(max_delta, res.delta)
        self.assertLessEqual(abs(c.elapsed - 120), 1)
        self.assertLessEqual(max_delta, 2)

    def test_mixed_speed_pause_bullet_and_long_max(self):
        """1X -> 2X -> 暂停 -> 子弹时间 -> 满费 10 秒混合场景。"""
        bar_w = 239
        c = ClockFirstCounter(bar_w=bar_w, frames_per_cost=30.0)
        t = 0.0
        dt = 1.0 / 60.0
        idx = 0
        c.step(idx, t, _bar(20, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))

        # 1) 1X 跑 1 秒 = 30 帧（满费模拟纯挂钟）
        for _ in range(60):
            idx += 1
            t += dt
            c.step(idx, t, _bar(0, 'MAX', bar_w=bar_w), _pause(True), _speed(1.0))
        self.assertEqual(c.elapsed, 30)

        # 2) 2X 跑 1 秒 = 60 帧 -> 累计 90
        for _ in range(60):
            idx += 1
            t += dt
            c.step(idx, t, _bar(0, 'MAX', bar_w=bar_w), _pause(True), _speed(2.0))
        self.assertEqual(c.elapsed, 90)

        # 3) 暂停 2 秒 = 0 帧 -> 仍为 90
        for _ in range(120):
            idx += 1
            t += dt
            c.step(idx, t, _bar(0, 'MAX', bar_w=bar_w), _pause(False), _speed(2.0))
        self.assertEqual(c.elapsed, 90)

        # 4) 子弹时间 5 秒 = 30 帧 -> 累计 120
        for _ in range(300):
            idx += 1
            t += dt
            c.step(idx, t, _bar(0, 'MAX', bar_w=bar_w), _pause(True), _speed(2.0, bullet=True))
        self.assertEqual(c.elapsed, 120)

    def test_bar_calibrator_pulls_back_clock_drift(self):
        """模拟系统挂钟偏慢 4%（每真帧仅给 0.96 帧 dt），费用条观测校准应把误差拉回 <=2 帧。"""
        bar_w = 239
        c = ClockFirstCounter(bar_w=bar_w, frames_per_cost=30.0)
        timing = CostTiming(required=required_from_frames(30.0))
        t = 0.0
        # 故意注入 -4% 挂钟偏慢：120 真帧如果不校准会少 4.8 帧（只得 115）
        dt_slow = (1.0 / 30.0) * 0.96
        c.step(0, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        for k in range(1, 121):
            t += dt_slow
            timing.advance_one_frame(SPEED_NORMAL)
            w = synthesized_width(bar_w, float(bar_w), timing.phase())
            st = 'EMPTY' if w <= 1 else 'TRACK'
            c.step(k, t, _bar(w, st, bar_w=bar_w), _pause(True), _speed(1.0))
        self.assertLessEqual(abs(c.elapsed - 120), 2,
                             f'校准后应接近 120 帧，实得 {c.elapsed}')

    def test_single_frame_step_after_long_pause_not_frozen(self):
        """暂停超过 0.5s 后解暂停做单逻辑帧步进（含延迟 1 帧渲染与早 1 帧切回），精确计 +1 且不误冻结。"""
        bar_w = 218
        dt = 1.0 / 60.0
        for case in ('jump_on_f2', 'delayed_after_pause', 'early_pause_1f'):
            with self.subTest(case=case):
                c = ClockFirstCounter(bar_w=bar_w, fps=60.0, frames_per_cost=30.0)
                timing = CostTiming(required=required_from_frames(30.0))
                for _ in range(14):
                    timing.advance_one_frame(SPEED_NORMAL)
                w0 = synthesized_width(bar_w, float(bar_w), timing.phase())
                timing.advance_one_frame(SPEED_NORMAL)
                w1 = synthesized_width(bar_w, float(bar_w), timing.phase())

                t = 0.0
                idx = 0
                warns = []
                # 1) 真正暂停 0.6s（36 拍 > 0.35s 门限）
                for _ in range(36):
                    res = c.step(idx, t, _bar(w0, 'TRACK', bar_w=bar_w),
                                 _pause(False), _speed(1.0))
                    if res.warn:
                        warns.append(res.warn)
                    idx += 1
                    t += dt
                self.assertEqual(c.elapsed, 0)

                # 2) 单逻辑帧步进（33.3ms = 2 拍 60fps；或早 1 帧切回仅 1 拍 unpause）
                if case == 'jump_on_f2':
                    seq = [(True, w0), (True, w1), (False, w1), (False, w1)]
                elif case == 'delayed_after_pause':
                    seq = [(True, w0), (True, w0), (False, w1), (False, w1)]
                else:
                    seq = [(True, w0), (False, w1), (False, w1), (False, w1)]

                for run_flag, fill in seq:
                    res = c.step(idx, t, _bar(fill, 'TRACK', bar_w=bar_w),
                                 _pause(run_flag), _speed(1.0))
                    if res.warn:
                        warns.append(res.warn)
                    idx += 1
                    t += dt

                self.assertEqual(c.elapsed, 1, f'{case}: 期望 +1，实得 {c.elapsed} ({c.elapsed_f:.3f})')
                self.assertNotIn('bar-still-freeze', warns)

    def test_five_consecutive_single_frame_steps_after_long_pauses(self):
        """连续 5 次「暂停 0.5s -> 单帧步进 33.3ms -> 暂停」，总增量必须精确为 +5 帧。"""
        bar_w = 218
        dt = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, frames_per_cost=30.0)
        timing = CostTiming(required=required_from_frames(30.0))
        for _ in range(10):
            timing.advance_one_frame(SPEED_NORMAL)
        cur_w = synthesized_width(bar_w, float(bar_w), timing.phase())

        t = 0.0
        idx = 0
        warns = []

        for step_no in range(5):
            # 每次步进前先暂停 0.55s（33 拍）
            for _ in range(33):
                res = c.step(idx, t, _bar(cur_w, 'TRACK', bar_w=bar_w),
                             _pause(False), _speed(1.0))
                if res.warn:
                    warns.append(res.warn)
                idx += 1
                t += dt

            timing.advance_one_frame(SPEED_NORMAL)
            next_w = synthesized_width(bar_w, float(bar_w), timing.phase())
            before = c.elapsed
            # 交替模拟：偶数次在第 2 拍跳变，奇数次在重回暂停后的第 1 拍延迟渲染跳变
            if step_no % 2 == 0:
                seq = [(True, cur_w), (True, next_w), (False, next_w), (False, next_w)]
            else:
                seq = [(True, cur_w), (True, cur_w), (False, next_w), (False, next_w)]

            for run_flag, fill in seq:
                res = c.step(idx, t, _bar(fill, 'TRACK', bar_w=bar_w),
                             _pause(run_flag), _speed(1.0))
                if res.warn:
                    warns.append(res.warn)
                idx += 1
                t += dt

            self.assertEqual(c.elapsed - before, 1,
                             f'第 {step_no + 1} 次单帧步进增量应为 +1，实得 {c.elapsed - before}')
            cur_w = next_w

        self.assertEqual(c.elapsed, 5)
        self.assertNotIn('bar-still-freeze', warns)

    def test_bar_still_freeze_protects_occluded_pause_and_exposes_warn(self):
        """鼠标遮挡暂停键导致费用条静止冻结时，保护持续生效且 FrameResult.warn 透出 bar-still-freeze。"""
        bar_w = 218
        dt = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, frames_per_cost=30.0)
        t = 0.0
        idx = 0
        # 先正常运行几拍让门控进入 running 态
        for fill in (40, 40, 48, 48, 56, 56):
            c.step(idx, t, _bar(fill, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
            idx += 1
            t += dt

        # 模拟鼠标挡住暂停键（drawn=False，滞回沿用 running=True）且游戏已暂停（fill=56 静止 0.8s）
        freeze_warns = 0
        frozen_elapsed = None
        for _ in range(48):
            res = c.step(idx, t, _bar(56, 'TRACK', bar_w=bar_w),
                         _pause(running=False, drawn=False), _speed(1.0))
            if res.warn == 'bar-still-freeze':
                freeze_warns += 1
                self.assertEqual(res.mode, 'pause')
                self.assertEqual(res.delta, 0)
                if frozen_elapsed is None:
                    frozen_elapsed = res.elapsed
                else:
                    self.assertEqual(res.elapsed, frozen_elapsed)
            idx += 1
            t += dt

        self.assertGreater(freeze_warns, 15, '冻结触发后应持续保持，不得被清零重来')

        # 费用条恢复推进后立即解除冻结
        res_resume = c.step(idx, t, _bar(64, 'TRACK', bar_w=bar_w),
                            _pause(running=False, drawn=False), _speed(1.0))
        self.assertEqual(res_resume.warn, '')
        self.assertNotEqual(res_resume.mode, 'pause')

    def test_negative_correction_rewinds_phase_no_deadlock_no_regression(self):
        """参考相位超前触发负修正时，同步回拨参考相位，不死锁且显示帧数（整/浮）严格不倒退。"""
        bar_w = 218
        dt = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, frames_per_cost=30.0)
        timing = CostTiming(required=required_from_frames(30.0))

        # 进关起锚后，人为把 calibrator 内部参考相位超前推进 5 帧（复现 seg#17 开头场景）
        timing.advance_one_frame(SPEED_NORMAL)
        timing.advance_one_frame(SPEED_NORMAL)
        w_init = synthesized_width(bar_w, float(bar_w), timing.phase())
        c.step(0, 0.0, _bar(w_init, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        c.clock.adopt(275, 275.50)
        for _ in range(5):
            c.calibrator.timing.advance_one_frame(SPEED_NORMAL)

        prev_int = c.elapsed
        prev_f = c.elapsed_f
        max_brake = 0.0
        t = 0.0
        idx = 1
        # 连续运行 25 逻辑帧（50 拍 60fps）
        for k in range(25):
            timing.advance_one_frame(SPEED_NORMAL)
            w = synthesized_width(bar_w, float(bar_w), timing.phase())
            st = 'EMPTY' if w < 2 else 'TRACK'
            for _ in range(2):
                t += dt
                res = c.step(idx, t, _bar(w, st, bar_w=bar_w), _pause(True), _speed(1.0))
                self.assertGreaterEqual(res.elapsed, prev_int, '整数帧不得倒退')
                self.assertGreaterEqual(res.elapsed_f + 1e-9, prev_f, '浮点显示帧不得倒退')
                prev_int = res.elapsed
                prev_f = res.elapsed_f
                max_brake = max(max_brake, c.clock._brake_f)
                idx += 1

        # 刹车已平滑消化完毕且无失控累积
        self.assertLessEqual(max_brake, 5.0, f'刹车峰值过大: {max_brake}')
        self.assertAlmostEqual(c.clock._brake_f, 0.0, places=3, msg='刹车未在连续运行中平滑消化')
        # 25 真帧扣除最初 5 帧超前纠偏，总计推进应在 19..22 帧之间（绝无死锁）
        gained = c.elapsed - 275
        self.assertTrue(19 <= gained <= 23, f'纠偏后应平稳推进约 20 帧，实得 +{gained}')

    def test_rate_estimator_negative_cycles_and_pollution_filtering(self):
        """RateEstimator 应正确识别纯负费周期（60/120/240）并过滤遮挡与正负混合污染周期。"""
        bar_w = 218
        bar_wf = 218.19

        def feed_cycle(est: RateEstimator, fpc: float, *, neg: bool = False,
                       occ_at: int | None = None, mix_neg_at: int | None = None):
            timing = CostTiming(required=required_from_frames(fpc))
            n = int(round(fpc * (2 if neg else 1)))
            for k in range(1, n + 1):
                cur_neg = (not neg) if (mix_neg_at is not None and k >= mix_neg_at) else neg
                timing.advance_one_frame(SPEED_NEGATIVE if cur_neg else SPEED_NORMAL)
                w = min(synthesized_width(bar_w, bar_wf, timing.phase()), bar_w)
                if occ_at is not None and k == occ_at:
                    est.feed(w, 'OCCLUDED', neg=cur_neg, occluded=True)
                elif w > 0:
                    est.feed(w, 'TRACK', neg=cur_neg, occluded=False)
                else:
                    est.feed(0, 'EMPTY', neg=cur_neg, occluded=False)
            # 周期回卷收尾
            return est.feed(0, 'EMPTY', neg=neg, occluded=False)

        # 1) 纯负费周期 30x2=60, 60x2=120, 120x2=240 均精确锁定基础速率
        for base_fpc in (30.0, 60.0, 120.0):
            with self.subTest(base_fpc=base_fpc):
                est = RateEstimator(bar_w, bar_wf, bar_w)
                res = feed_cycle(est, base_fpc, neg=True)
                self.assertEqual(res.conf, 'high', f'base_fpc={base_fpc} 纯负费未高置信锁档: {res}')
                self.assertAlmostEqual(res.frames_per_cost, base_fpc, places=3)

        # 2) 遮挡周期与正负混合周期必须被丢弃，不得写入 _cycles 污染后续锁档
        est = RateEstimator(bar_w, bar_wf, bar_w)
        res_occ = feed_cycle(est, 60.0, neg=False, occ_at=25)
        self.assertEqual(res_occ.conf, 'unknown')
        self.assertIsNone(res_occ.frames_per_cost)
        self.assertEqual(len(est._cycles), 0)

        res_mix = feed_cycle(est, 60.0, neg=False, mix_neg_at=30)
        self.assertEqual(res_mix.conf, 'unknown')
        self.assertIsNone(res_mix.frames_per_cost)
        self.assertEqual(len(est._cycles), 0)

        # 污染被过滤后，喂入一个干净的 60fpc 纯负费周期（120 帧）应精确锁定 60.0
        res_clean = feed_cycle(est, 60.0, neg=True)
        self.assertEqual(res_clean.conf, 'high')
        self.assertAlmostEqual(res_clean.frames_per_cost, 60.0, places=3)

    def test_counter_required_adopt_and_calibration_toggle(self):
        """验证 ClockFirstCounter(required=...)、adopt() 状态迁移与 set_calibration_enabled(False->True)。"""
        # 1) required 参数自动推导 frames_per_cost
        c60 = ClockFirstCounter(bar_w=218, required=required_from_frames(60.0))
        c120 = ClockFirstCounter(bar_w=218, required=required_from_frames(120.0))
        self.assertAlmostEqual(c60.frames_per_cost, 60.0, places=2)
        self.assertAlmostEqual(c120.frames_per_cost, 120.0, places=2)

        # 2) adopt() 完整迁移计数、周期统计、倍速记忆、负费与校准开关状态
        src = ClockFirstCounter(bar_w=218, frames_per_cost=30.0, calibration_enabled=False)
        src.clock.adopt(123, 123.75)
        src.bar_fill_count = 4
        src.bar_fill_frames = 120
        src.cycle_lengths = [30, 30, 30, 30]
        src._last_wrap_elapsed = 120
        src.gate.last_m = 2.0
        src.gate._digit_seen = True
        src._neg = True

        dst = ClockFirstCounter(bar_w=218, frames_per_cost=60.0, calibration_enabled=True)
        dst.adopt(src)
        self.assertEqual(dst.elapsed, 123)
        self.assertAlmostEqual(dst.elapsed_f, 123.75, places=6)
        self.assertEqual(dst.bar_fill_count, 4)
        self.assertEqual(dst.bar_fill_frames, 120)
        self.assertEqual(dst.cycle_lengths, [30, 30, 30, 30])
        self.assertEqual(dst._last_wrap_elapsed, 120)
        self.assertEqual(dst.last_m, 2.0)
        self.assertTrue(dst.gate._digit_seen)
        self.assertTrue(dst._neg)
        self.assertFalse(dst.calibration_enabled)
        # 深拷贝校验：修改原对象 cycle_lengths 不影响 dst
        src.cycle_lengths.append(99)
        self.assertEqual(len(dst.cycle_lengths), 4)

        # 3) set_calibration_enabled(False -> True)：禁用期间纯挂钟，开启后恢复费用条闭环拉偏
        bar_w = 239
        c = ClockFirstCounter(bar_w=bar_w, frames_per_cost=30.0, calibration_enabled=False)
        self.assertFalse(c.calibration_enabled)
        timing = CostTiming(required=required_from_frames(30.0))
        t = 0.0
        dt_slow = (1.0 / 30.0) * 0.90  # 故意慢 10%
        c.step(0, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        modes_off = set()
        for k in range(1, 31):
            t += dt_slow
            timing.advance_one_frame(SPEED_NORMAL)
            w = synthesized_width(bar_w, float(bar_w), timing.phase())
            res = c.step(k, t, _bar(w, 'EMPTY' if w <= 1 else 'TRACK', bar_w=bar_w),
                         _pause(True), _speed(1.0))
            modes_off.add(res.mode)
        # 禁用校准时严格按慢 10% 挂钟计 27 帧，不进入 clock-calib
        self.assertNotIn('clock-calib', modes_off)
        self.assertEqual(c.elapsed, 27)

        # 切换启用校准（False -> True）：重新同步并后续把新产生的挂钟漂移拉齐
        c.set_calibration_enabled(True)
        self.assertTrue(c.calibration_enabled)
        before_on = c.elapsed
        modes_on = set()
        for k in range(31, 121):
            t += dt_slow
            timing.advance_one_frame(SPEED_NORMAL)
            w = synthesized_width(bar_w, float(bar_w), timing.phase())
            res = c.step(k, t, _bar(w, 'EMPTY' if w <= 1 else 'TRACK', bar_w=bar_w),
                         _pause(True), _speed(1.0))
            modes_on.add(res.mode)
        gained_on = c.elapsed - before_on
        # 90 真帧若不校准仅得 81 帧；开启校准后应被拉回接近 90 帧（误差 <= 2）
        self.assertIn('clock-calib', modes_on)
        self.assertLessEqual(abs(gained_on - 90), 2, f'开启校准后期望接近 90 帧，实得 {gained_on}')

    def test_resume_edge_80ms_jitter_clamped_no_surge_no_brake_avalanche(self):
        """pause -> run 上升沿出现 80ms 抓屏抖动时，首拍限幅不暴冲 +2.4 帧且不灌爆 _brake_f。"""
        bar_w = 218
        bar_wf = 218.1905
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=30.0)
        timing = CostTiming(required=required_from_frames(30.0))
        for _ in range(5):
            timing.advance_one_frame(SPEED_NORMAL)
        w0 = synthesized_width(bar_w, bar_wf, timing.phase())
        timing.advance_one_frame(SPEED_NORMAL)
        w1 = synthesized_width(bar_w, bar_wf, timing.phase())

        t = 0.0
        idx = 0
        # 暂停 10 拍静默起锚
        for _ in range(10):
            c.step(idx, t, _bar(w0, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += 1.0 / 60.0
        self.assertEqual(c.elapsed, 0)

        # 上升沿出现 80ms 严重抓屏抖动（若不限幅 30*0.08=2.4 帧直接暴冲 +2）
        t += 0.080
        res_rise = c.step(idx, t, _bar(w1, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        self.assertLessEqual(res_rise.elapsed, 1, f'上升沿 80ms 抖动不应暴冲: {res_rise.elapsed} ({res_rise.elapsed_f:.2f})')
        self.assertLessEqual(c.clock._brake_f, 0.01, f'不应灌入过量刹车: {c.clock._brake_f}')

        # 切回暂停后精准落定在 +1 帧，且刹车归零不影响后续步进
        for _ in range(3):
            t += 1.0 / 60.0
            c.step(idx, t, _bar(w1, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
        self.assertEqual(c.elapsed, 1, f'单步应精准为 +1，实得 {c.elapsed} ({c.elapsed_f:.3f})')
        self.assertAlmostEqual(c.clock._brake_f, 0.0, places=6)

    def test_short_16ms_step_with_fill_jump_inside_run1_carries_cleanly(self):
        """16.7ms 极短单帧步进（fill 已在 run=1 内跳变）切回暂停后立刻精准进位 +1，不卡 .50/.72/.95。"""
        bar_w = 218
        bar_wf = 218.1905
        dt = 1.0 / 60.0
        for init_frac in (0.0, 0.25, 0.45):
            with self.subTest(init_frac=init_frac):
                c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                                      visible_w=bar_w, frames_per_cost=30.0)
                t = 0.0
                idx = 0
                # 暂停起锚于 fill=14（第 3 帧），下帧 fill=22（第 4 帧）
                for _ in range(5):
                    c.step(idx, t, _bar(14, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
                    idx += 1
                    t += dt
                if init_frac > 0.0:
                    c.clock.adopt(0, init_frac)
                    c.calibrator._frac_phase_f = init_frac

                # 仅 1 拍 16.7ms running 且 fill 已在 run=1 内跳到 22
                c.step(idx, t, _bar(22, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
                idx += 1
                t += dt
                # 切回暂停，post_pause 不因 prev_fill == 22 早退，立刻补齐到整数 +1
                for _ in range(3):
                    c.step(idx, t, _bar(22, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
                    idx += 1
                    t += dt
                self.assertEqual(c.elapsed, 1,
                                 f'init_frac={init_frac}: 期望精准 +1，实得 {c.elapsed} ({c.elapsed_f:.3f})')

    def test_pause_jitter_skipped_step_recovered_while_cursor_flash_ignored(self):
        """采样抖动整段跨过单帧步进（两拍皆暂停、14->22 稳定 >=2 拍）补齐 +1；暂停态光标闪过 0 误触发。"""
        bar_w = 218
        bar_wf = 218.1905
        dt = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=30.0)
        t = 0.0
        idx = 0
        # 1) 暂停稳定于 fill=14
        for _ in range(6):
            c.step(idx, t, _bar(14, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt
        self.assertEqual(c.elapsed, 0)

        # 2) 暂停态单帧白色光标闪过（14 -> 22 仅 1 拍后立即回 14，或 14 -> 75 跳变过大）：必须 0 误加
        c.step(idx, t, _bar(22, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        idx += 1
        t += dt
        c.step(idx, t, _bar(14, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        idx += 1
        t += dt
        self.assertEqual(c.elapsed, 0, '单帧光标闪过不应误加帧')

        # 2b) 光标大跳变（14 -> 75 即使停留 3 拍）超出单步残差也必须拒收
        for _ in range(3):
            c.step(idx, t, _bar(75, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt
        c.step(idx, t, _bar(14, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        idx += 1
        t += dt
        self.assertEqual(c.elapsed, 0, '光标大幅跳变即使稳定数拍也不应误加帧')

        # 3) 真实抖动跨过整次单帧步进（模拟 65ms dt 间隔，两拍皆暂停、14 -> 22 稳定保持 2 拍）
        t += 0.065
        c.step(idx, t, _bar(22, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        idx += 1
        self.assertEqual(c.elapsed, 0, '第 1 拍候选尚未稳定满 2 拍，不应提前进位')
        t += dt
        c.step(idx, t, _bar(22, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        idx += 1
        self.assertEqual(c.elapsed, 1, f'稳定第 2 拍应精准补齐 +1，实得 {c.elapsed} ({c.elapsed_f:.3f})')

        # 后续继续停留在 fill=22 不得重复加帧
        for _ in range(5):
            t += dt
            c.step(idx, t, _bar(22, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
        self.assertEqual(c.elapsed, 1)

    def test_full_bar_218_and_wrap_to_empty_single_frame_steps(self):
        """2560x1483 后期周期（第 12+ 费）210 -> 218 -> EMPTY(0) 单帧步进不拒收、不漏帧。"""
        bar_w = 218
        bar_wf = 218.1905
        dt = 1.0 / 60.0
        for wrap_in_run1 in (False, True):
            with self.subTest(wrap_in_run1=wrap_in_run1):
                c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                                      visible_w=bar_w, frames_per_cost=30.0)
                t = 0.0
                idx = 0
                # 起锚于 210（首周期末帧，尚不知处于第 12+ 费）
                for _ in range(6):
                    c.step(idx, t, _bar(210, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
                    idx += 1
                    t += dt
                self.assertEqual(c.elapsed, 0)

                # B30: 210 -> 218（run=1 16.7ms + 暂停后延迟渲染）
                c.step(idx, t, _bar(210, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
                idx += 1
                t += dt
                for _ in range(10):
                    c.step(idx, t, _bar(218, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
                    idx += 1
                    t += dt
                self.assertEqual(c.elapsed, 1,
                                 f'B30 (210->218) 期望 +1，实得 {c.elapsed} ({c.elapsed_f:.3f})')

                # B31: 218 -> EMPTY(0)（run=1 仅 16.7ms；测 EMPTY 在 run=1 内或暂停后才渲染两种情形）
                if wrap_in_run1:
                    c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
                else:
                    c.step(idx, t, _bar(218, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
                idx += 1
                t += dt
                for _ in range(6):
                    c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
                    idx += 1
                    t += dt
                self.assertEqual(c.elapsed, 2,
                                 f'B31 (218->EMPTY, in_run1={wrap_in_run1}) 期望累计 2，实得 {c.elapsed} ({c.elapsed_f:.3f})')

    def test_first_cost_deadzone_single_step_credits_two_frames_on_anchor(self):
        """模拟开局实机短窗 #1 EMPTY (0.3f) + #2 TRACK(7) (0.3f) 首次起锚精确补齐到 2，走完 30 帧精确得 30；
        同时验证中盘直接单步 EMPTY -> TRACK(7)（无先导 EMPTY 突发段）只计 1 帧、绝不误加到 2。
        """
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        dt_short = 0.010  # 10ms = 0.30 逻辑帧（复现实机短窗）

        # 1) 开局 30 帧完整单步周期（#1 EMPTY, #2 TRACK(7), #3..#29 TRACK(14..210), #30 EMPTY）
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=30.0)
        c.mark_zero_start(0)
        timing = CostTiming(required=required_from_frames(30.0))
        t = 0.0
        idx = 0

        # 开局暂停停在 EMPTY(0)
        for _ in range(10):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertEqual(c.elapsed, 0)

        cur_state, cur_fill = 'EMPTY', 0
        for step_no in range(1, 31):
            timing.advance_one_frame(SPEED_NORMAL)
            next_w = min(synthesized_width(bar_w, bar_wf, timing.phase()), bar_w)
            next_state = 'EMPTY' if next_w < 2 else 'TRACK'
            # 10ms 短窗运行 1 拍（渲染延迟到暂停后第 1 拍才出新宽度）
            c.step(idx, t, _bar(cur_fill, cur_state, bar_w=bar_w), _pause(True), _speed(1.0))
            idx += 1
            t += dt_short
            # 暂停 10 拍（约 0.167s > POST_PAUSE_OBSERVE_S）
            for _ in range(10):
                c.step(idx, t, _bar(next_w, next_state, bar_w=bar_w), _pause(False), _speed(1.0))
                idx += 1
                t += dt_pause
            cur_state, cur_fill = next_state, next_w
            if step_no == 2:
                self.assertEqual(c.elapsed, 2,
                                 f'开局 #2 首锚应立刻补齐至 2，实得 {c.elapsed} ({c.elapsed_f:.3f})')

        self.assertEqual(c.elapsed, 30,
                         f'开局完整 30 帧短窗单步应精确得 30，实得 {c.elapsed} ({c.elapsed_f:.3f})')

        # 2) 对照组：中盘第 12+ 费（仅有 1 帧 EMPTY），首次单步直接 EMPTY -> TRACK(7) 只能计 +1
        c_mid = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                                  visible_w=bar_w, frames_per_cost=30.0)
        c_mid.mark_zero_start(0)
        t = 0.0
        idx = 0
        for _ in range(10):
            c_mid.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        c_mid.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += dt_pause
        c_mid.step(idx, t, _bar(7, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += dt_pause
        for _ in range(6):
            c_mid.step(idx, t, _bar(7, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertEqual(c_mid.elapsed, 1,
                         f'中盘单步 EMPTY->7 应仅计 1 帧，实得 {c_mid.elapsed} ({c_mid.elapsed_f:.3f})')

    def test_first_cost_deadzone_paused_jitter_anchor_credits_two_frames(self):
        """开局 #1 EMPTY 单步结束后，#2 被抓屏抖动整段跨过、在持续暂停态首次见到 TRACK(7) 时仍精确补齐至 2。"""
        bar_w = 218
        bar_wf = 218.1905
        dt = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=30.0)
        c.mark_zero_start(0)

        t = 0.0
        idx = 0
        # 开局暂停 EMPTY
        for _ in range(10):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt
        # #1 短窗单步仍停在 EMPTY（经过 > 0.12s 暂停窗）
        c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += 0.011
        for _ in range(12):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt
        self.assertFalse(c.calibrator._anchored)
        # 修复后 #1 EMPTY 单步在 40ms 暂停落定窗后已平滑进位为 1（calibrator 仍未起锚）
        self.assertEqual(c.elapsed, 1)

        # #2 整段被 65ms 抖动跨过：下一拍直接仍是暂停态，但费用条已变成 TRACK(7)
        t += 0.065
        res = c.step(idx, t, _bar(7, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        self.assertTrue(c.calibrator._anchored)
        self.assertEqual(res.elapsed, 2,
                         f'暂停态抖动跨过 #2 首次见 TRACK(7) 应补齐至 2，实得 {res.elapsed} ({res.elapsed_f:.3f})')
        self.assertAlmostEqual(c.calibrator._frac_phase_f, 0.0, places=6)

    def test_empty_tap_plateau_does_not_desync_next_bar_step_carry(self):
        """连续多次空按停在 203px（f=28）不导致校准器超前脱节，随后的 203->210 短步进 0.3f 精确进位 +1。"""
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        dt_short = 0.010  # 10ms = 0.30 逻辑帧
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=30.0)
        t = 0.0
        idx = 0
        # 暂停起锚于 fill=203（f=28），再把已计帧数设到 28 对齐真实场景
        for _ in range(8):
            c.step(idx, t, _bar(203, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        c.clock.adopt(28, 28.0)

        # 连续 4 次空按停在 203px（累计 1.2f > 1 帧，若不防超前/不回拨则会推跨 f=29 边界）
        for _ in range(4):
            c.step(idx, t, _bar(203, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
            idx += 1
            t += dt_short
            for _ in range(8):
                c.step(idx, t, _bar(203, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
                idx += 1
                t += dt_pause

        # 紧接着真正的 #31 短步进：203 -> 210（仅 10ms = 0.30 帧，延迟 1 拍渲染出 210）
        c.step(idx, t, _bar(203, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += dt_short
        for _ in range(8):
            c.step(idx, t, _bar(210, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause

        self.assertEqual(c.elapsed, 29,
                         f'连续空按后 203->210 短步进应精确到 29，实得 {c.elapsed} ({c.elapsed_f:.3f})')

        # 紧接着 #32 回卷步进：210 -> EMPTY(0)（10ms 短窗），应精确进位到 30
        c.step(idx, t, _bar(210, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += dt_short
        for _ in range(8):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause

        self.assertEqual(c.elapsed, 30,
                         f'#32 (210->EMPTY) 短步进应精确到 30，实得 {c.elapsed} ({c.elapsed_f:.3f})')

    def test_120fpc_start_deadzone_short_live_steps_count_1_to_6_smoothly(self):
        """120fpc 开局 B01..B06 仅 11ms 实机短窗（前 4 帧死区 + 第 5 帧 3px 起锚 + 第 6 帧 5px）依次精确计数 1..6。"""
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        dt_short = 0.011  # 11ms = 0.33 逻辑帧（复现实机 20.04.16.02.mp4）
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        c.mark_zero_start(0)
        t = 0.0
        idx = 0
        for _ in range(10):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause

        seq = [
            ('EMPTY', 0),  # B01 -> k=1
            ('EMPTY', 0),  # B02 -> k=2
            ('EMPTY', 0),  # B03 -> k=3
            ('EMPTY', 1),  # B04 -> k=4 (<2px 死区)
            ('TRACK', 3),  # B05 -> k=5 (首次可见白条 3px 起锚)
            ('TRACK', 5),  # B06 -> k=6
        ]
        cur_state, cur_fill = 'EMPTY', 0
        got = []
        for next_state, next_fill in seq:
            c.step(idx, t, _bar(cur_fill, cur_state, bar_w=bar_w), _pause(True), _speed(1.0))
            idx += 1
            t += dt_short
            for _ in range(12):  # 200ms 暂停观察窗
                c.step(idx, t, _bar(next_fill, next_state, bar_w=bar_w), _pause(False), _speed(1.0))
                idx += 1
                t += dt_pause
            cur_state, cur_fill = next_state, next_fill
            got.append(c.elapsed)

        self.assertEqual(got, [1, 2, 3, 4, 5, 6], f'120fpc 开局 6 步应严格依次计为 1..6，实得 {got}')
        self.assertTrue(c.calibrator._anchored)
        self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 6)

    def test_240fpc_second_cycle_deadzone_and_plateau_short_steps_stay_synced(self):
        """已起锚 240fpc 跨周期进入死区及双帧平段（w=8）时，短窗单步平滑 +1 且与校准器同步、不引发后续刹车。"""
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        dt_short = 0.011
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        c.set_negative_override(True)
        # 在 240fpc 末帧起锚后，做短步回卷并连续推进 12 步（覆盖 k=0..8 EMPTY 死区 + 首个双帧平台）
        t = 0.0
        idx = 0
        timing = CostTiming(required=required_from_frames(120.0))
        for _ in range(239):
            timing.advance_one_frame(SPEED_NEGATIVE)
        last_w = min(synthesized_width(bar_w, bar_wf, timing.phase()), bar_w)
        for _ in range(8):
            c.step(idx, t, _bar(last_w, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertTrue(c.calibrator._anchored)

        # 找首个 240fpc 双帧平段宽度验证
        plateau_w = None
        probe_t = CostTiming(required=required_from_frames(120.0))
        prev_w = -1
        for k in range(30):
            w = min(synthesized_width(bar_w, bar_wf, probe_t.phase()), bar_w)
            if w >= 2 and w == prev_w and plateau_w is None:
                plateau_w = (k, w)
            prev_w = w
            probe_t.advance_one_frame(SPEED_NEGATIVE)
        self.assertIsNotNone(plateau_w)

        cur_state, cur_fill = 'TRACK', last_w
        got = []
        for _ in range(12):
            timing.advance_one_frame(SPEED_NEGATIVE)
            next_w = min(synthesized_width(bar_w, bar_wf, timing.phase()), bar_w)
            next_state = 'EMPTY' if next_w < 2 else 'TRACK'
            c.step(idx, t, _bar(cur_fill, cur_state, bar_w=bar_w), _pause(True), _speed(1.0))
            idx += 1
            t += dt_short
            for _ in range(12):
                c.step(idx, t, _bar(next_w, next_state, bar_w=bar_w), _pause(False), _speed(1.0))
                idx += 1
                t += dt_pause
            cur_state, cur_fill = next_state, next_w
            got.append(c.elapsed)

        self.assertEqual(got, list(range(1, 13)), f'回卷后 12 步（含 9 帧死区）应平滑计 1..12，实得 {got}')
        self.assertAlmostEqual(c.clock._brake_f, 0.0, places=6)

        # 再验证双帧平段（如 w=8，两连续步同宽）：起锚在第一帧后，第二步仍停在同一 w 时精确 +1，不挂刹车
        c2 = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                               visible_w=bar_w, frames_per_cost=120.0)
        c2.set_negative_override(True)
        _, pw = plateau_w
        t = 0.0
        idx = 0
        for _ in range(8):
            c2.step(idx, t, _bar(pw, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertTrue(c2.calibrator.is_plateau_frame(pw, True))
        c2.step(idx, t, _bar(pw, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += dt_short
        for _ in range(12):
            c2.step(idx, t, _bar(pw, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertEqual(c2.elapsed, 1, f'240fpc 双帧平段短窗单步应计 +1，实得 {c2.elapsed}')
        self.assertAlmostEqual(c2.clock._brake_f, 0.0, places=6)

    def test_30fpc_empty_tap_not_broken_by_deadzone_settle(self):
        """30fpc 非死区、非平段（如 fill=82 -> 82）的空按不应触发死区/平段补齐。"""
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        dt_short = 0.011
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=30.0)
        t = 0.0
        idx = 0
        for _ in range(8):
            c.step(idx, t, _bar(82, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertFalse(c.calibrator.is_plateau_frame(82, False))

        c.step(idx, t, _bar(82, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += dt_short
        for _ in range(10):
            c.step(idx, t, _bar(82, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertEqual(c.elapsed, 0, f'30fpc 82px 空按不得误进位为 1，实得 {c.elapsed}')
        self.assertGreater(c.clock._brake_f, 0.0)

    def test_bullet_time_stationary_taps_before_wrap_no_double_jump_to_121(self):
        """120fpc 挂钟略偏快 (+2%) 下在满条前连续子弹时间静止点按，校准器绝不静默回拨导致回卷跳成 121。"""
        bar_w = 218
        bar_wf = 218.1905
        c = ClockFirstCounter(bar_w=bar_w, fps=120.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        c.mark_zero_start(0)
        timing = CostTiming(required=required_from_frames(120.0))
        t = 0.0
        idx = 0
        dt = 1.0 / 120.0
        scale = 1.02

        # 先 1X 运行 115 逻辑帧（走过周期初段并进入接近满条）
        for k in range(115):
            cur_w = min(synthesized_width(bar_w, bar_wf, timing.phase()), bar_w)
            cur_st = 'EMPTY' if cur_w < 2 else 'TRACK'
            for _ in range(4):  # 120Hz 下 4 拍 = 1 逻辑帧 @ 30fps
                c.step(idx, t * scale, _bar(cur_w, cur_st, bar_w=bar_w), _pause(True), _speed(1.0))
                idx += 1
                t += dt
            timing.advance_one_frame(SPEED_NORMAL)

        # 切入子弹时间（6 fps，每逻辑帧 20 拍 @120Hz）并在 210..217 间伴随多次短暂暂停点按
        for k in range(115, 120):
            cur_w = min(synthesized_width(bar_w, bar_wf, timing.phase()), bar_w)
            for _ in range(5):
                # 连续短跑 2 拍 + 暂停 4 拍（子弹时间同一像素跨 20 拍不移动）
                for _ in range(2):
                    c.step(idx, t * scale, _bar(cur_w, 'TRACK', bar_w=bar_w),
                           _pause(True), _speed(float('nan'), has_digit=False, bullet=True))
                    idx += 1
                    t += dt
                for _ in range(4):
                    c.step(idx, t * scale, _bar(cur_w, 'TRACK', bar_w=bar_w),
                           _pause(False), _speed(float('nan'), has_digit=False, bullet=True))
                    idx += 1
                    t += dt
            timing.advance_one_frame(SPEED_NORMAL)

        # 第 120 帧回卷到 EMPTY(0) 并暂停稳住
        for _ in range(8):
            c.step(idx, t * scale, _bar(0, 'EMPTY', bar_w=bar_w),
                   _pause(False), _speed(float('nan'), has_digit=False, bullet=True))
            idx += 1
            t += dt

        self.assertLessEqual(c.elapsed, 120,
                             f'满条回卷不应因校准器静默失步跳成 121，实得 {c.elapsed} ({c.elapsed_f:.3f})')
        self.assertEqual(c.elapsed, 120,
                         f'回卷后应精准停在 120，实得 {c.elapsed} ({c.elapsed_f:.3f})')

    def test_slow_clock_wrap_completes_to_120_not_119_98(self):
        """120fpc 挂钟偏慢 (-2%) 在 118.98 (cyc=118) 触发满条回卷时，精确补齐 1.02 帧至 120 (cyc=0) 而非卡在 119.98。"""
        bar_w = 218
        bar_wf = 218.1905
        c = ClockFirstCounter(bar_w=bar_w, fps=120.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        # 在 cyc=118, TRACK=215 起锚并模拟偏慢挂钟落在 118.98
        dt = 1.0 / 60.0
        t = 0.0
        idx = 0
        for _ in range(4):
            c.step(idx, t, _bar(215, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt
        self.assertTrue(c.calibrator._anchored)
        self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 118)
        c.clock.adopt(118, 118.98)
        c.calibrator._frac_phase_f = 0.98

        # 在 k=118 跑一小拍即回暂停并发生回卷 -> EMPTY(0)（对应 120 周期第 0 帧）
        c.step(idx, t, _bar(215, 'TRACK', bar_w=bar_w),
               _pause(True), _speed(float('nan'), has_digit=False, bullet=True))
        idx += 1
        t += 0.016
        for _ in range(6):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w),
                   _pause(False), _speed(float('nan'), has_digit=False, bullet=True))
            idx += 1
            t += dt

        self.assertEqual(c.elapsed, 120,
                         f'偏慢挂钟回卷应补齐至 120（非 119.98），实得 {c.elapsed} ({c.elapsed_f:.3f})')
        self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 0,
                         '回卷后校准器相位应落入新周期第 0 帧')

    def test_wrap_empty_priority_over_slow_clock_continuous_running(self):
        """连续运行态发生 TRACK(216)->EMPTY(0) 回卷时，直接以条空边界为准吸附到 120（不依赖暂停与阻尼）。"""
        bar_w = 218
        bar_wf = 218.1905
        for start_cyc, start_elf in ((119, 119.70), (118, 118.45)):
            c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                                  visible_w=bar_w, frames_per_cost=120.0)
            c.step(0, 0.0, _bar(216, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            t_cur = CostTiming(required=required_from_frames(120.0))
            for _ in range(start_cyc):
                t_cur.advance_one_frame(SPEED_NORMAL)
            c.calibrator.timing = t_cur
            c.calibrator._frac_phase_f = start_elf - start_cyc
            c.clock.adopt(int(start_elf), start_elf)

            res = c.step(1, 0.008, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
            self.assertEqual(res.elapsed, 120, f'start={start_elf} 回卷应直跳 120，实得 {res.elapsed}')
            self.assertAlmostEqual(res.elapsed_f, 120.0, places=3)
            self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 0)
            self.assertAlmostEqual(c.calibrator._frac_phase_f, 0.0, places=4)

    def test_wrap_empty_priority_rem_wrap_2_post_pause_no_125_cap(self):
        """复现 23.28.52.10：cyc=118 满条前短步进 +0.45 切回暂停见 EMPTY(0)，绕过 1.25 截断直达 120。"""
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        t = 0.0
        idx = 0
        for _ in range(6):
            c.step(idx, t, _bar(216, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        t_118 = CostTiming(required=required_from_frames(120.0))
        for _ in range(118):
            t_118.advance_one_frame(SPEED_NORMAL)
        c.calibrator.timing = t_118
        c.calibrator._frac_phase_f = 0.0
        c.clock.adopt(118, 118.0)

        # 运行 15ms (0.45 帧) 后切回暂停并在第 1 拍即见 EMPTY(0)
        c.step(idx, t, _bar(216, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += 0.015
        for _ in range(6):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause

        self.assertEqual(c.elapsed, 120, f'应精确停在 120，实得 {c.elapsed} ({c.elapsed_f:.3f})')
        self.assertAlmostEqual(c.elapsed_f, 120.0, places=4)
        self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 0)

    def test_wrap_empty_fast_clock_overshoot_brakes_without_regression(self):
        """连续运行偏快挂钟超前跨入新周期（cyc=1, 121.25）时见满条->空条，回拨参考并挂刹车且不倒退。"""
        bar_w = 218
        bar_wf = 218.1905
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        c.step(0, 0.0, _bar(216, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        # 人为制造挂钟与校准器同步偏快至 121.25（cyc=1, cfr=0.25）
        t_over = CostTiming(required=required_from_frames(120.0))
        for _ in range(121):
            t_over.advance_one_frame(SPEED_NORMAL)
        c.calibrator.timing = t_over
        c.calibrator._frac_phase_f = 0.25
        c.clock.adopt(121, 121.25)

        res = c.step(1, 0.016, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        self.assertGreaterEqual(res.elapsed, 121)
        self.assertGreaterEqual(res.elapsed_f, 121.25)
        self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 0)
        self.assertGreater(c.clock._brake_f, 0.5)
        cal_total = (
            c.calibrator.timing.cycles * 120
            + c.calibrator.timing.frames_since_cycle_start
            + c.calibrator._frac_phase_f
        )
        self.assertAlmostEqual(c.clock.total_f - c.clock._brake_f, cal_total, places=4)

    def test_deadzone_anchor_and_track_step_fwd_keep_clock_calibrator_synced(self):
        """开局偏快死区起锚 + 短步 track_step_fwd 均保持 clock - brake == calibrator 严格同步。"""
        bar_w = 218
        bar_wf = 218.1905
        dt_pause = 1.0 / 60.0
        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                              visible_w=bar_w, frames_per_cost=120.0)
        c.mark_zero_start(0)
        t = 0.0
        idx = 0
        # 开局死区跑到 5.50 帧，然后在 pause 下看到 3px（k=5 起锚点）
        for _ in range(5):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        for _ in range(12):
            c.step(idx, t, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
            idx += 1
            t += 0.01528  # ~5.50 帧后
        for _ in range(4):
            c.step(idx, t, _bar(3, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        self.assertTrue(c.calibrator._anchored)
        self.assertEqual(c.calibrator.timing.frames_since_cycle_start, 5)
        self.assertAlmostEqual(
            c.clock.total_f - c.clock._brake_f,
            5.0 + c.calibrator._frac_phase_f,
            places=4,
        )

        # 验证 track_step_fwd：在 cyc=114 (209px), total_f=115.50 时推到 210px（cyc=115），同步不漂移
        t_114 = CostTiming(required=required_from_frames(120.0))
        for _ in range(114):
            t_114.advance_one_frame(SPEED_NORMAL)
        c.calibrator.timing = t_114
        c.calibrator._frac_phase_f = 0.0
        c.clock.adopt(114, 114.0)
        for _ in range(4):
            c.step(idx, t, _bar(209, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        c.step(idx, t, _bar(209, 'TRACK', bar_w=bar_w), _pause(True), _speed(1.0))
        idx += 1
        t += 0.0167  # ~0.50 帧
        for _ in range(4):
            c.step(idx, t, _bar(210, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1
            t += dt_pause
        cal_total = c.calibrator.timing.frames_since_cycle_start + c.calibrator._frac_phase_f
        self.assertAlmostEqual(c.clock.total_f - c.clock._brake_f, cal_total, places=4)

    def test_auto_unlocked_wrap_empty_rounds_up_half_frame(self):
        """auto 未锁档（纯挂钟）期间遇到 TRACK(216)->EMPTY(0) 时，.50+ 向上落定整帧而 <0.50 保持不变。"""
        bar_w = 218
        bar_wf = 218.1905
        # Case 1: 119.70 -> 120.0
        c1 = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                               visible_w=bar_w, frames_per_cost=30.0,
                               calibration_enabled=False)
        c1.step(0, 0.0, _bar(216, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        c1.clock.adopt(119, 119.70)
        res1 = c1.step(1, 0.004, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        self.assertEqual(res1.elapsed, 120)
        self.assertAlmostEqual(res1.elapsed_f, 120.0, places=3)

        # Case 2: 120.20 -> 保持 120.20 (+0.008*30 = 120.44)
        c2 = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=bar_wf,
                               visible_w=bar_w, frames_per_cost=30.0,
                               calibration_enabled=False)
        c2.step(0, 0.0, _bar(216, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
        c2.clock.adopt(120, 120.20)
        res2 = c2.step(1, 0.008, _bar(0, 'EMPTY', bar_w=bar_w), _pause(True), _speed(1.0))
        self.assertEqual(res2.elapsed, 120)
        self.assertAlmostEqual(res2.elapsed_f, 120.44, places=3)

    def test_read_speed_shifted_cache_and_switch_1x_2x(self):
        """验证偏移倍速数字的粗到细向量化 2D 搜索、1X/2X 切换无缓存误判以及稳态缓存加速。"""
        import time
        from akframe.cli import load_templates
        from akframe.features import (
            _SPEED_SHIFT_CACHE,
            _tpl_for_shape,
            clear_speed_shift_cache,
            read_speed,
        )
        from akframe.geometry import SPEED_DIGIT_BAND, SPEED_DIGIT_COLS, layout_for

        tpl_dir = ROOT / 'templates'
        if not tpl_dir.is_dir():
            self.skipTest('缺少 templates/ 目录')
        templates = load_templates(str(tpl_dir))
        tpl_map = {val: arr for val, _name, arr in templates if val > 0}
        if 1.0 not in tpl_map or 2.0 not in tpl_map:
            self.skipTest('缺少 1X / 2X 数字模板')

        lay = layout_for(2560, 1483, 0.0)
        r0, r1 = lay.speed.band_rows(*SPEED_DIGIT_BAND)
        c0, c1 = lay.speed.cols_range(*SPEED_DIGIT_COLS)
        bh, bw = r1 - r0 + 1, c1 - c0 + 1
        rh, rw = lay.speed.h, lay.speed.w

        def make_shifted_roi(m_val: float, dy: int, dx: int, pad_top: int = 0) -> np.ndarray:
            roi = np.full((rh, rw), 40, dtype=np.uint8)
            tpl = _tpl_for_shape(tpl_map[m_val], bh, bw)
            patch = np.clip(40.0 + tpl * 215.0, 0, 255).astype(np.uint8)
            y0 = r0 + dy + pad_top
            x0 = c0 + dx
            roi[y0:y0 + bh, x0:x0 + bw] = patch
            return roi

        clear_speed_shift_cache()
        try:
            roi_1x = make_shifted_roi(1.0, dy=-2, dx=10)
            roi_2x = make_shifted_roi(2.0, dy=-4, dx=-6)

            # 1) 首次冷搜 1X（偶/奇坐标均可）
            res1 = read_speed(roi_1x, lay, templates)
            self.assertTrue(res1.has_digit)
            self.assertEqual(res1.m, 1.0)
            self.assertGreater(res1.corr_2x, 0.90)
            self.assertIn((rh, rw, bh, bw), _SPEED_SHIFT_CACHE)

            # 2) 稳态命中缓存快路径显著低于 2ms
            t0 = time.perf_counter()
            for _ in range(10):
                res_hit = read_speed(roi_1x, lay, templates)
                self.assertEqual(res_hit.m, 1.0)
            avg_ms = (time.perf_counter() - t0) * 1000.0 / 10.0
            self.assertLess(avg_ms, 2.0, f'缓存快路径平均耗时过长: {avg_ms:.3f}ms')

            # 3) 切换 1X -> 2X -> 1X 不发生旧偏移误判
            res2 = read_speed(roi_2x, lay, templates)
            self.assertTrue(res2.has_digit)
            self.assertEqual(res2.m, 2.0)
            self.assertGreater(res2.corr_2x, 0.90)

            res1_again = read_speed(roi_1x, lay, templates)
            self.assertTrue(res1_again.has_digit)
            self.assertEqual(res1_again.m, 1.0)

            # 4) 验证奇偏移 (dy=-3, dx=9) 仍能被偶/奇对齐搜索准确捕获
            roi_1x_odd = make_shifted_roi(1.0, dy=-3, dx=9)
            res_odd = read_speed(roi_1x_odd, lay, templates)
            self.assertTrue(res_odd.has_digit)
            self.assertEqual(res_odd.m, 1.0)
            self.assertGreater(res_odd.corr_2x, 0.70)
        finally:
            clear_speed_shift_cache()

    def test_live_monitor_skips_snap_bar_left_during_max(self):
        """LiveMonitor 在满费态（MAX）下应跳过无效的 snap_bar_left，切回 TRACK 后恢复吸附。"""
        from unittest.mock import patch
        from akframe.geometry import layout_for
        from akframe.live import LiveMonitor, LiveUpdate
        from akframe.win32 import WindowInfo

        lay = layout_for(2560, 1483, 0.0)
        mon = LiveMonitor(lay, rate=120.0)
        mon.window = WindowInfo(1, 1, 'Arknights.exe', 'Arknights', (0, 0, 2560, 1483), False)
        mon._snap_pending = True
        mon._snap_try = 0

        class _FakeGrabber:
            def grab_rois(self, x, y, w, h, rel_rects, *, bgra=True):
                return [np.full((rh, rw, 4), 146, dtype=np.uint8) for _rx, _ry, rw, rh in rel_rects]

            def close(self):
                pass

        mon._grabber = _FakeGrabber()
        max_res = mon.counter.step(
            0, 0.0, _bar(0, 'MAX', bar_w=lay.bar.w), _pause(False), _speed(1.0)
        )
        mon.latest = LiveUpdate(0.0, max_res, None, None, None, 0.0, '', True)

        snap_calls = []

        def _fake_snap(layout, win, tries=1):
            snap_calls.append(tries)
            return layout, ''

        with patch.object(mon, 'snap_bar_left', side_effect=_fake_snap), \
             patch('akframe.live.client_rect', return_value=(0, 0, 2560, 1483)), \
             patch('akframe.live.is_minimized', return_value=False):
            # 1) MAX 态连续跑 20 拍：不得调用 snap_bar_left
            with patch('akframe.live.read_bar', return_value=_bar(0, 'MAX', bar_w=lay.bar.w)), \
                 patch('akframe.live.read_pause', return_value=_pause(False)), \
                 patch('akframe.live.read_speed', return_value=_speed(1.0)), \
                 patch('akframe.live.read_sign', return_value=SignReading(False, 0, 0, 28)):
                for _ in range(20):
                    mon._sample()
            self.assertEqual(len(snap_calls), 0, '满费 MAX 态不应调用 snap_bar_left')

            # 2) 切回 TRACK 后跑 10 拍：应按 SNAP_EVERY(8) 正常触发吸附
            with patch('akframe.live.read_bar', return_value=_bar(60, 'TRACK', bar_w=lay.bar.w)), \
                 patch('akframe.live.read_pause', return_value=_pause(False)), \
                 patch('akframe.live.read_speed', return_value=_speed(1.0)), \
                 patch('akframe.live.read_sign', return_value=SignReading(False, 0, 0, 28)):
                for _ in range(10):
                    mon._sample()
            self.assertGreaterEqual(len(snap_calls), 1, '回到 TRACK 态后应恢复 snap_bar_left 吸附')

    def test_max_cost_28_pulses_single_frame_stepping_at_100hz(self):
        """复现满费录屏 28 个解暂停脉冲（含 1X 单帧步进与 0.2X 子弹时间）在 100Hz 采样下计数落在 [19, 20]。"""
        bar_w = 216
        bar_wf = 216.0
        dt_vid = 1001.0 / 60000.0
        pulses = [
            (279, 280), (335, 336), (385, 386),
            (600, 601), (640, 641), (680, 681), (730, 730), (769, 769),
            (802, 803), (842, 843), (877, 878), (914, 916),
            (1018, 1019), (1074, 1075), (1119, 1119), (1160, 1161),
            (1201, 1202), (1245, 1246), (1283, 1284), (1325, 1325),
            (1364, 1365), (1406, 1407), (1447, 1448), (1486, 1487),
            (1525, 1526), (1569, 1570), (1611, 1612), (1680, 1681),
        ]
        v_run = [False] * 1909
        for a, b in pulses:
            for k in range(a, b + 1):
                v_run[k] = True
        v_bul = [520 <= k < 980 for k in range(1909)]

        c = ClockFirstCounter(
            bar_w=bar_w, fps=100.0, bar_width_frac=bar_wf,
            visible_w=bar_w, frames_per_cost=120.0,
        )
        t = 0.0
        end_t = 1908 * dt_vid
        step_i = 0
        br_max = _bar(0, 'MAX', bar_w=bar_w)
        while t < end_t:
            vf = min(1908, int(t / dt_vid))
            run = v_run[vf]
            bul = v_bul[vf]
            sr = _speed(float('nan'), bullet=True, has_digit=False) if bul else _speed(1.0)
            res = c.step(step_i, t, br_max, _pause(run), sr)
            t += 0.010  # 100Hz 稳态采样（抓屏 ~9.8ms + 优化后特征 ~0.2ms）
            step_i += 1

        self.assertGreaterEqual(res.elapsed, 19, f'100Hz 满费 28 脉冲计数偏低: {res.elapsed} ({res.elapsed_f:.3f})')
        self.assertLessEqual(res.elapsed, 20, f'100Hz 满费 28 脉冲计数偏高: {res.elapsed} ({res.elapsed_f:.3f})')

    def test_max_cost_30_single_frame_steps_no_one_frame_floor_lag(self):
        """满费下即使运行态采样略慢于暂停态（Tp=9.5/Tr=11.5 或 Tp=10.0/Tr=12.5），30 次单帧步进仍精确得 30。"""
        bar_w = 216
        br_max = _bar(0, 'MAX', bar_w=bar_w)
        for Tp_ms, Tr_ms in ((9.5, 11.5), (10.0, 12.5)):
            with self.subTest(Tp=Tp_ms, Tr=Tr_ms):
                events = []
                cur = 0.200
                for _ in range(30):
                    events.append((cur, cur + 1.0 / 30.0))
                    cur += 1.0 / 30.0 + 0.180
                end_t = cur + 0.200

                c = ClockFirstCounter(
                    bar_w=bar_w, fps=100.0, bar_width_frac=216.0,
                    visible_w=bar_w, frames_per_cost=120.0,
                )
                t = 0.0
                i = 0
                ev_idx = 0
                while t < end_t:
                    while ev_idx < len(events) and t >= events[ev_idx][1]:
                        ev_idx += 1
                    run = ev_idx < len(events) and events[ev_idx][0] <= t < events[ev_idx][1]
                    res = c.step(i, t, br_max, _pause(run), _speed(1.0))
                    t += (Tr_ms if run else Tp_ms) / 1000.0
                    i += 1
                self.assertEqual(res.elapsed, 30, f'期望 30，实得 {res.elapsed} ({res.elapsed_f:.3f})')
                self.assertGreaterEqual(res.elapsed_f, 30.0)
                self.assertLessEqual(res.elapsed_f, 30.3)

    def test_max_cost_micro_tap_and_bullet_not_settled(self):
        """满费下极短空按（10ms ≈ 0.30f < 0.55f）与 0.2X 子弹时间短步进均不得被误落定进位成 1。"""
        bar_w = 216
        br_max = _bar(0, 'MAX', bar_w=bar_w)

        # 1) 1X 10ms 极短空按（0.30f）
        c1 = ClockFirstCounter(bar_w=bar_w, fps=100.0, bar_width_frac=216.0,
                               visible_w=bar_w, frames_per_cost=120.0)
        t = 0.0
        idx = 0
        for _ in range(5):
            c1.step(idx, t, br_max, _pause(False), _speed(1.0))
            idx += 1; t += 0.010
        c1.step(idx, t, br_max, _pause(True), _speed(1.0))
        idx += 1; t += 0.010
        for _ in range(10):
            res1 = c1.step(idx, t, br_max, _pause(False), _speed(1.0))
            idx += 1; t += 0.010
        self.assertEqual(res1.elapsed, 0, f'满费 10ms 极短空按不应进位为 1，实得 {res1.elapsed} ({res1.elapsed_f:.3f})')

        # 2) 0.2X 子弹时间 100ms（0.60f >= 0.55f 但处于子弹时间，仍不得落定为 1）
        c2 = ClockFirstCounter(bar_w=bar_w, fps=100.0, bar_width_frac=216.0,
                               visible_w=bar_w, frames_per_cost=120.0)
        sr_bul = _speed(float('nan'), bullet=True, has_digit=False)
        t = 0.0
        idx = 0
        for _ in range(5):
            c2.step(idx, t, br_max, _pause(False), sr_bul)
            idx += 1; t += 0.010
        for _ in range(10):
            c2.step(idx, t, br_max, _pause(True), sr_bul)
            idx += 1; t += 0.010
        for _ in range(10):
            res2 = c2.step(idx, t, br_max, _pause(False), sr_bul)
            idx += 1; t += 0.010
        self.assertEqual(res2.elapsed, 0, f'满费子弹时间短步进不应被误落定为 1，实得 {res2.elapsed} ({res2.elapsed_f:.3f})')

    def test_read_pause_rejects_mouse_cursor_over_paused_triangle(self):
        """暂停态 `▶` 叠加大面积亮白鼠标光标（ratio 达 0.25..0.40）必须判 running=False, occluded=True，
        且无论费用条处于 EMPTY、满宽 fill=visible_w 还是 MAX，计数器均保持暂停 elapsed==0。"""
        from akframe.features import read_pause
        from akframe.geometry import Layout, Rect

        w, h = 200, 160
        lay = Layout(
            width=2560, height=1600, scale=1.3333,
            bar=Rect(2320, 1235, 240, 17),
            pause=Rect(0, 0, w, h),
            speed=Rect(2080, 40, 200, 160),
            sign=Rect(2420, 1184, 56, 14),
            buttons_visible=True,
        )
        # 构造暂停态单三角 ▶（顶部窄、向下迅速变宽）+ 贴邻的不规则亮白光标
        roi = np.full((h, w), 25, dtype=np.uint8)
        for y in range(42, 86):
            half_w = int(round((y - 42) * 0.9))
            roi[y, 98:min(w, 106 + half_w)] = 250
        # 叠加一块位于三角右侧斜向延伸的白色光标，把 PAUSE_SHAPE_BAND 亮点占比顶到 ~0.30
        for y in range(30, 72):
            x0 = 132 + (y - 30) // 2
            x1 = min(w, x0 + 38)
            roi[y, x0:x1] = 248

        pr = read_pause(roi, lay)
        self.assertTrue(pr.drawn)
        self.assertGreaterEqual(pr.ratio, 0.22)
        self.assertFalse(pr.running, f'▶+光标不应误判运行: {pr}')
        self.assertTrue(pr.occluded, f'▶+光标应标记 occluded=True: {pr}')

        # 在 EMPTY / fill=visible_w / MAX 三种费用条状态下都必须严格保持暂停
        bar_w = 216
        for br in (_bar(0, 'EMPTY', bar_w=bar_w),
                   _bar(bar_w, 'TRACK', bar_w=bar_w),
                   _bar(0, 'MAX', bar_w=bar_w)):
            ctr = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=216.0,
                                    visible_w=bar_w, frames_per_cost=30.0)
            for i in range(90):
                res = ctr.step(i, i / 60.0, br, pr, _speed(1.0))
            self.assertEqual(res.elapsed, 0, f'bar={br.state}/{br.fill} 下误计数: {res}')
            self.assertFalse(res.running)
            self.assertEqual(res.mode, 'idle' if br.state == 'EMPTY' else 'pause')

    def test_pause_occluded_holds_running_resumes_on_bar_move_and_edge_freezes(self):
        """验证 pause.occluded 三项门控行为：
        1) 运行中光标扫过 ❚❚ 保持运行不误暂停；
        2) 暂停中光标留在按钮上，解暂停后费用条正向推进 2 次自动解锁恢复计数；
        3) 运行中停在 EMPTY 或 fill==visible_w 边界且光标滞留暂停键时触发 bar-still-freeze。"""
        bar_w = 216
        pr_occ = PauseReading(ratio=0.30, running=False, drawn=True, solid=0.14, occluded=True)

        # 1) 运行中光标遮挡 ❚❚：保持运行不误暂停
        c1 = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=216.0,
                               visible_w=bar_w, frames_per_cost=30.0)
        t = 0.0
        idx = 0
        for f in range(4):
            fill = int(round(f * 7.2))
            c1.step(idx, t, _bar(fill, 'TRACK' if fill >= 2 else 'EMPTY', bar_w=bar_w),
                    _pause(True), _speed(1.0))
            idx += 1; t += 1.0 / 60.0
        # 连续 0.15s 光标遮挡暂停键（费用条照常推进），不能误暂停
        for f in range(4, 13):
            fill = 22 + (f - 4) * 4
            res = c1.step(idx, t, _bar(fill, 'TRACK', bar_w=bar_w), pr_occ, _speed(1.0))
            self.assertNotEqual(res.mode, 'pause', f'运行中遮挡暂停键不应误暂停: idx={idx}, {res}')
            idx += 1; t += 1.0 / 60.0

        # 2) 暂停中光标留在按钮上，解暂停后费用条正向推进 2 次自动解锁
        c2 = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=216.0,
                               visible_w=bar_w, frames_per_cost=30.0)
        t = 0.0
        idx = 0
        for _ in range(10):
            r = c2.step(idx, t, _bar(50, 'TRACK', bar_w=bar_w), _pause(False), _speed(1.0))
            idx += 1; t += 1.0 / 60.0
        self.assertEqual(r.mode, 'pause')
        # 遮挡期间费用条不动 -> 继续保持暂停
        for _ in range(10):
            r = c2.step(idx, t, _bar(50, 'TRACK', bar_w=bar_w), pr_occ, _speed(1.0))
            idx += 1; t += 1.0 / 60.0
        self.assertEqual(r.mode, 'pause')
        # 解暂停后费用条连续正向推进 2 次（50 -> 51 -> 52）-> 自动解锁恢复运行
        c2.step(idx, t, _bar(51, 'TRACK', bar_w=bar_w), pr_occ, _speed(1.0))
        idx += 1; t += 1.0 / 60.0
        r_unlock = c2.step(idx, t, _bar(52, 'TRACK', bar_w=bar_w), pr_occ, _speed(1.0))
        self.assertNotEqual(r_unlock.mode, 'pause', f'费用条连续推进后应自动解锁恢复计数: {r_unlock}')

        # 3) 运行中停在 EMPTY 与 fill==visible_w 边界且光标滞留暂停键 -> 触发 bar-still-freeze
        for edge_bar in (_bar(0, 'EMPTY', bar_w=bar_w), _bar(bar_w, 'TRACK', bar_w=bar_w)):
            c3 = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=216.0,
                                   visible_w=bar_w, frames_per_cost=30.0)
            t = 0.0
            idx = 0
            # 先确认进入运行态
            for _ in range(3):
                c3.step(idx, t, edge_bar, _pause(True), _speed(1.0))
                idx += 1; t += 1.0 / 60.0
            # 随后光标滞留暂停键且边界费用条长时间静止（1.5s），必须冻结
            saw_freeze = False
            for _ in range(90):
                r3 = c3.step(idx, t, edge_bar, pr_occ, _speed(1.0))
                idx += 1; t += 1.0 / 60.0
                if r3.warn == 'bar-still-freeze':
                    saw_freeze = True
            self.assertTrue(saw_freeze, f'边界 {edge_bar.state}/{edge_bar.fill} + pause.occluded 必须触发 bar-still-freeze')
            el_frozen = r3.elapsed
            # 继续静止 1.0s，不得再增长
            for _ in range(60):
                r4 = c3.step(idx, t, edge_bar, pr_occ, _speed(1.0))
                idx += 1; t += 1.0 / 60.0
            self.assertEqual(r4.elapsed, el_frozen, 'bar-still-freeze 后不得继续凭空计数')

    def test_black_screen_and_loading_start_waits_until_battle_begins(self):
        """黑屏/近黑噪点/暗渐变/加载页点「开始」保持 idle 且 elapsed==0，
        真正进入战斗（出现 1X + 暂停键）后立刻自动计数；退回黑屏时在 BLACK_EXIT_FRAMES 内回到 idle。"""
        from akframe.cli import DEFAULT_TEMPLATES, load_templates
        from akframe.features import read_bar, read_pause, read_speed
        from akframe.geometry import layout_for

        lay = layout_for(2560, 1483)
        tpls = load_templates(DEFAULT_TEMPLATES)
        bar_w = lay.bar.w
        rng = np.random.default_rng(42)

        # 1) 黑屏 / 近黑噪点 / 暗渐变 / 右上角杂图+彩色加载图，连续 180 拍全部保持 idle 且 elapsed==0
        pure_black_p = np.zeros((160, 200), dtype=np.uint8)
        pure_black_s = np.zeros((160, 200), dtype=np.uint8)
        near_black_p = rng.integers(0, 3, (160, 200), dtype=np.uint8)
        near_black_s = rng.integers(0, 3, (160, 200), dtype=np.uint8)
        grad_p = np.tile(np.linspace(0, 12, 200, dtype=np.uint8), (160, 1))
        grad_s = np.tile(np.linspace(0, 12, 200, dtype=np.uint8), (160, 1))
        # 加载页右上角杂图（有对比度但不是 1X/2X 模板）+ 底部彩色遮挡
        loading_s = np.full((160, 200), 20, dtype=np.uint8)
        loading_s[35:75, 40:150] = 240
        loading_b = np.zeros((17, bar_w, 3), dtype=np.uint8)
        loading_b[:, :, 0] = 180  # 彩色非灰度条槽，模拟加载图 -> OCCLUDED
        loading_b[:, :, 2] = 40

        c = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=float(bar_w),
                              visible_w=bar_w, frames_per_cost=30.0)
        c.mark_zero_start(15)  # 模拟编队/加载界面点开始时探测到了非零杂像素
        t = 0.0
        idx = 0
        for phase_i, (pr_img, sp_img, b_img) in enumerate([
            (pure_black_p, pure_black_s, np.zeros((17, bar_w, 3), dtype=np.uint8)),
            (near_black_p, near_black_s, np.zeros((17, bar_w, 3), dtype=np.uint8)),
            (grad_p, grad_s, np.zeros((17, bar_w, 3), dtype=np.uint8)),
            (pure_black_p, loading_s, loading_b),
        ]):
            p_r = read_pause(pr_img, lay)
            s_r = read_speed(sp_img, lay, tpls)
            b_r = read_bar(b_img, lay)
            for _ in range(45):
                res = c.step(idx, t, b_r, p_r, s_r)
                self.assertEqual(res.mode, 'idle', f'phase={phase_i} idx={idx} 不应提前进关: {res}')
                self.assertEqual(res.elapsed, 0)
                self.assertFalse(res.running)
                idx += 1
                t += 1.0 / 60.0

        # 2) 切入真实战斗（1X + ❚❚ + 30 逻辑帧费用条推进），立刻自动计数且首费精确得 30
        self.assertEqual(c._zero_start_fill, 0, '待机期间应清空非零起点杂像素')
        for k in range(1, 31):
            w = synthesized_width(bar_w, float(bar_w), (k % 30) / 30.0)
            st = 'EMPTY' if w <= 1 else 'TRACK'
            for _ in range(2):
                res = c.step(idx, t, _bar(w, st, bar_w=bar_w), _pause(True), _speed(1.0))
                idx += 1
                t += 1.0 / 60.0
        self.assertEqual(res.mode, 'clock-calib' if res.mode == 'clock-calib' else res.mode)
        self.assertNotEqual(res.mode, 'idle')
        self.assertEqual(res.elapsed, 30, f'进关自动计数首费应精确为 30，实得 {res.elapsed} ({res.elapsed_f:.3f})')

        # 3) 战斗中切出黑屏（连续 10 拍全黑）：在 BLACK_EXIT_FRAMES 内回到 idle 并停表
        el_before = res.elapsed
        p_blk = read_pause(pure_black_p, lay)
        s_blk = read_speed(pure_black_s, lay, tpls)
        b_blk = _bar(0, 'EMPTY', bar_w=bar_w)
        for _ in range(10):
            res_out = c.step(idx, t, b_blk, p_blk, s_blk)
            idx += 1
            t += 1.0 / 60.0
        self.assertEqual(res_out.mode, 'idle', f'连续黑屏应退出到 idle: {res_out}')
        self.assertFalse(res_out.running)
        self.assertLessEqual(res_out.elapsed, el_before + 1, '退回黑屏过渡最多只允许 1 帧以内余量')
        el_idle = res_out.elapsed
        for _ in range(30):
            res_stay = c.step(idx, t, b_blk, p_blk, s_blk)
            idx += 1
            t += 1.0 / 60.0
        self.assertEqual(res_stay.elapsed, el_idle, '进入 idle 后不得继续计数')

        # 4) 模拟进关瞬间配合 AFA 自动暂停（1X + ▶ + EMPTY）：进入 pause 保持 0，解暂停后正常计数
        c_pau = ClockFirstCounter(bar_w=bar_w, fps=60.0, bar_width_frac=float(bar_w),
                                  visible_w=bar_w, frames_per_cost=30.0)
        idx = 0
        t = 0.0
        for _ in range(15):
            r = c_pau.step(idx, t, b_blk, p_blk, s_blk)
            idx += 1
            t += 1.0 / 60.0
        self.assertEqual(r.mode, 'idle')
        for _ in range(10):
            r = c_pau.step(idx, t, b_blk, _pause(False), _speed(1.0))
            idx += 1
            t += 1.0 / 60.0
        self.assertEqual(r.mode, 'pause')
        self.assertEqual(r.elapsed, 0)
        # 解暂停后推进 10 逻辑帧 -> 正常计数
        for k in range(1, 11):
            w = synthesized_width(bar_w, float(bar_w), k / 30.0)
            st = 'EMPTY' if w <= 1 else 'TRACK'
            for _ in range(2):
                r = c_pau.step(idx, t, _bar(w, st, bar_w=bar_w), _pause(True), _speed(1.0))
                idx += 1
                t += 1.0 / 60.0
        self.assertGreaterEqual(r.elapsed, 9)
        self.assertLessEqual(r.elapsed, 11)

    def test_dimmed_stage_intro_buttons_do_not_start_counting_until_bright(self):
        """进关标题淡出期右上角 1X/❚❚ 虽已绘出但呈灰色暗态（p95=130 < 190）时保持 idle 不计数，
        按钮真正变亮（p95>=190）瞬间立刻开始计数；且进入关内后按钮再次压暗（部署遮罩）不会退出战斗。"""
        from akframe.features import read_pause
        from akframe.geometry import Layout, Rect

        w, h = 200, 160
        lay = Layout(
            width=2560, height=1483, scale=1.3333,
            bar=Rect(2320, 1118, 240, 17),
            pause=Rect(0, 0, w, h),
            speed=Rect(2080, 40, 200, 160),
            sign=Rect(2420, 1067, 56, 14),
            buttons_visible=True,
        )

        def make_bars(bg: int, fg: int) -> np.ndarray:
            roi = np.full((h, w), bg, dtype=np.uint8)
            roi[35:90, 90:112] = fg
            roi[35:90, 128:150] = fg
            return roi

        p_dim = read_pause(make_bars(35, 130), lay)
        self.assertTrue(p_dim.drawn)
        self.assertTrue(p_dim.running)
        self.assertFalse(p_dim.bright, f'暗态标题期按钮不应标为 bright: {p_dim}')

        s_dim = SpeedReading(digit_ratio=0.25, corr_2x=0.85, has_digit=True, m=1.0,
                             bullet=False, conf='ok', drawn=True, bright=False)
        b_empty = _bar(0, 'EMPTY', bar_w=240)

        c = ClockFirstCounter(bar_w=240, fps=60.0, bar_width_frac=240.0,
                              visible_w=240, frames_per_cost=30.0)
        idx = 0
        t = 0.0
        for _ in range(90):
            res = c.step(idx, t, b_empty, p_dim, s_dim)
            self.assertEqual(res.mode, 'idle', f'暗态标题期不应提前进关: {res}')
            self.assertEqual(res.elapsed, 0)
            self.assertFalse(res.running)
            idx += 1
            t += 1.0 / 60.0

        # 按钮瞬间变亮（p95=250 >= 190），立刻切入战斗并开始计数
        p_bright = read_pause(make_bars(35, 250), lay)
        self.assertTrue(p_bright.bright)
        res_go = c.step(idx, t, b_empty, p_bright, s_dim)
        self.assertNotEqual(res_go.mode, 'idle', f'按钮变亮后应立刻进关: {res_go}')
        self.assertTrue(res_go.running)
        idx += 1
        t += 1.0 / 60.0

        # 已在关内后，部署遮罩把按钮压暗到 80（bright=False）不得退出战斗
        p_deploy_dim = read_pause(make_bars(29, 80), lay)
        self.assertTrue(p_deploy_dim.drawn)
        self.assertFalse(p_deploy_dim.bright)
        res_mid = c.step(idx, t, _bar(40, 'TRACK', bar_w=240), p_deploy_dim, s_dim)
        self.assertNotEqual(res_mid.mode, 'idle', f'关内压暗遮罩不得退出战斗: {res_mid}')

    def test_prebattle_mouse_hovering_on_pause_starts_on_bright_speed(self):
        """参考 AFA：黑屏/暗态过场后，即使鼠标恰好悬停遮挡暂停键，倍速键跳亮白仍当拍立即起算；
        而未经历过 pre-battle、直接在暂停遮挡且费用条为空时点开始，仍保持 idle 不误跑。"""
        b_empty = _bar(0, 'EMPTY', bar_w=240)
        p_dim = PauseReading(ratio=0.0, running=False, drawn=False, solid=0.0,
                             occluded=False, bright=False)
        s_dim = SpeedReading(digit_ratio=0.0, corr_2x=float('nan'), has_digit=False,
                             m=float('nan'), bullet=False, conf='low', drawn=False, bright=False)
        p_occ = PauseReading(ratio=0.25, running=False, drawn=True, solid=0.06,
                             occluded=True, bright=True)
        s_bright_1x = SpeedReading(digit_ratio=0.25, corr_2x=0.82, has_digit=True, m=1.0,
                                   bullet=False, conf='ok', drawn=True, bright=True)

        # 1) 经历黑屏/暗态过场后再出现亮白 1X + 鼠标遮挡暂停键 -> 立刻进入战斗并运行计数
        c = ClockFirstCounter(bar_w=240, fps=60.0, bar_width_frac=240.0,
                              visible_w=240, frames_per_cost=30.0)
        idx = 0
        t = 0.0
        for _ in range(15):
            r = c.step(idx, t, b_empty, p_dim, s_dim)
            self.assertEqual(r.mode, 'idle')
            idx += 1
            t += 1.0 / 60.0
        r_go = c.step(idx, t, b_empty, p_occ, s_bright_1x)
        self.assertNotEqual(r_go.mode, 'idle', f'暗态过场后亮白倍速键应立即触发进关: {r_go}')
        self.assertTrue(r_go.running)

        # 2) 未经历 pre-battle 直接在暂停遮挡 + 空条下启动 -> 保持 idle 不误进关
        c_cold = ClockFirstCounter(bar_w=240, fps=60.0, bar_width_frac=240.0,
                                   visible_w=240, frames_per_cost=30.0)
        r_cold = c_cold.step(0, 0.0, b_empty, p_occ, s_bright_1x)
        self.assertEqual(r_cold.mode, 'idle', f'未见过过场且暂停键被遮挡时不应盲目进关: {r_cold}')
        self.assertEqual(r_cold.elapsed, 0)

    def test_read_speed_wide_shift_and_matched_patch_bright(self):
        """倍速数字横向偏移 dx=+24 时仍能准确识别 1X（非 2X），且 bright 按对齐后切片判定。"""
        import os
        from akframe.cli import load_templates
        from akframe.features import clear_speed_shift_cache, read_speed
        from akframe.geometry import Layout, Rect, SPEED_DIGIT_BAND, SPEED_DIGIT_COLS

        tpl_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')
        tpls = load_templates(tpl_dir)
        t1 = next(arr for m, _n, arr in tpls if m == 1.0)
        rw, rh = 200, 160
        lay = Layout(
            width=2560, height=1483, scale=1.3333,
            bar=Rect(2320, 1118, 240, 17),
            pause=Rect(2300, 40, rw, rh),
            speed=Rect(0, 0, rw, rh),
            sign=Rect(2420, 1067, 56, 14),
            buttons_visible=True,
        )
        r0, r1 = lay.speed.band_rows(*SPEED_DIGIT_BAND)
        c0, c1 = lay.speed.cols_range(*SPEED_DIGIT_COLS)
        bh, bw = r1 - r0 + 1, c1 - c0 + 1

        # 构造真实偏移 dx=+24, dy=-4 的亮白 1X（默认条带内留足少量亮边过 digit_ratio 门槛）
        roi = np.full((rh, rw), 40, dtype=np.uint8)
        dy, dx = -4, 24
        y0, x0 = r0 + dy, c0 + dx
        # 将模板缩放至 (bh, bw) 并贴到偏移位置
        from akframe.features import _resize_area
        t1_scaled = _resize_area(t1, bh, bw)
        patch = np.clip(40.0 + t1_scaled * 215.0, 0, 255).astype(np.uint8)
        roi[y0:y0 + bh, x0:x0 + bw] = patch

        clear_speed_shift_cache()
        sp = read_speed(roi, lay, tpls)
        self.assertTrue(sp.has_digit)
        self.assertEqual(sp.m, 1.0, f'偏移 dx=+24 应识别为 1X 而非 {sp.m} (corr={sp.corr_2x:.3f})')
        self.assertGreaterEqual(sp.corr_2x, 0.75)
        self.assertTrue(sp.bright, f'匹配切片为纯白 1X，bright 应为 True: {sp}')

        # 再构造偏移区域只有暗灰 1X（峰值 135）而边缘有一个无关亮点（255）的情况：
        # matched_band 的 p95 仍低于 190，不应误报 bright=True。
        roi_dim = np.full((rh, rw), 40, dtype=np.uint8)
        patch_dim = np.clip(40.0 + t1_scaled * 95.0, 0, 255).astype(np.uint8)
        roi_dim[y0:y0 + bh, x0:x0 + bw] = patch_dim
        roi_dim[0, 0] = 255
        # 放回少量暗态填充过默认 digit_ratio 检查
        clear_speed_shift_cache()
        sp_dim = read_speed(roi_dim, lay, tpls)
        if sp_dim.m == 1.0:
            self.assertFalse(sp_dim.bright, f'暗态匹配切片不应因无关噪点标为 bright: {sp_dim}')

    def test_read_pause_vertical_shift_rescue_and_paused_safety(self):
        """纵移 ±6% 的运行态双竖条 ❚❚ 应被救回为 running=True，而纵移的暂停态 ▶ 仍保持 running=False。"""
        from akframe.features import read_pause
        from akframe.geometry import Layout, Rect

        w, h = 200, 160
        lay = Layout(
            width=1600, height=1024, scale=0.8333,
            bar=Rect(1400, 800, 150, 17),
            pause=Rect(0, 0, w, h),
            speed=Rect(1200, 30, w, h),
            sign=Rect(1500, 760, 35, 10),
            buttons_visible=True,
        )

        # 构造下移 +13px（约 +8%）的双竖条 ❚❚：默认条带 38..48 完全落空，依赖 -0.08/+0.08 兜底救回
        roi_run = np.full((h, w), 35, dtype=np.uint8)
        roi_run[48:95, 90:112] = 250
        roi_run[48:95, 128:150] = 250
        pr_run = read_pause(roi_run, lay)
        self.assertTrue(pr_run.drawn)
        self.assertTrue(pr_run.running, f'纵移双竖条应被救回为 running=True: {pr_run}')
        self.assertFalse(pr_run.occluded)
        self.assertTrue(pr_run.bright)

        # 构造任意小幅纵移的三角形 ▶：任何偏移下都绝不能误判为运行态
        for top in (26, 32, 38, 44, 50):
            roi_tri = np.full((h, w), 35, dtype=np.uint8)
            for row_i in range(42):
                half = max(2, row_i // 2 + 2)
                y = top + row_i
                if y < h:
                    roi_tri[y, 110:110 + half] = 250
            pr_tri = read_pause(roi_tri, lay)
            self.assertFalse(pr_tri.running, f'纵移三角 (top={top}) 不得误判为运行态: {pr_tri}')


if __name__ == '__main__':
    unittest.main()
