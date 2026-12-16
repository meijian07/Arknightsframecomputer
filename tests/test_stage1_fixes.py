"""阶段 1C 修复专项回归测试（HDR 满费、均匀灰底、2560x1600 边距隔离、LiveMonitor 并发安全）。"""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from akframe.features import GREY_MAX, read_bar  # noqa: E402
from akframe.geometry import layout_for, measured_for  # noqa: E402
from akframe.live import LiveMonitor  # noqa: E402


class TestStage1Fixes(unittest.TestCase):
    def test_uniform_146_grey_is_max_not_max_cover(self):
        lay = layout_for(1920, 1080)
        roi = np.full((lay.bar.h, lay.bar.w), GREY_MAX, dtype=np.int16)
        bar = read_bar(roi, lay)
        self.assertEqual(bar.state, 'MAX')
        self.assertEqual(bar.fill, 0)
        self.assertGreaterEqual(bar.grey146_core, int(lay.bar.w * 0.625))

    def test_hdr_pq_max_updates_grey146_core(self):
        """HDR PQ 采集下满费灰底约 94，中间带 122 暗态白字，还原后应命中 MAX 且同步更新 grey146_core。"""
        lay = layout_for(2560, 1600)
        roi = np.full((lay.bar.h, lay.bar.w), 94, dtype=np.int16)
        r0, r1 = lay.bar_band
        # 模拟满费条中间的白色字样在 HDR 下被压到 ~122（p99∈[100,150) 且 hi-lo>=25）
        mid = lay.bar.w // 2
        roi[r0:r1 + 1, mid:mid + 12] = 122
        bar = read_bar(roi, lay)
        self.assertTrue(bar.dim)
        self.assertEqual(bar.state, 'MAX')
        self.assertGreaterEqual(bar.grey146_core, int(lay.bar.w * 0.625))

    def test_2560x1600_does_not_inherit_cropped_2558x1494_margin(self):
        rec, how = measured_for(2560, 1600)
        if rec is not None:
            self.assertAlmostEqual(float(rec.get('right_margin_unit') or 0.0), 0.0, places=3)
        # 2558x1494 精确匹配仍然有效
        rec_exact, how_exact = measured_for(2558, 1494)
        self.assertEqual(how_exact, 'exact')
        self.assertIsNotNone(rec_exact)

    def test_live_monitor_concurrent_config_calls_are_thread_safe(self):
        lay1 = layout_for(1920, 1080)
        lay2 = layout_for(2560, 1600)
        mon = LiveMonitor(lay1)
        errors = []

        def worker_layout():
            try:
                for i in range(40):
                    mon.set_layout(lay2 if i % 2 else lay1, keep_elapsed=True)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def worker_ctrl():
            try:
                for i in range(40):
                    mon.set_manual_pause(bool(i % 2))
                    if i % 10 == 0:
                        mon.reset()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=worker_layout)
        t2 = threading.Thread(target=worker_ctrl)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
