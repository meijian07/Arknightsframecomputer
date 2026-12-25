"""AFC PRTS Studio 核心状态桥接层。

统一将 LiveMonitor / WindowMonitor / DemoMonitor、TimelineStore、ROI 校准、
CSV 逐帧采集与练习打点能力封装为线程安全的 JSON 友好接口，供 HTTP/WebSocket 服务调用。
"""

from __future__ import annotations

import base64
import copy
import datetime as dt
import io
import json
import math
import os
import re
import threading
import time

import numpy as np
from PIL import Image

from ..demo import DemoMonitor
from ..geometry import (
    BAR_BAND_BOTTOM,
    BAR_BAND_TOP,
    PAUSE_SHAPE_BAND,
    SPEED_DIGIT_BAND,
    SPEED_DIGIT_COLS,
    Rect,
    apply_deltas,
    layout_for,
    layout_from_bar_box,
    load_calibration,
)
from ..launcher import (
    discover_games,
    effective_watched_exes,
    is_scheduled_task_installed,
    is_watcher_running,
    launch_executable,
    list_running_processes,
    set_auto_start_with_game,
)
from ..live import LiveMonitor
from ..paths import data_path
from ..settings import (
    COST_RATE_PRESETS,
    DEFAULT_FRAMES_PER_COST,
    clamp_frames_per_cost,
    load_launcher_prefs,
    load_studio_prefs,
    save_cost_rate,
    save_launcher_prefs,
    save_studio_prefs,
)
from ..state import LOGICAL_FPS
from ..timeline import (
    _COMMENT_RE,
    _LIST_RE,
    Teleprompter,
    Timeline,
    match_frame,
    parse_file,
    parse_lines,
    strip_markup,
)
from ..timeline_store import TimelineStore, sort_timeline_text
from ..win32 import ScreenGrabber, client_rect, list_windows, set_topmost, to_gray
from ..window import WindowMonitor, build_window_layout, save_window_profile, window_key

_TIME_TOKEN_RE = re.compile(r'(\d{1,3}):(\d{1,2}(?:\.\d+)?)')
_FRAME_TOKEN_RE = re.compile(r'(\d+)(?!\d|[-－]\d)(\s*(?:帧|[fF])?)')


def _monitor_ui_scaler(mon) -> float:
    """安全读取监控器的 ui_scaler，避免 0.0 被 falsy 逻辑误覆盖成 1.0。"""
    val = getattr(mon, 'ui_scaler', None)
    return 1.0 if val is None else float(val)


def _finite(val, default=None):
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _encode_gray_png_b64(arr: np.ndarray | None, *, max_width: int = 0) -> str | None:
    if arr is None:
        return None
    try:
        a = np.asarray(arr)
        if a.ndim == 3:
            a = a[:, :, 0]
        if a.size == 0:
            return None
        clipped = np.clip(a, 0, 255).astype(np.uint8)
        img = Image.fromarray(clipped, mode='L')
        scale = 1.0
        if max_width and img.width > max_width:
            scale = float(max_width) / float(img.width)
            new_h = max(1, int(round(img.height * scale)))
            img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format='PNG', optimize=False)
        return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
    except Exception:  # noqa: BLE001
        return None


def classify_cue_text(text: str) -> tuple[str, str, str]:
    """根据轴说明首词提取 (kind, action, body)，供前端上色与分泳道展示。"""
    clean = (text or '').strip().replace('\n', ' / ')
    if not clean:
        return ('note', '', '')
    parts = clean.split(None, 1)
    first = parts[0]
    rest = parts[1] if len(parts) > 1 else ''
    if any(k in clean[:6] for k in ('撤', '撤退', '撤离')):
        return ('retreat', first, rest)
    if any(k in clean[:6] for k in ('技', '开技', '点技能', '关技')):
        return ('skill', first, rest)
    if any(k in clean[:6] for k in ('部', '下', '放', '补', '朝')):
        return ('deploy', first, rest)
    return ('note', first if rest else '', rest if rest else clean)


def serialize_cues(tl: Timeline | None) -> list[dict]:
    if tl is None:
        return []
    out = []
    for idx, cue in enumerate(tl.cues):
        kind, action, body = classify_cue_text(cue.text)
        out.append({
            'id': idx,
            'frame': int(cue.frame),
            'time_s': round(float(cue.frame) / LOGICAL_FPS, 2),
            'text': cue.text,
            'action': action,
            'body': body,
            'kind': kind,
            'line': int(cue.line),
        })
    return out


def _shift_cue_line(line: str, delta: int, min_frame: int = 0) -> str:
    """只替换一行中真正的帧号/时间 token，保留 markdown 前缀、注释与说明。"""
    body = strip_markup(line)
    hit = match_frame(body)
    if hit is None:
        return line
    old_frame = int(hit[0])
    new_frame = max(int(min_frame), old_frame + int(delta))
    if new_frame == old_frame:
        return line

    # 计算在原行前缀装饰之后的正文起点
    m_prefix = re.match(r'^(\s*(?:>+\s*)?(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+)?[\*_`|\s]*)', line)
    head_len = len(m_prefix.group(1)) if m_prefix else 0
    tail = line[head_len:]

    # 优先匹配 m:ss(.x)
    tm = _TIME_TOKEN_RE.match(tail)
    if tm:
        secs = new_frame / LOGICAL_FPS
        mm = int(secs // 60)
        ss = secs - mm * 60.0
        if abs(ss - round(ss)) < 0.05:
            rep = f'{mm}:{int(round(ss)):02d}'
        else:
            rep = f'{mm}:{ss:04.1f}'
        return line[:head_len] + rep + tail[tm.end():]

    fm = _FRAME_TOKEN_RE.match(tail)
    if fm:
        suffix = fm.group(2) or ''
        return line[:head_len] + f'{new_frame}{suffix}' + tail[fm.end():]
    return line


def shift_timeline_text(
    text: str,
    delta: int,
    *,
    min_start_frame: int = 0,
    max_end_frame: int | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    target_lines: list[int] | set[int] | None = None,
) -> str:
    """对全文符合帧区间/行号范围/行号集合条件的轴点整体平移 delta 帧，完整保留注释与结构。"""
    delta = int(delta)
    min_f = 0 if min_start_frame is None else int(min_start_frame)
    max_f = None if max_end_frame is None else int(max_end_frame)
    l_start = None if line_start is None else int(line_start)
    l_end = None if line_end is None else int(line_end)
    target_set = None if target_lines is None else {int(x) for x in target_lines}
    if max_f is not None and min_f > max_f:
        raise ValueError('起始帧不能大于结束帧')
    if l_start is not None and l_end is not None and l_start > l_end:
        raise ValueError('起始行不能大于结束行')
    if delta == 0:
        return text
    lines = (text or '').splitlines()
    out: list[str] = []
    pending = False
    for lineno, line in enumerate(lines, 1):
        if _COMMENT_RE.match(line):
            out.append(line)
            continue
        body = strip_markup(line)
        if not body:
            out.append(line)
            continue
        heading = line.strip().startswith('#')
        hit = match_frame(body)
        is_cue = bool(
            hit is not None
            and (not pending or hit[2] or heading or _LIST_RE.match(line))
        )
        if is_cue and hit is not None:
            frame, rest, _ = hit
            f_val = int(frame)
            in_frame = f_val >= min_f and (max_f is None or f_val <= max_f)
            in_line = (l_start is None or lineno >= l_start) and (l_end is None or lineno <= l_end)
            in_target = target_set is None or lineno in target_set
            if in_frame and in_line and in_target:
                out.append(_shift_cue_line(line, delta))
            else:
                out.append(line)
            pending = not bool(rest)
        elif heading:
            pending = False
            out.append(line)
        else:
            out.append(line)
    return '\n'.join(out) + ('\n' if text.endswith('\n') else '')


def format_timeline_text(text: str) -> str:
    """规范化轴文本格式：去除行尾多余空白，统一帧号与正文间为单个空格。"""
    lines = (text or '').splitlines()
    out: list[str] = []
    pending = False
    for raw in lines:
        line = raw.rstrip()
        if _COMMENT_RE.match(line):
            out.append(line)
            continue
        body = strip_markup(line)
        if not body:
            out.append('')
            continue
        heading = line.strip().startswith('#')
        hit = match_frame(body)
        is_cue = bool(
            hit is not None
            and (not pending or hit[2] or heading or _LIST_RE.match(line))
        )
        if is_cue and hit is not None:
            frame, rest, explicit = hit
            if not heading and not _LIST_RE.match(line) and '|' not in line:
                suffix = '帧' if ('帧' in line[:16]) else ('f' if re.match(r'^\s*\d+\s*[fF]', line) else '')
                if rest:
                    out.append(f'{frame}{suffix} {rest}')
                else:
                    out.append(f'{frame}{suffix}')
            else:
                out.append(line)
            pending = not bool(rest)
        elif heading:
            pending = False
            out.append(line)
        else:
            out.append(line)
    return '\n'.join(out).rstrip('\n') + ('\n' if out else '')


class StudioBridge:
    """连接后端实时监视器、轴库及校准体系的状态总线。"""

    def __init__(
        self,
        monitor: LiveMonitor,
        *,
        calib_path: str = 'layout_calib.json',
        settings_path: str = 'cost_rate.json',
        timeline_path: str | None = None,
        timeline_text: str | None = None,
        maps_dir: str | None = None,
        watch_exe: str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.monitor: LiveMonitor = monitor
        self.calib_path = calib_path
        self.settings_path = settings_path
        self.maps_dir = maps_dir or data_path('maps')
        self.store = TimelineStore(self.maps_dir)
        self.watch_exe: str | None = (os.path.basename(str(watch_exe)).lower() if watch_exe else None)
        self._games_cache: list[dict] = []
        self._games_cache_ts: float = 0.0

        # 记录初始 PC 参数，供演示/窗口模式切回 PC 端时重建 LiveMonitor
        self._pc_params = {
            'exe': getattr(monitor, 'exe', 'Arknights.exe'),
            'title': getattr(monitor, 'title', None),
            'pid': getattr(monitor, 'pid', None),
            'rate': float(getattr(monitor, 'rate', 120.0)),
            'templates': list(getattr(monitor, 'templates', ())),
            'build_layout': getattr(monitor, 'build_layout', None),
            'ui_scaler': _monitor_ui_scaler(monitor),
            'negative': getattr(monitor, 'negative_mode', 'auto'),
        }

        if isinstance(monitor, DemoMonitor):
            self.source_mode = 'demo'
            self.demo_cfg = {
                'speed': float(monitor.speed),
                'bullet': bool(monitor.bullet),
                'maxed': bool(monitor.maxed),
                'pause_every': float(monitor.pause_every),
            }
        elif isinstance(monitor, WindowMonitor):
            self.source_mode = 'window'
            self.demo_cfg = {'speed': 1.0, 'bullet': False, 'maxed': False, 'pause_every': 0.0}
        else:
            self.source_mode = 'pc'
            self.demo_cfg = {'speed': 1.0, 'bullet': False, 'maxed': False, 'pause_every': 0.0}

        self.started: bool = False
        self.status_note: str = '未开始'
        self.last_action_msg: str = ''
        self.csv_path: str | None = getattr(monitor, '_csv_path', None)
        self.splits: list[dict] = []

        # 校准基准与偏移量
        self.deltas: dict[str, list[int]] = {
            'bar': [0, 0, 0, 0],
            'pause': [0, 0, 0, 0],
            'speed': [0, 0, 0, 0],
        }
        self.calib_scale: float | None = None
        self._load_pc_calib()

        # 初始化打轴器
        self.prompter = Teleprompter()
        self.active_timeline_path: str | None = None
        self.active_timeline_text: str = ''
        self._init_timeline(timeline_path, timeline_text)

    # ---------- 初始化辅助 ----------

    def _load_pc_calib(self) -> None:
        deltas, sc = load_calibration(self.calib_path)
        if deltas:
            for k in ('bar', 'pause', 'speed'):
                if k in deltas and len(deltas[k]) >= 4:
                    self.deltas[k] = [int(v) for v in deltas[k][:4]]
            self.calib_scale = sc

    def _init_timeline(self, timeline_path: str | None, timeline_text: str | None) -> None:
        prefs = load_studio_prefs(self.settings_path)
        if timeline_path and os.path.isfile(timeline_path):
            try:
                tl = parse_file(timeline_path)
                self.active_timeline_path = os.path.abspath(timeline_path)
                self.active_timeline_text = self._read_raw(self.active_timeline_path)
                self.prompter.set_timeline(tl)
                return
            except OSError:
                pass
        if timeline_text:
            tl = parse_lines(timeline_text.splitlines(), source='(演示轴)')
            self.active_timeline_path = None
            self.active_timeline_text = timeline_text
            self.prompter.set_timeline(tl)
            return
        saved_p = prefs.get('active_timeline') or ''
        if saved_p and os.path.isfile(saved_p):
            try:
                tl = parse_file(saved_p)
                self.active_timeline_path = os.path.abspath(saved_p)
                self.active_timeline_text = self._read_raw(self.active_timeline_path)
                self.prompter.set_timeline(tl)
                return
            except OSError:
                pass
        entries = self.store.list_entries()
        if entries:
            try:
                first_p = entries[0].path
                raw = self.store.read_file(first_p)
                tl = parse_lines(raw.splitlines(), source=first_p)
                self.active_timeline_path = first_p
                self.active_timeline_text = raw
                self.prompter.set_timeline(tl)
                return
            except OSError:
                pass
        self.prompter.set_timeline(Timeline())

    @staticmethod
    def _read_raw(path: str) -> str:
        with open(path, encoding='utf-8-sig') as fh:
            return fh.read()

    # ---------- 控制与多源切换 ----------

    def toggle_start_pause(self) -> dict:
        with self._lock:
            mon = self.monitor
            if not self.started:
                mon.start(reset_clock=True)
                self.started = True
                self.status_note = '正在计数'
            elif mon.manual_pause:
                mon.set_manual_pause(False)
                mon.begin_counting()
                if not mon.alive:
                    mon.start(reset_clock=False)
                self.status_note = '正在计数'
            else:
                mon.set_manual_pause(True)
                self.status_note = '暂停计数'
            return self.get_state_snapshot()

    def reset(self) -> dict:
        with self._lock:
            mon = self.monitor
            mon.stop()
            mon.set_manual_pause(False)
            mon.reset()
            self.started = False
            self.prompter.reset()
            self.status_note = '未开始'
            return self.get_state_snapshot()

    def recalibrate(self) -> dict:
        with self._lock:
            msg = self.monitor.recalibrate()
            self.last_action_msg = str(msg)
            return {'message': msg, 'state': self.get_state_snapshot()}

    def set_cost_rate(self, spec) -> dict:
        with self._lock:
            if isinstance(spec, str) and spec.strip().lower() in ('auto', 'off', 'none'):
                rate_val = 'auto'
                effective = self.monitor.set_cost_rate('auto')
            else:
                val = clamp_frames_per_cost(spec)
                rate_val = val
                effective = self.monitor.set_cost_rate(val)
                if self.settings_path:
                    try:
                        save_cost_rate(self.settings_path, val)
                    except OSError:
                        pass
            if not self.started:
                self.monitor.reset()
                self.prompter.reset()
            self.status_note = f'已切换回费 {int(round(effective))} 帧/费' if rate_val != 'auto' else '已切换自动识别速率'
            return self.get_state_snapshot()

    def switch_source(
        self,
        mode: str,
        *,
        hwnd: int | None = None,
        demo_cfg: dict | None = None,
        raise_target: bool = True,
    ) -> dict:
        mode = str(mode or 'pc').strip().lower()
        if mode not in ('pc', 'window', 'demo'):
            raise ValueError(f'不支持的输入源：{mode}')

        with self._lock:
            old = self.monitor
            old.stop()
            cost_rate = getattr(old, 'cost_rate', DEFAULT_FRAMES_PER_COST)
            csv_path = self.csv_path
            new_mon: LiveMonitor

            if mode == 'demo':
                cfg = dict(self.demo_cfg)
                if isinstance(demo_cfg, dict):
                    if 'speed' in demo_cfg:
                        cfg['speed'] = max(0.25, min(8.0, float(demo_cfg['speed'])))
                    if 'bullet' in demo_cfg:
                        cfg['bullet'] = bool(demo_cfg['bullet'])
                    if 'maxed' in demo_cfg:
                        cfg['maxed'] = bool(demo_cfg['maxed'])
                    if 'pause_every' in demo_cfg:
                        cfg['pause_every'] = max(0.0, min(60.0, float(demo_cfg['pause_every'])))
                self.demo_cfg = cfg
                new_mon = DemoMonitor(
                    speed=cfg['speed'],
                    bullet=cfg['bullet'],
                    maxed=cfg['maxed'],
                    pause_every=cfg['pause_every'],
                    rate=self._pc_params['rate'],
                    cost_rate=cost_rate,
                    ui_scaler=self._pc_params['ui_scaler'],
                )
            elif mode == 'window':
                if not hwnd:
                    raise ValueError('窗口模式必须指定窗口 hwnd')
                target = None
                for w in list_windows():
                    if int(w.hwnd) == int(hwnd):
                        target = w
                        break
                if target is None:
                    raise ValueError('未找到指定的目标窗口')
                if raise_target:
                    try:
                        set_topmost(target.hwnd, True)
                    except Exception:  # noqa: BLE001
                        pass
                lay = build_window_layout(
                    target.exe, target.client[2], target.client[3],
                    ui_scaler=self._pc_params['ui_scaler'],
                )
                new_mon = WindowMonitor(
                    target,
                    layout=lay,
                    rate=self._pc_params['rate'],
                    templates=self._pc_params['templates'],
                    csv_path=csv_path,
                    cost_rate=cost_rate,
                    ui_scaler=self._pc_params['ui_scaler'],
                    negative=self._pc_params['negative'],
                )
            else:
                build_fn = self._pc_params['build_layout']
                from ..win32 import find_window
                win = find_window(
                    exe=self._pc_params['exe'],
                    title=self._pc_params['title'],
                    pid=self._pc_params['pid'],
                )
                lay = build_fn(*win.client_size) if (win and build_fn) else None
                new_mon = LiveMonitor(
                    lay,
                    exe=self._pc_params['exe'],
                    title=self._pc_params['title'],
                    pid=self._pc_params['pid'],
                    rate=self._pc_params['rate'],
                    templates=self._pc_params['templates'],
                    csv_path=csv_path,
                    build_layout=build_fn,
                    cost_rate=cost_rate,
                    ui_scaler=self._pc_params['ui_scaler'],
                    negative=self._pc_params['negative'],
                )
                new_mon.window = win

            if csv_path and mode != 'window':
                new_mon.set_csv_path(csv_path)
            self.monitor = new_mon
            self.source_mode = mode
            self.started = False
            self.prompter.reset()
            self.status_note = '未开始'
            return self.get_state_snapshot()

    # ---------- 游戏路径自动检索、自动绑定与启动联动 ----------

    def _scan_games(self, *, rescan: bool = False) -> list[dict]:
        now = time.monotonic()
        if not rescan and self._games_cache and (now - self._games_cache_ts) < 5.0:
            # 用最新运行进程刷新在线状态，避免每次打开设置页重扫注册表
            procs = list_running_processes()
            by_exe: dict[str, int] = {}
            by_path: dict[str, int] = {}
            for p in procs:
                el = str(p.get('exe_lower') or '').lower()
                pid = int(p.get('pid') or 0)
                if el and el not in by_exe:
                    by_exe[el] = pid
                pp = str(p.get('path') or '').strip()
                if pp:
                    by_path[os.path.normcase(os.path.normpath(pp)).lower()] = pid
            refreshed = []
            for item in self._games_cache:
                copy_item = dict(item)
                pk = os.path.normcase(os.path.normpath(copy_item['exe_path'])).lower()
                pid = by_path.get(pk) or by_exe.get(copy_item['exe_lower'])
                copy_item['running'] = pid is not None
                copy_item['pid'] = pid
                refreshed.append(copy_item)
            self._games_cache = refreshed
            return [dict(x) for x in refreshed]

        lprefs = load_launcher_prefs(self.settings_path)
        items = discover_games(custom_games=lprefs.get('custom_games') or [])
        self._games_cache = items
        self._games_cache_ts = now
        return [dict(x) for x in items]

    def get_effective_watched_exes(self) -> set[str]:
        lprefs = load_launcher_prefs(self.settings_path)
        out = effective_watched_exes(lprefs, self._games_cache)
        if self.watch_exe:
            out.add(self.watch_exe)
        return out

    def poll_auto_bind(self, watched_exes: set[str] | None = None) -> bool:
        """在未开始计数且尚未绑定窗口时自动探测并绑定游戏/模拟器窗口（绝不自动开始计数）。"""
        with self._lock:
            if self.started or self.source_mode != 'pc':
                return False
            if isinstance(self.monitor, DemoMonitor) or self.monitor.window is not None:
                return False

            from ..win32 import find_window

            # 1) 优先绑定官方 PC 端
            pc_exe = self._pc_params.get('exe') or 'Arknights.exe'
            win = find_window(
                exe=pc_exe,
                title=self._pc_params.get('title'),
                pid=self._pc_params.get('pid'),
            )
            if win is not None and not win.minimized and win.client[2] >= 200 and win.client[3] >= 200:
                build_fn = self._pc_params.get('build_layout')
                if build_fn:
                    lay = build_fn(*win.client_size)
                    self.monitor.set_layout(lay, keep_elapsed=False)
                self.monitor.window = win
                self.status_note = f'已自动绑定 {win.exe}'
                return True

            # 2) 回退绑定watch_exe或已勾选监听的模拟器窗口（不强制置顶目标窗口，以免盖住面板）
            targets = set(watched_exes) if watched_exes is not None else self.get_effective_watched_exes()
            if self.watch_exe:
                targets.add(self.watch_exe)
            if not targets:
                return False
            candidates = []
            for w in list_windows():
                if w.minimized:
                    continue
                cw, ch = int(w.client[2]), int(w.client[3])
                if cw < 200 or ch < 200:
                    continue
                if os.path.basename(str(w.exe or '')).lower() in targets:
                    candidates.append((cw * ch, w))
            if not candidates:
                return False
            candidates.sort(key=lambda t: -t[0])
            target_win = candidates[0][1]
            self.switch_source('window', hwnd=target_win.hwnd, raise_target=False)
            self.status_note = f'已自动绑定 {target_win.exe}'
            return True

    def get_launcher_status(self, *, rescan: bool = False) -> dict:
        with self._lock:
            lprefs = load_launcher_prefs(self.settings_path)
            games = self._scan_games(rescan=rescan)
            eff_watched = effective_watched_exes(lprefs, games)
            default_path = str(lprefs.get('default_game_path') or '').strip()
            if not default_path and games:
                default_path = games[0]['exe_path']
            default_norm = os.path.normcase(os.path.normpath(default_path)).lower() if default_path else ''
            configured_watch = set(lprefs.get('watched_exes') or [])
            for g in games:
                gnorm = os.path.normcase(os.path.normpath(g['exe_path'])).lower()
                g['is_default'] = bool(default_norm and gnorm == default_norm)
                g['watched'] = (g['exe_lower'] in configured_watch) if configured_watch else True
            installed = is_scheduled_task_installed()
            return {
                'prefs': lprefs,
                'games': games,
                'effective_watched': sorted(eff_watched),
                'autostart_installed': installed,
                'task_installed': installed,
                'watcher_running': is_watcher_running(),
            }

    def update_launcher_settings(self, updates: dict) -> dict:
        with self._lock:
            result_extra: dict = {'ok': True}
            clean_updates = dict(updates or {})
            if 'auto_start_with_game' in clean_updates:
                want = bool(clean_updates.pop('auto_start_with_game'))
                res = set_auto_start_with_game(want, self.settings_path)
                result_extra['ok'] = bool(res.get('ok'))
                if res.get('message'):
                    result_extra['message'] = res['message']
                if res.get('error'):
                    result_extra['error'] = res['error']
            if clean_updates:
                if clean_updates.get('launch_game_on_start'):
                    cur_lp = load_launcher_prefs(self.settings_path)
                    cur_def = str(clean_updates.get('default_game_path', cur_lp.get('default_game_path')) or '').strip()
                    if not cur_def:
                        games = self._scan_games(rescan=False)
                        valid = next((g for g in games if g.get('exists')), None)
                        if valid:
                            clean_updates['default_game_path'] = valid['exe_path']
                save_launcher_prefs(self.settings_path, **clean_updates)
                if 'message' not in result_extra and result_extra['ok']:
                    result_extra['message'] = '启动设置已保存'
            status = self.get_launcher_status(rescan=False)
            return {**result_extra, **status}

    def add_custom_game(self, exe_path: str, name: str = '') -> dict:
        clean_path = str(exe_path or '').strip()
        if not clean_path or not os.path.isfile(clean_path):
            raise ValueError('所选程序文件不存在')
        if not clean_path.lower().endswith('.exe'):
            raise ValueError('请选择 .exe 可执行文件')
        with self._lock:
            lprefs = load_launcher_prefs(self.settings_path)
            custom_games = list(lprefs.get('custom_games') or [])
            norm = os.path.normpath(clean_path)
            key = os.path.normcase(norm).lower()
            clean_name = str(name or '').strip() or os.path.splitext(os.path.basename(norm))[0]
            updated = False
            for item in custom_games:
                if os.path.normcase(os.path.normpath(item['exe_path'])).lower() == key:
                    item['name'] = clean_name
                    updated = True
                    break
            if not updated:
                custom_games.append({'name': clean_name, 'kind': 'custom', 'exe_path': norm})
            save_dict: dict = {'custom_games': custom_games}
            if not lprefs.get('default_game_path'):
                save_dict['default_game_path'] = norm
            save_launcher_prefs(self.settings_path, **save_dict)
            self._games_cache_ts = 0.0
            status = self.get_launcher_status(rescan=True)
            return {'ok': True, 'message': f'已添加：{clean_name}', **status}

    def remove_custom_game(self, exe_path: str) -> dict:
        clean_path = str(exe_path or '').strip()
        if not clean_path:
            raise ValueError('未指定要移除的程序路径')
        key = os.path.normcase(os.path.normpath(clean_path)).lower()
        with self._lock:
            lprefs = load_launcher_prefs(self.settings_path)
            custom_games = [
                item for item in (lprefs.get('custom_games') or [])
                if os.path.normcase(os.path.normpath(item['exe_path'])).lower() != key
            ]
            save_dict: dict = {'custom_games': custom_games}
            dp = str(lprefs.get('default_game_path') or '')
            if dp and os.path.normcase(os.path.normpath(dp)).lower() == key:
                save_dict['default_game_path'] = ''
            save_launcher_prefs(self.settings_path, **save_dict)
            self._games_cache_ts = 0.0
            status = self.get_launcher_status(rescan=True)
            return {'ok': True, 'message': '已移除自定义程序', **status}

    def launch_game(self, exe_path: str | None = None) -> tuple[bool, str]:
        with self._lock:
            target = str(exe_path or '').strip()
            if not target:
                lprefs = load_launcher_prefs(self.settings_path)
                target = str(lprefs.get('default_game_path') or '').strip()
            if not target:
                games = self._scan_games(rescan=False)
                if games:
                    target = games[0]['exe_path']
            if not target:
                return False, '尚未识别到可启动的游戏或模拟器，请先手动添加 .exe'
            return launch_executable(target)

    # ---------- 遥测快照 & ROI 预览 ----------

    def get_state_snapshot(self) -> dict:
        with self._lock:
            mon = self.monitor
            upd = mon.latest
            st = mon.stats
            res = upd.result
            lay = mon.layout

            raw_cr = getattr(mon, 'cost_rate', DEFAULT_FRAMES_PER_COST)
            is_auto_cfg = isinstance(raw_cr, str) and raw_cr.strip().lower() in ('auto', 'off', 'none')
            is_auto = bool(is_auto_cfg or mon.rate_est is not None)
            if mon.counter is not None:
                fpc = float(mon.counter.frames_per_cost)
            elif not is_auto_cfg:
                fpc = float(clamp_frames_per_cost(raw_cr))
            else:
                fpc = float(DEFAULT_FRAMES_PER_COST)
            elapsed = int(res.elapsed) if res is not None else 0
            elapsed_f = _finite(res.elapsed_f, float(elapsed)) if res is not None else 0.0
            game_time_s = round(elapsed_f / LOGICAL_FPS, 2)

            if self.source_mode == 'demo' and isinstance(mon, DemoMonitor):
                src_label = f'演示沙盒 · {mon.describe()}'
            elif self.source_mode == 'window' and mon.window is not None:
                src_label = f'窗口 · {mon.window.exe} ({mon.window.title[:24]})'
            else:
                if mon.window is not None:
                    src_label = f'PC端 · {mon.window.exe}'
                else:
                    src_label = f'PC端 · 等待 {mon.exe}'

            win_size = None
            if mon.window is not None:
                win_size = [int(mon.window.client[2]), int(mon.window.client[3])]
            elif lay is not None:
                win_size = [int(lay.width), int(lay.height)]

            tl = self.prompter.timeline
            tl_name = tl.name if tl and tl.source else (
                os.path.basename(self.active_timeline_path) if self.active_timeline_path else '(未选择轴)'
            )

            return {
                'elapsed': elapsed,
                'elapsed_f': round(float(elapsed_f), 3),
                'game_time_s': game_time_s,
                'bar_state': str(res.bar_state) if res is not None else 'NONE',
                'fill': int(res.fill) if res is not None else 0,
                'bar_w': int(lay.bar.w) if lay is not None else 0,
                'bar_width_f': round(float(lay.bar_width_f), 2) if lay is not None else 0.0,
                'phase': round(_finite(res.phase, 0.0), 4) if res is not None else 0.0,
                'running': bool(res.running) if res is not None else False,
                'm': _finite(res.m, None) if res is not None else None,
                'bullet': bool(res.bullet) if res is not None else False,
                'negative': bool(res.negative) if res is not None else False,
                'mode': str(res.mode) if res is not None else 'idle',
                'warn': str(res.warn) if res is not None else '',
                'delta': int(res.delta) if res is not None else 0,
                'err': round(_finite(res.err, 0.0), 3) if res is not None else 0.0,
                'bar_fill_count': int(res.bar_fill_count) if res is not None else 0,
                'bar_fill_frames': int(res.bar_fill_frames) if res is not None else 0,
                'started': bool(self.started),
                'manual_pause': bool(mon.manual_pause),
                'alive': bool(mon.alive),
                'cost_rate': 'auto' if is_auto else int(round(fpc)),
                'frames_per_cost': round(fpc, 2),
                'rate_locked': bool(mon.rate_locked),
                'rate_auto': is_auto,
                'hz': round(_finite(st.hz, 0.0), 1),
                'grab_ms': round(_finite(st.grab_ms, 0.0), 2),
                'gap_ms': round(_finite(st.gap_ms, 0.0), 2),
                'gap_max_ms': round(_finite(st.gap_max_ms, 0.0), 2),
                'samples': int(st.samples),
                'ticks': int(st.ticks),
                'unreadable_s': round(_finite(st.unreadable_s, 0.0), 2),
                'resyncs': int(st.resyncs),
                'errors': int(st.errors),
                'last_error': str(st.last_error or ''),
                'note': str(upd.note or self.status_note),
                'readable': bool(upd.readable),
                'source_mode': self.source_mode,
                'source_label': src_label,
                'window_size': win_size,
                'demo_cfg': dict(self.demo_cfg),
                'csv_recording': bool(self.csv_path),
                'csv_path': self.csv_path or '',
                'csv_rows': int(st.rows),
                'active_timeline_name': tl_name,
                'active_timeline_path': self.active_timeline_path or '',
                'cue_count': len(tl.cues) if tl is not None else 0,
                'warning_count': len(tl.warnings) if tl is not None else 0,
                'split_count': len(self.splits),
            }

    def get_roi_images_b64(self) -> dict:
        with self._lock:
            upd = self.monitor.latest
            lay = self.monitor.layout
            return {
                'bar_b64': _encode_gray_png_b64(upd.bar_img),
                'pause_b64': _encode_gray_png_b64(upd.pause_img),
                'speed_b64': _encode_gray_png_b64(upd.speed_img),
                'bands': {
                    'bar_top_ratio': (BAR_BAND_TOP / float(lay.bar.h)) if (lay and lay.bar.h) else 0.3,
                    'bar_bot_ratio': (BAR_BAND_BOTTOM / float(lay.bar.h)) if (lay and lay.bar.h) else 0.75,
                    'pause_band': list(PAUSE_SHAPE_BAND),
                    'speed_band': list(SPEED_DIGIT_BAND),
                    'speed_cols': list(SPEED_DIGIT_COLS),
                },
                'layout': lay.to_dict() if lay is not None else None,
            }

    # ---------- 窗口扫描与校准 ----------

    def list_windows_info(self) -> list[dict]:
        out = []
        for w in list_windows():
            if w.minimized:
                continue
            if 'AFC ·' in (w.title or ''):
                continue
            out.append({
                'hwnd': int(w.hwnd),
                'pid': int(w.pid),
                'exe': str(w.exe),
                'title': str(w.title),
                'w': int(w.client[2]),
                'h': int(w.client[3]),
            })
        return out

    def capture_target_snapshot(self) -> dict:
        """抓取目标窗口客户区整幅灰度图（Demo 模式返回合成整图）供框选框与 8× 放大镜校准。"""
        with self._lock:
            mon = self.monitor
            lay = mon.layout

            if isinstance(mon, DemoMonitor):
                w = lay.width if lay else 1920
                h = lay.height if lay else 1080
                canvas = np.full((h, w), 28, dtype=np.uint8)
                # 画示意棋盘格背景与合成 HUD 元素
                canvas[::60, :] = 38
                canvas[:, ::60] = 38
                if lay is not None:
                    res = mon.latest.result
                    fill = int(res.fill) if res is not None else int(lay.bar.w * 0.45)
                    b = lay.bar
                    canvas[b.y:b.y + b.h, b.x:b.x + b.w] = 58
                    if fill > 0:
                        canvas[b.y + 5:min(h, b.y + 13), b.x:min(w, b.x + min(fill, b.w))] = 248
                    p = lay.pause
                    canvas[p.y:p.y + p.h, p.x:p.x + p.w] = 75
                    canvas[p.y + int(p.h * 0.22):p.y + int(p.h * 0.78),
                           p.x + int(p.w * 0.34):p.x + int(p.w * 0.46)] = 245
                    canvas[p.y + int(p.h * 0.22):p.y + int(p.h * 0.78),
                           p.x + int(p.w * 0.54):p.x + int(p.w * 0.66)] = 245
                    s = lay.speed
                    canvas[s.y:s.y + s.h, s.x:s.x + s.w] = 75
                    canvas[s.y + int(s.h * 0.3):s.y + int(s.h * 0.7),
                           s.x + int(s.w * 0.3):s.x + int(s.w * 0.7)] = 225
                img = Image.fromarray(canvas, mode='L')
                buf = io.BytesIO()
                img.save(buf, format='PNG')
                return {
                    'ok': True,
                    'is_demo': True,
                    'width': w,
                    'height': h,
                    'image_b64': 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii'),
                    'layout': lay.to_dict() if lay else None,
                    'deltas': copy.deepcopy(self.deltas),
                }

            win = mon.window
            if win is None:
                return {'ok': False, 'error': '当前未绑定到游戏或目标窗口，请先切换窗口或打开游戏。'}
            cx, cy, cw, ch = client_rect(win.hwnd)
            if cw < 320 or ch < 240:
                return {'ok': False, 'error': f'目标窗口客户区过小或已最小化（{cw}×{ch}）'}
            with ScreenGrabber() as grabber:
                bgra = grabber.grab_bgra(cx, cy, cw, ch)
            gray = to_gray(bgra)
            img = Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8), mode='L')
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            if lay is None or (lay.width, lay.height) != (cw, ch):
                lay = mon.build_layout(cw, ch)
            return {
                'ok': True,
                'is_demo': False,
                'width': int(cw),
                'height': int(ch),
                'image_b64': 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii'),
                'layout': lay.to_dict(),
                'deltas': copy.deepcopy(self.deltas),
            }

    def apply_bar_box(self, x: int, y: int, w: int, h: int) -> dict:
        with self._lock:
            mon = self.monitor
            cur = mon.layout
            if cur is None:
                raise ValueError('当前没有活跃的布局，无法应用框选')
            fw, fh = int(cur.width), int(cur.height)
            box = Rect(
                max(0, min(int(x), fw - 20)),
                max(0, min(int(y), fh - 4)),
                max(20, min(int(w), fw - max(0, int(x)))),
                max(4, min(int(h), fh - max(0, int(y)))),
            )
            scaler = _monitor_ui_scaler(mon)
            client_sz, offset_pt, new_lay = layout_from_bar_box((fw, fh), box, ui_scaler=scaler)
            mon.set_layout(new_lay, keep_elapsed=True)
            if isinstance(mon, WindowMonitor) and mon.window is not None:
                key = window_key(mon.exe, (fw, fh))
                save_window_profile(
                    key, client_sz, offset_pt, scaler,
                    source='PRTS Studio 框选', note='Web 前端交互式框选应用',
                    layout=new_lay, path=mon.profiles_path,
                )
            else:
                base = layout_for(fw, fh, scaler)
                self.deltas = {
                    'bar': [new_lay.bar.x - base.bar.x, new_lay.bar.y - base.bar.y,
                            new_lay.bar.w - base.bar.w, new_lay.bar.h - base.bar.h],
                    'pause': [new_lay.pause.x - base.pause.x, new_lay.pause.y - base.pause.y,
                              new_lay.pause.w - base.pause.w, new_lay.pause.h - base.pause.h],
                    'speed': [new_lay.speed.x - base.speed.x, new_lay.speed.y - base.speed.y,
                              new_lay.speed.w - base.speed.w, new_lay.speed.h - base.speed.h],
                }
                self.calib_scale = base.scale
                self._write_pc_calib(base, new_lay)
            return {'layout': new_lay.to_dict(), 'deltas': copy.deepcopy(self.deltas)}

    def apply_roi_box(self, target: str, x: int, y: int, w: int, h: int) -> dict:
        """按目标通道应用交互框选：`bar` 反推三路布局，`pause`/`speed` 仅更新对应框。"""
        clean_target = str(target or 'bar').strip().lower()
        if clean_target not in ('bar', 'pause', 'speed'):
            raise ValueError(f'未知 ROI 目标：{clean_target}')
        if clean_target == 'bar':
            return self.apply_bar_box(x, y, w, h)
        with self._lock:
            mon = self.monitor
            cur = mon.layout
            if cur is None:
                raise ValueError('当前没有活跃的布局，无法应用框选')
            fw, fh = int(cur.width), int(cur.height)
            rx = max(0, min(int(x), fw - 4))
            ry = max(0, min(int(y), fh - 4))
            rw = max(4, min(int(w), fw - rx))
            rh = max(4, min(int(h), fh - ry))
            nr = Rect(rx, ry, rw, rh)
            from dataclasses import replace
            new_lay = replace(cur, **{clean_target: nr})
            new_lay.validate()
            mon.set_layout(new_lay, keep_elapsed=True)
            scaler = _monitor_ui_scaler(mon)
            if isinstance(mon, WindowMonitor) and mon.window is not None:
                key = window_key(mon.exe, (fw, fh))
                save_window_profile(
                    key, (fw, fh), (0, 0), scaler,
                    source='PRTS Studio 框选', note=f'Web 框选更新 {clean_target}',
                    layout=new_lay, path=mon.profiles_path,
                )
            else:
                base = layout_for(fw, fh, scaler)
                self.deltas[clean_target] = [
                    nr.x - getattr(base, clean_target).x,
                    nr.y - getattr(base, clean_target).y,
                    nr.w - getattr(base, clean_target).w,
                    nr.h - getattr(base, clean_target).h,
                ]
                self.calib_scale = base.scale
                self._write_pc_calib(base, new_lay)
            return {'layout': new_lay.to_dict(), 'deltas': copy.deepcopy(self.deltas)}

    def nudge_roi(self, target: str, dx: int = 0, dy: int = 0, dw: int = 0, dh: int = 0) -> dict:
        if target not in ('bar', 'pause', 'speed'):
            raise ValueError(f'未知 ROI 目标：{target}')
        with self._lock:
            mon = self.monitor
            cur = mon.layout
            if cur is None:
                raise ValueError('当前没有活跃布局')
            if isinstance(mon, WindowMonitor):
                old_r = getattr(cur, target)
                nr = Rect(
                    max(0, min(old_r.x + int(dx), cur.width - 5)),
                    max(0, min(old_r.y + int(dy), cur.height - 5)),
                    max(4, min(old_r.w + int(dw), cur.width - max(0, old_r.x + int(dx)))),
                    max(4, min(old_r.h + int(dh), cur.height - max(0, old_r.y + int(dy)))),
                )
                from dataclasses import replace
                new_lay = replace(cur, **{target: nr})
                if target == 'bar':
                    new_lay = replace(
                        new_lay,
                        sign=Rect(
                            max(0, min(cur.sign.x + int(dx), cur.width - cur.sign.w - 1)),
                            max(0, min(cur.sign.y + int(dy), cur.height - cur.sign.h - 1)),
                            cur.sign.w, cur.sign.h,
                        ),
                    )
                new_lay.validate()
                mon.set_layout(new_lay, keep_elapsed=True)
            else:
                d = self.deltas[target]
                d[0] += int(dx)
                d[1] += int(dy)
                d[2] += int(dw)
                d[3] += int(dh)
                scaler = _monitor_ui_scaler(mon)
                base = layout_for(cur.width, cur.height, scaler)
                self.calib_scale = base.scale
                new_lay = apply_deltas(base, self.deltas, self.calib_scale)
                mon.set_layout(new_lay, keep_elapsed=True)
            return {'layout': mon.layout.to_dict(), 'deltas': copy.deepcopy(self.deltas)}

    def save_calibration(self) -> dict:
        with self._lock:
            mon = self.monitor
            cur = mon.layout
            if cur is None:
                return {'ok': False, 'message': '没有可保存的布局'}
            cur.validate()
            if isinstance(mon, WindowMonitor):
                save_window_profile(
                    window_key(mon.exe, (cur.width, cur.height)),
                    (cur.width, cur.height), (0, 0),
                    _monitor_ui_scaler(mon),
                    source='PRTS Studio 微调', note='Web 校准保存',
                    layout=cur, path=mon.profiles_path,
                )
                return {'ok': True, 'message': '窗口校准已保存'}
            scaler = _monitor_ui_scaler(mon)
            base = layout_for(cur.width, cur.height, scaler)
            self._write_pc_calib(base, cur)
            return {'ok': True, 'message': f'PC 端校准已写入 {os.path.basename(self.calib_path)}'}

    def reset_calibration(self) -> dict:
        with self._lock:
            self.deltas = {'bar': [0, 0, 0, 0], 'pause': [0, 0, 0, 0], 'speed': [0, 0, 0, 0]}
            self.calib_scale = None
            mon = self.monitor
            cur = mon.layout
            if cur is not None:
                scaler = _monitor_ui_scaler(mon)
                base = layout_for(cur.width, cur.height, scaler)
                mon.set_layout(base, keep_elapsed=True)
            return {
                'layout': mon.layout.to_dict() if mon.layout else None,
                'deltas': copy.deepcopy(self.deltas),
                'message': '已恢复默认几何布局',
            }

    def _write_pc_calib(self, base, final) -> None:
        if not self.calib_path:
            return
        d = os.path.dirname(os.path.abspath(self.calib_path))
        if d:
            os.makedirs(d, exist_ok=True)
        data = {
            'client': [base.width, base.height],
            'scale': base.scale,
            'deltas': self.deltas,
            'abs': final.to_dict(),
        }
        with open(self.calib_path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)

    # ---------- 轴库与编辑器操作 ----------

    def list_timelines(self, query: str = '') -> list[dict]:
        with self._lock:
            entries = self.store.list_entries(query)
            return [
                {
                    'name': e.name,
                    'stem': os.path.splitext(e.name)[0],
                    'path': e.path,
                    'cue_count': e.cue_count,
                    'warning_count': e.warning_count,
                    'mtime': e.mtime,
                    'active': bool(
                        self.active_timeline_path
                        and os.path.normcase(self.active_timeline_path) == os.path.normcase(e.path)
                    ),
                }
                for e in entries
            ]

    def read_timeline(self, path: str) -> dict:
        with self._lock:
            text = self.store.read_file(path)
            tl = parse_lines(text.splitlines(), source=path)
            return {
                'path': os.path.abspath(path),
                'name': os.path.basename(path),
                'text': text,
                'cues': serialize_cues(tl),
                'warnings': list(tl.warnings),
            }

    def create_timeline(self, name: str = '新战术轴', text: str | None = None) -> dict:
        with self._lock:
            created = self.store.create_file(name, text)
            return self.read_timeline(created)

    def duplicate_timeline(self, path: str) -> dict:
        with self._lock:
            content = self.store.read_file(path)
            stem = os.path.splitext(os.path.basename(path))[0]
            created = self.store.create_file(f'{stem}_副本', content)
            return self.read_timeline(created)

    def save_timeline(self, path: str, text: str) -> dict:
        with self._lock:
            saved = self.store.save_file(path, text)
            if (
                self.active_timeline_path
                and os.path.normcase(self.active_timeline_path) == os.path.normcase(saved)
            ):
                self.active_timeline_text = text
                tl = parse_lines(text.splitlines(), source=saved)
                self.prompter.set_timeline(tl)
            return self.read_timeline(saved)

    def rename_timeline(self, path: str, new_name: str) -> dict:
        with self._lock:
            old_abs = os.path.abspath(path)
            renamed = self.store.rename_file(old_abs, new_name)
            if (
                self.active_timeline_path
                and os.path.normcase(self.active_timeline_path) == os.path.normcase(old_abs)
            ):
                self.active_timeline_path = renamed
                if self.settings_path:
                    save_studio_prefs(self.settings_path, active_timeline=renamed)
                tl = parse_lines(self.active_timeline_text.splitlines(), source=renamed)
                self.prompter.set_timeline(tl)
            return self.read_timeline(renamed)

    def delete_timelines(self, paths: list[str]) -> dict:
        with self._lock:
            deleted, errors = self.store.delete_files(paths)
            active_deleted = any(
                self.active_timeline_path and os.path.normcase(self.active_timeline_path) == os.path.normcase(p)
                for p in deleted
            )
            if active_deleted:
                self.active_timeline_path = None
                if self.settings_path:
                    save_studio_prefs(self.settings_path, active_timeline='')
            return {
                'deleted': deleted,
                'errors': [{'path': p, 'error': err} for p, err in errors],
                'active_deleted': active_deleted,
            }

    def import_timeline_text(self, filename: str, text: str) -> dict:
        with self._lock:
            created = self.store.create_file(filename or 'imported.md', text)
            return self.read_timeline(created)

    def apply_timeline(self, text: str, path: str | None = None, *, save_if_path: bool = True) -> dict:
        with self._lock:
            src_label = path or '(临时编辑轴)'
            if path and save_if_path:
                saved = self.store.save_file(path, text)
                self.active_timeline_path = saved
                src_label = saved
                if self.settings_path:
                    save_studio_prefs(self.settings_path, active_timeline=saved)
            elif path is None:
                self.active_timeline_path = None

            self.active_timeline_text = text
            tl = parse_lines((text or '').splitlines(), source=src_label)
            self.prompter.set_timeline(tl)
            cur_f = self.monitor.counter.elapsed if self.monitor.counter is not None else 0
            if cur_f > 0:
                self.prompter.update(int(cur_f))
            return {
                'path': self.active_timeline_path or '',
                'name': tl.name if tl.source else '(临时轴)',
                'text': text,
                'cues': serialize_cues(tl),
                'warnings': list(tl.warnings),
            }

    def transform_timeline(self, text: str, op: str, **params) -> dict:
        op = str(op or '').strip().lower()
        if op == 'sort':
            new_text = sort_timeline_text(text)
        elif op == 'shift':
            def _opt_int(val, default=None):
                if val is None or val == '':
                    return default
                return int(val)

            delta = _opt_int(params.get('delta'), 0)
            min_f = _opt_int(params.get('min_start_frame'), 0)
            max_f = _opt_int(params.get('max_end_frame'), None)
            line_start = _opt_int(params.get('line_start'), None)
            line_end = _opt_int(params.get('line_end'), None)
            raw_lines = params.get('lines')
            target_lines = (
                [int(x) for x in raw_lines]
                if isinstance(raw_lines, (list, tuple, set))
                else None
            )
            new_text = shift_timeline_text(
                text,
                delta,
                min_start_frame=min_f,
                max_end_frame=max_f,
                line_start=line_start,
                line_end=line_end,
                target_lines=target_lines,
            )
        elif op == 'format':
            new_text = format_timeline_text(text)
        else:
            raise ValueError(f'未知轴变换操作：{op}')
        tl = parse_lines(new_text.splitlines(), source=self.active_timeline_path or '(草稿)')
        return {
            'text': new_text,
            'cues': serialize_cues(tl),
            'warnings': list(tl.warnings),
        }

    def get_timeline_payload(self) -> dict:
        with self._lock:
            tl = self.prompter.timeline
            return {
                'path': self.active_timeline_path or '',
                'name': tl.name if tl and tl.source else '(未命名)',
                'text': self.active_timeline_text,
                'cues': serialize_cues(tl),
                'warnings': list(tl.warnings) if tl else [],
            }

    # ---------- 练习打点与 CSV 录帧 ----------

    def mark_split(self, label: str = '') -> dict:
        with self._lock:
            snap = self.get_state_snapshot()
            frame_i = int(snap['elapsed'])
            frame_f = float(snap['elapsed_f'])
            tl = self.prompter.timeline
            nearest_cue = None
            delta_f = None
            if tl and tl.cues:
                best = min(tl.cues, key=lambda c: abs(c.frame - frame_f))
                nearest_cue = {'frame': int(best.frame), 'text': best.text}
                delta_f = round(frame_f - float(best.frame), 2)
            entry = {
                'id': len(self.splits) + 1,
                'frame': frame_i,
                'frame_f': round(frame_f, 2),
                'time_s': snap['game_time_s'],
                'label': (label or '').strip() or (nearest_cue['text'][:24] if nearest_cue else f'打点 #{len(self.splits) + 1}'),
                'nearest_frame': nearest_cue['frame'] if nearest_cue else None,
                'nearest_text': nearest_cue['text'] if nearest_cue else '',
                'delta_f': delta_f,
                'wall_ts': dt.datetime.now().strftime('%H:%M:%S'),
            }
            self.splits.append(entry)
            return entry

    def get_splits(self) -> list[dict]:
        with self._lock:
            return list(self.splits)

    def clear_splits(self) -> list[dict]:
        with self._lock:
            self.splits.clear()
            return []

    def export_splits_markdown(self) -> str:
        with self._lock:
            lines = [
                '# AFC 实战打点记录',
                f'// 生成时间：{dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
                '',
            ]
            for sp in self.splits:
                note = sp['label']
                if sp['delta_f'] is not None:
                    note += f'  // 偏差 {sp["delta_f"]:+.1f}f (参考 {sp["nearest_frame"]}f)'
                lines.append(f'{sp["frame"]} {note}')
            return '\n'.join(lines) + '\n'

    def save_splits_to_library(self, name: str = '') -> dict:
        with self._lock:
            if not self.splits:
                raise ValueError('当前没有打点记录可保存')
            clean_name = (name or '').strip() or f'打点轴_{dt.datetime.now().strftime("%H%M")}'
            lines = [
                f'# {clean_name}',
                f'// 打点保存：{dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
                '',
            ]
            for sp in self.splits:
                note = sp['label']
                if sp['delta_f'] is not None:
                    note += f'  // 偏差 {sp["delta_f"]:+.1f}f (参考 {sp["nearest_frame"]}f)'
                lines.append(f'{sp["frame"]} {note}')
            created = self.store.create_file(clean_name, '\n'.join(lines) + '\n')
            return self.read_timeline(created)

    def toggle_csv_recording(self, on: bool, path: str | None = None) -> dict:
        with self._lock:
            if on:
                target = path or data_path(
                    os.path.join('out', 'captures', f'afc_{dt.datetime.now().strftime("%Y%m%d_%H%M%S")}.csv')
                )
                os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
                self.csv_path = target
                self.monitor.set_csv_path(target)
            else:
                self.csv_path = None
                self.monitor.set_csv_path(None)
            return self.get_state_snapshot()

    def init_payload(self, window_caps: dict | None = None) -> dict:
        with self._lock:
            return {
                'state': self.get_state_snapshot(),
                'timeline': self.get_timeline_payload(),
                'timelines': self.list_timelines(),
                'prefs': load_studio_prefs(self.settings_path),
                'presets': [
                    {'frames': int(f), 'label': lbl} for f, lbl in COST_RATE_PRESETS
                ],
                'splits': self.get_splits(),
                'window_caps': window_caps or {},
            }
