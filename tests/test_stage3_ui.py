"""阶段三单元测试：轴库存储、磨砂主题与字体渲染、三态主面板及编辑器闭环验证。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from akframe.demo import DEMO_AXIS_TEXT, DemoMonitor  # noqa: E402
from akframe.scale import ScaleGeom, Theme, build as build_scale  # noqa: E402
from akframe.scale_render import render as render_scale  # noqa: E402
from akframe.settings import load_ui_prefs, save_ui_prefs  # noqa: E402
from akframe.timeline import Cue, Teleprompter, Timeline, parse_lines  # noqa: E402
from akframe.timeline_store import TimelineStore, sort_timeline_text  # noqa: E402


class TestTimelineStore(unittest.TestCase):
    """轴文件库增删改查、批量多选删除与路径安全校验。"""

    def test_crud_search_sort_import_and_path_guard(self):
        with tempfile.TemporaryDirectory() as td:
            store_dir = os.path.join(td, 'maps')
            outside_file = os.path.join(td, 'secret.md')
            with open(outside_file, 'w', encoding='utf-8') as fh:
                fh.write('10 外部机密\n')

            store = TimelineStore(store_dir)
            p1 = store.create_file('测试轴')
            p2 = store.create_file('测试轴')
            p3 = store.create_file('危机合约.md', '300 后放\n120 先手\n// 备注\n120 部署桃金娘\n')
            self.assertNotEqual(p1, p2)
            self.assertTrue(os.path.basename(p1) == '测试轴.md')
            self.assertTrue(os.path.basename(p2) == '测试轴_2.md')

            entries = store.list_entries()
            self.assertEqual(len(entries), 3)
            filtered = store.list_entries('合约')
            self.assertEqual([e.name for e in filtered], ['危机合约.md'])

            # 越界读/写/删必须拒绝且不碰外部文件
            with self.assertRaises(ValueError):
                store.read_file(outside_file)
            deleted, errs = store.delete_files([outside_file, p1, p2])
            self.assertEqual(len(deleted), 2)
            self.assertEqual(len(errs), 1)
            self.assertTrue(os.path.isfile(outside_file))
            self.assertFalse(os.path.isfile(p1))
            self.assertFalse(os.path.isfile(p2))

            # 重命名与外部导入
            p3_ren = store.rename_file(p3, '重命名合约')
            self.assertTrue(p3_ren.endswith('重命名合约.md'))
            p_imp = store.import_file(outside_file)
            self.assertEqual(os.path.dirname(p_imp), os.path.abspath(store_dir))
            self.assertIn('外部机密', store.read_file(p_imp))

            # 按帧排序
            unsorted = '# 标题\n\n240 晚操作\n90 早操作\n120\n多行说明A\n'
            sorted_txt = sort_timeline_text(unsorted)
            cues = parse_lines(sorted_txt.splitlines()).cues
            self.assertEqual([c.frame for c in cues], [90, 120, 240])
            self.assertIn('多行说明A', cues[1].text)


class TestStage3ScaleAndPrefs(unittest.TestCase):
    """磨砂偏好持久化与增强型刻度表字体/圆角渲染。"""

    def test_ui_prefs_roundtrip_and_clamp(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = os.path.join(td, 'cost_rate.json')
            save_ui_prefs(cfg, scale_font_size=99, editor_font_size=4, window_alpha=0.2)
            got = load_ui_prefs(cfg)
            self.assertEqual(got['scale_font_size'], 26)
            self.assertEqual(got['editor_font_size'], 9)
            self.assertAlmostEqual(got['window_alpha'], 0.78, places=4)

    def test_scale_geom_font_scaling_and_render(self):
        cues = [
            Cue(100, '部署 桃金娘', 1, '100 部署 桃金娘'),
            Cue(130, '技能 极境', 2, '130 技能 极境'),
            Cue(150, '部署 玛恩纳', 3, '150 部署 玛恩纳'),
        ]
        tp = Teleprompter(Timeline(cues=cues, source='test'))
        p = tp.update(120)
        for fsz in (14, 18, 24):
            g = ScaleGeom(width=440, height=280, px_per_frame=280 / 150.0).with_font_size(fsz)
            lay = build_scale(120.4, cues, p.done, g)
            img = render_scale(lay, Theme())
            self.assertEqual(img.size, (440, 280))


class TestMonitorAppStage3UI(unittest.TestCase):
    """主面板三态、平滑滚动插值与轴库小型编辑器集成测试。"""

    def test_three_states_smooth_scroll_and_timeline_editor(self):
        with tempfile.TemporaryDirectory() as td:
            orig_cwd = os.getcwd()
            os.chdir(td)
            try:
                os.makedirs(os.path.join(td, 'maps'), exist_ok=True)
                calib_p = os.path.join(td, 'calib.json')
                rate_p = os.path.join(td, 'rate.json')
                dm = DemoMonitor(speed=1.0, rate=60.0)
                from akframe.ui import MonitorApp

                app = MonitorApp(
                    dm,
                    calib_path=calib_p,
                    settings_path=rate_p,
                    timeline_text=DEMO_AXIS_TEXT,
                )
                try:
                    # 默认正常态，宽度 >= 420；切到缩略态更小巧；切到展开态更高
                    self.assertEqual(app._view_mode, 'normal')
                    norm_w, norm_h = app._win_w, app._win_h

                    app.set_view_mode('compact')
                    self.assertEqual(app._view_mode, 'compact')
                    comp_w, comp_h = app._win_w, app._win_h
                    self.assertLess(comp_w, norm_w)
                    self.assertLess(comp_h, norm_h)
                    self.assertEqual(app.btn_compact_start.cget('text'), '开始')

                    app.set_view_mode('expanded')
                    self.assertEqual(app._view_mode, 'expanded')
                    self.assertTrue(app._more)
                    exp_w, exp_h = app._win_w, app._win_h
                    self.assertGreater(exp_h, norm_h)
                    self.assertEqual(exp_w, norm_w)

                    # 调节刻度字体大小并校验持久化
                    app.adjust_scale_font(2)
                    self.assertEqual(app._scale_font_size, 20)
                    self.assertEqual(load_ui_prefs(rate_p)['scale_font_size'], 20)

                    # 平滑滚动插值测试
                    app._smooth_frame_f = 10.0
                    app._smooth_last_t = 1.0
                    f1 = app._advance_smooth_frame(12.0, True, 30.0, now=1.016)
                    self.assertGreater(f1, 10.0)
                    self.assertLess(f1, 12.6)
                    f_snap = app._advance_smooth_frame(0.0, False, 0.0, now=1.032)
                    self.assertEqual(f_snap, 0.0)

                    # 打开分栏式轴库与编辑器，新建 -> 编辑 -> 插入帧 -> 应用 -> 批量删除
                    app.open_axis_dialog()
                    dlg = app._axis_dlg
                    self.assertIsNotNone(dlg)

                    with mock.patch('akframe.timeline_editor._ask_name_dialog', return_value='关卡一'):
                        dlg._action_new()
                    with mock.patch('akframe.timeline_editor._ask_name_dialog', return_value='关卡二'):
                        dlg._action_new()

                    dlg._action_insert_frame()
                    dlg.txt_axis.insert('insert', '测试部署')
                    dlg._action_apply()
                    self.assertIn('测试部署', app.prompter.timeline.cues[0].text)

                    # 多选删除两个文件
                    dlg.lb_files.selection_clear(0, 'end')
                    dlg.lb_files.selection_set(0, 1)
                    with mock.patch('akframe.timeline_editor.messagebox.askyesno', return_value=True):
                        dlg._action_delete()
                    self.assertEqual(len(app.timeline_store.list_entries()), 0)

                    dlg.close()
                    self.assertIsNone(app._axis_dlg)
                finally:
                    app.quit()
            finally:
                os.chdir(orig_cwd)


if __name__ == '__main__':
    unittest.main()
