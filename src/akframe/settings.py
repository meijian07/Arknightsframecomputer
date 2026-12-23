"""回费速率设置：一费需要多少个逻辑帧。

为什么不自动认、改成手填：游戏里 30 逻辑帧 = 1 费是常态，只有战前点了减回费速度的
tag 才会变成 60（-50%）或 120（-75%）。自动识别一旦认错档位，**绝对帧号会整段漂移**
（差一档就是几百帧），而打轴器要的正是绝对帧号 —— 所以默认给一个人手可控的档位，
自动识别只当可选功能保留（见 cost_rate.py）。

设置文件（默认 cost_rate.json），两个键共用一个文件：

    {"frames_per_cost": 60.0}

frames_per_cost  = 战前减回费 tag：一费几个逻辑帧（见上）；
# （2026-10-11 起只有 frames_per_cost 一个键：局内负费改成一直按画面判，不再可配）

文件不存在 / 读不动 / 值不是正数 -> 一律退回 30，不抛异常：这是给前端启动时读的，
宁可给一个能用的默认值，也不要因为一个坏文件就打不开界面。

档位取值就是「一费几个逻辑帧」，和倍速无关（倍速只改变每秒走多少逻辑帧，不改变
一费要攒多少），也和画面帧率（60 / 120）无关。
"""

from __future__ import annotations

import json
import os

from .state import LOGICAL_FPS

DEFAULT_FRAMES_PER_COST = LOGICAL_FPS      # 30：1 秒 1 费，普通关卡

# ---- 局内负费（费用条上出现减号）----
# 负费期间每逻辑帧只攒一半，一费 30 -> 60 逻辑帧（见 state.speed_for_cost_state）。
# 2026-10-11 按用户要求：界面上的 auto / on / off 下拉框删了，负费**一直开着**
# —— 就是 'auto'：按画面判（费用数字左边那条纯白横条，见 features.read_sign）。
# 仅保留命令行 --negative（run_monitor）作为真出问题时的逃生通道：扫描框是照抄前人的
# （geometry.sign_rect），本机还没有一段真实的负费录像能对着钉它（见 docs 第 31 节）。

MIN_FRAMES_PER_COST = 1.0
MAX_FRAMES_PER_COST = 300.0                # 已知最慢档是 120（4 秒 1 费），留一倍余量

# 前端下拉框里的档位：(一费几个逻辑帧, 说明)。39 / 45 / 90 是前人文档里出现过的
# 非标档（1.3 / 1.5 / 3 秒 1 费），列出来省得手输；档位表见 docs 第 15.1 节。
#
# 说明文字必须**短**：它和帧数拼成下拉框条目的文案，而这个文案同时也印在收起态面板
# 那个按钮上（Tk 的 OptionMenu 按钮宽度跟着显示文本走）—— 文案长一格，整个面板就宽
# 一格。档位统一显示成「回费效率百分比」：30 帧/费 = 100%，60 帧/费 = 50%，
# 120 帧/费 = 25%。内部仍存 frames_per_cost，存档格式不变。
# 实测长文案会把收起态面板顶宽 —— 档位菜单
# 还没显式给 width 的时候，收起态面板干脆被顶到 578（帧号三位数那一下）。
# 「几秒 1 费」可以从帧数推出来（帧数 / 30 = 秒），切完档提示行里也会原样印一遍
# （见 format_frames_per_cost），所以不放进档位名里。
COST_RATE_PRESETS = (
    (30.0, '100% 正常回费'),
    (40.0, '75% 一级减费'),
    (60.0, '50% 二级减费'),
    (120.0, '25% 三级减费'),
)


def clamp_frames_per_cost(value) -> float:
    """把任意输入夹到 [1, 300]；不是数 / NaN / 非正数 -> 默认 30。

    前端输入框里什么都可能被敲进来，统一走这里，别让一个手滑把状态机带崩。
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return DEFAULT_FRAMES_PER_COST
    if v != v or v <= 0:                   # NaN / 0 / 负数
        return DEFAULT_FRAMES_PER_COST
    return float(min(max(v, MIN_FRAMES_PER_COST), MAX_FRAMES_PER_COST))


def format_frames_per_cost(frames: float) -> str:
    """给界面 / 控制台用的一句话，例如 60 -> '60 帧/费（2.00 秒 1 费）'。"""
    f = clamp_frames_per_cost(frames)
    return '%.0f 帧/费（%.2f 秒 1 费）' % (f, f / LOGICAL_FPS)


def parse_negative(value) -> str:
    """把任意输入（'auto'/'on'/'off'，或 True/False/1/0）归一成三个档之一。

    认不出来一律按 'auto'（按画面判）——这是唯一「不会把计数带偏」的兜底：
    强开强关一旦选错，整段录像就是 2 倍偏差。
    """
    if value is True:
        return 'on'
    if value is False:
        return 'off'
    text = str(value or '').strip().lower()
    if text in ('1', 'true', 'yes', 'on'):
        return 'on'
    if text in ('0', 'false', 'no', 'off'):
        return 'off'
    return 'auto'


def negative_override(mode):
    """手动档 -> Counter.set_negative_override 要的那个值：auto -> None。"""
    mode = parse_negative(mode)
    return None if mode == 'auto' else (mode == 'on')


def _read_settings(path: str) -> dict:
    """读整个设置文件；不存在 / 坏了 / 不是对象 -> 空 dict（不是异常）。"""
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_cost_rate(path: str) -> float:
    """读设置文件里的「一费几个逻辑帧」。文件不存在 / 损坏 -> 30。"""
    return clamp_frames_per_cost(_read_settings(path).get('frames_per_cost'))


def save_cost_rate(path: str, frames_per_cost: float) -> None:
    """写设置文件。写不动（目录不存在 / 只读 / 被占用）由调用方决定怎么提示。

    这个文件里现在只有 frames_per_cost 一个键（负费已改成一直按画面判）。
    """
    data = _read_settings(path)
    data['frames_per_cost'] = clamp_frames_per_cost(frames_per_cost)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


UI_DEFAULTS = {
    'scale_font_size': 18,
    'editor_font_size': 11,
    'window_alpha': 0.93,
}


def _clamp_int(val, lo: int, hi: int, default: int) -> int:
    try:
        v = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _clamp_float(val, lo: float, hi: float, default: float) -> float:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if v != v:
        return default
    return float(max(lo, min(hi, v)))


def load_ui_prefs(path: str) -> dict:
    """读取界面偏好设置（字体大小、磨砂透明度等），缺失或损坏时返回安全默认值。"""
    raw = _read_settings(path).get('ui')
    src = raw if isinstance(raw, dict) else {}
    return {
        'scale_font_size': _clamp_int(src.get('scale_font_size'), 13, 26, UI_DEFAULTS['scale_font_size']),
        'editor_font_size': _clamp_int(src.get('editor_font_size'), 9, 18, UI_DEFAULTS['editor_font_size']),
        'window_alpha': _clamp_float(src.get('window_alpha'), 0.78, 1.0, UI_DEFAULTS['window_alpha']),
    }


def save_ui_prefs(path: str, **updates) -> None:
    """保存界面偏好设置到设置文件的 ui 字段下；写入失败静默忽略。"""
    if not path:
        return
    data = _read_settings(path)
    prefs = load_ui_prefs(path)
    if 'scale_font_size' in updates:
        prefs['scale_font_size'] = _clamp_int(updates['scale_font_size'], 13, 26, prefs['scale_font_size'])
    if 'editor_font_size' in updates:
        prefs['editor_font_size'] = _clamp_int(updates['editor_font_size'], 9, 18, prefs['editor_font_size'])
    if 'window_alpha' in updates:
        prefs['window_alpha'] = _clamp_float(updates['window_alpha'], 0.78, 1.0, prefs['window_alpha'])
    data['ui'] = prefs
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass


STUDIO_DEFAULTS = {
    'mode': 'tactical',
    'theme': 'obsidian',
    'scale_font_size': 18,
    'scale_span': 150,
    'lead_frames': 0,
    'audio_enabled': False,
    'audio_profile': 'pulse',
    'audio_volume': 0.45,
    'topmost': True,
    'opacity': 0.96,
    'active_timeline': '',
    'win_x': None,
    'win_y': None,
    'compact': False,
    'prompter_open': False,
    'prompter_h': 300,
    'compact_prompter_h': 202,
}

_STUDIO_MODES = ('hud', 'tactical', 'studio')
_STUDIO_THEMES = ('obsidian', 'rhodes', 'arctic', 'aurora')
_AUDIO_PROFILES = ('pulse', 'tactical', 'mute')


def _clamp_bool(val, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        text = val.strip().lower()
        if text in ('1', 'true', 'yes', 'on'):
            return True
        if text in ('0', 'false', 'no', 'off'):
            return False
    return default


def _clamp_choice(val, choices: tuple, default: str) -> str:
    text = str(val or '').strip().lower()
    return text if text in choices else default


def _clamp_opt_int(val, lo: int, hi: int, default):
    if val is None or val == '':
        return None
    try:
        v = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _sanitize_studio_prefs(src: dict, base: dict = None) -> dict:
    cur = dict(STUDIO_DEFAULTS if base is None else base)
    return {
        'mode': _clamp_choice(src.get('mode', cur['mode']), _STUDIO_MODES, cur['mode']),
        'theme': _clamp_choice(src.get('theme', cur['theme']), _STUDIO_THEMES, cur['theme']),
        'scale_font_size': _clamp_int(src.get('scale_font_size', cur['scale_font_size']), 14, 26, cur['scale_font_size']),
        'scale_span': _clamp_int(src.get('scale_span', cur['scale_span']), 90, 300, cur['scale_span']),
        'lead_frames': _clamp_int(src.get('lead_frames', cur['lead_frames']), 0, 10, cur['lead_frames']),
        'audio_enabled': _clamp_bool(src.get('audio_enabled', cur['audio_enabled']), cur['audio_enabled']),
        'audio_profile': _clamp_choice(src.get('audio_profile', cur['audio_profile']), _AUDIO_PROFILES, cur['audio_profile']),
        'audio_volume': _clamp_float(src.get('audio_volume', cur['audio_volume']), 0.0, 1.0, cur['audio_volume']),
        'topmost': _clamp_bool(src.get('topmost', cur['topmost']), cur['topmost']),
        'opacity': _clamp_float(src.get('opacity', cur['opacity']), 0.45, 1.0, cur['opacity']),
        'active_timeline': str(src.get('active_timeline', cur['active_timeline']) or '')[:512],
        'win_x': _clamp_opt_int(src.get('win_x', cur['win_x']), -16000, 16000, cur['win_x']),
        'win_y': _clamp_opt_int(src.get('win_y', cur['win_y']), -16000, 16000, cur['win_y']),
        'compact': _clamp_bool(src.get('compact', cur['compact']), cur['compact']),
        'prompter_open': _clamp_bool(src.get('prompter_open', cur['prompter_open']), cur['prompter_open']),
        'prompter_h': _clamp_int(src.get('prompter_h', cur['prompter_h']), 32, 820, cur['prompter_h']),
        'compact_prompter_h': _clamp_int(src.get('compact_prompter_h', cur['compact_prompter_h']), 32, 620, cur['compact_prompter_h']),
    }


def load_studio_prefs(path: str) -> dict:
    """读取 Studio 前端偏好设置（存放于设置文件 studio 键下），缺失或损坏时回退安全默认值。"""
    raw = _read_settings(path).get('studio')
    src = raw if isinstance(raw, dict) else {}
    return _sanitize_studio_prefs(src)


def save_studio_prefs(path: str, **updates) -> dict:
    """增量更新并持久化 Studio 偏好设置；始终返回夹取后的完整偏好字典。"""
    base = load_studio_prefs(path) if path else dict(STUDIO_DEFAULTS)
    merged = _sanitize_studio_prefs(updates, base)
    if not path:
        return merged
    data = _read_settings(path)
    data['studio'] = merged
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return merged


LAUNCHER_DEFAULTS = {
    'auto_start_with_game': False,   # 启动游戏时自动启动 AFC（计划任务 + 轻驻留监听）
    'launch_game_on_start': False,   # 启动 AFC 时同时启动默认游戏
    'auto_exit_with_game': False,    # 随游戏进程关闭自动退出 AFC
    'default_game_path': '',         # 默认启动的游戏 exe 路径
    'watched_exes': [],              # 参与自动监听的小写 exe 名列表（空表示监听全部已识别+内置目标）
    'custom_games': [],              # 手动添加列表：[{name, kind, exe_path}]
}


def _sanitize_watched_exes(raw, fallback: list) -> list:
    if not isinstance(raw, (list, tuple)):
        return list(fallback)
    out = []
    seen = set()
    for item in raw:
        name = os.path.basename(str(item or '').strip()).lower()
        if not name or not name.endswith('.exe') or name in seen:
            continue
        seen.add(name)
        out.append(name[:128])
        if len(out) >= 64:
            break
    return out


def _sanitize_custom_games(raw, fallback: list) -> list:
    if not isinstance(raw, (list, tuple)):
        return [dict(x) for x in fallback]
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        exe_path = str(item.get('exe_path') or '').strip()[:1024]
        if not exe_path:
            continue
        key = os.path.normcase(os.path.normpath(exe_path)).lower()
        if key in seen:
            continue
        seen.add(key)
        kind = str(item.get('kind') or 'custom').strip().lower()
        if kind not in ('pc', 'emulator', 'custom'):
            kind = 'custom'
        name = str(item.get('name') or os.path.splitext(os.path.basename(exe_path))[0] or '自定义客户端').strip()[:120]
        out.append({
            'name': name,
            'kind': kind,
            'exe_path': exe_path,
        })
        if len(out) >= 32:
            break
    return out


def _sanitize_launcher_prefs(src: dict, base: dict = None) -> dict:
    cur = dict(LAUNCHER_DEFAULTS if base is None else base)
    cur['watched_exes'] = list(cur.get('watched_exes') or [])
    cur['custom_games'] = [dict(x) for x in (cur.get('custom_games') or [])]
    default_path = str(src.get('default_game_path', cur['default_game_path']) or '').strip()[:1024]
    return {
        'auto_start_with_game': _clamp_bool(
            src.get('auto_start_with_game', cur['auto_start_with_game']),
            cur['auto_start_with_game'],
        ),
        'launch_game_on_start': _clamp_bool(
            src.get('launch_game_on_start', cur['launch_game_on_start']),
            cur['launch_game_on_start'],
        ),
        'auto_exit_with_game': _clamp_bool(
            src.get('auto_exit_with_game', cur['auto_exit_with_game']),
            cur['auto_exit_with_game'],
        ),
        'default_game_path': default_path,
        'watched_exes': _sanitize_watched_exes(
            src.get('watched_exes', cur['watched_exes']),
            cur['watched_exes'],
        ),
        'custom_games': _sanitize_custom_games(
            src.get('custom_games', cur['custom_games']),
            cur['custom_games'],
        ),
    }


def load_launcher_prefs(path: str) -> dict:
    """读取启动与自动检索偏好（存放于设置文件 launcher 键下），缺失或损坏时回退安全默认值。"""
    raw = _read_settings(path).get('launcher')
    src = raw if isinstance(raw, dict) else {}
    return _sanitize_launcher_prefs(src)


def save_launcher_prefs(path: str, **updates) -> dict:
    """增量更新并持久化启动器偏好设置；始终返回夹取后的完整偏好字典。"""
    base = load_launcher_prefs(path) if path else dict(LAUNCHER_DEFAULTS)
    merged = _sanitize_launcher_prefs(updates, base)
    if not path:
        return merged
    data = _read_settings(path)
    data['launcher'] = merged
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return merged
