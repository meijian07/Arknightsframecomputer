"""AFC PRTS Studio 本地 HTTP + WebSocket 服务端与桌面宿主生命周期管理。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import weakref

from aiohttp import WSMsgType, web

from ..demo import DemoMonitor
from ..launcher import AutoExitTracker, browse_exe_dialog, list_running_processes
from ..paths import app_dir
from ..settings import load_launcher_prefs, load_studio_prefs, save_studio_prefs
from ..win32 import clear_timer_resolution, set_timer_resolution
from .bridge import StudioBridge
from .desktop import DesktopWindowHost


def _resolve_static_dir() -> str:
    """兼容源码开发态与 PyInstaller 打包态解析静态资源目录。"""
    cands = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')]
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        cands.append(os.path.join(meipass, 'akframe', 'web', 'static'))
    cands.append(os.path.join(app_dir(), 'akframe', 'web', 'static'))
    for c in cands:
        if os.path.isdir(c):
            return c
    return cands[0]


STATIC_DIR = _resolve_static_dir()


def _json_response(data: dict | list, *, status: int = 200) -> web.Response:
    return web.Response(
        text=json.dumps(data, ensure_ascii=False),
        status=status,
        content_type='application/json',
        headers={'Cache-Control': 'no-store'},
    )


async def _read_json(request: web.Request) -> dict:
    try:
        raw = await request.json()
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


class StudioServer:
    """独立后台事件循环托管的 aiohttp HTTP + WebSocket 服务。"""

    def __init__(
        self,
        bridge: StudioBridge,
        desktop: DesktopWindowHost | None = None,
        *,
        host: str = '127.0.0.1',
        port: int = 0,
    ) -> None:
        self.bridge = bridge
        self.desktop = desktop
        self.host = host
        self.want_port = int(port)
        self.port: int = 0

        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._stop_async: asyncio.Event | None = None
        self._start_error: BaseException | None = None

        self._ws_clients: weakref.WeakSet[web.WebSocketResponse] = weakref.WeakSet()
        self._roi_subs: set[int] = set()
        self._has_ever_connected = False
        self._last_disconnect_t: float | None = None
        self._close_requested: bool = False
        self._last_borderless: bool = False
        if self.desktop is not None and hasattr(self.desktop, 'set_state_callback'):
            self.desktop.set_state_callback(self._on_desktop_state_change)
        if self.desktop is not None and hasattr(self.desktop, 'set_geometry_callback'):
            self.desktop.set_geometry_callback(self._on_desktop_geometry_save)

    def _on_desktop_state_change(self, caps: dict) -> None:
        loop = self._loop
        if loop and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(self.broadcast('window_state', caps), loop)
            except RuntimeError:
                pass

    def _on_desktop_geometry_save(self, geo: dict) -> None:
        if self.bridge.settings_path and isinstance(geo, dict):
            save_studio_prefs(self.bridge.settings_path, **geo)

    async def _broadcast_timelines(self) -> list[dict]:
        timelines = self.bridge.list_timelines()
        await self.broadcast('timelines_updated', {'timelines': timelines})
        return timelines

    @property
    def url(self) -> str:
        return f'http://{self.host}:{self.port}/'

    def start(self, timeout: float = 5.0) -> str:
        if self._thread and self._thread.is_alive():
            return self.url
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._run_loop, name='akframe-studio-web', daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=timeout):
            raise TimeoutError('StudioServer 启动超时')
        if self._start_error is not None:
            raise self._start_error
        return self.url

    def stop(self) -> None:
        loop = self._loop
        stop_ev = self._stop_async
        if loop and stop_ev and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_ev.set)
            except RuntimeError:
                pass
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None

    def active_ws_count(self) -> int:
        return len(list(self._ws_clients))

    def should_auto_exit(self) -> bool:
        """仅在用户显式点击关闭按钮、或窗口真正关闭且无活跃页面连接时允许自动退出。"""
        if self._close_requested:
            return True
        if self.active_ws_count() > 0:
            return False
        if self.desktop is not None and self.desktop.native_window:
            if getattr(self.desktop, '_ever_found_hwnd', False) and not self.desktop.is_alive():
                return True
        if self._has_ever_connected and self._last_disconnect_t:
            if (time.perf_counter() - self._last_disconnect_t) > 2.5:
                if self.desktop is None or not self.desktop.native_window or not self.desktop.is_alive():
                    return True
        return False

    # ---------- 后台事件循环与路由 ----------

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except BaseException as exc:  # noqa: BLE001
            self._start_error = exc
            self._ready.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            self._loop = None

    async def _serve(self) -> None:
        self._stop_async = asyncio.Event()
        app = self._build_app()
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.want_port)
        await site.start()
        sockets = site._server.sockets  # noqa: SLF001
        if sockets:
            self.port = int(sockets[0].getsockname()[1])
        else:
            self.port = self.want_port
        self._ready.set()

        broadcaster = asyncio.create_task(self._broadcast_loop())
        try:
            await self._stop_async.wait()
        finally:
            broadcaster.cancel()
            try:
                await broadcaster
            except asyncio.CancelledError:
                pass
            for ws in list(self._ws_clients):
                try:
                    await ws.close()
                except Exception:  # noqa: BLE001
                    pass
            await runner.cleanup()

    def _build_app(self) -> web.Application:
        @web.middleware
        async def no_cache_middleware(request: web.Request, handler):
            resp = await handler(request)
            if request.path.startswith('/static/') or request.path == '/':
                resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
                resp.headers['Pragma'] = 'no-cache'
            return resp

        app = web.Application(client_max_size=8 * 1024 * 1024, middlewares=[no_cache_middleware])
        app.router.add_get('/', self._handle_index)
        app.router.add_get('/ws', self._handle_ws)
        app.router.add_get('/api/init', self._handle_init)
        app.router.add_get('/api/state', self._handle_state)
        app.router.add_get('/api/windows', self._handle_windows)
        app.router.add_get('/api/prefs', self._handle_get_prefs)
        app.router.add_post('/api/prefs', self._handle_post_prefs)
        app.router.add_post('/api/control', self._handle_control)
        app.router.add_post('/api/cost-rate', self._handle_cost_rate)
        app.router.add_post('/api/source', self._handle_source)

        app.router.add_get('/api/timelines', self._handle_list_timelines)
        app.router.add_get('/api/timelines/file', self._handle_read_timeline)
        app.router.add_post('/api/timelines/new', self._handle_new_timeline)
        app.router.add_post('/api/timelines/duplicate', self._handle_dup_timeline)
        app.router.add_post('/api/timelines/save', self._handle_save_timeline)
        app.router.add_post('/api/timelines/rename', self._handle_rename_timeline)
        app.router.add_post('/api/timelines/delete', self._handle_delete_timelines)
        app.router.add_post('/api/timelines/import', self._handle_import_timeline)
        app.router.add_post('/api/timelines/apply', self._handle_apply_timeline)
        app.router.add_post('/api/timelines/transform', self._handle_transform_timeline)

        app.router.add_get('/api/calib/snapshot', self._handle_calib_snapshot)
        app.router.add_post('/api/calib/box', self._handle_calib_box)
        app.router.add_post('/api/calib/nudge', self._handle_calib_nudge)
        app.router.add_post('/api/calib/save', self._handle_calib_save)
        app.router.add_post('/api/calib/reset', self._handle_calib_reset)

        app.router.add_post('/api/csv', self._handle_csv)
        app.router.add_get('/api/splits', self._handle_splits)
        app.router.add_post('/api/splits/save', self._handle_save_splits)
        app.router.add_get('/api/export/splits', self._handle_export_splits)
        app.router.add_post('/api/window', self._handle_window)
        app.router.add_post('/api/window/open', self._handle_window_open)
        app.router.add_post('/api/window/action', self._handle_window_action)

        app.router.add_get('/api/launcher', self._handle_launcher_status)
        app.router.add_post('/api/launcher/settings', self._handle_launcher_settings)
        app.router.add_post('/api/launcher/launch', self._handle_launcher_launch)
        app.router.add_post('/api/launcher/browse', self._handle_launcher_browse)
        app.router.add_post('/api/launcher/custom/add', self._handle_launcher_custom_add)
        app.router.add_post('/api/launcher/custom/remove', self._handle_launcher_custom_remove)

        if os.path.isdir(STATIC_DIR):
            app.router.add_static('/static/', STATIC_DIR, show_index=False)
        return app

    async def broadcast(self, event_type: str, payload: dict | list) -> None:
        msg = json.dumps({'type': event_type, 'data': payload}, ensure_ascii=False)
        dead: list[web.WebSocketResponse] = []
        for ws in list(self._ws_clients):
            if ws.closed:
                dead.append(ws)
                continue
            try:
                await ws.send_str(msg)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self._ws_clients.discard(ws)
            self._roi_subs.discard(id(ws))

    async def _broadcast_loop(self) -> None:
        last_sig = None
        last_sent = 0.0
        last_roi = 0.0
        last_autobind = 0.0
        while True:
            await asyncio.sleep(1.0 / 60.0)
            now = time.perf_counter()
            if (now - last_autobind) >= 1.5:
                last_autobind = now
                if self.bridge.poll_auto_bind():
                    if self._ws_clients:
                        await self.broadcast('tick', self.bridge.get_state_snapshot())
            if not self._ws_clients:
                continue
            if self.desktop is not None:
                caps = self.desktop.capabilities()
                cur_b = bool(caps.get('borderless'))
                if cur_b != self._last_borderless:
                    self._last_borderless = cur_b
                    await self.broadcast('window_state', caps)
            snap = self.bridge.get_state_snapshot()
            sig = (
                snap['elapsed_f'],
                snap['fill'],
                snap['bar_state'],
                snap['running'],
                snap['started'],
                snap['manual_pause'],
                snap['mode'],
                snap['negative'],
                snap['m'],
                snap['ticks'],
                snap['cost_rate'],
                snap['source_mode'],
            )
            if sig != last_sig or (now - last_sent) >= 0.08:
                last_sig = sig
                last_sent = now
                await self.broadcast('tick', snap)

            if self._roi_subs and (now - last_roi) >= 0.08:
                last_roi = now
                roi = self.bridge.get_roi_images_b64()
                msg = json.dumps({'type': 'roi', 'data': roi}, ensure_ascii=False)
                for ws in list(self._ws_clients):
                    if id(ws) in self._roi_subs and not ws.closed:
                        try:
                            await ws.send_str(msg)
                        except Exception:  # noqa: BLE001
                            self._roi_subs.discard(id(ws))

    # ---------- HTTP 处理器 ----------

    async def _handle_index(self, _req: web.Request) -> web.Response:
        index_p = os.path.join(STATIC_DIR, 'index.html')
        if not os.path.isfile(index_p):
            return web.Response(text='AFC PRTS Studio 静态资源缺失', status=500)
        with open(index_p, encoding='utf-8') as fh:
            html = fh.read()
        ver = str(int(time.time()))
        html = (
            html.replace('href="/static/styles.css"', f'href="/static/styles.css?v={ver}"')
            .replace('src="/static/audio.js"', f'src="/static/audio.js?v={ver}"')
            .replace('src="/static/ruler.js"', f'src="/static/ruler.js?v={ver}"')
            .replace('src="/static/timeline_track.js"', f'src="/static/timeline_track.js?v={ver}"')
            .replace('src="/static/telemetry.js"', f'src="/static/telemetry.js?v={ver}"')
            .replace('src="/static/studio.js"', f'src="/static/studio.js?v={ver}"')
            .replace('src="/static/app.js"', f'src="/static/app.js?v={ver}"')
        )
        return web.Response(
            text=html,
            content_type='text/html',
            headers={'Cache-Control': 'no-store'},
        )

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(request)
        self._ws_clients.add(ws)
        self._has_ever_connected = True
        self._last_disconnect_t = None

        caps = self.desktop.capabilities() if self.desktop else {'native_window': False}
        init_data = self.bridge.init_payload(window_caps=caps)
        await ws.send_str(json.dumps({'type': 'init', 'data': init_data}, ensure_ascii=False))

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        req = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(req, dict):
                        mtype = req.get('type')
                        if mtype == 'subscribe_roi':
                            if req.get('enabled'):
                                self._roi_subs.add(id(ws))
                            else:
                                self._roi_subs.discard(id(ws))
                        elif mtype == 'win_drag_start' and self.desktop is not None:
                            self.desktop.begin_drag(str(req.get('kind') or 'move'))
                        elif mtype == 'win_drag_move' and self.desktop is not None:
                            self.desktop.update_drag()
                        elif mtype == 'win_drag_end' and self.desktop is not None:
                            self.desktop.end_drag()
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._ws_clients.discard(ws)
            self._roi_subs.discard(id(ws))
            if not self._ws_clients:
                self._last_disconnect_t = time.perf_counter()
        return ws

    async def _handle_init(self, _req: web.Request) -> web.Response:
        caps = self.desktop.capabilities() if self.desktop else {'native_window': False}
        return _json_response(self.bridge.init_payload(window_caps=caps))

    async def _handle_state(self, _req: web.Request) -> web.Response:
        return _json_response(self.bridge.get_state_snapshot())

    async def _handle_windows(self, _req: web.Request) -> web.Response:
        return _json_response({'windows': self.bridge.list_windows_info()})

    async def _handle_get_prefs(self, _req: web.Request) -> web.Response:
        return _json_response(load_studio_prefs(self.bridge.settings_path))

    async def _handle_post_prefs(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        prefs = save_studio_prefs(self.bridge.settings_path, **body)
        if self.desktop is not None and 'theme' in body:
            self.desktop.set_dark_titlebar(prefs['theme'] != 'arctic')
        await self.broadcast('prefs_updated', prefs)
        return _json_response(prefs)

    async def _handle_control(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        action = str(body.get('action') or '').strip().lower()
        if action == 'start_pause':
            snap = self.bridge.toggle_start_pause()
            await self.broadcast('tick', snap)
            return _json_response({'ok': True, 'state': snap})
        if action == 'reset':
            snap = self.bridge.reset()
            await self.broadcast('tick', snap)
            return _json_response({'ok': True, 'state': snap})
        if action == 'recalibrate':
            res = self.bridge.recalibrate()
            await self.broadcast('tick', res['state'])
            return _json_response({'ok': True, **res})
        if action == 'mark_split':
            entry = self.bridge.mark_split(str(body.get('label') or ''))
            splits = self.bridge.get_splits()
            await self.broadcast('splits_updated', splits)
            return _json_response({'ok': True, 'split': entry, 'splits': splits})
        if action == 'clear_splits':
            splits = self.bridge.clear_splits()
            await self.broadcast('splits_updated', splits)
            return _json_response({'ok': True, 'splits': splits})
        return _json_response({'ok': False, 'error': f'未知操作：{action}'}, status=400)

    async def _handle_cost_rate(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        snap = self.bridge.set_cost_rate(body.get('cost_rate', 30))
        await self.broadcast('tick', snap)
        return _json_response({'ok': True, 'state': snap})

    async def _handle_source(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            snap = self.bridge.switch_source(
                body.get('mode', 'pc'),
                hwnd=body.get('hwnd'),
                demo_cfg=body.get('demo_cfg'),
            )
            await self.broadcast('tick', snap)
            return _json_response({'ok': True, 'state': snap})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    # ---------- 轴库 API ----------

    async def _handle_list_timelines(self, req: web.Request) -> web.Response:
        q = req.query.get('q', '')
        return _json_response({'timelines': self.bridge.list_timelines(q)})

    async def _handle_read_timeline(self, req: web.Request) -> web.Response:
        path = req.query.get('path', '')
        try:
            return _json_response({'ok': True, **self.bridge.read_timeline(path)})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_new_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.create_timeline(str(body.get('name') or '新战术轴'), body.get('text'))
            timelines = await self._broadcast_timelines()
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_dup_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.duplicate_timeline(str(body.get('path') or ''))
            timelines = await self._broadcast_timelines()
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_save_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.save_timeline(str(body.get('path') or ''), str(body.get('text') or ''))
            if (
                self.bridge.active_timeline_path
                and os.path.normcase(self.bridge.active_timeline_path) == os.path.normcase(data['path'])
            ):
                await self.broadcast('timeline_updated', self.bridge.get_timeline_payload())
            timelines = await self._broadcast_timelines()
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_rename_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.rename_timeline(str(body.get('path') or ''), str(body.get('new_name') or ''))
            await self.broadcast('timeline_updated', self.bridge.get_timeline_payload())
            timelines = await self._broadcast_timelines()
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_delete_timelines(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        paths = body.get('paths') or []
        if not isinstance(paths, list) or not paths:
            return _json_response({'ok': False, 'error': '未选择要删除的轴文件'}, status=400)
        res = self.bridge.delete_timelines([str(p) for p in paths])
        if res['active_deleted']:
            await self.broadcast('timeline_updated', self.bridge.get_timeline_payload())
        timelines = await self._broadcast_timelines()
        return _json_response({'ok': True, 'timelines': timelines, **res})

    async def _handle_import_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.import_timeline_text(str(body.get('filename') or 'imported.md'), str(body.get('text') or ''))
            timelines = await self._broadcast_timelines()
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_apply_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            path = body.get('path') or None
            save_flag = bool(body.get('save', True))
            data = self.bridge.apply_timeline(str(body.get('text') or ''), path=path, save_if_path=save_flag)
            await self.broadcast('timeline_updated', data)
            await self.broadcast('tick', self.bridge.get_state_snapshot())
            timelines = await self._broadcast_timelines()
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_transform_timeline(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            res = self.bridge.transform_timeline(
                str(body.get('text') or ''),
                str(body.get('op') or 'sort'),
                delta=body.get('delta', 0),
                min_start_frame=body.get('min_start_frame', 0),
                max_end_frame=body.get('max_end_frame'),
                line_start=body.get('line_start'),
                line_end=body.get('line_end'),
                lines=body.get('lines'),
            )
            return _json_response({'ok': True, **res})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    # ---------- ROI 校准 API ----------

    async def _handle_calib_snapshot(self, _req: web.Request) -> web.Response:
        return _json_response(self.bridge.capture_target_snapshot())

    async def _handle_calib_box(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            target = str(body.get('target') or 'bar').strip().lower()
            res = self.bridge.apply_roi_box(
                target,
                int(body.get('x', 0)),
                int(body.get('y', 0)),
                int(body.get('w', 200)),
                int(body.get('h', 17)),
            )
            await self.broadcast('tick', self.bridge.get_state_snapshot())
            return _json_response({'ok': True, **res})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_calib_nudge(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            res = self.bridge.nudge_roi(
                str(body.get('target') or 'bar'),
                int(body.get('dx', 0)),
                int(body.get('dy', 0)),
                int(body.get('dw', 0)),
                int(body.get('dh', 0)),
            )
            return _json_response({'ok': True, **res})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_calib_save(self, _req: web.Request) -> web.Response:
        try:
            return _json_response(self.bridge.save_calibration())
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_calib_reset(self, _req: web.Request) -> web.Response:
        return _json_response({'ok': True, **self.bridge.reset_calibration()})

    # ---------- CSV / 打点 / 窗口控制 ----------

    async def _handle_csv(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        snap = self.bridge.toggle_csv_recording(bool(body.get('enabled', False)), body.get('path'))
        await self.broadcast('tick', snap)
        return _json_response({'ok': True, 'state': snap})

    async def _handle_splits(self, _req: web.Request) -> web.Response:
        return _json_response({'splits': self.bridge.get_splits()})

    async def _handle_save_splits(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.save_splits_to_library(str(body.get('name') or ''))
            timelines = self.bridge.list_timelines()
            await self.broadcast('timelines_updated', {'timelines': timelines})
            return _json_response({'ok': True, 'timelines': timelines, **data})
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_export_splits(self, _req: web.Request) -> web.Response:
        md = self.bridge.export_splits_markdown()
        return web.Response(
            text=md,
            content_type='text/markdown; charset=utf-8',
            headers={
                'Content-Disposition': 'attachment; filename="afc_splits.md"',
                'Cache-Control': 'no-store',
            },
        )

    async def _handle_window(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        persist = bool(body.get('persist', True))
        updates = {}
        if 'topmost' in body:
            on = bool(body['topmost'])
            updates['topmost'] = on
            if self.desktop is not None:
                self.desktop.set_topmost(on)
        if 'opacity' in body:
            op = float(body['opacity'])
            updates['opacity'] = op
            if self.desktop is not None:
                self.desktop.set_opacity(op)
        if 'mode' in body:
            mode = str(body['mode'])
            updates['mode'] = mode
            if self.desktop is not None:
                self.desktop.resize_for_mode(mode)
        if persist and updates:
            prefs = save_studio_prefs(self.bridge.settings_path, **updates)
            await self.broadcast('prefs_updated', prefs)
        else:
            prefs = load_studio_prefs(self.bridge.settings_path)
        return _json_response({'ok': True, 'prefs': prefs})

    async def _handle_window_open(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        view = str(body.get('view') or '').strip().lower()
        if view not in ('editor', 'settings'):
            return _json_response({'ok': False, 'error': f'不支持的二级窗口视图：{view}'}, status=400)
        line = body.get('line')
        tab = str(body.get('tab') or '').strip().lower()
        qs = [f'view={view}']
        if line is not None:
            try:
                qs.append(f'line={int(line)}')
            except (TypeError, ValueError):
                pass
        if tab and view == 'settings':
            qs.append(f'tab={tab}')
        target_url = f'{self.url}?{"&".join(qs)}'
        if self.desktop is not None:
            info = self.desktop.open_child(view, target_url)
            if info.get('reused') and line is not None:
                await self.broadcast('editor_focus', {'line': int(line)})
            return _json_response({'ok': True, **info})
        return _json_response({'ok': True, 'opened': False, 'reused': False, 'native': False, 'url': target_url})

    async def _handle_window_action(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        action = str(body.get('action') or '').strip().lower()
        if action == 'minimize':
            ok = self.desktop.minimize() if self.desktop is not None else False
            return _json_response({'ok': True, 'minimized': bool(ok)})
        if action == 'toggle_maximize':
            maximized = self.desktop.toggle_maximize() if self.desktop is not None else False
            await self.broadcast('window_state', {'maximized': bool(maximized)})
            return _json_response({'ok': True, 'maximized': bool(maximized)})
        if action == 'close':
            self._close_requested = True
            if self.desktop is not None:
                threading.Thread(target=self.desktop.request_close, daemon=True).start()
            return _json_response({'ok': True, 'closing': True})
        if action == 'set_panel_layout':
            compact = bool(body.get('compact', False))
            prompter_open = bool(body.get('prompter_open', False))
            if self.desktop is not None:
                info = self.desktop.set_panel_layout(compact=compact, prompter_open=prompter_open)
                return _json_response({'ok': True, **info})
            save_studio_prefs(self.bridge.settings_path, compact=compact, prompter_open=prompter_open)
            return _json_response({'ok': True, 'compact': compact, 'prompter_open': prompter_open})
        return _json_response({'ok': False, 'error': f'未知窗口动作：{action}'}, status=400)

    # ---------- 启动与游戏路径自动检索 API ----------

    async def _handle_launcher_status(self, req: web.Request) -> web.Response:
        rescan = req.query.get('rescan', '') in ('1', 'true', 'yes')
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, lambda: self.bridge.get_launcher_status(rescan=rescan))
        return _json_response({'ok': True, **data})

    async def _handle_launcher_settings(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, lambda: self.bridge.update_launcher_settings(body))
        status = 200 if data.get('ok', True) else 500
        return _json_response(data, status=status)

    async def _handle_launcher_launch(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        exe_path = body.get('exe_path')
        ok, msg = self.bridge.launch_game(str(exe_path) if exe_path else None)
        return _json_response({'ok': ok, 'message': msg if ok else None, 'error': None if ok else msg},
                              status=200 if ok else 400)

    async def _handle_launcher_browse(self, _req: web.Request) -> web.Response:
        loop = asyncio.get_running_loop()
        picked = await loop.run_in_executor(None, browse_exe_dialog)
        return _json_response({'ok': True, 'cancelled': not bool(picked), 'exe_path': picked or ''})

    async def _handle_launcher_custom_add(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.add_custom_game(str(body.get('exe_path') or ''), str(body.get('name') or ''))
            return _json_response(data)
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)

    async def _handle_launcher_custom_remove(self, req: web.Request) -> web.Response:
        body = await _read_json(req)
        try:
            data = self.bridge.remove_custom_game(str(body.get('exe_path') or ''))
            return _json_response(data)
        except Exception as exc:  # noqa: BLE001
            return _json_response({'ok': False, 'error': str(exc)}, status=400)


class StudioApp:
    """PRTS Studio 应用程序入口：协调 Monitor、Server 与 DesktopWindowHost。"""

    def __init__(
        self,
        monitor,
        *,
        calib_path: str = 'layout_calib.json',
        settings_path: str = 'cost_rate.json',
        timeline_path: str | None = None,
        timeline_text: str | None = None,
        port: int = 0,
        open_mode: str = 'app',
        duration: float = 0.0,
        watch_exe: str | None = None,
    ) -> None:
        self.bridge = StudioBridge(
            monitor,
            calib_path=calib_path,
            settings_path=settings_path,
            timeline_path=timeline_path,
            timeline_text=timeline_text,
            watch_exe=watch_exe,
        )
        self.desktop = DesktopWindowHost()
        self.server = StudioServer(self.bridge, self.desktop, port=port)
        self.open_mode = open_mode
        self.duration = float(duration or 0.0)
        self._stop_event = threading.Event()

    def run(self) -> int:
        set_timer_resolution(1)
        prefs = load_studio_prefs(self.bridge.settings_path)
        try:
            url = self.server.start()
            print(f'PRTS Studio 服务已就绪: {url}')
            self.desktop.launch(
                url,
                mode='main',
                topmost=prefs['topmost'],
                opacity=prefs['opacity'],
                dark_mode=(prefs['theme'] != 'arctic'),
                open_mode=self.open_mode,
                compact=prefs['compact'],
                prompter_open=prefs['prompter_open'],
                prompter_h=prefs['prompter_h'],
                compact_prompter_h=prefs['compact_prompter_h'],
                win_x=prefs['win_x'],
                win_y=prefs['win_y'],
            )
            t0 = time.perf_counter()
            fallback_done = False
            exit_tracker = AutoExitTracker(grace_seconds=3.0)
            last_exit_check = t0
            while not self._stop_event.is_set():
                time.sleep(0.15)
                now = time.perf_counter()
                if self.duration > 0 and (now - t0) >= self.duration:
                    break
                if (now - last_exit_check) >= 2.0:
                    last_exit_check = now
                    if not isinstance(self.bridge.monitor, DemoMonitor):
                        lprefs = load_launcher_prefs(self.bridge.settings_path)
                        if lprefs.get('auto_exit_with_game'):
                            watched = self.bridge.get_effective_watched_exes()
                            game_running = any(
                                str(p.get('exe_lower') or '').lower() in watched
                                for p in list_running_processes()
                            )
                            if exit_tracker.step(game_running, now):
                                print('检测到目标游戏已退出，AFC 自动关闭。')
                                break
                        else:
                            exit_tracker.reset()
                if (
                    not fallback_done
                    and self.open_mode == 'app'
                    and (time.perf_counter() - t0) >= 8.0
                    and not getattr(self.desktop, '_ever_found_hwnd', False)
                    and self.server.active_ws_count() == 0
                ):
                    fallback_done = True
                    print(f'未捕获到独立应用窗，已自动改用默认浏览器打开: {url}')
                    self.desktop.native_window = False
                    import webbrowser
                    webbrowser.open(url, new=1)
                if self.open_mode == 'app' and self.server.should_auto_exit():
                    break
            return 0
        except KeyboardInterrupt:
            return 0
        finally:
            self.close()

    def close(self) -> None:
        self._stop_event.set()
        try:
            self.bridge.monitor.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.server.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.desktop.close()
        except Exception:  # noqa: BLE001
            pass
        clear_timer_resolution(1)
