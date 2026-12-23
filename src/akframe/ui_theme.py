"""灰黑色磨砂质感界面主题与抗锯齿圆角自定义组件。

设计要点：
1. 采用分层深炭灰黑（#1c1e22 / #24272d / #14161a）搭配冷银描边与冰蓝高亮（#60a5fa），
   配合 Windows DWM 暗色边框与窗口半透明，呈现细腻的磨砂卡片层次。
2. PillButton 与 SegmentedModeBar 基于 2x 超采样 PIL 圆角底图 + tkinter.Canvas 实现，
   消除原生 Tk 按钮直角与最小 34px 高度僵硬感，同时保持与普通 tk.Button 一致的调用接口。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont

from PIL import Image, ImageDraw, ImageTk

# ---- 灰黑色磨砂色板 ----
UI_BG = '#1c1e22'         # 主面板磨砂灰黑底
GLASS_BORDER = '#3d424d'  # 窗口外框冷银描边（DWM + 内框）
CARD = '#24272d'          # 悬浮卡片层
CARD_BORDER = '#343943'   # 卡片 1px 描边
CARD_HI = '#30343d'       # 悬停高亮表面
CARD_PRESS = '#3a3f4b'    # 按下态表面
SUNKEN = '#14161a'        # 深凹槽（刻度区 / 编辑器 / 胶囊槽）

UI_FG = '#f2f4f8'         # 主字（柔白）
UI_DIM = '#9aa1ae'        # 次要信息
FAINT = '#707784'         # 辅助说明
RULE = '#e8ecf4'          # 强调横线
RULE_DIM = '#313640'      # 细分隔线

ACCENT = '#60a5fa'        # 交互与高亮冰蓝
ACCENT_HI = '#7cb8ff'
ACCENT_SOFT = '#22324a'
PRIMARY = '#e8ecf4'       # 主按钮高对比浅底
PRIMARY_HI = '#ffffff'
PRIMARY_FG = '#14161a'
RING = '#3c424e'          # 描边键边框

OK = '#4ade80'
WARN = '#f59e0b'
ERR = '#f87171'
ERR_SOFT = '#3b2024'
ERR_SOFT_HI = '#52292e'

ROI_COLORS = {'bar': '#5aa7ff', 'pause': '#b9b9c0', 'speed': '#f59e0b'}
WINDOW_ALPHA = 0.93

FONT_UI = 'Microsoft YaHei UI'
FONT_NUM = 'Bahnschrift SemiBold'
FONT_MONO = 'Consolas'

_PILL_IMG_CACHE: dict[tuple, ImageTk.PhotoImage] = {}
_FONT_CACHE: dict[tuple, tkfont.Font] = {}


def _get_font(family: str, size: int, bold: bool = False) -> tkfont.Font:
    key = (family, int(size), bool(bold))
    f = _FONT_CACHE.get(key)
    if f is None:
        f = tkfont.Font(family=family, size=int(size), weight='bold' if bold else 'normal')
        _FONT_CACHE[key] = f
    return f


def _hex_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = (color or '#1c1e22').lstrip('#')
    if len(c) == 3:
        c = ''.join(ch * 2 for ch in c)
    if len(c) != 6:
        return (28, 30, 34, alpha)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _pill_photo(master, w: int, h: int, fill: str, outline: str | None,
                bg: str, radius: int) -> ImageTk.PhotoImage:
    """按 2x 超采样绘制圆角胶囊底图（LRU/键缓存），避免边缘锯齿。"""
    key = (w, h, fill, outline or '', bg, radius)
    cached = _PILL_IMG_CACHE.get(key)
    if cached is not None:
        return cached
    scale = 2
    sw, sh, sr = w * scale, h * scale, min(radius * scale, min(w, h))
    img = Image.new('RGBA', (sw, sh), _hex_rgba(bg, 255))
    dr = ImageDraw.Draw(img)
    dr.rounded_rectangle(
        [0, 0, sw - 1, sh - 1],
        radius=sr,
        fill=_hex_rgba(fill, 255),
        outline=_hex_rgba(outline, 255) if outline else None,
        width=scale if outline else 0,
    )
    img = img.resize((w, h), Image.Resampling.LANCZOS)
    photo = ImageTk.PhotoImage(img, master=master)
    if len(_PILL_IMG_CACHE) > 256:
        _PILL_IMG_CACHE.clear()
    _PILL_IMG_CACHE[key] = photo
    return photo


def pill_palette(style: str, parent_bg: str = UI_BG) -> dict:
    """按按钮等级返回配色集合（normal/hover/press/disabled）。"""
    if style == 'primary':
        return {
            'bg': PRIMARY, 'bg_hi': PRIMARY_HI, 'bg_dn': '#cfd6e2',
            'fg': PRIMARY_FG, 'fg_hi': PRIMARY_FG, 'fg_dis': FAINT,
            'bd': None, 'bd_hi': None, 'bold': True,
        }
    if style == 'accent':
        return {
            'bg': ACCENT, 'bg_hi': ACCENT_HI, 'bg_dn': '#4b91e8',
            'fg': '#0f141d', 'fg_hi': '#0f141d', 'fg_dis': FAINT,
            'bd': None, 'bd_hi': None, 'bold': True,
        }
    if style == 'outline':
        return {
            'bg': '#272b33', 'bg_hi': CARD_HI, 'bg_dn': CARD_PRESS,
            'fg': UI_FG, 'fg_hi': '#ffffff', 'fg_dis': FAINT,
            'bd': RING, 'bd_hi': '#505868', 'bold': False,
        }
    if style == 'danger':
        return {
            'bg': ERR_SOFT, 'bg_hi': ERR_SOFT_HI, 'bg_dn': '#632f35',
            'fg': ERR, 'fg_hi': '#fca5a5', 'fg_dis': FAINT,
            'bd': '#5c2d34', 'bd_hi': ERR, 'bold': False,
        }
    # ghost / 默认轻量键
    return {
        'bg': parent_bg, 'bg_hi': '#2b2f38', 'bg_dn': CARD_PRESS,
        'fg': UI_DIM, 'fg_hi': UI_FG, 'fg_dis': FAINT,
        'bd': None, 'bd_hi': None, 'bold': False,
    }


class PillButton(tk.Canvas):
    """抗锯齿圆角按钮：支持 text / command / style / state 的全兼容替换控件。"""

    def __init__(self, parent, text: str = '', command=None, *,
                 style: str = 'outline', size: int = 9,
                 padx: int = 10, pady: int = 4, radius: int = 7,
                 width: int | None = None, height: int | None = None,
                 font_family: str = FONT_UI, **kw):
        parent_bg = kw.pop('parent_bg', None)
        if parent_bg is None:
            parent_bg = kw.pop('bg', None)
        else:
            kw.pop('bg', None)
        if parent_bg is None:
            try:
                parent_bg = str(parent.cget('bg'))
            except tk.TclError:
                parent_bg = UI_BG
        kw.pop('bd', None)
        kw.pop('relief', None)
        self._parent_bg = parent_bg
        self._text = str(text)
        self._command = command
        self._style = style
        self._size = int(size)
        self._padx = int(padx)
        self._pady = int(pady)
        self._radius = int(radius)
        self._fixed_w = width
        self._fixed_h = height
        self._font_family = font_family
        self._state = 'normal'
        self._hover = False
        self._pressed = False
        self._photo = None

        w, h = self._measure_box()
        super().__init__(
            parent, width=w, height=h, bg=parent_bg,
            highlightthickness=0, bd=0, cursor='hand2', **kw,
        )
        self._bg_item = self.create_image(0, 0, anchor='nw')
        self._txt_item = self.create_text(w / 2, h / 2, anchor='center')
        self._render()

        self.bind('<Enter>', self._on_enter)
        self.bind('<Leave>', self._on_leave)
        self.bind('<ButtonPress-1>', self._on_press)
        self.bind('<ButtonRelease-1>', self._on_release)

    def _measure_box(self) -> tuple[int, int]:
        pal = pill_palette(self._style, self._parent_bg)
        f = _get_font(self._font_family, self._size, bold=pal['bold'])
        tw = f.measure(self._text or ' ')
        th = f.metrics('linespace')
        w = self._fixed_w if self._fixed_w is not None else max(24, int(tw + self._padx * 2))
        h = self._fixed_h if self._fixed_h is not None else max(24, int(th + self._pady * 2))
        return w, h

    def _render(self) -> None:
        pal = pill_palette(self._style, self._parent_bg)
        w, h = self._measure_box()
        if int(self.cget('width')) != w or int(self.cget('height')) != h:
            super().configure(width=w, height=h)

        disabled = (self._state == 'disabled')
        if disabled:
            fill = CARD if self._style != 'ghost' else self._parent_bg
            fg = pal['fg_dis']
            outline = pal['bd']
            cursor = ''
        elif self._pressed:
            fill = pal['bg_dn']
            fg = pal['fg_hi']
            outline = pal['bd_hi']
            cursor = 'hand2'
        elif self._hover:
            fill = pal['bg_hi']
            fg = pal['fg_hi']
            outline = pal['bd_hi']
            cursor = 'hand2'
        else:
            fill = pal['bg']
            fg = pal['fg']
            outline = pal['bd']
            cursor = 'hand2'

        if str(self.cget('cursor')) != cursor:
            super().configure(cursor=cursor)

        self._photo = _pill_photo(self, w, h, fill, outline, self._parent_bg, self._radius)
        self.itemconfigure(self._bg_item, image=self._photo)
        f = _get_font(self._font_family, self._size, bold=pal['bold'])
        self.coords(self._txt_item, w / 2, h / 2)
        self.itemconfigure(self._txt_item, text=self._text, fill=fg, font=f)

    def _on_enter(self, _ev=None) -> None:
        if self._state != 'disabled':
            self._hover = True
            self._render()

    def _on_leave(self, _ev=None) -> None:
        self._hover = False
        self._pressed = False
        self._render()

    def _on_press(self, _ev=None) -> None:
        if self._state != 'disabled':
            self._pressed = True
            self._render()

    def _on_release(self, event=None) -> None:
        was = self._pressed
        self._pressed = False
        self._render()
        if was and self._state != 'disabled' and self._command is not None:
            if event is not None:
                inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
                if not inside:
                    return
            self._command()

    def invoke(self) -> None:
        if self._state != 'disabled' and self._command is not None:
            self._command()

    def configure(self, cnf=None, **kw):
        params = dict(cnf or {})
        params.update(kw)
        need_render = False
        if 'text' in params:
            self._text = str(params.pop('text'))
            need_render = True
        if 'command' in params:
            self._command = params.pop('command')
        if 'style' in params:
            self._style = str(params.pop('style'))
            need_render = True
        if 'state' in params:
            st = str(params.pop('state'))
            self._state = 'disabled' if st == 'disabled' else 'normal'
            need_render = True
        if 'parent_bg' in params:
            self._parent_bg = str(params.pop('parent_bg'))
            params['bg'] = self._parent_bg
            need_render = True
        params.pop('bd', None)
        params.pop('relief', None)
        res = super().configure(**params) if params else None
        if need_render:
            self._render()
        return res

    config = configure

    def cget(self, key: str):
        if key == 'text':
            return self._text
        if key == 'state':
            return self._state
        return super().cget(key)


class SegmentedModeBar(tk.Frame):
    """标题栏三态切换胶囊条（缩略 / 正常 / 展开）。"""

    MODES = (
        ('compact', '缩略'),
        ('normal', '正常'),
        ('expanded', '展开'),
    )

    def __init__(self, parent, on_select=None, initial: str = 'normal'):
        super().__init__(
            parent, bg=SUNKEN, highlightthickness=1,
            highlightbackground=CARD_BORDER, bd=0,
        )
        self._on_select = on_select
        self._mode = initial
        self._items: dict[str, tk.Frame] = {}
        self._labels: dict[str, tk.Label] = {}
        self._bars: dict[str, tk.Frame] = {}

        for key, text in self.MODES:
            slot = tk.Frame(self, bg=SUNKEN, cursor='hand2')
            slot.pack(side='left', padx=1, pady=1)
            lb = tk.Label(
                slot, text=text, bg=SUNKEN, fg=UI_DIM,
                font=(FONT_UI, 8), padx=7, pady=2, cursor='hand2',
            )
            lb.pack(side='top')
            bar = tk.Frame(slot, bg=SUNKEN, height=2)
            bar.pack(side='bottom', fill='x', padx=5)
            for w in (slot, lb, bar):
                w.bind('<Button-1>', lambda _e, m=key: self._pick(m))
            self._items[key] = slot
            self._labels[key] = lb
            self._bars[key] = bar

        self.set_mode(initial)

    def _pick(self, mode: str) -> None:
        if mode == self._mode:
            return
        self.set_mode(mode)
        if self._on_select is not None:
            self._on_select(mode)

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        for key, slot in self._items.items():
            active = (key == mode)
            bg = CARD_HI if active else SUNKEN
            fg = UI_FG if active else UI_DIM
            bar_bg = ACCENT if active else SUNKEN
            slot.configure(bg=bg)
            self._labels[key].configure(bg=bg, fg=fg, font=(FONT_UI, 8, 'bold' if active else 'normal'))
            self._bars[key].configure(bg=bar_bg)
