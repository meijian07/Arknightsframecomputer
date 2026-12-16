"""真实像素回归测试体系：

1. TestRealPixelMicroClips（CI 与本地必跑，不跳过）：
   加载随仓库提交的 5 段轻量级真实像素微片段（tests/fixtures/real_clips/*.npz），
   覆盖真实弹窗全条遮挡、半遮子弹时间、2X 负费持续计数、1X 单帧步进与延迟渲染、
   240 逻辑帧回卷 + w=0 死区子弹时间步进 + 白色鼠标光标横扫等高风险实机场景。
2. TestLocalFullGoldenBench（本地存在 out/golden/*.npz 时自动执行，CI 缺失时自动跳过）：
   对本地全量 10 段黄金长录屏切片执行固定档 + 自动档双模式全量回归。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools'))

from akframe.cli import DEFAULT_TEMPLATES, load_templates  # noqa: E402
from eval_golden import evaluate_npz  # noqa: E402

REAL_CLIPS_DIR = ROOT / 'tests' / 'fixtures' / 'real_clips'
LOCAL_GOLDEN_DIR = ROOT / 'out' / 'golden'

EXPECTED_MICRO_CLIPS = (
    'clip_01_modal_popup.npz',
    'clip_02_half_bullet.npz',
    'clip_03_2x_neg.npz',
    'clip_04_1x_frame_step.npz',
    'clip_05_240_bullet_cursor.npz',
)


def _read_meta(npz_path: Path) -> dict:
    with np.load(npz_path, allow_pickle=False) as data:
        return json.loads(str(data['meta'].item()))


class TestRealPixelMicroClips(unittest.TestCase):
    """5 段轻量级真实像素微片段回归（CI 与本地必跑）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.templates = load_templates(DEFAULT_TEMPLATES)
        cls.clip_paths = sorted(REAL_CLIPS_DIR.glob('*.npz'))

    def test_expected_micro_clip_fixtures_present(self) -> None:
        names = {p.name for p in self.clip_paths}
        for expected in EXPECTED_MICRO_CLIPS:
            self.assertIn(expected, names, f'缺少真实像素微片段 fixture: {expected}')

    def test_real_pixel_micro_clips_regression(self) -> None:
        self.assertGreaterEqual(len(self.clip_paths), len(EXPECTED_MICRO_CLIPS))
        for path in self.clip_paths:
            with self.subTest(clip=path.name):
                rep = evaluate_npz(path, templates=self.templates)
                nw = rep['new']
                gt = rep['gt_elapsed']
                tol = rep['tol']

                self.assertIsNotNone(gt, f'{path.name} 缺少 gt_elapsed 元数据')
                self.assertLessEqual(
                    abs(nw['elapsed'] - gt), tol,
                    f"{path.name}: elapsed={nw['elapsed']} ({nw['elapsed_f']}), "
                    f"gt={gt}±{tol}, warns={nw['warns']}",
                )
                self.assertEqual(nw['int_regressions'], 0, f'{path.name} 出现整数帧倒退')
                self.assertEqual(nw['float_regressions'], 0, f'{path.name} 出现浮点帧倒退')
                self.assertEqual(
                    rep['bar_still_freeze_frames'], 0,
                    f"{path.name} 误触发 bar-still-freeze: {rep['bar_still_freeze_frames']} 帧",
                )

                if path.name == 'clip_01_modal_popup.npz':
                    has_modal = nw['warns'].get('modal-occluded', 0) > 0
                    has_occ = rep['occluded_frames'] >= 50
                    self.assertTrue(
                        has_modal or has_occ,
                        f"clip_01 未检出弹窗遮挡: warns={nw['warns']}, occ={rep['occluded_frames']}",
                    )
                    self.assertLessEqual(abs(nw['elapsed'] - gt), 2)

                if path.name in ('clip_03_2x_neg.npz', 'clip_05_240_bullet_cursor.npz'):
                    self.assertGreater(
                        rep['neg_hyst_frames'], 0,
                        f"{path.name} 未有效识别负费: raw={rep['sign_raw_hits']}, hyst={rep['neg_hyst_frames']}",
                    )


class TestLocalFullGoldenBench(unittest.TestCase):
    """本地全量 10 段黄金切片双模式（固定档 + 自动档）回归；CI 无本地素材时自动跳过。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.golden_paths = sorted(LOCAL_GOLDEN_DIR.glob('*.npz')) if LOCAL_GOLDEN_DIR.is_dir() else []
        if not cls.golden_paths:
            raise unittest.SkipTest('本地未找到 out/golden/*.npz，跳过全量黄金回归（CI 正常行为）')
        cls.templates = load_templates(DEFAULT_TEMPLATES)

    def _assert_golden_report(self, path: Path, rep: dict, mode_label: str, expected_fpc: float) -> None:
        nw = rep['new']
        gt = rep['gt_elapsed']
        tol = rep['tol']
        tag = f'{path.name} [{mode_label}]'

        self.assertIsNotNone(gt, f'{tag} 缺少 gt_elapsed')
        self.assertLessEqual(
            abs(nw['elapsed'] - gt), tol,
            f"{tag}: elapsed={nw['elapsed']} ({nw['elapsed_f']}), gt={gt}±{tol}, "
            f"fpc_used={rep['fpc_used']}, locked={rep['auto_locked_fpc']}, warns={nw['warns']}",
        )
        self.assertEqual(nw['int_regressions'], 0, f'{tag} 出现整数帧倒退')
        self.assertEqual(nw['float_regressions'], 0, f'{tag} 出现浮点帧倒退')
        self.assertEqual(
            rep['bar_still_freeze_frames'], 0,
            f"{tag} 误触发 bar-still-freeze: {rep['bar_still_freeze_frames']} 帧",
        )
        if mode_label == 'auto' and rep['auto_locked_fpc'] is not None:
            self.assertAlmostEqual(
                float(rep['auto_locked_fpc']), float(expected_fpc), places=3,
                msg=f"{tag} 自动锁档错误: locked={rep['auto_locked_fpc']} vs expected={expected_fpc}",
            )

    def test_local_full_golden_fixed_and_auto(self) -> None:
        for path in self.golden_paths:
            meta = _read_meta(path)
            expected_fpc = float(meta.get('fpc', meta.get('frames_per_cost', 30.0)))

            with self.subTest(clip=path.name, mode='fixed'):
                rep_fixed = evaluate_npz(path, templates=self.templates, fpc=expected_fpc)
                self._assert_golden_report(path, rep_fixed, 'fixed', expected_fpc)

            with self.subTest(clip=path.name, mode='auto'):
                rep_auto = evaluate_npz(path, templates=self.templates, fpc='auto')
                self._assert_golden_report(path, rep_auto, 'auto', expected_fpc)


if __name__ == '__main__':
    unittest.main()
