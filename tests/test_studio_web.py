import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

import aiohttp

from akframe.demo import DEMO_AXIS_TEXT, DemoMonitor
from akframe.settings import load_cost_rate, load_studio_prefs, save_studio_prefs
from akframe.web import StudioBridge, StudioServer


def _http_json(url: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode('utf-8')
    headers = {'Content-Type': 'application/json'} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method='POST' if payload is not None else 'GET')
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode('utf-8'))


class TestStudioPrefs(unittest.TestCase):
    def test_prefs_roundtrip_and_clamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, 'cost_rate.json')
            d0 = load_studio_prefs(p)
            self.assertEqual(d0['mode'], 'tactical')
            self.assertEqual(d0['theme'], 'obsidian')

            saved = save_studio_prefs(
                p,
                mode='hud',
                theme='rhodes',
                scale_font_size=99,
                scale_span=50,
                lead_frames=99,
                opacity=0.1,
                audio_enabled=True,
                audio_volume=2.5,
                win_x=120,
                win_y=80,
                compact=True,
                prompter_open=True,
                prompter_h=12,
                compact_prompter_h=9999,
            )
            self.assertEqual(saved['mode'], 'hud')
            self.assertEqual(saved['theme'], 'rhodes')
            self.assertEqual(saved['scale_font_size'], 26)
            self.assertEqual(saved['scale_span'], 90)
            self.assertEqual(saved['lead_frames'], 10)
            self.assertEqual(saved['opacity'], 0.45)
            self.assertTrue(saved['audio_enabled'])
            self.assertEqual(saved['audio_volume'], 1.0)
            self.assertEqual(saved['win_x'], 120)
            self.assertEqual(saved['win_y'], 80)
            self.assertTrue(saved['compact'])
            self.assertTrue(saved['prompter_open'])
            self.assertEqual(saved['prompter_h'], 32)
            self.assertEqual(saved['compact_prompter_h'], 620)

            d1 = load_studio_prefs(p)
            self.assertEqual(d1, saved)

            aurora_saved = save_studio_prefs(p, theme='aurora')
            self.assertEqual(aurora_saved['theme'], 'aurora')
            self.assertEqual(load_studio_prefs(p)['theme'], 'aurora')


class TestStudioServerAndBridge(unittest.TestCase):
    def test_full_studio_http_ws_and_timeline_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_p = os.path.join(tmp, 'cost_rate.json')
            calib_p = os.path.join(tmp, 'layout_calib.json')
            maps_d = os.path.join(tmp, 'maps')

            mon = DemoMonitor(speed=4.0, rate=120.0)
            bridge = StudioBridge(
                mon,
                calib_path=calib_p,
                settings_path=settings_p,
                timeline_text=DEMO_AXIS_TEXT,
                maps_dir=maps_d,
            )
            srv = StudioServer(bridge, port=0)
            base_url = srv.start()
            try:
                # 1. 初始化与静态资源
                init_d = _http_json(base_url + 'api/init')
                self.assertIn('state', init_d)
                self.assertGreater(len(init_d['timeline']['cues']), 5)

                with urllib.request.urlopen(base_url, timeout=5) as resp:
                    html = resp.read().decode('utf-8')
                    self.assertIn('AFC · 帧数计数器', html)
                    # 主面板右上角 5 符号按钮（严格顺序：对角、齿轮、横线、方框、叉）
                    pos_ids = [
                        'id="btn-toggle-compact"',
                        'id="btn-open-settings-win"',
                        'id="btn-win-min"',
                        'id="btn-win-max"',
                        'id="btn-win-close"',
                    ]
                    positions = [html.find(tok) for tok in pos_ids]
                    self.assertTrue(all(p >= 0 for p in positions))
                    self.assertEqual(positions, sorted(positions))
                    # 底部展开键、4档提词器容器、提词器内打点功能
                    self.assertIn('id="btn-toggle-prompter"', html)
                    self.assertIn('id="prompter-rows"', html)
                    self.assertIn('id="btn-prompter-split"', html)
                    self.assertIn('id="prompter-splits-drawer"', html)
                    self.assertIn('id="btn-splits-save"', html)
                    self.assertNotIn('id="btn-splits-export"', html)
                    # 正常形态使用汉字按钮，精简形态通过 .btn-ico 显示符号
                    self.assertIn('id="main-start-lbl">开始</span>', html)
                    self.assertIn('class="btn-lbl">重置</span>', html)
                    self.assertIn('id="btn-compact-expand"', html)
                    self.assertIn('data-rate="auto" title="自动识别回费效率"><span class="rate-main">自动</span><span class="rate-sub">识别</span></button>', html)
                    self.assertIn('一减费', html)
                    self.assertIn('二减费', html)
                    self.assertIn('三减费', html)
                    self.assertIn('id="btn-audio-toggle">已关闭</button>', html)
                    self.assertIn('id="btn-prompter-split" title="记录当前帧打点">打点</button>', html)
                    self.assertIn('<span>记录</span>', html)
                    self.assertIn('id="btn-open-editor-win" title="打开轴库与编辑器">轴库</button>', html)
                    self.assertIn('btn-splits-save', html)
                    self.assertIn('btn-ico', html)
                    # 标准齿轮 SVG
                    self.assertIn('viewBox="0 0 24 24"', html)
                    # 新增撤销、试听、Toast 容器与极光主题入口
                    self.assertIn('id="btn-undo-axis"', html)
                    self.assertIn('id="btn-audio-test"', html)
                    self.assertIn('id="toast-host"', html)
                    self.assertIn('data-pick-theme="aurora"', html)
                    # 编辑器原有校验
                    self.assertIn('+ 备注', html)
                    self.assertIn('排序', html)
                    self.assertIn('chk-cue-all', html)
                    self.assertIn('btn-cue-clear', html)
                    self.assertNotIn('+ 游标帧', html)
                    self.assertNotIn('按帧排序', html)
                    self.assertNotIn('modal-shift', html)

                # 2. 启停三态 + 实机演示推进 + 打点 + 改档持久化
                s1 = _http_json(base_url + 'api/control', {'action': 'start_pause'})
                self.assertTrue(s1['state']['started'])
                time.sleep(0.35)
                sp = _http_json(base_url + 'api/control', {'action': 'mark_split', 'label': '测试节点'})
                self.assertTrue(sp['ok'])
                self.assertGreater(sp['split']['frame'], 0)

                s2 = _http_json(base_url + 'api/control', {'action': 'start_pause'})
                self.assertTrue(s2['state']['manual_pause'])

                # 打点直接保存到轴库 + 空打点保存应返回 400
                sp_save = _http_json(base_url + 'api/splits/save', {'name': '测试打点轴'})
                self.assertTrue(sp_save['ok'])
                self.assertTrue(os.path.isfile(sp_save['path']))
                self.assertIn('测试打点轴', [t['stem'] for t in sp_save['timelines']])
                self.assertGreaterEqual(len(sp_save['cues']), 1)
                _http_json(base_url + 'api/control', {'action': 'clear_splits'})
                req_empty_sp = urllib.request.Request(
                    base_url + 'api/splits/save',
                    data=json.dumps({'name': '空轴'}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_sp:
                    urllib.request.urlopen(req_empty_sp, timeout=5)
                self.assertEqual(ctx_sp.exception.code, 400)
                ctx_sp.exception.close()
                # 删除刚创建的测试打点轴，保持后续列表计数断言不变
                _http_json(base_url + 'api/timelines/delete', {'paths': [sp_save['path']]})

                r_cost = _http_json(base_url + 'api/cost-rate', {'cost_rate': 60})
                self.assertEqual(r_cost['state']['frames_per_cost'], 60.0)
                self.assertEqual(load_cost_rate(settings_p), 60.0)

                # 3. 多轴库 CRUD + 批量平移 + 排序 + 应用 + 批量删除
                n1 = _http_json(base_url + 'api/timelines/new', {'name': '关卡A'})
                self.assertTrue(n1['ok'])
                n2 = _http_json(base_url + 'api/timelines/duplicate', {'path': n1['path']})
                self.assertTrue(n2['ok'])

                # 批量时间平移 +30 帧并保留注释
                raw_ax = '// 头部注释\n# 1-7 关\n30 部署 桃金娘\n90 技能 银灰\n'
                tr = _http_json(base_url + 'api/timelines/transform', {'text': raw_ax, 'op': 'shift', 'delta': 30})
                self.assertTrue(tr['ok'])
                self.assertIn('// 头部注释', tr['text'])
                self.assertIn('# 1-7 关', tr['text'])
                self.assertIn('60 部署 桃金娘', tr['text'])
                self.assertIn('120 技能 银灰', tr['text'])

                # 部分帧平移：尾部（仅 min_start_frame）
                part_ax = '30 部署 桃金娘\n90 技能 银灰\n150 撤退 桃金娘\n210 部署 玛恩纳\n'
                tr_tail = _http_json(base_url + 'api/timelines/transform', {
                    'text': part_ax, 'op': 'shift', 'delta': 20, 'min_start_frame': 90,
                })
                self.assertTrue(tr_tail['ok'])
                self.assertEqual([c['frame'] for c in tr_tail['cues']], [30, 110, 170, 230])

                # 部分帧平移：中间帧区间（min_start_frame + max_end_frame）
                tr_mid = _http_json(base_url + 'api/timelines/transform', {
                    'text': part_ax, 'op': 'shift', 'delta': 15, 'min_start_frame': 90, 'max_end_frame': 150,
                })
                self.assertTrue(tr_mid['ok'])
                self.assertEqual([c['frame'] for c in tr_mid['cues']], [30, 105, 165, 210])

                # 部分帧平移：指定行范围（line_start + line_end）
                tr_ln = _http_json(base_url + 'api/timelines/transform', {
                    'text': part_ax, 'op': 'shift', 'delta': -10, 'line_start': 2, 'line_end': 3,
                })
                self.assertTrue(tr_ln['ok'])
                self.assertEqual([c['frame'] for c in tr_ln['cues']], [30, 80, 140, 210])

                # 部分帧平移：离散行号集合（lines）
                tr_set = _http_json(base_url + 'api/timelines/transform', {
                    'text': part_ax, 'op': 'shift', 'delta': 20, 'lines': [1, 3],
                })
                self.assertTrue(tr_set['ok'])
                self.assertEqual([c['frame'] for c in tr_set['cues']], [50, 90, 170, 210])

                # 非法帧区间应返回 HTTP 400
                req_bad = urllib.request.Request(
                    base_url + 'api/timelines/transform',
                    data=json.dumps({
                        'text': part_ax, 'op': 'shift', 'delta': 10,
                        'min_start_frame': 200, 'max_end_frame': 100,
                    }).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    urllib.request.urlopen(req_bad, timeout=5)
                self.assertEqual(ctx_err.exception.code, 400)
                bad_body = json.loads(ctx_err.exception.read().decode('utf-8'))
                self.assertFalse(bad_body['ok'])
                ctx_err.exception.close()

                ap = _http_json(base_url + 'api/timelines/apply', {'path': n1['path'], 'text': tr['text'], 'save': True})
                self.assertTrue(ap['ok'])
                self.assertEqual(ap['cues'][0]['frame'], 60)

                ren = _http_json(base_url + 'api/timelines/rename', {'path': n1['path'], 'new_name': '关卡A_终版'})
                self.assertTrue(ren['ok'])
                self.assertEqual(len(ren['timelines']), 2)

                del_res = _http_json(base_url + 'api/timelines/delete', {'paths': [e['path'] for e in ren['timelines']]})
                self.assertTrue(del_res['ok'])
                self.assertEqual(len(del_res['timelines']), 0)

                # 4. 校准快照与交互框选应用
                snap_res = _http_json(base_url + 'api/calib/snapshot')
                self.assertTrue(snap_res['ok'])
                self.assertTrue(snap_res['image_b64'].startswith('data:image/png;base64,'))

                box_res = _http_json(base_url + 'api/calib/box', {'x': 2000, 'y': 1100, 'w': 230, 'h': 18})
                self.assertTrue(box_res['ok'])
                self.assertTrue(os.path.isfile(calib_p))

                pause_res = _http_json(base_url + 'api/calib/box', {'target': 'pause', 'x': 1700, 'y': 48, 'w': 54, 'h': 54})
                self.assertTrue(pause_res['ok'])
                self.assertEqual(pause_res['layout']['pause']['x'], 1700)
                self.assertEqual(pause_res['layout']['pause']['w'], 54)

                speed_res = _http_json(base_url + 'api/calib/box', {'target': 'speed', 'x': 1580, 'y': 46, 'w': 58, 'h': 56})
                self.assertTrue(speed_res['ok'])
                self.assertEqual(speed_res['layout']['speed']['x'], 1580)
                self.assertEqual(speed_res['layout']['speed']['h'], 56)

                # 5. 热切换演示参数
                src_res = _http_json(base_url + 'api/source', {
                    'mode': 'demo',
                    'demo_cfg': {'speed': 2.0, 'bullet': False, 'maxed': False},
                })
                self.assertTrue(src_res['ok'])
                self.assertEqual(src_res['state']['demo_cfg']['speed'], 2.0)

                # 5b. 二级窗口唤醒路由检查（无原生宿主时返回 URL 供独立浏览器打开）
                w_ed = _http_json(base_url + 'api/window/open', {'view': 'editor', 'line': 12})
                self.assertTrue(w_ed['ok'])
                self.assertIn('view=editor', w_ed['url'])
                self.assertIn('line=12', w_ed['url'])

                w_st = _http_json(base_url + 'api/window/open', {'view': 'settings', 'tab': 'appearance'})
                self.assertTrue(w_st['ok'])
                self.assertIn('view=settings', w_st['url'])

                # 5c. 无边框窗口动作 API（无原生宿主时优雅返回）
                wa_min = _http_json(base_url + 'api/window/action', {'action': 'minimize'})
                self.assertTrue(wa_min['ok'])
                wa_max = _http_json(base_url + 'api/window/action', {'action': 'toggle_maximize'})
                self.assertTrue(wa_max['ok'])
                self.assertIn('maximized', wa_max)
                wa_lay = _http_json(base_url + 'api/window/action', {
                    'action': 'set_panel_layout', 'compact': True, 'prompter_open': True,
                })
                self.assertTrue(wa_lay['ok'])
                self.assertTrue(wa_lay['compact'])
                self.assertTrue(wa_lay['prompter_open'])
                req_bad_wa = urllib.request.Request(
                    base_url + 'api/window/action',
                    data=json.dumps({'action': 'invalid_act'}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_wa:
                    urllib.request.urlopen(req_bad_wa, timeout=5)
                self.assertEqual(ctx_wa.exception.code, 400)
                ctx_wa.exception.close()

                # 6. WebSocket 实时订阅、prefs_updated 跨窗广播与 ROI 推送
                async def check_ws():
                    ws_url = base_url.replace('http://', 'ws://') + 'ws'
                    async with aiohttp.ClientSession() as sess:
                        async with sess.ws_connect(ws_url, timeout=5) as ws:
                            msg0 = await ws.receive_json(timeout=3)
                            self.assertEqual(msg0['type'], 'init')
                            await ws.send_json({'type': 'subscribe_roi', 'enabled': True})
                            _http_json(base_url + 'api/prefs', {'theme': 'rhodes', 'scale_font_size': 20})
                            _http_json(base_url + 'api/window', {'opacity': 0.72, 'persist': False})
                            self.assertNotAlmostEqual(load_studio_prefs(settings_p)['opacity'], 0.72, places=2)
                            _http_json(base_url + 'api/timelines/new', {'name': '广播测试轴'})
                            _http_json(base_url + 'api/control', {'action': 'start_pause'})
                            got_tick = False
                            got_roi = False
                            got_prefs = False
                            got_timelines = False
                            for _ in range(40):
                                pkt = await ws.receive_json(timeout=3)
                                if pkt['type'] == 'tick':
                                    got_tick = True
                                elif pkt['type'] == 'roi':
                                    got_roi = True
                                elif pkt['type'] == 'prefs_updated':
                                    got_prefs = (pkt['data']['theme'] == 'rhodes')
                                elif pkt['type'] == 'timelines_updated':
                                    got_timelines = True
                                if got_tick and got_roi and got_prefs and got_timelines:
                                    break
                            self.assertTrue(got_tick)
                            self.assertTrue(got_roi)
                            self.assertTrue(got_prefs)
                            self.assertTrue(got_timelines)

                asyncio.run(check_ws())
            finally:
                srv.stop()
                mon.stop()


class TestDesktopHostLiveness(unittest.TestCase):
    def test_edge_ipc_exit_does_not_falsely_kill_host_and_active_ws_blocks_auto_exit(self):
        from akframe.web.desktop import DesktopWindowHost

        host = DesktopWindowHost()
        host.native_window = True
        host._probe_done = True
        host._ever_found_hwnd = False
        host.hwnd = 0
        # Edge 复用老进程退出时（hwnd 尚未抓到且未曾出现），is_alive 必须保持 True 防秒退
        self.assertTrue(host.is_alive())

        # 只有真实捕获过 HWND 且该 HWND 销毁（句柄=0/失效）时才判关闭
        host._ever_found_hwnd = True
        host.hwnd = 0
        self.assertFalse(host.is_alive())

        # 若仍存在活跃 WebSocket 客户端，should_auto_exit 绝不允许返回 True
        class _DummyWS:
            pass

        dummy_ws = _DummyWS()
        mon = DemoMonitor()
        srv = StudioServer(StudioBridge(mon, timeline_text=DEMO_AXIS_TEXT), desktop=host, port=0)
        srv._ws_clients.add(dummy_ws)
        self.assertFalse(srv.should_auto_exit())
        srv._ws_clients.clear()
        self.assertTrue(srv.should_auto_exit())

    def test_compact_expand_hidden_rule_and_topmost_guard(self):
        from unittest import mock
        from akframe.web import desktop as desktop_mod

        css_path = os.path.join(ROOT, 'src', 'akframe', 'web', 'static', 'styles.css')
        with open(css_path, encoding='utf-8') as fh:
            css = fh.read()
        self.assertIn('html:not([data-compact="true"]) .btn-compact-expand', css)
        self.assertIn('display: none !important;', css)
        self.assertIn('html:not([data-prompter="open"]) .main-core', css)
        self.assertIn('@media (max-height: 196px)', css)
        self.assertIn('@media (max-height: 64px)', css)
        html_path = os.path.join(ROOT, 'src', 'akframe', 'web', 'static', 'index.html')
        with open(html_path, encoding='utf-8') as fh:
            html = fh.read()
        self.assertLess(
            html.index('id="main-ruler-wrap"'),
            html.index('id="btn-toggle-prompter"'),
            '展开/收起键应位于计轴器容器之后（展开时贴在计轴器底部）',
        )

        host = desktop_mod.DesktopWindowHost()
        host._topmost = True
        host._edge_hwnd = 222
        host._children = {'settings': 333}
        host_hwnd = 111
        external_fg = 999

        with (
            mock.patch.object(desktop_mod, 'is_window', return_value=True),
            mock.patch.object(desktop_mod._user32, 'IsIconic', return_value=0),
            mock.patch.object(desktop_mod._user32, 'GetForegroundWindow', return_value=external_fg),
            mock.patch.object(desktop_mod, 'is_topmost', return_value=False),
            mock.patch.object(desktop_mod, 'is_above', return_value=False),
            mock.patch.object(desktop_mod, 'win32_set_topmost') as m_pin,
        ):
            host._enforce_topmost_guard(host_hwnd)
            m_pin.assert_any_call(host_hwnd, True)
            m_pin.assert_any_call(333, True)

        # 前景窗口是二级窗口时，绝不抢回置顶覆盖自己的子窗
        with (
            mock.patch.object(desktop_mod, 'is_window', return_value=True),
            mock.patch.object(desktop_mod._user32, 'IsIconic', return_value=0),
            mock.patch.object(desktop_mod._user32, 'GetForegroundWindow', return_value=333),
            mock.patch.object(desktop_mod, 'win32_set_topmost') as m_pin,
        ):
            host._enforce_topmost_guard(host_hwnd)
            m_pin.assert_not_called()

    def test_prepare_profile_dir_and_edge_cmd_suppress_fre(self):
        from akframe.web import desktop as desktop_mod

        with tempfile.TemporaryDirectory() as tmp:
            prof = os.path.join(tmp, 'edge_prof')
            desktop_mod._prepare_profile_dir(prof)

            self.assertTrue(os.path.isfile(os.path.join(prof, 'First Run')))
            with open(os.path.join(prof, 'Default', 'Preferences'), encoding='utf-8') as fh:
                prefs = json.load(fh)
            self.assertFalse(prefs['signin']['allowed'])
            self.assertFalse(prefs['signin']['allowed_on_next_startup'])
            self.assertTrue(prefs['edge']['fre']['has_completed_fre'])

            with open(os.path.join(prof, 'Local State'), encoding='utf-8') as fh:
                ls = json.load(fh)
            self.assertTrue(ls['fre']['has_user_completed_fre'])

            host = desktop_mod.DesktopWindowHost(profile_dir=prof)
            host.browser_path = r'C:\Fake\msedge.exe'
            cmd = host._browser_app_cmd('http://127.0.0.1:1234/', 380, 228, 100, 100)
            for flag in ('--no-first-run', '--disable-fre', '--disable-sync', '--disable-signin-promo'):
                self.assertIn(flag, cmd)
            feat = [c for c in cmd if c.startswith('--disable-features=')][0]
            self.assertIn('msImplicitSignIn', feat)
            self.assertIn('msEdgeFre', feat)


class TestCostRateWithoutWindow(unittest.TestCase):
    def test_cost_rate_switch_without_game_window(self):
        from akframe.live import LiveMonitor

        with tempfile.TemporaryDirectory() as tmp:
            settings_p = os.path.join(tmp, 'cost_rate.json')
            mon = LiveMonitor(layout=None)
            self.assertIsNone(mon.counter)
            bridge = StudioBridge(mon, settings_path=settings_p, timeline_text=DEMO_AXIS_TEXT)

            for rate in (40, 60, 120, 30):
                snap = bridge.set_cost_rate(rate)
                self.assertEqual(snap['cost_rate'], rate)
                self.assertEqual(snap['frames_per_cost'], float(rate))
                self.assertFalse(snap['rate_auto'])

            snap_auto = bridge.set_cost_rate('auto')
            self.assertEqual(snap_auto['cost_rate'], 'auto')
            self.assertTrue(snap_auto['rate_auto'])


class TestLauncherApi(unittest.TestCase):
    def test_launcher_endpoints_and_ui_markers_mocked(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            settings_p = os.path.join(tmp, 'cost_rate.json')
            fake_exe = os.path.join(tmp, 'FakeArknights.exe')
            with open(fake_exe, 'wb') as fh:
                fh.write(b'MZ')

            mon = DemoMonitor(speed=1.0, rate=60.0)
            bridge = StudioBridge(
                mon,
                settings_path=settings_p,
                timeline_text=DEMO_AXIS_TEXT,
                maps_dir=os.path.join(tmp, 'maps'),
            )
            srv = StudioServer(bridge, port=0)
            base_url = srv.start()
            try:
                with urllib.request.urlopen(base_url, timeout=5) as resp:
                    html = resp.read().decode('utf-8')
                    self.assertIn('data-stab="launch">启动与退出</button>', html)
                    self.assertIn('id="stab-launch"', html)
                    self.assertIn('id="btn-auto-start-game"', html)
                    self.assertIn('id="btn-launch-game-on-start"', html)
                    self.assertIn('id="btn-auto-exit-game"', html)
                    self.assertIn('id="btn-launcher-rescan"', html)
                    self.assertIn('id="btn-launcher-add"', html)

                fake_games = [{
                    'name': '明日方舟 (官方 PC 端)',
                    'kind': 'pc',
                    'exe_name': 'Arknights.exe',
                    'exe_lower': 'arknights.exe',
                    'exe_path': fake_exe,
                    'source': '单元测试',
                    'custom': False,
                    'exists': True,
                    'running': False,
                    'pid': None,
                }]
                with (
                    mock.patch('akframe.web.bridge.discover_games', return_value=fake_games),
                    mock.patch('akframe.web.bridge.is_scheduled_task_installed', return_value=False),
                    mock.patch('akframe.web.bridge.is_watcher_running', return_value=False),
                    mock.patch('akframe.web.bridge.set_auto_start_with_game', return_value={
                        'ok': True,
                        'message': '已模拟注册',
                        'prefs': {'auto_start_with_game': True},
                    }) as m_toggle,
                ):
                    st0 = _http_json(base_url + 'api/launcher?rescan=1')
                    self.assertTrue(st0['ok'])
                    self.assertEqual(len(st0['games']), 1)

                    added = _http_json(base_url + 'api/launcher/custom/add', {'exe_path': fake_exe, 'name': '我的方舟'})
                    self.assertTrue(added['ok'])
                    self.assertEqual(added['prefs']['default_game_path'], os.path.normpath(fake_exe))

                    # 清空默认路径后再开启 launch_game_on_start，应自动落盘首项已识别游戏路径
                    _http_json(base_url + 'api/launcher/settings', {'default_game_path': ''})
                    st_upd = _http_json(base_url + 'api/launcher/settings', {
                        'launch_game_on_start': True,
                        'auto_exit_with_game': True,
                        'auto_start_with_game': True,
                    })
                    self.assertTrue(st_upd['ok'])
                    self.assertTrue(st_upd['prefs']['launch_game_on_start'])
                    self.assertTrue(st_upd['prefs']['auto_exit_with_game'])
                    self.assertEqual(st_upd['prefs']['default_game_path'], fake_exe)
                    m_toggle.assert_called_once()

                    removed = _http_json(base_url + 'api/launcher/custom/remove', {'exe_path': fake_exe})
                    self.assertTrue(removed['ok'])
                    self.assertEqual(removed['prefs']['custom_games'], [])
                    self.assertEqual(removed['prefs']['default_game_path'], '')
            finally:
                srv.stop()
                mon.stop()

    def test_monitor_ui_scaler_preserves_zero(self):
        """ui_scaler=0.0 时，桥接层与校准重置必须保留 0.0，不能被 falsy 逻辑覆盖为 1.0。"""
        from akframe.geometry import layout_for
        from akframe.web.bridge import StudioBridge, _monitor_ui_scaler

        with tempfile.TemporaryDirectory() as tmp:
            mon = DemoMonitor(size=(2560, 1483), ui_scaler=0.0)
            self.assertEqual(_monitor_ui_scaler(mon), 0.0)
            self.assertEqual(_monitor_ui_scaler(type('M', (), {'ui_scaler': None})()), 1.0)
            bridge = StudioBridge(
                mon,
                maps_dir=tmp,
                calib_path=os.path.join(tmp, 'calib.json'),
                settings_path=os.path.join(tmp, 'settings.json'),
            )
            self.assertEqual(bridge._pc_params['ui_scaler'], 0.0)
            expected = layout_for(2560, 1483, ui_scaler=0.0)
            out = bridge.reset_calibration()
            self.assertEqual(out['layout']['speed'], expected.speed.to_dict())
            self.assertEqual(out['layout']['pause'], expected.pause.to_dict())
            mon.stop()


if __name__ == '__main__':
    unittest.main()
