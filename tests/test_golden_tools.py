"""黄金 ROI 切片评测工具（eval_golden.py）端到端冒烟测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools'))

from akframe.fp24 import CostTiming, SPEED_NORMAL, required_from_frames  # noqa: E402
from akframe.geometry import layout_for  # noqa: E402
from akframe.synthesis import synthesized_width  # noqa: E402
from eval_golden import evaluate_npz  # noqa: E402


class TestGoldenEvaluator(unittest.TestCase):
    def test_evaluate_synthetic_npz_with_cursor_occlusion(self):
        lay = layout_for(1920, 1080)
        n = 90
        fps = 30.0
        fpc = 30.0
        bar_arr = np.full((n, lay.bar.h, lay.bar.w, 3), 60, dtype=np.uint8)
        pause_arr = np.zeros((n, lay.pause.h, lay.pause.w), dtype=np.uint8)
        speed_arr = np.zeros((n, lay.speed.h, lay.speed.w), dtype=np.uint8)
        sign_arr = np.zeros((n, lay.sign.h, lay.sign.w), dtype=np.uint8)

        # 画双竖条运行态暂停键
        ph, pw = lay.pause.h, lay.pause.w
        pause_arr[:, int(ph * 0.22):int(ph * 0.78), int(pw * 0.34):int(pw * 0.46)] = 255
        pause_arr[:, int(ph * 0.22):int(ph * 0.78), int(pw * 0.54):int(pw * 0.66)] = 255

        r0, r1 = lay.bar_band
        timing = CostTiming(required=required_from_frames(fpc))
        for i in range(n):
            if i > 0:
                timing.advance_one_frame(SPEED_NORMAL)
            w = synthesized_width(lay.bar.w, lay.bar_width_f, timing.phase())
            if w > 0:
                bar_arr[i, r0:r1 + 1, :min(w, lay.bar.w), :] = 255
            # 第 30..45 帧在白条前沿放彩色光标遮挡
            if 30 <= i < 45:
                c0 = max(0, w - 3)
                c1 = min(lay.bar.w, w + 4)
                bar_arr[i, r0:r1 + 1, c0:c1, :] = (20, 200, 255)

        meta = {
            'source': 'synth.mp4',
            'width': 1920,
            'height': 1080,
            'fps': fps,
            'frames_per_cost': fpc,
            'ui_scaler': 1.0,
            'n_frames': n,
            'note': 'synthetic cursor occlusion',
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'synth.npz'
            np.savez_compressed(p, bar=bar_arr, pause=pause_arr,
                                speed=speed_arr, sign=sign_arr,
                                meta=json.dumps(meta))
            rep = evaluate_npz(p, templates=[])

        self.assertGreaterEqual(rep['occluded_frames'], 10)
        # 90 帧 1X 逻辑时间 = 89 帧（第 0 帧 dt=0），新引擎在光标遮挡下应误差 <= 2
        self.assertLessEqual(abs(rep['new']['elapsed'] - 89), 2, rep['new'])
        self.assertLessEqual(rep['new']['max_jump'], 2)


if __name__ == '__main__':
    unittest.main()
