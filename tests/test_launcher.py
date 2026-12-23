import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

from akframe import launcher
from akframe.settings import load_launcher_prefs, save_launcher_prefs


class TestLauncherPrefs(unittest.TestCase):
    def test_defaults_roundtrip_and_sanitize(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, 'cost_rate.json')
            d0 = load_launcher_prefs(p)
            self.assertFalse(d0['auto_start_with_game'])
            self.assertFalse(d0['launch_game_on_start'])
            self.assertFalse(d0['auto_exit_with_game'])
            self.assertEqual(d0['default_game_path'], '')
            self.assertEqual(d0['watched_exes'], [])
            self.assertEqual(d0['custom_games'], [])

            saved = save_launcher_prefs(
                p,
                auto_start_with_game=True,
                launch_game_on_start=1,
                auto_exit_with_game='yes',
                default_game_path=r'D:\Games\Arknights\Arknights.exe',
                watched_exes=[
                    r'C:\Foo\Arknights.EXE',
                    'arknights.exe',
                    'not_an_exe.txt',
                    'MuMuNxMain.exe',
                ],
                custom_games=[
                    {'name': '自定义A', 'exe_path': r'E:\A\app.exe'},
                    {'name': '重复A', 'exe_path': r'e:\a\app.exe'},
                    {'name': '', 'exe_path': r'E:\B\CustomSim.exe', 'kind': 'invalid'},
                    {'name': '无路径', 'exe_path': ''},
                ],
            )
            self.assertTrue(saved['auto_start_with_game'])
            self.assertTrue(saved['launch_game_on_start'])
            self.assertTrue(saved['auto_exit_with_game'])
            self.assertEqual(saved['watched_exes'], ['arknights.exe', 'mumunxmain.exe'])
            self.assertEqual(len(saved['custom_games']), 2)
            self.assertEqual(saved['custom_games'][0]['name'], '自定义A')
            self.assertEqual(saved['custom_games'][1]['name'], 'CustomSim')
            self.assertEqual(saved['custom_games'][1]['kind'], 'custom')
            self.assertEqual(load_launcher_prefs(p), saved)


class TestGameDiscovery(unittest.TestCase):
    def test_discover_merges_processes_launcher_and_custom_dedup(self):
        existing = {
            r'd:\hypergryph launcher\games\arknights game\arknights.exe',
            r'c:\program files\netease\mumuplayer\nx_main\mumunxmain.exe',
            r'e:\tools\myemu.exe',
        }

        def fake_exists(path: str) -> bool:
            return os.path.normcase(os.path.normpath(path)).lower() in existing

        procs = [
            {
                'pid': 1001,
                'exe': 'Launcher.exe',
                'exe_lower': 'launcher.exe',
                'path': r'D:\Hypergryph Launcher\Launcher.exe',
            },
            {
                'pid': 2002,
                'exe': 'MuMuNxMain.exe',
                'exe_lower': 'mumunxmain.exe',
                'path': r'C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuNxMain.exe',
            },
        ]
        custom = [
            {'name': '我的模拟器', 'kind': 'custom', 'exe_path': r'E:\Tools\MyEmu.exe'},
            # 同路径覆盖自定义名称而不产生重复项
            {'name': 'MuMu 主力', 'kind': 'emulator', 'exe_path': r'c:\program files\netease\mumuplayer\nx_main\mumunxmain.exe'},
        ]

        items = launcher.discover_games(
            custom_games=custom,
            processes=procs,
            check_exists=fake_exists,
            scan_system=False,
        )
        self.assertEqual(len(items), 3)
        by_exe = {x['exe_lower']: x for x in items}
        self.assertEqual(by_exe['arknights.exe']['kind'], 'pc')
        self.assertEqual(by_exe['arknights.exe']['source'], '运行中启动器')
        self.assertTrue(by_exe['mumunxmain.exe']['running'])
        self.assertEqual(by_exe['mumunxmain.exe']['pid'], 2002)
        self.assertTrue(by_exe['mumunxmain.exe']['custom'])
        self.assertEqual(by_exe['mumunxmain.exe']['name'], 'MuMu 主力')
        self.assertEqual(by_exe['myemu.exe']['kind'], 'custom')
        # 运行中的排在最前
        self.assertTrue(items[0]['running'])

    def test_extract_lnk_exe_path_utf16_and_ascii(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, 'ark_utf16.lnk')
            blob1 = (
                b'L\x00\x00\x00'
                + b'\x00' * 16
                + r'D:\Games\Arknights\Arknights.exe'.encode('utf-16-le')
                + b'\x00\x00'
            )
            with open(p1, 'wb') as fh:
                fh.write(blob1)
            self.assertEqual(
                launcher.extract_lnk_exe_path(p1),
                os.path.normpath(r'D:\Games\Arknights\Arknights.exe'),
            )

            p2 = os.path.join(tmp, 'ld_ascii.lnk')
            blob2 = b'L\x00\x00\x00junk' + rb'C:\LDPlayer\LDPlayer9\dnplayer.exe' + b'\x00tail'
            with open(p2, 'wb') as fh:
                fh.write(blob2)
            self.assertEqual(
                launcher.extract_lnk_exe_path(p2),
                os.path.normpath(r'C:\LDPlayer\LDPlayer9\dnplayer.exe'),
            )

            p_bad = os.path.join(tmp, 'invalid.lnk')
            with open(p_bad, 'wb') as fh:
                fh.write(b'NOTALNK')
            self.assertEqual(launcher.extract_lnk_exe_path(p_bad), '')


class TestWatchAndExitStateMachines(unittest.TestCase):
    def test_game_watch_state_edge_trigger_and_priority(self):
        watched = {'arknights.exe', 'dnplayer.exe'}
        # 启动时游戏已在运行：不应重复触发
        st0 = launcher.GameWatchState(watched, initial_procs=[{'exe_lower': 'arknights.exe'}])
        self.assertIsNone(st0.step([{'exe_lower': 'arknights.exe'}], studio_running=False))
        # 游戏退出后重新启动 -> 仅上升沿触发一次
        self.assertIsNone(st0.step([], studio_running=False))
        self.assertEqual(
            st0.step([{'exe_lower': 'dnplayer.exe'}, {'exe_lower': 'arknights.exe'}], studio_running=False),
            'arknights.exe',
        )
        # 持续运行不再重复触发
        self.assertIsNone(st0.step([{'exe_lower': 'arknights.exe'}], studio_running=False))
        # AFC 已在运行时不触发
        self.assertIsNone(st0.step([], studio_running=False))
        self.assertIsNone(st0.step([{'exe_lower': 'dnplayer.exe'}], studio_running=True))

    def test_auto_exit_tracker_grace_period(self):
        tr = launcher.AutoExitTracker(grace_seconds=3.0)
        # 从未看到游戏运行，即使一直是 False 也不退出
        self.assertFalse(tr.step(False, 0.0))
        self.assertFalse(tr.step(False, 10.0))
        # 看到游戏运行
        self.assertFalse(tr.step(True, 12.0))
        # 短暂消失 2 秒未达宽限期不退出
        self.assertFalse(tr.step(False, 13.0))
        self.assertFalse(tr.step(False, 15.0))
        # 恢复运行重置计时
        self.assertFalse(tr.step(True, 15.5))
        # 持续消失满 3 秒触发退出
        self.assertFalse(tr.step(False, 20.0))
        self.assertFalse(tr.step(False, 22.9))
        self.assertTrue(tr.step(False, 23.0))


class TestScheduledTaskMocked(unittest.TestCase):
    def test_autostart_command_line_and_xml_format(self):
        xml_text = launcher.build_scheduled_task_xml(
            r'C:\AFC\AFC.exe',
            ['--watch-game', '--settings', r'C:\My AFC\cost_rate.json'],
            r'C:\AFC',
        )
        self.assertIn('<LogonTrigger>', xml_text)
        self.assertIn('<RunLevel>LeastPrivilege</RunLevel>', xml_text)
        self.assertIn('"C:\\My AFC\\cost_rate.json"', xml_text)

        with tempfile.TemporaryDirectory() as tmp:
            sp = os.path.join(tmp, 'my settings', 'cost_rate.json')
            cmd = launcher.build_autostart_command_line(sp)
            self.assertIn('--watch-game', cmd)
            self.assertIn('--settings', cmd)
            self.assertIn(os.path.abspath(sp), cmd)

    def test_autostart_hkcu_run_and_vbs_fallback_mocked(self):
        written = {}

        class _FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class _FakeWinreg:
            HKEY_CURRENT_USER = 1
            REG_SZ = 1
            KEY_SET_VALUE = 2

            def CreateKey(self, root, subkey):
                return _FakeKey()

            def OpenKey(self, root, subkey, *_args):
                return _FakeKey()

            def SetValueEx(self, _key, name, _res, typ, val):
                written[name] = (typ, val)

            def QueryValueEx(self, _key, name):
                if name not in written:
                    raise FileNotFoundError(name)
                return written[name][1], written[name][0]

            def DeleteValue(self, _key, name):
                if name not in written:
                    raise FileNotFoundError(name)
                del written[name]

        class _BlockedWinreg(_FakeWinreg):
            def SetValueEx(self, *_args):
                raise PermissionError('blocked by AV')

            def DeleteValue(self, *_args):
                raise FileNotFoundError('missing')

        with tempfile.TemporaryDirectory() as tmp:
            sp = os.path.join(tmp, 'cost_rate.json')
            fake_appdata = os.path.join(tmp, 'AppData')
            with mock.patch.dict(os.environ, {'APPDATA': fake_appdata}):
                wr = _FakeWinreg()
                ok_i, msg_i = launcher.install_autostart(sp, winreg_mod=wr)
                self.assertTrue(ok_i)
                self.assertIn(launcher.AUTOSTART_NAME, written)
                self.assertIn('--watch-game', written[launcher.AUTOSTART_NAME][1])
                self.assertTrue(launcher.is_autostart_installed(winreg_mod=wr))

                ok_u, _ = launcher.uninstall_autostart(winreg_mod=wr)
                self.assertTrue(ok_u)
                self.assertNotIn(launcher.AUTOSTART_NAME, written)
                self.assertFalse(launcher.is_autostart_installed(winreg_mod=wr))

                # 注册表被安全软件拦截时，应自动降级写入用户启动目录 .vbs 并可干净删除
                wr_blk = _BlockedWinreg()
                ok_fb, msg_fb = launcher.install_autostart(sp, winreg_mod=wr_blk)
                self.assertTrue(ok_fb)
                self.assertIn('.vbs', msg_fb)
                vbs_p = launcher._startup_vbs_path()
                self.assertTrue(os.path.isfile(vbs_p))
                self.assertTrue(launcher.is_autostart_installed(winreg_mod=wr_blk))

                ok_fb_del, _ = launcher.uninstall_autostart(winreg_mod=wr_blk)
                self.assertTrue(ok_fb_del)
                self.assertFalse(os.path.exists(vbs_p))

    def test_set_auto_start_toggle_mocked_no_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp = os.path.join(tmp, 'cost_rate.json')
            with (
                mock.patch.object(launcher, 'install_autostart', return_value=(True, '已注册开机自启 AFC_GameAutoStart')) as m_inst,
                mock.patch.object(launcher, 'start_watcher_process', return_value=(True, '已启动后台游戏监听')) as m_start,
                mock.patch.object(launcher, 'stop_watcher_process', return_value=True) as m_stop,
                mock.patch.object(launcher, 'uninstall_autostart', return_value=(True, '已卸载开机自启 AFC_GameAutoStart')) as m_uninst,
                mock.patch.object(launcher, 'is_autostart_installed', return_value=False),
                mock.patch.object(launcher, 'is_watcher_running', return_value=False),
            ):
                r_on = launcher.set_auto_start_with_game(True, sp)
                self.assertTrue(r_on['ok'])
                self.assertTrue(r_on['prefs']['auto_start_with_game'])
                self.assertTrue(r_on['autostart_installed'])
                m_inst.assert_called_once()
                m_start.assert_called_once()

                r_off = launcher.set_auto_start_with_game(False, sp)
                self.assertTrue(r_off['ok'])
                self.assertFalse(r_off['prefs']['auto_start_with_game'])
                m_stop.assert_called_once()
                m_uninst.assert_called_once()


if __name__ == '__main__':
    unittest.main()
