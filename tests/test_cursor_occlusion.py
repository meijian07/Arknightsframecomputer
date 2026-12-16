"""鼠标光标遮挡与多行一致性清洗专项单元测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from akframe.features import GREY_MAX, read_bar  # noqa: E402
from akframe.geometry import layout_for  # noqa: E402


def _make_bar_bgr(lay, fill: int, bg: int = 60, fg: int = 255) -> np.ndarray:
    roi = np.full((lay.bar.h, lay.bar.w, 3), bg, dtype=np.uint8)
    r0, r1 = lay.bar_band
    if fill > 0:
        roi[r0:r1 + 1, :min(fill, lay.bar.w), :] = fg
    return roi


class TestCursorOcclusion(unittest.TestCase):
    def setUp(self):
        self.lay = layout_for(1920, 1080)
        self.r0, self.r1 = self.lay.bar_band

    def test_clean_bgr_and_gray_bar(self):
        roi_bgr = _make_bar_bgr(self.lay, fill=100)
        bar_bgr = read_bar(roi_bgr, self.lay)
        self.assertEqual(bar_bgr.state, 'TRACK')
        self.assertEqual(bar_bgr.fill, 100)
        self.assertFalse(bar_bgr.occluded)
        self.assertGreaterEqual(bar_bgr.confidence, 0.95)

        roi_gray = roi_bgr[:, :, 0].astype(np.int16)
        bar_gray = read_bar(roi_gray, self.lay)
        self.assertEqual(bar_gray.state, 'TRACK')
        self.assertEqual(bar_gray.fill, 100)
        self.assertFalse(bar_gray.occluded)

    def test_colored_cursor_on_dark_track_does_not_inflate_fill(self):
        roi = _make_bar_bgr(self.lay, fill=80)
        # 在暗轨道右侧（列 140..146）放置高饱和度青蓝色光标尖端
        roi[self.r0:self.r1 + 1, 140:147, :] = (255, 210, 40)
        bar = read_bar(roi, self.lay)
        self.assertEqual(bar.state, 'TRACK')
        self.assertEqual(bar.fill, 80)
        self.assertFalse(bar.occluded)
        self.assertGreaterEqual(bar.occluded_cols, 7)

    def test_partial_rows_cursor_repaired_by_main_cluster(self):
        roi = _make_bar_bgr(self.lay, fill=100)
        # 仅压住采样带顶部 2 行（黑边光标）跨越前沿 95..105
        roi[self.r0:self.r0 + 2, 95:106, :] = (15, 15, 15)
        bar = read_bar(roi, self.lay)
        self.assertEqual(bar.state, 'TRACK')
        self.assertLessEqual(abs(bar.fill - 100), 1)
        self.assertFalse(bar.occluded)

    def test_full_column_cursor_on_frontier_marks_occluded(self):
        roi = _make_bar_bgr(self.lay, fill=100)
        # 强彩色光标正好压在白条前沿 98..104 的全部行上
        roi[self.r0:self.r1 + 1, 98:105, :] = (40, 180, 255)
        bar = read_bar(roi, self.lay)
        self.assertEqual(bar.state, 'OCCLUDED')
        self.assertTrue(bar.occluded)
        self.assertLessEqual(bar.confidence, 0.2)

    def test_large_area_occlusion_marks_occluded(self):
        roi = _make_bar_bgr(self.lay, fill=100)
        # 覆盖 20% 宽度的强彩色特效/大光标（远离前沿也应判遮挡）
        span = max(25, int(self.lay.bar.w * 0.20))
        roi[self.r0:self.r1 + 1, 10:10 + span, :] = (250, 80, 20)
        bar = read_bar(roi, self.lay)
        self.assertEqual(bar.state, 'OCCLUDED')
        self.assertTrue(bar.occluded)

    def test_small_cursor_on_max_bar_stays_max(self):
        roi = np.full((self.lay.bar.h, self.lay.bar.w, 3), GREY_MAX, dtype=np.uint8)
        # 在满费 146 灰条上划过一小块 6 列彩色光标
        roi[self.r0:self.r1 + 1, 30:36, :] = (20, 220, 255)
        bar = read_bar(roi, self.lay)
        self.assertEqual(bar.state, 'MAX')
        self.assertFalse(bar.occluded)


if __name__ == '__main__':
    unittest.main()
