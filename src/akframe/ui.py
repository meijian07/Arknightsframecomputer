"""简易测试前端：实时帧数显示 + 三个 ROI 的实时预览 + ROI 校准工具。

为什么要有预览和校准：geometry.py 里的尺寸常数目前只在 2560x1600 这一个窗口尺寸上
实测过。换个窗口大小 / 换个平台（目标是「多样接口」），ROI 可能偏几个像素，而偏几像素
就足以让读数全错。所以前端的第一职责不是好看，而是**让你能一眼看出 ROI 有没有对准**：

    预览图上的红线 = 特征提取实际使用的那条带
    屏幕上加粗的方框 = 当前 ROI 位置，直接叠在游戏画面上

**没有任何键盘快捷键**（用户 2026-10-12：「把快捷键删掉！！！游戏里有快捷键会冲突」）。

计数器是**常驻在游戏旁边**的：按一下空格想暂停游戏，游戏收到「暂停」、面板也收到
「开始计数」，两边打架。所以 2026-10-12 把一个键都不剩地删了 —— 以前绑过的有
空格 / P / C / T / Ctrl+R / Ctrl+Enter / F5 / ↑↓ / Ctrl+Q / Esc，以及校准模式的
Tab / 方向键 / Shift+方向键 / S / R / K。

每个动作都在界面上有按钮，功能一个没少：
    开始 / 暂停 / 继续 = 主按钮三态        暂停计数        清零 + 停
    手动校准（二级窗口里：目标 / ←↑↓→ / 步长 / ROI 框 / 保存校准 / 恢复默认）
    打轴器（导入轴… / 重载）
    展开 / 收起 = 标题栏那个 ▴ / ▾        重新校准 = 「校准」那行的键        退出 = 右上角 ×

回费效率（减费 tag）：默认 30 帧/费（1 秒 1 费）。点了「回费速度 -50% / -75%」的 tag
时，在**收起态**面板「回费效率」那一行选 60 / 120，或直接填数字后点「应用」——
改完立刻生效**并清零**（换档就是从这一刻重新数），并写回设置文件 cost_rate.json，
下次启动自动带上。

打轴器（提词器）：点展开区右上角「导入轴…」打开一个**独立小窗**——里面既能
把 md 文件拖进去，也能直接写（点「应用到提词器」）。计数器走到对应帧号时，刻度表上那条
就滚到指针位置，同时把说明放大显示出来。轴文件格式见 timeline.py 顶部注释和
maps/example.md。

读窗口（第 3 条需求「多样接口」）：**不解码文件**，直接读屏幕上正在显示的那个窗口 ——
把录屏用播放器打开、置顶，点「读取窗口…」选它 → 自动校准（没把握就点「框选费用条」
对着参照图手动圈）→ **点「开始计数」** 才起采样线程。游戏窗口本身也走这条路，所以
「识别游戏」和「识别视频」是同一套代码，只是 ROI 从 window_calib.json 来
（键 = 进程名 + 客户区尺寸）—— 见 window.py。
读窗口时目标窗口会被自动钉在最上层，我们自己的窗（面板 / 取景器 / 对话框）则每 0.7 秒
被复核一遍：目标压到我们头上就全部抬回来（置顶是一层，同一层里最后抬起来的在最上面）
—— 见 _keep_pin / _raise_if_covered / _raise_ours 和 docs 第 28、44 节。
（原先还有「打开录像文件…」直接喂 mp4 的那一条，已按用户要求删掉，见 docs 第 27 节。）
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sys
import threading
import time
import traceback
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog

from PIL import Image, ImageDraw, ImageTk

from . import boxpick
from .geometry import (BAR_BAND_BOTTOM, BAR_BAND_TOP, PAUSE_SHAPE_BAND, Rect,
                       SPEED_DIGIT_BAND, SPEED_DIGIT_COLS, apply_deltas,
                       layout_for, layout_from_bar_box, load_calibration)
from .live import LiveMonitor
from .paths import app_dir
from .settings import (COST_RATE_PRESETS, DEFAULT_FRAMES_PER_COST,
                       clamp_frames_per_cost, load_ui_prefs, parse_negative,
                       save_cost_rate, save_ui_prefs)
from .scale import ScaleGeom, Theme, build as build_scale
from .scale_render import render as render_scale
from .state import LOGICAL_FPS
from .timeline import Teleprompter, parse_lines
from .timeline_editor import TimelineEditorDialog
from .timeline_store import TimelineStore
from .ui_theme import (
    ACCENT, ACCENT_SOFT, CARD, CARD_BORDER, CARD_HI, ERR, FAINT, FONT_MONO,
    FONT_NUM, FONT_UI, GLASS_BORDER, OK, PRIMARY, RING, ROI_COLORS, RULE,
    RULE_DIM, SUNKEN, UI_BG, UI_DIM, UI_FG, WARN, WINDOW_ALPHA,
    PillButton, SegmentedModeBar,
)
from .win32 import (ScreenGrabber, add_taskbar_button, arknights_ui_scaler,
                    clear_timer_resolution, client_rect, is_above, is_topmost,
                    is_window, minimize_window, raise_window,
                    set_click_through, set_erase_brush, set_frosted_glass,
                    set_round_corners, set_round_corners_on_map,
                    set_timer_resolution, set_topmost, to_gray, top_level,
                    virtual_screen_bounds, work_area)

# 「把 md 文件拖进【导入 / 编辑轴】窗口」这一条要 tkinterdnd2（**可选**依赖）：
#     pip install tkinterdnd2
# 没装的话轴窗口照常能用（点「选择 md 文件…」/ 直接写），只是不吃拖放 —— 所以
# 这里绝不能硬 import，否则没装的人连程序都起不来。
try:                                             # pragma: no cover
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _HAS_DND = True
except Exception:                                # noqa: BLE001
    DND_FILES = None
    TkinterDnD = None
    _HAS_DND = False


def make_root():
    """建 Tk 根窗口。装了 tkinterdnd2 就用它那个 —— 只有它建出来的窗口才能当拖放目标。"""
    if _HAS_DND:
        return TkinterDnD.Tk()
    return tk.Tk()
from .window import WindowMonitor, WindowSource, build_window_layout


def grab_window_client(win, rect: Rect):
    """抓一个窗口**客户区**里的一块，返回灰度图（框选参照图要用）。

    和 window.WindowSource._grab 是同一件事，只是这里不需要一个跑起来的帧源对象：
    截图窗口当参照物只要一次抓屏。
    """
    cx, cy = client_rect(win.hwnd)[:2]
    with ScreenGrabber() as grabber:
        arr = grabber.grab_bgra(cx + int(rect.x), cy + int(rect.y),
                                max(1, int(rect.w)), max(1, int(rect.h)))
    return to_gray(arr)


# 输入框里的初始提示（# 开头 = 注释，解析器会跳过，不会变成轴）
# 注意：提示行必须用 // 开头（解析器整行跳过）。写成 # 开头的话，'# 120 部署银灰'
# 剥掉井号后正好是一条合法轴，会被当成真的轴吃掉。
AXIS_HINT = ('// 在这里直接写轴：帧号开头，后面跟说明，和 md 轴文件同一个格式\n'
             '//   120 部署银灰\n'
             '//   350 开技能\n'
             '//   1:05 撤退        （也可以用 分:秒，1:05 = 1950 帧）\n'
             '// 写完点右边的「应用到提词器」\n')

# 读窗口那条链路的阶段名（window.WindowSource：没有探测和抽流，多了一步自检）
WINDOW_STAGES = {'align': '自动对齐费用条', 'measure': '量费用条槽',
                 'buttons': '搜右上角两个按钮', 'verify': '自检：费用条在不在动',
                 'ready': '就绪'}

# 「读窗口」的目标窗口每隔多少秒**复核**一次置顶（见 MonitorApp._keep_pin）。
# 0.7s 是「够快」和「别每拍都去问系统」之间的折中。复核不等于重钉：标记还在就一个系统
# 调用都不发 —— 无条件重钉每 0.7 秒会把面板盖一下，用户看到的就是「窗口会闪」。
PIN_KEEP_S = 0.7
PIN_KEEP_S = 0.7

# 配色与字体常量统一由 akframe.ui_theme 提供，这里保留模块级导出以兼容旧脚本。
# 校准目标 / ROI 框 / 预览按这个顺序走。
ROI_ORDER = ('bar', 'pause', 'speed')

# 三个 ROI 的中文名（手动校准窗口里当按钮用）。
ROI_LABELS = {'bar': '费用条', 'pause': '暂停键', 'speed': '倍速键'}

def _btn_kw(style: str) -> dict:
    """二级窗口兼容按钮五档配色（主面板交互优先用 PillButton）。"""
    if style == 'primary':
        return dict(bg=PRIMARY, fg='#14161a', activebackground=RULE,
                    activeforeground='#14161a', hover='#ffffff')
    if style == 'outline':
        return dict(bg='#272b33', fg=UI_FG, activebackground=CARD_HI, activeforeground=UI_FG,
                    hover=CARD_HI, highlightthickness=1, highlightbackground=RING)
    if style == 'danger':
        return dict(bg='#3b2024', fg=ERR, activebackground='#52292e', activeforeground=ERR,
                    hover='#52292e', highlightthickness=1, highlightbackground=ERR)
    if style == 'ghost':
        return dict(bg=UI_BG, fg=UI_DIM, activebackground=CARD_HI, activeforeground=UI_FG,
                    hover=CARD_HI)
    return dict(bg=CARD_HI, fg=UI_FG, activebackground=RULE, activeforeground=UI_BG,
                hover='#383d47')

# 取景器的完整说明：平时只显示一行（PICKER_HINTS 里按当前目标给），点右上角 ? 才铺开。
# 2026-10-13 从窗口顶部搬到这里 —— 原文里那些 ** 是 markdown 写法，tk.Label 不认，
# 用户看到的就是字面「**左边**」，所以全部去掉。
PICKER_HINTS = {
    'bar': '费用条：左右两条边贴住条槽两头，上下让白条居中（只读框正中间那条带）',
    'pause': '暂停键：把淡青虚影和画面里的 ❚❚ 叠到一起；蓝带的上沿压住竖条最上边',
    'speed': '倍速键：和暂停键联动，一样大、一起挪',
}

PICKER_HELP = (
    '三步：① 先选目标 ② 在左边那张图上圈住那一块 —— 和 Windows 截图一样：'
    '拖框里面 = 挪框，拖四个角 / 四条边 = 放大缩小，\n'
    '在框外面拖 = 重新拉一个框。③ 剩下那 1~2 个像素在右边放大图里看'
    '（左键拖 = 挪视窗看框外面，滚轮 / ctrl+滚轮 = 放大缩小，双击 = 复位），\n'
    '微调用放大图下面那两行按钮：左 / 右 / 上 / 下 各 ±1 个像素、整框 ←→↑↓（一次 1px）。\n'
    '红色实线就是手动框的四条边，它们跟着框走；白色虚线是自动校准推测的框，'
    '所以「框相对条 / 按钮偏了多少」四个方向一起看得见。\n'
    '红色 = 你正在调的手动框；白色虚线 = 自动校准推测的位置（只是参考）。\n'
    '费用条：左右两条边贴住条槽的两头，上下让白条居中'
    '（读的只是框正中间那条带，框高矮不影响读数）。\n'
    '暂停键 / 倍速键：两个框联动（一样大、一起挪），可以随便拉大拉小。\n'
    '那两块淡青色虚影就是字形该长的地方 —— 把虚影和画面里真的 ❚❚ 叠到一起就对上了。'
    '虚影是斜的：游戏把这两个竖条画成平行四边形，虚影照同一条斜率画，所以能叠得上；\n'
    '虚影比字形大 = 框拉大了，比字形小 = 框拉小了。\n'
    '暂停键怎么对齐：读的是框顶部那条窄带（放大图上淡蓝的那一条，约占框高的 24%~30%）'
    '—— 运行中的字形是双竖条 ❚❚，\n'
    '蓝带的上沿要正好压住竖条的最上边（暂停时是单三角 ▶，只蹭到那个尖）。'
    '带子整个落在字形上面 = 框挪高了；切进字形太深 = 挪低了。\n'
    '对完点一下游戏里的暂停键，面板「暂停键」那行应该在 运行中 / 已暂停 之间跟着翻。')

# 刻度表的**可视跨度**（2026-10-11 按用户要求固定）：整条刻度刚好盖住 150 帧
# —— 1 倍速下 = 5 秒 = 5 费，指针钉在正中，上下各 75 帧。
# 以前是 0.5x / 1x / 1.5x / 3x 四档手动缩放（还有 [ ] 两个键）。用户要的是固定值，
# 所以现在 px_per_frame 由刻度区高度反算：height / SCALE_SPAN_FRAMES。
SCALE_SPAN_FRAMES = 150.0
SCALE_HEIGHT = 280            # 刻度区高（px）

# 收起态这两行的行高**钉死**（px，2026-10-13）：
#   HEAD_H     —— 标题行。窗内那行重复的标题删掉之后只剩 ▼ / − / × 三个键，36 够放
#                （9pt 的按钮 34px 高；Tk 的按钮有 34px 的地板，再矮只能缩字号，不做）。
#   RATE_ROW_H —— 「回费效率」那一行。右边「自定义」那一截是按需铺的（见 53 节），
#                行高必须钉住，否则选一次「自定义」整块面板就往上长 3px。
HEAD_H = 36
RATE_ROW_H = 36
#   NOTE_H     —— 底部那行「正在计数…」。10pt 里那行字的**自然高是 33px**（微软雅黑
#                UI 10pt 的 linespace），一行 20px 的字白占 33px，用户一直要「尽量
#                缩小」。2026-10-13 钉成 22px：标签 place 进一个定高 Frame
#                （pack_propagate(False)）—— 切掉的只是上下两截**空行距**，字面在
#                linespace 里居中（实测占 7~27px），22px 装得下，一px 都不切。
NOTE_H = 22

# 底部那一行**只许出现这七个词**（用户 2026-10-17：「只留下未开始，正在计数，暂停计数，
# 正在校准，校准完成请开始，应用完成，导入失败请重试这几种状态，其他状态全删掉」）：
#     未开始 / 正在计数 / 暂停计数 / 正在校准       —— 四个**状态**（_status_text 算）
#     校准完成请开始 / 应用完成 / 导入失败请重试     —— 三个**动作结果**
# _set_note 卡着这张表（不在表里的字一个都不写），所以「已清零」「回费速率 = …」
# 「已切换到 X」这类说到哪儿是哪儿的反馈全没了。2026-10-18 用户把那六条报备过的
# 例外也删了：出错只印控制台，底下这一行**只有**这七个词。
NOTE_WORDS = ('未开始', '正在计数', '暂停计数', '正在校准',
              '校准完成请开始', '应用完成', '导入失败请重试')

# 采样线程多久没有心跳就判「停了」。选 1 秒：正常采样 120Hz（心跳每 8ms 一次），
# 1 秒 = 120 次心跳一次都没来，绝不可能是抖动；而 1 倍速下一个逻辑帧才 33ms，
# 卡满 1 秒已经是肉眼可见的停顿，必须提示。
STALL_WARN_S = 1.0

# 满费的两个状态（state.BAR_PRESENT_STATES 去掉 TRACK）：满费时大数字印两位小数。
FULL_COST_STATES = ('MAX', 'MAX_FADE')
# 大数字右边留的空白（像素）。_sync_rule 里预留列宽时要把这一条加回去：grid 的
# minsize 管的是**整格**（控件 + 这一侧的 padx），漏掉它最后一位数字会被切掉。
NUM_RIGHT_PAD = 13
# 满费结束后还按「满费格式」多印几拍再切回整数。为什么要有这个保持：MAX / TRACK 的
# 边界上偶尔会读错一拍，不保持的话数字会在 123 和 123.00 之间闪一下（8ms 一拍）。
FULL_COST_HOLD_TICKS = 12


# 「自己填一个数」的那个下拉项。选中它不切档，只把光标丢进输入框。
RATE_CUSTOM_LABEL = '自定义（在右边输入）'
AUTO_RATE_LABEL = '自动识别中…'


def _rate_label(frames: float) -> str:
    """档位 -> 下拉框里显示的文字（回费效率百分比）。

    内部仍然用「一费多少逻辑帧」，只在界面这一层换算：100% = 30 帧/费，
    50% = 60 帧/费，25% = 120 帧/费。
    """
    f = clamp_frames_per_cost(frames)
    for v, desc in COST_RATE_PRESETS:
        if abs(v - f) < 1e-9:
            return desc
    return '%s  自定义' % _rate_percent_text(f)


def _rate_percent(frames: float) -> float:
    """一费多少帧 -> 回费效率百分比（30 帧/费 = 100%）。"""
    return LOGICAL_FPS * 100.0 / clamp_frames_per_cost(frames)


def _rate_percent_text(frames: float) -> str:
    """百分比文案：整数就不带小数，其余保留一位。"""
    p = _rate_percent(frames)
    if abs(p - round(p)) < 0.05:
        return '%.0f%%' % round(p)
    return '%.1f%%' % p


def _percent_to_frames(percent: float) -> float:
    """回费效率百分比 -> 一费多少帧（50% -> 60 帧/费）。"""
    return clamp_frames_per_cost(LOGICAL_FPS * 100.0 / float(percent))


def _is_preset_rate(frames: float) -> bool:
    """这个档位是不是下拉里那几个预设档。

    用来决定「自定义」那一截（说明 + 输入框 + 应用）要不要铺出来：预设档收起、不是预设档
    就留着（下拉自己也会显示成「39  自定义」）。
    """
    f = clamp_frames_per_cost(frames)
    return any(abs(v - f) < 1e-9 for v, _desc in COST_RATE_PRESETS)


def _fmt_time(seconds: float) -> str:
    """把秒数格式化成 mm:ss.cc（游戏内时间，1 倍速等效）。"""
    if seconds < 0:
        seconds = 0.0
    m = int(seconds // 60)
    s = seconds - m * 60
    return '%02d:%05.2f' % (m, s)


_FONTS = {}


def _tkfont(spec):
    """按字号缓存 tkfont.Font —— 量文字宽度（截断、排版）都靠它。"""
    key = tuple(spec) if isinstance(spec, (list, tuple)) else spec
    if key not in _FONTS:
        _FONTS[key] = tkfont.Font(font=spec)
    return _FONTS[key]


def _elide(text: str, spec, max_px: int) -> str:
    """太长就截到 max_px 以内、尾巴挂个 …（窗口列表里那种一行 90 个字的名字）。"""
    f = _tkfont(spec)
    if f.measure(text) <= max_px:
        return text
    out = ''
    for ch in text:
        if f.measure(out + ch + '…') > max_px:
            break
        out += ch
    return out + '…'


def _drag_window(widget, top):
    """把「按住这里拖窗口」接到某个控件上。

    overrideredirect 之后系统那套拖动就没了，得自己接。注意只接 header 上那几个控件：
    接到整窗上会把画布里的拖框操作一起吃掉。Tk 的事件**不会**从子控件冒到父控件，
    所以 header 上每一个可见控件都得单独接一遍。
    """
    at = {}

    def press(e):
        at['x'] = e.x_root - top.winfo_x()
        at['y'] = e.y_root - top.winfo_y()

    def move(e):
        if 'x' in at:
            top.geometry('+%d+%d' % (e.x_root - at['x'], e.y_root - at['y']))

    widget.bind('<Button-1>', press)
    widget.bind('<B1-Motion>', move)
    widget.bind('<ButtonRelease-1>', lambda _e: at.clear())


def _place_dialog(top, root, dx=30, dy=70):
    """把二级窗口摆在面板右下角，并**夹进工作区**。

    为什么必须夹：实测本机工作区到 y=1528 就没了（下面是任务栏）。面板自己摆在
    y=1111~1520，二级窗口按「面板 + 70」摆就是 1181 起步 —— 一个 490 高的窗口下缘
    落到 1671，最下面那排键（读这个窗口 / 取消）整个压在任务栏底下，点都点不到。
    """
    top.update_idletasks()
    wx, wy, ww, wh = work_area()
    w = max(1, top.winfo_reqwidth())
    h = max(1, top.winfo_reqheight())
    # 先夹上界再夹下界（反过来会让「窗口比工作区还大」这种情况跑到屏幕外面去）
    x = max(wx + 8, min(root.winfo_rootx() + dx, wx + ww - w - 8))
    y = max(wy + 8, min(root.winfo_rooty() + dy, wy + wh - h - 8))
    top.geometry('+%d+%d' % (x, y))


def _dialog_header(top, title, on_close, on_hint=None, hint_text='? 完整说明'):
    """二级窗口统一 header：灰黑磨砂玻璃外壳 + 3px 状态色条 + 标题，右边 ? / ×。"""
    set_round_corners(top)
    set_round_corners_on_map(top)
    set_frosted_glass(top, border_color=GLASS_BORDER)
    try:
        top.attributes('-alpha', WINDOW_ALPHA)
    except tk.TclError:
        pass
    head = tk.Frame(top, bg=CARD)
    head.pack(fill='x')
    bar = tk.Frame(head, width=3, bg=ACCENT)
    bar.pack(side='left', fill='y')
    lab = tk.Label(head, text=title, bg=CARD, fg=UI_FG, font=(FONT_UI, 10, 'bold'), anchor='w')
    lab.pack(side='left', padx=(12, 0), pady=(7, 6))

    def mk(text, cmd, px):
        b = tk.Button(head, text=text, command=cmd, bg=CARD, fg=UI_DIM,
                      activebackground=CARD_HI, activeforeground=UI_FG, relief='flat',
                      bd=0, highlightthickness=0, cursor='hand2',
                      font=(FONT_UI, 10), padx=px, pady=1)
        b.bind('<Enter>', lambda _e: b.configure(bg=CARD_HI, fg=UI_FG))
        b.bind('<Leave>', lambda _e: b.configure(bg=CARD, fg=UI_DIM))
        return b

    grabbed = [head, bar, lab]
    close = mk('×', on_close, 10)
    close.pack(side='right', padx=(2, 8), pady=(5, 5))
    grabbed.append(close)
    if on_hint is not None:
        q = mk(hint_text, on_hint, 6)
        q.pack(side='right', padx=(2, 0), pady=(5, 5))
        grabbed.append(q)
    tk.Frame(top, height=1, bg=RULE_DIM).pack(fill='x')
    for w in grabbed:
        _drag_window(w, top)
    return head


class BoxPicker:
    """手动框选三个 ROI 的**取景器**：摆一帧画面当参照物，让用户对着它框。

    为什么不再用实时那条全屏半透明遮罩（MonitorApp.box_bar）：那是「蒙住屏幕、凭手感
    拖」的 —— 2560x1600 的画面缩到屏幕上，鼠标差 2 个像素就是 3~4 个逻辑帧的相位差。
    用户的原话是「手动截取不准确，需要参照物」，所以这里给三样：

        * 刻度尺：费用条的设计是「条槽宽 = 30 个逻辑帧」，参照图上把预测的条槽画成
          30 等分的橙尺 —— 对的是刻度，不是空气；
        * 放大镜：框那一块放大，红色实线是手动框的四条边，白色虚线是自动
          校准推测框；白块的左端压没压在红线上、白条在上下两条红线之间
          居没居中，一眼就能看出来；能按住拖动（看框外面）、滚轮局部放大、
          双击复位；
        * 最满的一帧：「跳到最满的一帧」让用户拿到白块右端 = 条槽右端的那
          一帧。（原来还有一个「吸附左端」按钮，用户 2026-10-11：「不要搞吸附功能了，
          实测下来一次没用过」—— 按钮和 boxpick.snap_box 一起删了）。

    2026-10-11 第二轮（用户：「暂停键倍速键也会截取不到，需要手动校准；最好加一个
    放大镜，放大部分画面方便对齐」）：

        * 目标从「只有费用条」扩到三个（费用条 / 暂停键 / 倍速键）。自动搜按钮失败时
          那两路以前**没有手工补救的路**（_no_buttons 一关就永远读不到），现在能自己钉；
        * 按钮**只能挪不能缩**：read_pause / read_speed 的判别条带是按 ROI 高度的**占比**
          取的（见 geometry.PAUSE_SHAPE_BAND / SPEED_DIGIT_BAND），尺寸一变条带就落到别
          的地方去，所以按钮框固定用 layout_for 算出的标称尺寸，拖动只改位置；
        * 两个按钮**联动**：游戏里它们都锚在客户区右上角、间距是常量，所以拖一个另一个
          用同一个位移跟着走（分别夹边界会让相对位置散开 = 等于把其中一个挪错）；
        * 放大镜跟着当前目标走：费用条看条带那几行，按钮看它的判别条带（同一条红线）。

    对象用完即弃（应用 / 取消 / Esc 都调 close），面板靠 on_apply(boxes) 拿结果 ——
    boxes 是 {目标名: Rect}，**用户没动过的按钮框不回传**，好让后端继续去自动搜。

    2026-10-11 第三轮（用户：「手动校准界面右边的放大图要可以自己移动，不然很难对准」）：
    右边那块放大图能按住拖动 —— 视窗可以从框里挪出去看周围，而框的边线照旧画着
    （见 boxpick.magnify 的 pan）。同一轮把「暂停键对齐看哪儿」写进了顶部那几行说明。
    2026-10-11 第四轮（用户：「费用条难以准确框选，加一个可移动的局部放大功能，
    查看上下左右是否对齐」）：放大图里**框的四条边一起画**（原来只有左右两条）——
    只标左右的话，上下对没对上只能猜；顺手修掉 pan=0 时右边那条画不出来（原来画在
    sx(x + w) 上，正好等于图宽，被越界判掉了）。

    2026-10-12 第五轮（用户：「框选调整成创建一个框去移动，在右侧的放大区调整框进行
    微调」＋「手动框选暂停键参考不明确，最好加一个暂停键的虚影方便对齐」）：

        * 左边那张图只负责**建框 / 挪框**（费用条拖一下画一个新框；按钮按住拖，那一对
          一起走）；对齐全挪进右边那块放大图；
        * 放大图里：**按住框的身子拖 = 挪框**（原来这里是平移视窗）、**按住某一条边拖
          = 只改那一条边**、Shift+拖 / 中键拖 = 挪视窗（看框外面）、滚轮 = 局部放大、
          双击 = 复位；
        * 原来那两行「±1 像素」微调按钮（左端 / 右端 / 整框 / 整块挪）**全删了** ——
          用户要的就是「在右侧放大区调整」，那一排按钮既占地方、又和放大图抢同一件事；
        * 暂停键多了两块**淡青色虚影**（boxpick.pause_ghost = 双竖条该长的地方）：
          它们跟着框走，和画面里真的 ❚❚ 重合就算对上了 —— 这就是「参考不明确」的答案。

    2026-10-12 第六轮（用户：「放大做的什么鬼，先在左侧原画面创建一个框，就像 Windows 的
    截图一样可以拖动框放大缩小移动，右侧为框内放大图，放大图下方可以微调px；暂停键无法
    手动框选」）：把上一轮那套「在放大图里拖框」整个撤掉，分工改成截图工具的样子 ——

        * 左边那张图：拖框里面 = 挪框、拖手柄 = 拉边 / 拉角、框外面拖 = 拉新框
          （框在画布上太薄时，那两条边上的**中点**手柄不拿出来 —— 四角照旧，见
          _live_handles：画的这一份和 _hit 认的这一份必须是同一个函数，画出来却抓不住
          比不画更糟）；
        * 右边放大图：只看（左键拖 = 挪视窗、滚轮 = 局部放大、双击 = 复位）；
        * 放大图下面加回两行 px 微调（左 / 右 / 上 / 下 ±1、整框 ←→↑↓）——
          和第 46 轮删掉的那两排不是一回事：那两排是**唯一**的微调入口（拖框还没做），
          现在拖框在左边、微调在放大图底下，各管一段；
        * 按钮那一对现在**可以拉大拉小**了（原来写死标称尺寸、只能挪）——
          判别条带是按框高的**占比**算的，所以「虚影和字形重合」这件事本身就是把框
          拉对尺寸的过程；右上角那一对依旧联动（拉一个另一个同样大小、同样的四个边差）；
        * 「暂停键无法手动框选」的真因：layout 说「画面里没有右上角按钮」时，这里原来把
          pause / speed 两个目标**直接收掉**（1x1 占位框不拿出来骗人），于是点了「暂停键」
          什么都不发生。现在照旧给框，起点按条槽宽推一份。

    2026-10-12 第七轮（用户：「暂停键是斜着的，虚影对不上」）：虚影从**正矩形**改成
    **平行四边形**（`boxpick.pause_ghost` 现在返回四个点的多边形，斜率
    `PAUSE_GHOST_SHEAR = 0.19`）。游戏画出来的 ❚❚ 本来就是斜切过的，正矩形不管怎么
    挪都有一半压在字形外面 —— 这正是用户看到的「对不上」。
    """

    # 放大图画布的内尺寸：画布控件是 560x190，留 2px 边框，真正画图的是 556x186。
    ZOOM_PANEL = (556, 186)

    def __init__(self, parent, fetch, frames: int, index: int, on_apply, on_note=None,
                 on_close=None):
        self.fetch = fetch                  # fetch(i) -> (灰度帧, 参考 layout)
        self.on_close = on_close            # 收尾回调（应用 / 取消 / Esc 都会走）
        self._closed = False
        self.frames = max(1, int(frames))
        self.on_apply = on_apply
        self.on_note = on_note or (lambda text, hold=3.0: None)
        self.index = max(0, min(int(index), self.frames - 1))
        self.frame = None
        self.guide = None
        self.boxes = {}                     # {目标名: Rect}（客户区坐标）
        self.target = ROI_ORDER[0]          # 当前在框哪一个
        self.dirty = set()                  # 用户真拖过的目标（没动过的不回传）
        self._grab = None                   # 左图按住：('new' / 'inside' / 'handle',
                                            #   哪条边, 按下那一刻的 (x, y), 框, 全部框)
        self._bg = None
        self._photo = {}
        self.scale = 1.0
        self.pan = [0.0, 0.0]               # 视窗相对**框中心**的偏移（见 boxpick.zoom_view）
        self.zoom = 1.0                     # 局部放大倍数（1 = 窗口就是整个框）
        self._zpan_from = None              # 按住放大图：挪视窗的起点

        top = tk.Toplevel(parent)
        self.top = top
        top.configure(bg=UI_BG)
        top.attributes('-topmost', True)
        top.overrideredirect(True)

        # 顶部（2026-10-13）：原来这儿挂着 12 行 / 681 字的总说明，还带着字面的 **。
        # 现在只留一行、跟着当前目标走，全文点右上角 ? 展开（内容一个字没删）。
        def toggle_help():
            if help_lab.winfo_manager():
                help_lab.pack_forget()
            else:
                help_lab.pack(fill='x', padx=10, pady=(6, 0), before=trow)

        _dialog_header(top, '框选 ROI', self.close, on_hint=toggle_help)
        hint = tk.Frame(top, bg=UI_BG)
        hint.pack(fill='x', padx=10, pady=(8, 0))
        self.lb_hint = tk.Label(hint, bg=UI_BG, fg=UI_DIM, font=(FONT_UI, 9),
                                justify='left', anchor='w',
                                text=PICKER_HINTS.get(self.target, ''))
        self.lb_hint.pack(side='left')
        help_lab = tk.Label(top, bg=UI_BG, fg=UI_FG, font=(FONT_UI, 9), justify='left',
                            anchor='w', text=PICKER_HELP)

        trow = tk.Frame(top, bg=UI_BG)
        trow.pack(fill='x', padx=10)
        tk.Label(trow, text='目标', bg=UI_BG, fg=UI_DIM, font=(FONT_UI, 9)).pack(side='left')
        self.tgt_btns = {}
        for name in ROI_ORDER:
            b = self._btn(trow, ROI_LABELS[name], None)
            b.configure(command=lambda n=name: self.set_target(n), padx=10)
            b.pack(side='left', padx=3)
            self.tgt_btns[name] = b

        mid = tk.Frame(top, bg=UI_BG)
        mid.pack(fill='both', expand=True, padx=10, pady=(6, 0))
        self.cv = tk.Canvas(mid, bg=SUNKEN, highlightthickness=0, cursor='crosshair',
                            width=640, height=400)
        self.cv.pack(side='left')
        side = tk.Frame(mid, bg=UI_BG)
        side.pack(side='left', padx=(8, 0), anchor='n')
        self.cv_zoom = tk.Canvas(side, bg=SUNKEN, highlightthickness=0, width=560, height=190)
        self.cv_zoom.pack(anchor='w')
        # 放大图下面那两行：px 级微调（用户 2026-10-12：「放大图下方可以微调px」）。
        nrow = tk.Frame(side, bg=UI_BG)
        nrow.pack(fill='x', pady=(6, 0))
        for label, kind, step in (('左 −1', 'l', -1), ('左 +1', 'l', 1),
                                  ('右 −1', 'r', -1), ('右 +1', 'r', 1),
                                  ('上 −1', 't', -1), ('上 +1', 't', 1),
                                  ('下 −1', 'b', -1), ('下 +1', 'b', 1)):
            self._btn(nrow, label,
                      lambda k=kind, s=step: self.nudge_edge(k, s)).pack(side='left', padx=1)
        mrow = tk.Frame(side, bg=UI_BG)
        mrow.pack(fill='x', pady=(2, 0))
        tk.Label(mrow, text='整框', bg=UI_BG, fg=UI_DIM,
                 font=(FONT_UI, 9)).pack(side='left')
        for label, dx, dy in (('←', -1, 0), ('→', 1, 0), ('↑', 0, -1), ('↓', 0, 1)):
            self._btn(mrow, label,
                      lambda a=dx, b=dy: self.nudge_move(a, b)).pack(side='left', padx=2)
        tk.Label(mrow, text='一次 1 个像素', bg=UI_BG, fg=FAINT,
                 font=(FONT_UI, 9)).pack(side='left', padx=6)
        # 读数用雅黑（雅黑的数字本来就是等宽的，两行照样对得齐）—— 全项目除了轴
        # 文本编辑器那一处，不再出现第三种字形。
        self.lb_read = tk.Label(side, text='', bg=UI_BG, fg=UI_FG, font=(FONT_UI, 10),
                                justify='left', anchor='w')
        self.lb_read.pack(fill='x', pady=(6, 0))

        frow = tk.Frame(top, bg=UI_BG)
        frow.pack(fill='x', padx=10, pady=(8, 0))
        if self.frames > 1:
            tk.Label(frow, text='参照帧', bg=UI_BG, fg=UI_DIM,
                     font=(FONT_UI, 9)).pack(side='left')
            self.sk = tk.Scale(frow, from_=0, to=self.frames - 1, orient='horizontal',
                               showvalue=0, bg=UI_BG, fg=UI_FG, troughcolor=SUNKEN, bd=0,
                               highlightthickness=0, sliderrelief='flat', resolution=1,
                               length=360, activebackground=RULE, font=(FONT_UI, 8))
            self.sk.set(self.index)
            self.sk.pack(side='left', padx=6)
            self.sk.bind('<ButtonRelease-1>', self._seek)
            self._btn(frow, '◀ 1 帧', lambda: self.load(self.index - 1)).pack(side='left', padx=2)
            self._btn(frow, '1 帧 ▶', lambda: self.load(self.index + 1)).pack(side='left', padx=2)
            self.lb_pos = tk.Label(frow, text='', bg=UI_BG, fg=UI_DIM, font=(FONT_UI, 9))
            self.lb_pos.pack(side='left', padx=6)

        # （这里原来有三排「±1 像素」微调按钮：2026-10-12 上午按用户要求删掉，改成在放大图
        #   里拖框；当天晚上用户说「放大做的什么鬼……放大图下方可以微调px」，于是它们回来
        #   了 —— 但搬到了**放大图下面**那一块，见 self.cv_zoom 后面那两行。）
        brow = tk.Frame(top, bg=UI_BG)
        brow.pack(fill='x', padx=10, pady=(6, 10))
        self.btn_ok = self._btn(brow, '用这些框（按框钉住 ROI）', self._apply,
                                style='primary')
        self.btn_ok.pack(side='left')
        self._btn(brow, '取消', self.close, style='ghost').pack(side='left', padx=6)

        self.cv.bind('<Button-1>', self._down)
        self.cv.bind('<B1-Motion>', self._drag)
        self.cv.bind('<ButtonRelease-1>', self._up)
        # 放大图：左键拖 = 挪视窗（看框外面）；滚轮 = 局部放大；双击 = 复位。
        self.cv_zoom.configure(cursor='fleur')
        self.cv_zoom.bind('<Button-1>', self._zdown)
        self.cv_zoom.bind('<B1-Motion>', self._zdrag)
        self.cv_zoom.bind('<ButtonRelease-1>', self._zup)
        self.cv_zoom.bind('<Leave>', self._zup)
        # Windows 上按住 Ctrl / Shift 滚会发带修饰键的那个序列，三个都绑到同一个处理上。
        for seq in ('<MouseWheel>', '<Control-MouseWheel>', '<Shift-MouseWheel>'):
            self.cv_zoom.bind(seq, self._wheel)
        self.cv_zoom.bind('<Double-Button-1>', self._zfit)
        # （原来这里绑着 <Escape> 关窗口 —— 2026-10-12 按用户要求删了，关窗口点「取消」
        #   或右上角的 ×。）
        top.protocol('WM_DELETE_WINDOW', self.close)

        self.load(self.index)

    # ---- 小部件 ----
    def _btn(self, parent, text, cmd, style='normal'):
        st = _btn_kw(style)
        st.pop('hover', None)
        return tk.Button(parent, text=text, command=cmd, bd=0, relief='flat',
                         font=(FONT_UI, 9), padx=6, pady=2, **st)

    # ---- 当前目标的框 ----
    @property
    def box(self):
        """当前目标的框 —— 微调 / 放大镜全部作用在它上面。"""
        return self.boxes.get(self.target)

    def set_target(self, name: str) -> None:
        """换一个要框的目标（三个 ROI 的名字见 ROI_ORDER）。"""
        if name not in ROI_ORDER or name not in self.boxes:
            return
        self.target = name
        # 顶部那一行提示跟着目标换（原来是一段跟谁都不贴的 12 行总说明）
        self.lb_hint.configure(text=PICKER_HINTS.get(name, ''))
        self.pan = [0.0, 0.0]               # 换目标 = 换一个视窗（别带着上一个的平移）
        self.zoom = 1.0
        self._sync_target_btns()
        self.redraw()

    def _sync_target_btns(self) -> None:
        """当前目标那个键反色（白底深字），其余是普通态。"""
        for name, b in self.tgt_btns.items():
            if name == self.target:
                b.configure(bg=RULE, fg=UI_BG)
            else:
                b.configure(bg=CARD_HI, fg=UI_FG)


    # ---- 载入一帧参照图 ----
    def load(self, i):
        i = max(0, min(int(i), self.frames - 1))
        try:
            frame, guide = self.fetch(i)
        except Exception as exc:                        # noqa: BLE001
            self.on_note('取参照帧失败：%s' % exc)
            return
        self.index = i
        self.frame = frame
        self.guide = guide
        h, w = frame.shape[:2]
        # 左图是「找位置」用的，真正对齐在右边放大图 —— 0.55 倍（本机 1408x880）把
        # 窗口顶到 1996x1366（屏幕 78%x85%），收到的 0.40 倍够看清条槽在哪。
        max_w = max(420, int(self.top.winfo_screenwidth() * 0.40))
        max_h = max(280, int(self.top.winfo_screenheight() * 0.40))
        self.scale = min(1.0, max_w / float(w), max_h / float(h))
        img = boxpick.guide_image(frame, guide)
        if self.scale < 1.0:
            img = img.resize((max(1, int(w * self.scale)), max(1, int(h * self.scale))),
                             Image.BILINEAR)
        self._bg = ImageTk.PhotoImage(img)
        self.cv.configure(width=img.width, height=img.height)
        self.cv.delete('all')
        self.cv.create_image(0, 0, anchor='nw', image=self._bg)
        if not self.boxes:
            # 三个框都从预测位置起步：对上了就直接用，没对上就在它附近拖 —— 总比从零开始强
            self.boxes = {
                'bar': Rect(int(guide.bar.x), int(guide.bar.y) - 4, int(guide.bar.w), 25),
                'pause': guide.pause,
                'speed': guide.speed,
            }
            if not guide.buttons_visible:
                # 这份 layout 认定「画面里没有右上角按钮」（校准表里就是关着的，或者画面
                # 被裁过）：可用户**正是**为这种情况才要手动框。以前这里把两个目标直接
                # 收掉，于是「暂停键」那个键点了没反应（用户 2026-10-12：「暂停键无法
                # 手动框选」）。现在照旧给他框，起点按**条槽宽**推一份。
                pb, sb = self._guess_buttons(guide.bar)
                if pb is not None:
                    self.boxes['pause'], self.boxes['speed'] = pb, sb

            self.pan = [0.0, 0.0]
            self.zoom = 1.0
        if self.target not in self.boxes:
            self.target = 'bar'
        if hasattr(self, 'lb_pos'):
            self.sk.set(self.index)
            self.lb_pos.configure(text='第 %d / %d 帧' % (self.index, self.frames - 1))
        self._sync_target_btns()
        self.redraw()

    def _seek(self, _event=None):
        self.load(self.sk.get())

    def _guess_buttons(self, bar):
        """读不到右上角按钮时，按**条槽宽**推一份按钮框当起点。

        推出来的尺寸和位置都是猜的（正是自动那套没成功才走到这儿），所以只是**起点** ——
        用户自己拉着虚影去对字形（见 _draw_zoom 的 ghost）。
        """
        try:
            _client, _off, lay = layout_from_bar_box(self._frame_size(), bar)
        except Exception:                       # noqa: BLE001
            return (None, None)
        return (lay.pause, lay.speed)


    # ---- 画 ----
    def _to_img(self, x, y):
        return int(x / self.scale), int(y / self.scale)

    def _band_rows(self, r):
        """这个目标真正被读取的那几行（画面绝对行号）—— 放大镜上的红线画在它们上面。"""
        if self.target == 'bar':
            # 读的时候条 ROI 是**框正中间**那 17 行（见 geometry.layout_from_bar_box），
            # 所以这里必须按同一口径算 —— 蓝线画在别的地方会把用户带偏。
            a, b = boxpick.band_rows_of(r)
            return (r.y + a, r.y + b)
        frac = PAUSE_SHAPE_BAND if self.target == 'pause' else SPEED_DIGIT_BAND
        a, b = r.band_rows(*frac)
        return (r.y + a, r.y + b)

    def redraw(self):
        self.cv.delete('box')
        if self.frame is None or not self.boxes:
            return
        for name in ROI_ORDER:
            r = self.boxes.get(name)
            if r is None:
                continue
            on = name == self.target
            x0, y0 = int(r.x * self.scale), int(r.y * self.scale)
            x1, y1 = int((r.x + r.w) * self.scale), int((r.y + r.h) * self.scale)
            # 三个手动框统一红色：当前目标实线 + 八个手柄，其余目标用暗红虚线，
            # 既看得出「都是手动框」，又分得清正在调哪一个。
            style = {'outline': '#ff4646', 'width': 2}
            if not on:
                style = {'outline': '#b83232', 'width': 1, 'dash': (4, 3)}
            self.cv.create_rectangle(x0, y0, x1, y1, tags='box', **style)
            if on:
                self.cv.create_line(x0, y0, x0, y1, fill='#ff4646', width=2, tags='box')
                self.cv.create_line(x1, y0, x1, y1, fill='#ff4646', width=2, tags='box')
                for hx, hy in self._live_handles(r).values():
                    self.cv.create_rectangle(hx - self.HANDLE_PX, hy - self.HANDLE_PX,
                                             hx + self.HANDLE_PX, hy + self.HANDLE_PX,
                                             outline='#ffffff', tags='box')
        self.lb_read.configure(text=self._read_text())
        ok = self._valid()
        self.btn_ok.configure(state='normal' if ok else 'disabled',
                              bg=PRIMARY if ok else CARD, fg=UI_BG if ok else FAINT)
        self._draw_zoom()


    def _read_text(self):
        r = self.box
        if r is None:
            return ''
        head = '%s  x=%d y=%d  宽 %d 高 %d' % (ROI_LABELS.get(self.target, self.target),
                                              r.x, r.y, r.w, r.h)
        if self.target == 'bar':
            return (head + '\n条带行 %d..%d ｜ 每逻辑帧 %.2f px（宽 / 30）'
                    % (r.y + BAR_BAND_TOP, r.y + BAR_BAND_BOTTOM - 1, r.w / 30.0))
        a, b = self._band_rows(r)
        return (head + '\n取样条带 第 %d..%d 行（ROI 内，读取只用这几行）'
                % (a - r.y, b - r.y))

    def _valid(self):
        r = self.box
        if self.frame is None or r is None:
            return False
        h, w = self.frame.shape[:2]
        if r.x < 0 or r.y < 0 or r.x + r.w > w or r.y + r.h > h:
            return False
        return r.w >= 20 if self.target == 'bar' else r.w >= 8

    def _draw_zoom(self):
        r = self.box
        if r is None:
            return
        # 暂停键：淡青虚影（双竖条该长的地方）+ 条带整条填一层淡色（用户 2026-10-12：
        # 「暂停键参考不明确」—— 两条 1px 的蓝线要回答「字的顶边压在线的哪一侧」太容易
        # 看错，一条带的上沿就没这个歧义）；费用条不需要，那两条线本来就压在看得见的
        # 白块上。
        pause = self.target == 'pause'
        img = boxpick.magnify(self.frame, r, panel=self.ZOOM_PANEL,
                              layout=self.guide,
                              band=self._band_rows(r), pan=self.pan, zoom=self.zoom,
                              ghost=boxpick.pause_ghost(r) if pause else (),
                              band_fill=pause)
        self._photo['zoom'] = ImageTk.PhotoImage(img)
        self.cv_zoom.delete('all')
        self.cv_zoom.create_image(0, 0, anchor='nw', image=self._photo['zoom'])

    # ---- 放大图看哪儿：视窗一直跟着框（用户 2026-10-15：「移动框时放大小窗反向
    # 移动，应该和框同方向移动」）----
    #
    # pan 是「视窗相对**框中心**的偏移」（画面像素，见 boxpick.zoom_view / pan_of_view）：
    # 挪框的时候视窗跟着一起走，放大图里那四条彩线**待在原地**，动的是底下的画面 ——
    # 这就是「同方向」。上一版把 pan 定义成「视窗相对框左上角」，又在挪框时反向补同样多
    # （`_pan_carry`），于是视窗钉死在**同一块画面**上、彩线在框底下乱跑，用户看到的就是
    # 「反向移动」。同一轮里「放大图固定成某个比例」（那会儿视窗尺寸被冻在打开取景器那一刻
    # 的框上）也一起没了：现在视窗的形状跟着框走，见 boxpick.fit_panel。
    def _zoom_lo(self):
        """现在能缩到多小：缩到底 = 整幅画面装进面板（见 boxpick.zoom_floor）。"""
        r = self.box
        if r is None or self.frame is None:
            return self.ZOOM_MIN
        return boxpick.zoom_floor(r, self._frame_size(), self.ZOOM_PANEL)

    # ---- 放大图：只看 + 挪视窗 / 滚轮局部放大 / 双击复位 ----
    #
    # 用户 2026-10-12：「放大做的什么鬼」—— 上一轮把「拖框」放进了放大图（拖身子挪框、
    # 拖边改边），结果在放大图里随便一拖，框就跑到别处去了。现在分工摆清楚：
    #     左边那张图   = 建框 / 挪框 / 拉边（Windows 截图那套）
    #     右边放大图   = 只看；左键拖 = 挪视窗（看框外面）、滚轮 = 局部放大、双击 = 复位
    #     放大图下面两行 = 一次 1 个像素的微调
    def _zdown(self, event):
        if self.box is None:
            return
        self._zpan_from = (event.x, event.y, self.pan[0], self.pan[1])

    def _zdrag(self, event):
        self._pan_drag(event)

    def _zup(self, _event=None):
        self._zpan_from = None

    def _pan_drag(self, event):
        """挪视窗：画面跟着手走（鼠标往右拖，那块画面也往右走 = 视窗往左）。"""
        r = self.box
        if self._zpan_from is None or r is None:
            return
        ox, oy, px, py = self._zpan_from
        # 除数必须是放大镜**真正在用**的那个倍数：缩到底时视窗比画面还大，会被裁掉一截，
        # 而 zoom_scale 算的是没裁的那份（见 boxpick.zoom_view）。
        _vx, _vy, _vw, _vh, k, _ky = boxpick.zoom_view(r, self.ZOOM_PANEL, self.pan,
                                                       self.zoom, self._frame_size())
        self.pan = [px - (event.x - ox) / k, py - (event.y - oy) / k]
        self._pan_clamp()
        self._draw_zoom()


    # ---- 放大图：滚轮 = 局部放大（用户：「做局部放大！类似 ctrl+滚轮 的还是框选放大都行」）----
    ZOOM_STEP = 1.25                        # 一格滚轮的倍数
    ZOOM_MIN = boxpick.ZOOM_MIN             # 绝对下限（实际下限看 _zoom_lo）
    ZOOM_MAX = boxpick.ZOOM_MAX

    def _wheel(self, event):
        """滚轮一格 = 放大 / 缩小一档（ctrl+滚轮 / shift+滚轮 走同一条路，见上面的 bind）。

        往上滚 = 放大、往下滚 = 缩小，缩到 `_zoom_lo()` 为止（缩到底 = 整幅画面，见
        boxpick.zoom_floor）；缩放中心 = 鼠标底下那一点（见 _zoom_at）。
        """
        if getattr(event, 'delta', 0) == 0:
            return
        step = self.ZOOM_STEP if event.delta > 0 else 1.0 / self.ZOOM_STEP
        self._zoom_at(step, event.x, event.y)

    def _zoom_at(self, factor, cx, cy):
        """缩放，并且**盯着鼠标底下那一点**缩（用户 2026-10-13：「放大鼠标单击的地方」）。

        为什么要盯住鼠标：放大图里差几个像素就是「框偏了」，用户是对着「白条左端」那个
        具体位置放大的 —— 放大之后它还在鼠标底下，就不用重新找、也不用再拖一次。

        **光标必须压在图上**：放大图（＝视窗 x 倍数）比画布小，右边 / 下面空着几十到
        一百多像素。在空处滚轮时，光标底下根本没有画面点 —— 拿那个「点」当锚点，算出来的
        视窗整个往框的左上角跑（画面上看就是「跟着框走、很乱」，用户同一句里报的正是这个）。
        所以先把 (cx, cy) 夹进**图**里：在空处滚 = 锚在离光标最近的那条图边，图不会乱走。
        """
        r = self.box
        if r is None or self.frame is None:
            return
        size = self._frame_size()
        vx, vy, vw, vh, k, _ky = boxpick.zoom_view(r, self.ZOOM_PANEL, self.pan,
                                                   self.zoom, size)
        cx = min(max(int(round(cx)), 0), max(0, int(round(vw * k)) - 1))    # 夹进图里
        cy = min(max(int(round(cy)), 0), max(0, int(round(vh * k)) - 1))
        fx, fy = vx + cx / k, vy + cy / k                    # 光标底下那个画面点
        self.zoom = boxpick.clamp_zoom(self.zoom * factor, self._zoom_lo(), self.ZOOM_MAX)
        _vx, _vy, vw2, vh2, k2, _k2 = boxpick.zoom_view(r, self.ZOOM_PANEL, self.pan,
                                                        self.zoom, size)
        # 缩完图可能变窄（视窗小了），那一列放不下就退到图里最近的一列 —— 锚点照样在
        # 图上，只是不再正好压在光标底下（差得最多就是空出来的那几列）。
        ax = min(cx, max(0, int(round(vw2 * k2)) - 1))
        ay = min(cy, max(0, int(round(vh2 * k2)) - 1))
        # 反推 pan（口径见 boxpick.pan_of_view）：让锚点 (fx, fy) 正好落在放大图的 (ax, ay)。
        self.pan = boxpick.pan_of_view(r, self.ZOOM_PANEL, self.zoom,
                                       fx - ax / k2, fy - ay / k2)
        self._pan_clamp()
        self.redraw()

    def _zfit(self, _event=None):
        """双击 = 回到「就是框里」（缩放和平移一起复位）。"""
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self.redraw()

    def _pan_clamp(self):
        """把 pan 夹进「视窗还在画面里」的范围。

        为什么不留给 magnify 夹：那里夹的是**画的时候**用的 vx/vy，pan 自己会越走越远 ——
        拖出去一大截再往回拖，要先「空拖」同样距离才动，手感像卡住。

        视窗多大必须跟放大镜**完全一致**（zoom > 1 时视窗比框小），所以这里把 pan 交给
        `boxpick.zoom_view`（它负责夹）再把夹完的结果读回来 —— 各算一份上下界最容易在
        缩放之后对不上。
        """
        r = self.box
        if r is None or self.frame is None:
            self.pan = [0.0, 0.0]
            return
        vx, vy = boxpick.zoom_view(r, self.ZOOM_PANEL, self.pan, self.zoom,
                                   self._frame_size())[:2]
        # 夹完的视窗得用 pan_of_view 反读回 pan（口径是「相对框中心」，不是相对框左上角）：
        # 各算一份最容易在缩放之后对不上，差 1 像素就是「越拖越偏」。
        self.pan = boxpick.pan_of_view(r, self.ZOOM_PANEL, self.zoom, vx, vy)

    # ---- 左边那张图：建框 / 挪框 / 拉边（Windows 截图那套） ----
    #
    # 用户 2026-10-12：「先在左侧原画面创建一个框，就像 Windows 的截图一样可以拖动框放大
    # 缩小移动」。所以这里只做截图工具那三件事：
    #     按在**手柄**上 -> 拉那一条边 / 那个角（八个手柄）
    #     按在框**里面** -> 整块挪
    #     按在框**外面** -> 拉一个新框（橡皮筋）
    # 位移一律**相对按下那一刻**算（见 boxpick.resize_box）：逐拍累加会攒下每一步的取整
    # 误差，手抖一下再抖回来框就回不到原位 —— 而这是「对 1 个像素」的活儿（6px = 1 帧）。
    #
    # 中点手柄什么时候不认：框在某个方向上太薄（费用条那个 25px 高的框缩到画布上只有
    # 9px）时，那条边上的中点会挤在角手柄上 —— 那一对中点就不认。**四角永远认**：Windows
    # 截图那套里四个角是最主要的手势，而角手柄落在两个方向的两条线上，不会跟谁抢。
    HANDLE_PX = 3                   # 手柄方块的半边长（画布像素）
    EDGE_PX = 3                     # 压在边线上（没正好压住方块）也算抓住了那条边

    def _handle_pts(self, r):
        """当前目标那个框的八个手柄在画布上的位置（四角 + 四边中点）。"""
        x0, y0 = int(r.x * self.scale), int(r.y * self.scale)
        x1, y1 = int((r.x + r.w) * self.scale), int((r.y + r.h) * self.scale)
        mx, my = (x0 + x1) // 2, (y0 + y1) // 2
        return {'tl': (x0, y0), 't': (mx, y0), 'tr': (x1, y0), 'r': (x1, my),
                'br': (x1, y1), 'b': (mx, y1), 'bl': (x0, y1), 'l': (x0, my)}

    def _live_handles(self, r):
        """这个框上**既画得出来、又按得住**的那几个手柄（四角 + 认得出的中点）。

        为什么画的这一份和 _hit 认的这一份必须是一个函数：画出来却抓不住比不画更糟 ——
        用户按住那个白方块往外拖，框一动不动，又回到「放大做的什么鬼」。
        """
        x0, y0 = int(r.x * self.scale), int(r.y * self.scale)
        x1, y1 = int((r.x + r.w) * self.scale), int((r.y + r.h) * self.scale)
        tall = (y1 - y0) > 4 * self.EDGE_PX
        wide = (x1 - x0) > 4 * self.EDGE_PX
        out = {}
        for kind, pt in self._handle_pts(r).items():
            if kind in ('t', 'b') and not tall:
                continue
            if kind in ('l', 'r') and not wide:
                continue
            out[kind] = pt
        return out

    def _hit(self, x, y):
        """左键按在画布上的哪儿 -> ('handle', 哪条边) / ('inside', None) / ('new', None)。"""
        r = self.box
        if r is None:
            return ('new', None)
        x0, y0 = int(r.x * self.scale), int(r.y * self.scale)
        x1, y1 = int((r.x + r.w) * self.scale), int((r.y + r.h) * self.scale)
        tall = (y1 - y0) > 4 * self.EDGE_PX
        wide = (x1 - x0) > 4 * self.EDGE_PX
        for kind, (hx, hy) in self._live_handles(r).items():
            if abs(x - hx) <= self.HANDLE_PX and abs(y - hy) <= self.HANDLE_PX:
                return ('handle', kind)
        if not (x0 - self.EDGE_PX <= x <= x1 + self.EDGE_PX
                and y0 - self.EDGE_PX <= y <= y1 + self.EDGE_PX):
            return ('new', None)
        near_t = tall and abs(y - y0) <= self.EDGE_PX
        near_b = tall and abs(y - y1) <= self.EDGE_PX
        near_l = wide and abs(x - x0) <= self.EDGE_PX
        near_r = wide and abs(x - x1) <= self.EDGE_PX
        if near_t or near_b or near_l or near_r:
            kind = (('t' if near_t else 'b') if (near_t or near_b) else '')
            kind += (('l' if near_l else 'r') if (near_l or near_r) else '')
            return ('handle', kind)
        return ('inside', None)

    def _min_w(self) -> int:
        """这个目标允许的最小宽（费用条的框要够宽，按钮小得多）。"""
        return self.MIN_W if self.target == 'bar' else self.BTN_MIN

    def _min_h(self) -> int:
        return self.MIN_H if self.target == 'bar' else self.BTN_MIN

    def _down(self, event):
        what, kind = self._hit(event.x, event.y)
        self._grab = (what, kind, self._to_img(event.x, event.y), self.box,
                      dict(self.boxes))
        if what == 'new':
            self.pan = [0.0, 0.0]           # 拉新框 = 重新对准，视窗回到「就是框里」
            self.zoom = 1.0

    def _drag(self, event):
        if self._grab is None:
            return
        what, kind, start, was, was_all = self._grab
        if was is None:
            return
        ix, iy = self._to_img(event.x, event.y)
        ox, oy = start
        if what == 'new':
            h, w = self.frame.shape[:2]
            x0, x1 = sorted((max(0, min(ox, w - 1)), max(0, min(ix, w - 1))))
            y0, y1 = sorted((max(0, min(oy, h - 1)), max(0, min(iy, h - 1))))
            new = Rect(x0, y0, max(2, x1 - x0), max(2, y1 - y0))
        else:
            new = boxpick.resize_box(was, 'move' if what == 'inside' else kind,
                                     ix - ox, iy - oy, self._frame_size(),
                                     self._min_w(), self._min_h())
        if new == was:
            return
        self._set_boxes(was_all, new)
        # 不补 pan：视窗是「相对框中心」定的，框挪到哪儿放大图就跟到哪儿（第 55 轮用户：
        # 「移动框时放大小窗反向移动，应该和框同方向移动」）。
        self.redraw()

    def _up(self, _event=None):
        self._grab = None

    def _set_boxes(self, was_all, new):
        """把新框写回去；右上角那一对**联动**（拉边 / 挪块都搬同样的四个边差）。"""
        names = ('pause', 'speed') if self.target in ('pause', 'speed') else (self.target,)
        self.boxes = boxpick.mirror_resize(was_all, self.target, new, self._frame_size(),
                                           names=names, min_w=self._min_w(),
                                           min_h=self._min_h())
        self.dirty.update(n for n in names if n in self.boxes)

    # ---- 放大图下面那两行：px 级微调 ----
    # 用户 2026-10-12：「放大图下方可以微调px」。走的和拖框**同一套**几何
    # （boxpick.resize_box），一次一拍 1 个像素 —— 对付的就是「红线和白块左端差 1~2px」。
    def nudge_edge(self, kind: str, step: int):
        """只动一条边：'l' / 'r' 动横的，'t' / 'b' 动竖的。"""
        self._nudge(kind, step if kind in ('l', 'r') else 0,
                    step if kind in ('t', 'b') else 0)

    def nudge_move(self, dx: int, dy: int):
        """整块挪 1 个像素。"""
        self._nudge('move', dx, dy)

    def _nudge(self, kind: str, dx: int, dy: int):
        was = self.box
        if was is None:
            return
        new = boxpick.resize_box(was, kind, dx, dy, self._frame_size(),
                                 self._min_w(), self._min_h())
        if new == was:
            return
        self._set_boxes(dict(self.boxes), new)
        self.redraw()

    def _frame_size(self):
        h, w = self.frame.shape[:2]
        return (w, h)

    # 框能拉到多小。为什么非要有像素级微调（而不是光靠拖）：参照图按窗口大小缩过
    # （2560 宽的录屏放进 1280 的窗口只有 0.5 倍），鼠标拖出来天生差 1~2 个画面像素，
    # 而「一费 30 帧」的相位对 1px 都敏感（6px = 1 帧）—— 所以拖完还要能在放大图下面
    # 一个像素一个像素地抠，抠的时候红色框线在白块的哪一侧看得清清楚楚。
    MIN_W = 20                      # 费用条的框：条槽 30 帧、每帧 6px，20px 以下没意义
    MIN_H = 3
    BTN_MIN = 8                     # 按钮小得多，能拉到的下限也小

    # ---- 收尾 ----
    def _apply(self):
        if not self.boxes:
            return
        # 费用条那一根**总是**交回去（它就是取景器的正题：位置以参照图上的框为准，
        # 哪怕用户一个像素都没动）；按钮只在用户真拖过时才交 —— 没动过说明「预测的位置
        # 看着还行」，那就让后端照旧按模板去搜（搜出来的和预测的往往不是一回事，
        # 不该拿一份没人验过的预测把它盖掉）。
        boxes = {n: r for n, r in self.boxes.items() if n == 'bar' or n in self.dirty}
        box = boxes.get('bar')
        self.close()
        self.on_apply(box if len(boxes) == 1 else boxes)

    def close(self):
        """关掉取景器（应用 / 取消 / Esc / 右上角 × 都走这里）。

        为什么要有 on_close 回调：这个对象是「用完即弃」的，而**取消**这条路不经过
        on_apply —— 面板那边的 self._picker 就永远不是 None 了，于是「手动校准」以后
        点了什么都不发生（用户报的「手动校准点取消后有时会无法再次手动校准」）。
        所以收尾统一走 on_close，让面板把那个引用清掉。
        幂等：应用那条路是先 close() 再 on_apply()，不能回调两次。
        """
        if self._closed:
            return
        self._closed = True
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        if self.on_close is not None:
            self.on_close()


class MonitorApp:
    # 面板宽度（**收起和展开是同一个宽度**，2026-10-11 按用户要求）。
    # 用户原话：「展开是向上展开，展开后的宽度不变」—— 所以展开只长高、
    # 不长宽，且窗口的**下边缘钉在原地**往上顶（见 _place）。展开区里所有会宽
    # 的东西都得收进这个宽度：刻度表画布 = 内宽（COLLAPSED_W - 20）、ROI 预览画布按可用宽
    # 实时算（_fit_preview_canvas）、长句子全给 wraplength（_set_wraps）。
    # 470 是照看板批注从 560 收下来的：要「尽量和游戏里显示费用的
    # 那个框差不多大」。
    COLLAPSED_W = 470
    # 右侧拖拽缩放的范围。320 是实测下限：大数字行要约 291px、控制行约 282px，
    # 320 再留一点呼吸空间，帧号和「开始 / 暂停」都不会被裁掉。
    MIN_PANEL_W = 320
    MAX_PANEL_W = 640

    def __init__(self, monitor: LiveMonitor, *, calib_path: str = 'layout_calib.json',
                 settings_path: str = 'cost_rate.json', poll_ms: int = 8,
                 timeline_path: str = None, timeline_text: str = None,
                 templates=None):
        # poll_ms 是**面板重绘**的周期，不是采样周期（采样在 live.py 的线程里独立跑）。
        # 游戏 1 倍速下每秒走 30 个逻辑帧，面板必须显著快过 30 Hz，数字才会每拍只
        # 变化 0 或 1；慢了就会一次跳 2 帧，看着像「漏帧」（而帧操一次只推 1 帧，
        # 看着又是对的 —— 用户最早的反馈正是「一帧一帧过是对的、1 倍速下像在漏帧」）。
        #
        # 16 这个旧值是错的，因为 Windows 的定时器粒度是 **15.6 ms**：tkinter 的
        # after(n) 实际落在 ceil(n / 15.6) x 15.6 上。n=16 比 15.6 大一丁点，于是被抬到
        # 31.2 ms —— 实测面板 32.8 Hz，刚好压在 33.3 ms（1 倍速下一逻辑帧的显示时长）
        # 上，还是偶尔跳 2 帧。降到 8 之后实测周期 15.55 ms（64 Hz），翻了一倍。
        # 关键规律：**只要 n 跨过 15.6，周期就翻倍**，所以别往回调大。
        #
        # 实测（--demo-axis，真实 Tk 主循环，6 秒，取每次 _tick 的挂钟间隔中位数）：
        #     n=4  -> 15.53 ms (64.4 Hz)      n=8  -> 15.55 ms (64.3 Hz)
        #     n=16 -> 30.53 ms (32.8 Hz)      n=33 -> 46.65 ms (21.4 Hz)
        # 再往上就是被「整窗口重绘约 14.7 ms」卡住的上限，调 n 已经没用。
        # CPU 代价很小：n=16 约占一个核的 5%，n=8 约 13%。
        self.monitor = monitor
        # 实时那条链路整个留着：读窗口时把它停掉，点「切回实时」原样接回来
        # （LiveMonitor.start 会重新起线程，窗口由它自己每拍重新找，不用重建对象）。
        self.live_monitor = monitor
        self._src_kind = 'live'                 # 'live' / 'window'
        # 用户已经选了「窗口」但后台还在校准时，按钮先显示目标模式（窗口）。
        # 校准失败 / 取消选择时清掉，回到真正在用的那一侧（见 _sync_ctrl_row）。
        self._src_pending = None                # None / 'window'
        # ---- 读窗口（window.py 那条链路）----
        self._window_win = None                 # 选中的目标窗口（win32.WindowInfo）
        self._window_src = None                 # 校准好的 WindowSource（关掉要 close）
        self._window_busy = False               # 后台在校准窗口
        self._window_stage = ('align', -1.0, '')
        self._window_result = None              # (src 或 None, 异常或 None, 窗口, 提示)
        # 计数该不该在跑（看门狗靠它区分「用户主动停的」和「线程死了」）。
        # 2026-10-11 初值改成 False：面板起来是**待命**态（主按钮写「开始」）。
        # 以前 run_monitor 一进来就 start()，而这里又是 True，于是
        # 主按钮一上来就是「暂停」——「开始」那个态根本没机会出现
        # （用户原话「现在根本没有开始键」）。
        # 现在两条链路一样：点了才开始（读窗口那条本来就是）。
        self._counting_started = False
        self._pinned_hwnd = None                # 被我们钉到最上层的窗口（切走时还回去）
        self._pin_at = 0.0                      # 上次重新钉置顶的时刻（见 _keep_pin）
        self._full_ticks = 0                    # 满费格式还要多印几拍（见 _tick_body）
        self._roi_hits_logged = ()              # 上一拍压住的 ROI（只印控制台，不铺界面）
        self._res_warn_logged = ''              # 上一条 res.warn（变化时才印，免得每拍刷屏）
        self._picker = None                     # 参照图取景器（BoxPicker，框选费用条用）
        # 倍速模板（read_speed 认 1X / 2X 数字笔画用）。run_monitor 会把它传进来；
        # 没传就自己从 templates/ 读一份（面板单独当库用时也能起来）。
        if templates is None:
            from .cli import DEFAULT_TEMPLATES, load_templates
            templates = load_templates(DEFAULT_TEMPLATES)
        self.templates = list(templates)
        self.calib_path = calib_path
        # 回费速率写回这个文件（改档时）；局内负费已改成**一直开着**（见负费那段注释）
        # ——不再写回去，也不再读。negative_mode 只是为了读图时打印「减号 run/thr」那条证据。
        self.settings_path = settings_path
        self.negative_mode = parse_negative(getattr(monitor, 'negative_mode', 'auto'))
        self.poll_ms = poll_ms
        self.deltas = {k: [0, 0, 0, 0] for k in ROI_ORDER}
        self.calib_scale = None
        self.target = 'bar'
        self._tick_times = []      # 面板重绘的实测速率（见 _tick_body）
        self.overlay = None
        self._photos = {}
        # 打轴器：prompter 只管「当前帧号 -> 该看哪条轴」，这里只管画
        self.prompter = Teleprompter()
        self._timeline_path = None      # 当前轴来自哪个 md 文件；None = 来自面板输入框
        self._rate_custom_open = False  # 「自定义」那一截现在是铺着还是收着（见 53 节）
        self._panel_w = self.COLLAPSED_W  # 用户拖右边缘后的当前面板宽度
        # 采样线程的存活看门狗（见 _tick_body）：盯 stats.ticks 这个心跳。
        self._last_ticks = -1
        self._stall_since = 0.0
        self._stall_logged = False              # 「采样已停」只在进入故障时印一次控制台
        # 刻度表的几何和配色。布局数学全在 akframe.scale 里（tools/check_scale.py
        # 能脱离界面把它验一遍），这里只负责照着自己画。
        # px_per_frame 由「固定跨度」反算：150 帧正好铺满 280px 高
        # （2026-10-11 起固定，没有缩放档了）。
        # 画布宽 = 面板内宽（2026-10-13）：以前写死 420，展开态右边空着 32px、画布
        # 离面板右缘只剩 42px 的那条「副产物」。改成 COLLAPSED_W - 20（两侧 padx 10）
        # 之后刻度区正好铺满 —— 不能再跟着 _refit 算出来的 w 走，那会自激
        # （w -> 画布 -> reqw -> w，实测顶到 609，见 _refit）。
        # ---- 灰黑磨砂设置 + 定时精度 + 轴文件库 ----
        set_timer_resolution(1)
        prefs = load_ui_prefs(self.settings_path)
        self._scale_font_size = int(prefs['scale_font_size'])
        self._editor_font_size = int(prefs['editor_font_size'])
        self._window_alpha = float(prefs['window_alpha'])
        self.timeline_store = TimelineStore(self._maps_dir())
        self._smooth_frame_f: float | None = None
        self._smooth_last_t: float = 0.0
        self._smooth_target_f: float | None = None
        self._smooth_running: bool = False
        self._smooth_rate_fps: float = 0.0

        self.scale_geom = ScaleGeom(
            width=self._panel_w - 22, height=SCALE_HEIGHT,
            px_per_frame=SCALE_HEIGHT / SCALE_SPAN_FRAMES,
        ).with_font_size(self._scale_font_size)
        self.scale_theme = Theme()
        self._prom_state = None
        self._axis_win = None
        self._axis_dlg = None
        self.txt_axis = None
        self._axis_text = AXIS_HINT
        # 刻度表本体是**一张 PIL 图**（akframe.scale_render），下面这两个是它贴到
        # Canvas 上的那一个图元和那一份 PhotoImage —— 必须留引用，否则会被回收成空白。
        self._scale_item = None
        self._scale_photo = None
        self._scale_drawn_w = None
        # 上一张图是「由什么状态算出来的」（见 _redraw_scale）—— 一样就不再重画。
        self._scale_key = None
        # 每个 Label 上一次写进去的 (文本, 颜色)。见 _set_text —— 面板每 8ms 刷一拍，
        # 内容没变还去 configure 的话光这一项就吃掉十几毫秒（实测 150% DPI 下一次 Tk
        # configure 平均 0.8ms），事件循环被塞满，拖窗口就一顿一顿的。
        self._memo = {}
        self._note_hold = 0.0           # 提示行的保留截止时刻（见 _set_note）
        self._rule_need = None          # 上一拍大数字那一格的预留宽（见 _sync_rule）
        self._load_calib()

        # 两态尺寸缓存：key -> (宽, 高)。见 _refit 上面的说明。
        self._fit_cache = {}
        self.root = make_root()
        self.root.title('AFC')
        # 任务栏 / Alt+Tab 用 AFC 自己的图标；打包后从 exe 旁边的 assets 里取，
        # 开发时从仓库根目录取。取不到就退回 Tk 默认图标，不影响功能。
        try:
            icon = os.path.join(app_dir(), 'assets', 'logo', 'afc', 'afc.ico')
            if not os.path.exists(icon):
                icon = os.path.join(getattr(sys, '_MEIPASS', ''), 'assets', 'logo', 'afc', 'afc.ico')
            if os.path.exists(icon):
                self.root.iconbitmap(default=icon)
        except Exception:
            pass
        self.root.configure(bg=UI_BG, highlightthickness=1, highlightbackground=GLASS_BORDER)
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        try:
            self.root.attributes('-alpha', self._window_alpha)
        except tk.TclError:
            pass
        set_round_corners(self.root)
        set_round_corners_on_map(self.root)
        set_frosted_glass(self.root, border_color=GLASS_BORDER)
        self.root.bind('<Map>', lambda ev: (ev.widget is self.root) and set_frosted_glass(self.root, border_color=GLASS_BORDER), add='+')
        sh = self.root.winfo_screenheight()
        # 三态面板模式：'compact'（缩略）/ 'normal'（正常）/ 'expanded'（展开）
        self._view_mode = 'normal'
        self._more = False
        self._calib = False         # ROI 校准模式：进去才吃 Tab / 方向键 / S / R / K
        self._dragging = False      # 正在拖窗口（拖动期间 _tick_body 跳过重活）
        self._resizing = False      # 正在拖右边缘改宽度（同样跳过重活）
        self._panel_w = self.COLLAPSED_W
        self._resize_at = None
        self._resize_start_w = self.COLLAPSED_W
        # 手动校准的二级窗口 + 它自己的状态（见 open_calib_dialog）
        self._calib_win = None
        self.calib_step = 1         # 微调步长（px）
        self.cv_bar = None          # ROI 预览画布：只在那个窗口开着时才有
        # 用户想放的位置（不是实际位置）：展开 / 收起时窗口高矮差三四倍，直接按实际
        # 位置改尺寸会把它顶出屏幕，所以位置统一由 _place() 从这一份算（见 _place）。
        #
        # 2026-10-11 把它从中线挪到**屏幕左下**：用户要「展开是向上展开」，而展开区
        # 本体就有 1172px 高（本机 150% DPI 实测）—— 摆在竖直中间时上面只剩 670px，
        # 根本不够往上长，_place 只能退成「贴着屏幕底边」（观感还是往下展开）。
        # 摆到左下之后实测：收起 470x364 @y=1111（客户区下边缘 1520）、展开 470x1172
        # @y=303（客户区下边缘还是 1520）—— 这才是纯正的**下边缘钉住、往上长**。
        # sh - 470 里的 470：收起态窗口高 364 + 标题栏 45 + 余量 ≈ 460，取整 470，
        # 想让收起态的客户区下边缘落在任务栏上方一点点。注意它只是个**上界**：本机
        # 工作区 1528、任务栏 72px 高，_place 里那条 `bottom - h - off - 8` 会先把
        # y 夹到 1111（< 1130），所以真正定位置的是那个夹子，这里只是别让它先跑偏。
        self._user_pos = (24, max(10, sh - 470))
        # 展开时窗口下边缘钉在这个位置（收起态摆好之后算出来，见 _place）
        self._anchor_bottom = 0
        # 上一次 geometry 请求的位置（见 _sync_pos）：拿它和窗口**真实**位置比，
        # 差出来那一段就是「窗口被别人挪走了」的那一段位移。
        self._asked_pos = None
        self.root.geometry('%dx%d+%d+%d' % (self._panel_w, 150,
                                            self._user_pos[0], self._user_pos[1]))
        self.root.protocol('WM_DELETE_WINDOW', self.quit)

        self._build_ui()
        # 建完界面才知道内容到底要多宽多高（换台机器 / 换字体缩放就不一样），这里按实际
        # 需求夹一次：窄了右边按钮会被裁（换窗口 / 退出），矮了最下面几行会被裁
        # （回费速率 / 提示 / 帮助）。写死 724 的那版在 150% 缩放的屏幕上就是裁着的 ——
        # tk 的点数会跟着系统 DPI 放大，同样的字号在物理像素上要宽 1.5 倍。
        self._win_w, self._win_h = self._panel_w, 150
        self._refit()
        self._fit_at = 0.0
        # timeline_text 是直接把轴喂进面板输入框（演示模式用：轴不来自文件，
        # 但仍然能在面板里改、能点「应用到提词器」重解析）。
        if timeline_text:
            self._set_axis_text(timeline_text)
            self.apply_axis_text()
        elif timeline_path:
            self.load_timeline(timeline_path)
        # 预量全部三态（缩略 / 正常 / 展开）并写入 _fit_cache，切态零闪烁
        self.set_view_mode('compact')
        self.set_view_mode('expanded')
        self.set_view_mode('normal')

        # 焦点拿回主窗口（没有快捷键了，但输入框里留着光标会一直闪、也容易被误敲）
        # 窗口上屏后再核一次任务栏按钮 / 擦除刷子：这两样都是「系统给的」，Tk 映射窗口
        # 时可能覆盖掉（见 _keep_taskbar_button 上面那段）。
        self.root.after(150, self._keep_taskbar_button)
        self.root.after(300, self.root.focus_set)
        self.root.after(80, self._tick)

    # ---------------- 界面 ----------------

    def _label(self, parent, text='', size=10, color=UI_FG, bold=False, bg=UI_BG, **kw):
        font = (FONT_UI, size, 'bold' if bold else 'normal')
        return tk.Label(parent, text=text, bg=bg, fg=color, font=font, **kw)

    def _btn(self, parent, text, cmd, hover=True, style='normal', **kw):
        """面板上的按钮统一走这里 —— 免得每个按钮各自写一遍颜色，改风格改不干净。

        hover=False 给「有选中态」的按钮用（比如刻度缩放那组）：悬停改底色会盖掉
        选中态（白底深字），Leave 时还会把选中态一起抹掉。
        """
        kw.setdefault('padx', 8)
        kw.setdefault('pady', 3)
        # font 也走 setdefault：调用方偶尔要更大号的字（比如选窗口那个键）。以前是写死
        # 在 tk.Button(...) 里的，谁传 font= 谁炸（实测 _window_dialog 直接 TypeError，
        # 「窗口（读一个窗口…）」整个入口打不开）。
        kw.setdefault('font', (FONT_UI, 9))
        st = _btn_kw(style)
        hover_bg = st.pop('hover')
        st.setdefault('highlightthickness', 0)
        b = tk.Button(parent, text=text, command=cmd, relief='flat',
                      cursor='hand2', **st, **kw)
        if hover:
            b.bind('<Enter>', lambda _e: b.configure(bg=hover_bg))
            b.bind('<Leave>', lambda _e: b.configure(bg=st['bg']))
        return b

    def _pill(self, parent, text, cmd, style='outline', size=9, padx=10, pady=4, **kw):
        """构造灰黑磨砂风抗锯齿圆角按钮。"""
        return PillButton(parent, text=text, command=cmd, style=style,
                          size=size, padx=padx, pady=pady, **kw)

    def _sep(self, parent):
        """两个小节之间那条 1px 淡分隔线。"""
        sep = tk.Frame(parent, height=1, bg=RULE_DIM)
        sep.pack(fill='x', padx=10, pady=(7, 0))
        return sep

    # ---------------- 三态模式切换（缩略 / 正常 / 展开） ----------------

    def set_view_mode(self, mode: str) -> None:
        """在 'compact'（缩略）、'normal'（正常）、'expanded'（展开）三态间切换。"""
        if mode not in ('compact', 'normal', 'expanded'):
            return
        self._view_mode = mode
        self._more = (mode == 'expanded')

        for w in (self.fr_compact, self.head, self._head_sep, self.fr_nums,
                  self.fr_rate_row, self.fr_ctrl, self.fr_note,
                  self.fr_more_top, self.fr_more):
            try:
                w.pack_forget()
            except tk.TclError:
                pass

        pad = dict(padx=10, pady=4)
        if mode == 'compact':
            self.fr_compact.pack(fill='both', expand=True, padx=10, pady=7)
        else:
            self.head.pack(fill='x')
            self._head_sep.pack(fill='x', padx=10, pady=(5, 0))
            if mode == 'expanded':
                self.fr_more_top.pack(fill='x')
            self.fr_nums.pack(fill='x', **pad)
            self.fr_rate_row.pack(fill='x', **pad)
            self.fr_ctrl.pack(fill='x', **pad)
            self.fr_note.pack(fill='x', padx=10, pady=(4, 6))

        if hasattr(self, 'mode_bar'):
            self.mode_bar.set_mode(mode)
        self.btn_more.configure(text='▾' if self._more else '▴')
        self._sync_ctrl_row()
        self._refit()

    def toggle_more(self):
        """展开 / 收起：在 normal 与 expanded 之间切换（若当前为缩略态则直接展开）。"""
        self.set_view_mode('normal' if self._view_mode == 'expanded' else 'expanded')

    def _pack_more(self):
        """保持与外部脚本兼容的展开辅助。"""
        self.set_view_mode('expanded')

    def _minimize(self):
        """最小化（任务栏）。再点一下任务栏图标就回来。

        2026-10-16：主面板去掉系统标题栏之后走的是 overrideredirect，Tk 的 iconify()
        对这种窗口**直接拒绝**（实测 TclError: override-redirect flag is set），按钮会
        变成死的。所以改叫 Win32 的 SW_MINIMIZE，任务栏那一格由 win32.add_taskbar_button
        保证存在。Tk 那条老路留着兜底（万一哪天面板又变回有边框那种）。
        """
        if minimize_window(self.root):
            return
        try:
            self.root.iconify()
        except tk.TclError:
            pass

    def _drag_start(self, event):
        """按住标题栏拖动窗口。

        记两样东西：鼠标按下的屏幕坐标，以及**按下那一刻**窗口在哪。之后每一拍都用
        「按下那一刻的位置 + 鼠标位移」算新位置 —— 不每拍重新读 winfo_x()/winfo_y()
        再反推（那样每一拍的取整误差都会进到算出来的位置里）。
        """
        self._drag_at = (event.x_root, event.y_root)
        self._drag_win = (self.root.winfo_x(), self.root.winfo_y())
        self._dragging = True

    def _drag_move(self, event):
        """拖动中：鼠标走到哪，窗口就跟到哪（展开态也一样）。

        **展开态必须先把锚点跟着挪**：_place 的展开分支只认 _anchor_bottom（「下边缘
        钉住、往上长」那条），不看 _user_pos[1]。不挪锚点的话，展开态竖直方向**根本
        拖不动**（实测拖 dy=-30，窗口一动没动），而这一下攒进 _user_pos 的偏移会在
        收起那一刻突然冒出来 —— 面板往下一跳，用户看到的就是「位置漂移」（视频 1）。
        """
        at = getattr(self, '_drag_at', None)
        if at is None:
            return
        self._user_pos = (self._drag_win[0] + (event.x_root - at[0]),
                          self._drag_win[1] + (event.y_root - at[1]))
        off = max(0, self.root.winfo_rooty() - self.root.winfo_y())
        self._anchor_bottom = self._user_pos[1] + self._win_h + off
        self._place(self._win_w, self._win_h)

    def _drag_end(self, event=None):
        """松手：结束「拖动中」状态，并按内容重新核一次尺寸 / 夹一次位置。

        拖动期间 _tick_body 是**跳过重活**的（见那里的注释），松手这一下补回来。
        """
        if not getattr(self, '_dragging', False):
            return
        self._dragging = False
        self._refit()

    def _resize_start(self, event):
        self._resize_at = event.x_root
        self._resize_start_w = self._win_w
        self._resizing = True

    def _resize_move(self, event):
        if self._resize_at is None:
            return
        want = self._resize_start_w + (event.x_root - self._resize_at)
        self._set_panel_width(want, live=True)

    def _resize_end(self, event=None):
        if not self._resizing:
            return
        self._resizing = False
        self._resize_at = None
        self._fit_cache.clear()
        self._refit()
        # _refit 命中缓存时不会碰刻度图（宽度没变也一样）；这里明确对齐一次，
        # 避免最后一次 1~7px 的节流差额留在画布上。
        if getattr(self, 'cv_scale', None) is not None:
            if self._prom_state is not None:
                self._redraw_scale()
            else:
                self._draw_scale_hint()

    def _set_panel_width(self, width, live=False):
        width = int(round(width))
        width = max(self.MIN_PANEL_W, min(self.MAX_PANEL_W, width))
        if width == self._panel_w:
            return
        self._panel_w = width
        self._set_scale_width(width)
        self._set_wraps(max(360, width - 30))
        if live:
            self._win_w = width
            self._place(width, self._win_h)
        else:
            self._fit_cache.clear()
            self._refit()

    @contextlib.contextmanager
    def _relayout(self):
        """换布局这一小段把窗口设成**全透明**（防「闪一下」）。

        2026-10-16 用户：「展开收起面板时 ui 会闪动一下」。根因是 Tk 的重绘在 idle 里
        做，而 _refit 中间必须调 update_idletasks() 才量得出内容要多高 —— 那一拍就会
        拿着**旧**的窗口尺寸把**新**布局画一遍（450x280 的刻度表先冒出来、底下的行被挤
        出去），看上去就是闪一下。设成全透明之后这一拍画在看不见的窗口上，等尺寸和内容
        都就位了再恢复。展开/收起、重校准都走 _refit，所以挂在这里最省事。

        为什么不用 withdraw / deiconify：那会把窗口从屏幕上摘掉再挂回来 —— 任务栏、
        Z 序、焦点都要重来一遍，而面板是置顶的，重新映射很容易被游戏窗口抢到上面去。
        -alpha 只改透明度，映射状态和 Z 序都不动。
        """
        try:
            self.root.attributes('-alpha', 0.0)
        except tk.TclError:                  # 窗口还没建出来 / 已经销毁
            yield
            return
        try:
            yield
        finally:
            try:
                self.root.attributes('-alpha', getattr(self, '_window_alpha', 1.0))
            except tk.TclError:
                pass

    def _refit(self):
        """换布局：重算一次窗口尺寸（命中缓存就只摆位置，不测量）。

        `_fit_at` 那一句见下面命中分支里的注释（不推后的话收起态会被 _fit_window 撑回去）。

        为什么要有缓存（2026-10-16 用户第二次报「展开收起还是会闪」，实测出来的根因）：
        Tk 换布局必须先 update_idletasks 才量得出内容要多高，而那一拍会**按旧窗口尺寸
        把新布局画一遍** —— 展开时是「打轴器已经插进去、但窗口还是收起的」，大数字被挤
        出窗口，看着就是一帧乱画面。实测这一拍 7ms，加上之后 resize 触发的整窗擦除 +
        重画，整段异常 26~47ms（连拍 300 帧/秒量出来的）。

        尺寸其实只在**内容变了**的时候才会变（回费自定义输入框收放、换模式），
        所以按 _size_key() 缓存两态的 (宽, 高)。命中就没有中间绘制那一拍，展开/收起
        只剩 resize 本身那一帧；不命中才走 _refit_now 老老实实重新量（并把中间那一拍
        用 _relayout 遮掉，见那里）。

        命中也要重铺 wraplength：两态量出来的 w 可能不一样（展开态内容更宽），
        不重铺的话提示行会按上一态的宽度折行、高度对不上。
        """
        key = self._size_key()
        got = self._fit_cache.get(key)
        if got is not None:
            self._win_w, self._win_h = got
            self._apply_wraps(got[0])
            self._place(got[0], got[1])
            # 这里**不能**顺手 update_idletasks（那就是要躲开的那一拍），所以这一趟
            # 结束的时候 geometry manager 还没重算 —— `winfo_reqheight()` 读到的还是
            # **上一态**的值（实测：收起之后仍是展开态的 628）。_fit_window 每 0.5 秒
            # 拿它和 _win_h 比一次、只见长不见缩，正好会在这一刻把收起态又撑回 628
            # （用户会看到「点了收起，面板过一下自己又变高」）。
            # 把它的计时器往后推一格：等下一拍 idle 把 reqheight 刷成真值再核。
            self._fit_at = time.perf_counter()
            return
        with self._relayout():
            self._refit_now()
        self._fit_cache[key] = (self._win_w, self._win_h)
        self._fit_at = time.perf_counter()

    def _size_key(self):
        """会影响窗口尺寸的那几样东西（其余内容变化一律不影响高度）。

        只有**真会换行 / 真会收放**的行才算进来：诊断那几行挂在 fr_diag 上、从头到尾
        不 pack，写多少个字都不占位；性能 / 采样那两行同理。算进来的是：
        - 展开态还是收起态（差着整块打轴器）
        - 回费效率那一行有没有铺出「自定义」的输入框（宽度会变）
        - 面板基准宽度（换分辨率 / 改常量时会变）

        **提示行的文字不算**（2026-10-16 第二次改）：fr_note 是 NOTE_H(22px) 的定高
        Frame、lb_note 在它里面 place —— 写多少个字都不占尺寸。之前把它算进指纹的
        代价是：每次提示文字换一句（「开始计数」「已暂停」「正在校准…」…），下一次
        展开 / 收起就变成**缓存没命中**，走 _refit_now 那条路（那一趟要 update_idletasks
        现量，得用 _relayout 把中间那一拍遮掉）—— 用户看到的就是面板**整块消失**一瞬。
        实测：这一条修掉之后，展开 / 收起在任何时候都命中缓存。
        """
        return (self._view_mode, self._panel_w,
                self.fr_rate_custom.winfo_manager() != '',
                int(getattr(self, '_scale_font_size', 18)))

    def _apply_wraps(self, w: int) -> None:
        if self._view_mode == 'compact':
            return
        base = self._panel_w
        self._set_scale_width(base)
        self._set_wraps(max(360, base - 30))
        self._fit_preview_canvas(base)
        self._set_wraps(max(360, w - 30))

    def _set_scale_width(self, win_w: int) -> None:
        """刻度画布跟着面板宽度走；宽度来自用户拖拽的固定值，不跟着测量结果自激。"""
        inner = max(220, int(win_w) - 22)
        if self.scale_geom.width != inner:
            self.scale_geom.width = inner
            self._scale_key = None
        cv = getattr(self, 'cv_scale', None)
        if cv is not None and int(cv.cget('width')) != inner:
            cv.configure(width=inner)
        # Canvas 宽度是立刻变的，但 PIL 图是上一拍画的：如果只改 Canvas，
        # 右边会露出一条旧图没覆盖的画布底色（用户看到的「黑块」）。
        # 拖动时按 8px 节流重画（22px 字号下一次约 1~2ms），松手后 _resize_end
        # 会再强制对齐一次。没有导入轴时重画提示文字，别让提示停在旧中心。
        drawn = getattr(self, '_scale_drawn_w', None)
        if cv is not None and drawn != inner:
            live = bool(getattr(self, '_resizing', False))
            if (not live) or abs(int(inner) - int(drawn or 0)) >= 8:
                if self._prom_state is not None:
                    self._redraw_scale()
                else:
                    self._draw_scale_hint()

    def _refit_now(self):
        """按当前展开状态把窗口尺寸重新夹一次（收起 = 小的，展开 = 大的）。

        为什么不写死尺寸：收起态只有 4 行，撑到 1000 高就是一大片空白；展开态的行数
        还会随提示文字换行变化（换台机器、换系统字体缩放又不一样）。所以宽度按状态给
        基准，高度按**内容实际需要**算。
        """
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if self._view_mode == 'compact':
            try:
                self.root.update_idletasks()
                need_w = self.root.winfo_reqwidth()
                need_h = self.root.winfo_reqheight()
            except Exception:                # noqa: BLE001
                return
            w = min(max(240, need_w), max(320, sw - 40))
            h = min(max(50, need_h), max(120, sh - 80))
            self._win_w, self._win_h = w, h
            self._place(w, h)
            return

        base = self._panel_w
        wrap = max(360, base - 30)
        self._set_scale_width(base)
        self._set_wraps(wrap)
        try:
            self.root.update_idletasks()
            need_w = self.root.winfo_reqwidth()
        except Exception:                    # noqa: BLE001  还在建 / 已经销毁
            return
        w = min(max(base, need_w), max(420, sw - 40))
        self._apply_wraps(w)
        try:
            self.root.update_idletasks()
            need_h = self.root.winfo_reqheight()
        except Exception:                    # noqa: BLE001
            return
        h = min(max(need_h, 120), max(240, sh - 80))
        self._win_w, self._win_h = w, h
        self._place(w, h)

    def _fit_preview_canvas(self, win_w: int) -> None:
        """把 ROI 预览画布调到「当前窗口装得下」的宽度。

        为什么不能写死 704：2026-10-11 起展开态的宽度和收起态一样（用户：
        「展开后的宽度不变」），而 704 会把整块面板顶宽 250px。
        _show() 本来就是按画布尺寸等比缩放居中的，所以这里只改画布宽 ——
        缩放倍数会自己变小（本机实测 k 从 2 掉到 1，费用条 ROI 240px 宽）。
        """
        if self.cv_bar is None:          # 手动校准窗口没开 -> 没有预览画布
            return
        # 24 = 左右各 10 的 padx + 4px 画布自己的边框
        self.cv_bar.configure(width=max(200, win_w - 24))

    def _set_wraps(self, wrap: int) -> None:
        """按可用宽度给会换行的那些行设换行宽度。

        右列那一行（时间）平时只有几个字，但它**不在**下面这一组里 ——
        单独给一个 420 的上限：大数字卡片本身就占掉 186~366px（跟着位数走），
        再宽收起态就不「小」了。
        """
        for lb in (self.lb_bar, self.lb_pause, self.lb_cycle, self.lb_perf,
                   self.lb_note,
                   # 展开区里这几行也会长：2026-10-11 起展开态宽度 = 收起态（同一个 base），
                   # 不给 wraplength 的话它们会按单行自然宽把整块面板顶宽（实测：轴文本
                   # 那行就要 509px，而 base 只有 470）。
                   self.lb_prom_title):
            lb.configure(wraplength=wrap)
        # 打轴器标题栏左边挂着切换下拉，右边挂着 A-/A+/轴库…/重载，扣掉它们避免顶宽主面板
        self.lb_prom_title.configure(wraplength=max(90, wrap - 265))
        self.lb_time.configure(wraplength=max(240, min(wrap, 420)))

    def _place(self, w, h):
        """把窗口摆到屏幕上：尺寸一变（展开 / 收起）就按「想放的位置」重算一次。

        展开 / 收起：**同一个宽度**（用户要「展开后的宽度不变」，切的就是 COLLAPSED_W），
        高度按内容需求；位置靠这一份算：收起态摆好后把**客户区下边缘**记进
        _anchor_bottom，展开时 y = 下边缘 - h，下边缘不动、往上长（用户要的「向上展开」）。

        为什么要有「锚住下边缘」这一步：展开区一出来内容就 1172px 高（本机 150% DPI
        实测），照原位置直接改尺寸的话下面半截会掉到屏幕外、被任务栏压住。锚住下边缘
        就等价于「往上铺」——多出来的高度全在屏幕上方，正在看的那几行不动。
        上面真装不下（y < 8）就只贴屏幕顶。
        横向仍旧夹一次：越界就往左收，收到头贴边（留 8px）。
        """
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        # 窗口左上角到**客户区**左上角还差一条边框 / 标题栏（本机实测 45px）：
        # 不把这一条算进去，贴底那次还是会露出小半行。
        off = max(0, self.root.winfo_rooty() - self.root.winfo_y())
        # 先把位置缓存对齐到窗口**真实**位置（见 _sync_pos）—— 不对的话，窗口被别的
        # 方式挪走之后，任何一次布局重算都会照旧缓存把它拽回去（用户报的「点击按钮
        # 都有可能导致窗口重置位置」）。拖拽中不对：_drag_move 有自己的账。
        if not self._dragging:
            self._sync_pos(off)
        ux, uy = self._user_pos
        # 贴底还要避开任务栏：Tk 报的屏幕高度把任务栏也算进去了（实测展开态底边落在
        # 1592、任务栏从 1552 起，最下面那行帮助就被压住了）。多显示器时先看窗口在不在
        # 主屏上，不在就不扣（SPI_GETWORKAREA 只管主屏）。
        ax, ay, aw, ah = work_area()
        bottom = ay + ah if (aw > 0 and ah > 0 and ax <= ux + w // 2 <= ax + aw) else sh
        x = min(max(8, ux), max(8, sw - w - 8))
        if self._more and self._anchor_bottom > 0:
            # 展开：**下边缘钉住、往上长**（用户要的「向上展开」）。
            # 面板平时摆在屏幕中下部，展开区往上铺才不会被任务栏 / 屏幕底边切。
            y = self._anchor_bottom - h - off
        else:
            y = min(max(8, uy), max(8, bottom - h - off - 8))
            # 收起态的客户区下边缘 = 展开时的锚点
            self._anchor_bottom = y + h + off
        # 只夹这一次：**上面装不下就贴屏幕顶**（y = 8）—— 以前这里还多一条
        # 「退成贴着屏幕底边（bottom - h - off - 8）」的兜底，那条会把面板一脚踢到
        # 屏幕底部：实测收起在 y=100 时展开，整块面板从 100 瞬移到 738（638px），
        # 用户报的「展开收起都会导致面板漂移」就是它（收起能回原地，展开又跳一次）。
        # 贴顶只是「往上长不动了、剩下的往下铺」，看着是长大而不是瞬移。
        y = min(max(8, y), max(8, bottom - h - off - 8))
        self.root.geometry('%dx%d+%d+%d' % (w, h, x, y))
        self._asked_pos = (x, y)
        grip = getattr(self, 'resize_grip', None)
        if grip is not None:
            if self._view_mode == 'compact':
                grip.place_forget()
            else:
                grip.place(x=max(0, int(w) - 6), y=HEAD_H, width=6,
                           height=max(1, int(h) - HEAD_H))
                grip.lift()
        self._keep_taskbar_button()
        # 圆角也顺手核一次（窗口级、跟尺寸无关的属性，不重设本来也不会掉 ——
        # 留着是给「换尺寸这一拍正好赶上重新映射」兜底）。
        set_round_corners(self.root)

    def _keep_taskbar_button(self):
        """核一次「无边框面板在任务栏里有没有按钮」（见 win32.add_taskbar_button）。

        为什么每拍核：Tk 重新映射窗口（最小化 -> 从任务栏点回来）之后可能把那一
        位清掉，那一刻盘再补一次就找不回来了。_place 只在「尺寸真的变了」时被调
        （不在 8ms 那条热路径上），所以这里顺手核一下不花钱。
        """
        add_taskbar_button(self.root)
        # 顺手把窗口类的擦除刷子也对齐到面板底色：Tk 每次重新映射窗口都可能把它改回
        # 黑色，而「展开 / 收起改尺寸」那一拍就是先按这把刷子擦一遍整块客户区再画 ——
        # 刷子不对的时候中间那一帧是一整块纯黑（见 win32.set_erase_brush）。
        set_erase_brush(self.root, UI_BG)

    def _sync_pos(self, off):
        """窗口被**别人**挪走时，把位置缓存按同一段位移平移（2026-10-11）。

        问题出在 `_user_pos` / `_anchor_bottom` 这两份缓存**只有拖面板自己那条标题栏**
        才会更新（head 那一条，见 _drag_move）。用系统标题栏拖、系统贴边 / 最大化、
        换分辨率、换显示器 —— 这些路都不经过它，缓存就停在原地；于是下一次布局重算
        （展开 / 收起、内容长高触发的 _fit_window…）照着旧缓存算位置，
        就把窗口**拽回去**了。用户的说法：「点击按钮都有可能导致窗口重置位置（漂移）」。

        2026-10-11 复现（本机 1067 高的屏）：geometry 直接挪到 (700, 200) -> 点展开 ->
        跳到 (24, 249) —— x 回到缓存里的 24，y 也按缓存里那个下边缘重算了一遍。

        为什么是**平移**而不是「直接覆盖成实际位置」：缓存里存的是「用户想要的位置」，
        它允许超出屏幕（_place 会夹）。覆盖会把这个语义丢掉 —— 贴着屏幕上边展开时
        y 会被夹到 8，覆盖之后收起就回不到原来的 y 了（「收起 -> 展开 -> 收起」这条
        会开始漂）。平移只搬运「挪走的那一段」，两个语义都保住。

        两处判据是必要的，不是保守：
            ismapped —— __init__ 那一趟窗口还没上屏，winfo_x/y 是假值，照它平移会把
                        面板摆到 (0,0) 去；
            asked is None —— 同上，还没请求过位置时没有可比的对象。
        """
        try:
            if not self.root.winfo_ismapped():
                return
            live = (self.root.winfo_x(), self.root.winfo_y())
        except tk.TclError:                    # 窗口已经销毁
            return
        asked = self._asked_pos
        if asked is None:
            return
        dx, dy = live[0] - asked[0], live[1] - asked[1]
        if not (dx or dy):
            return
        ux, uy = self._user_pos
        self._user_pos = (ux + dx, uy + dy)
        self._anchor_bottom += dy

    # ---------------- 输入源 / 主按钮 ----------------

    def _src_menu(self):
        """「校准：…」下拉 —— 选「读哪儿」（2026-10-11 第五轮改名）。

        看板批注：「改成校准 / 实时为自动校准 / 视频为手动校准」。但用户这一轮发现
        「自动 / 手动」和那个「手动校准」键撞名了，所以按**读哪儿**命名：
            PC端 = 实时链路（游戏窗口本身，ROI 按分辨率的实测表推算）；
            窗口 = 读一个窗口（录屏 / 播放器 / 视频），画面被缩放过，得自己框费用条。
        """
        m = tk.Menu(self.root, tearoff=0, bg=CARD, fg=UI_FG, activebackground=RULE,
                    activeforeground=UI_BG, relief='flat', font=(FONT_UI, 9))
        m.add_command(label='PC端（实时游戏窗口）', command=self.back_to_live)
        m.add_command(label='窗口（读一个窗口…）', command=self.read_window)
        try:
            m.tk_popup(self.btn_src.winfo_rootx(),
                       self.btn_src.winfo_rooty() + self.btn_src.winfo_height())
        finally:
            m.grab_release()

    def _primary_action(self):
        """主按钮：开始 -> 暂停 -> 继续（2026-10-11 照看板「开始和暂停合并」）。

        三态，字由 _primary_label() 算：
            没在计数    「开始计数」：起采样线程（= 原来的「开始 / 停止计数」）
            在计数      「暂停」    ：数字按住不动（= 原来的「暂停计数 (P)」）
            手动暂停中  「继续」    ：接着数（重新起锚，停的那段不补）
        清零把三态一起拉回「开始」，见 clear_count。
        """
        if self.monitor.alive and self._counting_started:
            self.toggle_manual_pause()      # 计数中 / 暂停中都是这个开关在翻
        else:
            self.toggle_count()             # 没在数 -> 起采样线程

    def _manual_paused(self) -> bool:
        return bool(getattr(self.monitor, 'manual_pause', False))

    def _primary_label(self) -> str:
        """主按钮上该写哪几个字（三态，见 _primary_action）。

        文案只取两个字（开始 / 暂停 / 继续）：看板批注要「尽量缩小」，而这个按钮是
        控制行里最宽的一个 —— 实测「开始计数」比「开始」宽 36px，正好把整行顶出 470。
        2026-10-11 用户又说「快捷键操作去掉…不需要快捷键操作」：括号里的键名全删了，
        2026-10-12 键本身也删了（见模块顶部注释），所以这里只剩两个字。
        """
        if not (self.monitor.alive and self._counting_started):
            return '开始'
        return '继续' if self._manual_paused() else '暂停'

    def _sync_ctrl_row(self):
        """主按钮 / 输入源按钮上的字，跟着「输入源 + 当前状态」走。

        只在这两个控件上写字，所以每拍调用一次也不心疼（内容没变就不 configure）。
        """
        kind = self._src_pending or self._src_kind
        want_src = {'live': '校准：PC端▾', 'window': '校准：窗口▾'}[kind]
        if self.btn_src.cget('text') != want_src:
            self.btn_src.configure(text=want_src)
        want = self._primary_label()
        if self.btn_start.cget('text') != want:
            self.btn_start.configure(text=want)
        if hasattr(self, 'btn_compact_start') and self.btn_compact_start.cget('text') != want:
            self.btn_compact_start.configure(text=want)
        self._sync_compact_dot()
        self._sync_rate_row()

    def _sync_compact_dot(self) -> None:
        cv = getattr(self, 'cv_compact_dot', None)
        if cv is None:
            return
        if not (self.monitor.alive and self._counting_started):
            col = FAINT
        elif self._manual_paused():
            col = WARN
        else:
            col = OK
        if getattr(self, '_compact_dot_color', None) != col:
            self._compact_dot_color = col
            cv.delete('all')
            cv.create_oval(2, 2, 10, 10, fill=col, outline='')
    def _fit_window(self, now):
        """内容长高 / 长宽了就跟着把窗口放大，别把边上的东西切掉。

        为什么需要：窗口尺寸是 __init__ 里照**占位文本**算出来定死的，运行时内容还会长：
            高：性能行 / 费用周期这些会换行的行一长就多占一行 —— 最下面的
                帮助行被切在窗口外（实测：性能行多换了一行，帮助行只剩半行）。
            宽：大数字那一格是按**整数位数**预留的（见 _sync_rule），99 -> 100 那一下
                整张卡就宽 45px —— 而窗口宽是 _refit 那一刻算死的，不管的话右列和右边
                那几个按钮直接被窗口右边缘切掉（实测：跑到 407 帧时「时间 00:13.57」
                只剩「时间 00:13.」）。
        所以每 0.5 秒核一次「内容到底要多宽多高」，不够就长大，上限是屏幕尺寸。
        只长不缩：缩会在文本忽长忽短时来回抖（要缩请走 _refit —— 展开 / 收起 / 重校准
        那几条路都会重新按内容算一次）。
        """
        if now - self._fit_at < 0.5:
            return
        self._fit_at = now
        try:
            need_h = self.root.winfo_reqheight()
            need_w = self.root.winfo_reqwidth()
        except Exception:                    # noqa: BLE001  窗口正在销毁
            return
        # 判据不带「2px 容差」：这里差 2px 就是最右边那个字被切掉（实测 470 的窗口
        # 装 472 的内容，'CSV (L)' 的右半边和时间的最后两位一起没了）。长是单向的，
        # 偶尔被 1px 的抖动骗着多长 1px 无所谓，切掉一个字符才是真丢信息。
        grew = False
        min_cap_w = 240 if self._view_mode == 'compact' else 420
        min_cap_h = 54 if self._view_mode == 'compact' else 640
        if need_w > self._win_w:
            self._win_w = min(need_w, max(min_cap_w, self.root.winfo_screenwidth() - 40))
            grew = True
        if need_h > self._win_h:
            self._win_h = min(need_h, max(min_cap_h, self.root.winfo_screenheight() - 20))
            grew = True
        if grew:
            self._place(self._win_w, self._win_h)

    def _draw_badge(self):
        """左上角菱形徽标（灰黑磨砂主题下：柔白外框 + 冰蓝内衬质感）。"""
        c, s, m = self.cv_badge, 44, 3
        c.delete('all')
        c.create_polygon(s / 2, m, s - m, s / 2, s / 2, s - m, m, s / 2, fill=RULE)
        c.create_text(s / 2, s / 2 + 1, text='F', fill=CARD, font=(FONT_NUM, 19))

    def _sync_rule(self):
        """大数字那一格的几何：白线宽度 + 这一格**预留**多宽。

        两条都只跟**整数位数**走，而且只拿「8」去量（数字里最宽的字形），绝不跟
        「这一拍印的是 123 还是 888.8」走。为什么必须这样：满费期间大数字带一位小数
        （`elapsed_f`），而满费那些拍走的通道会在「挂钟」和「倍速未知→冻结」之间来回
        切 —— 只要跟着文本宽度走，8ms 一拍就是「小数一出现整个界面抽搐一下」。

        修之前（数字格的宽度跟着这一拍的文本走）实测（那时候满费印的是两位小数）：

            文本        数字格  白线   卡片宽  右列 x   面板 reqw
            123          79     71     208     212      400
            123.45      150    142     228     232      420
            -> 小数一出现：白线 71 -> 142、右边三行整体右移 20px、面板跟着长 20px

        预留按「整数位个 8 + '.8'」算（满费只印一位小数，能把这一位数下任何文本都
        装下），白线按「整数位个 8」算。修之后实测（本机 150% 缩放、开了 DPI 感知，
        和面板真正跑起来时一致）：

            文本        数字格  白线   卡片宽  右列宽  面板 reqw
            0           121     56     186     168      466
            99          166     82     231     168      466
            123         211    127     276     168      472
            123.4       211    127     276     168      472
            888.8       211    127     276     168      472
            1234.5      256    172     321     168      517
            12345.6     301    217     366     168      562

        （数字格 = 这一格的 minsize = 量出来的 '8'x位数 + '.8' + NUM_RIGHT_PAD；
        卡片宽 = 数字格 + 65，65 是右边那个菱形徽标占的；右列 = 右边那两行「逻辑帧 /
        时间」共同要的宽，是个常数 168。面板 reqw 那块 2~3 位数时由控制行决定（446），
        4 位数起才由这一行决定 —— 那时 _fit_window 会把窗口一起放大，不会切。）

        —— 同一位数内**没有任何东西会动**，连 123 -> 888 这种换字形都不会（1 号数字
        只要 18px、8 号要 30px，按实际文本量的话白线会在 30px 里来回跳）；位数真涨
        一位（99 -> 100）时白线和格子一起变一次，那是应该变的：游戏里那条压条本来
        就是跟着费用位数变长的。

        怎么做到像素级精确：Label 的 `width=` 单位是**字符**，Tk 拿字体平均宽去乘
        （本机 40pt Bahnschrift 平均宽 30px），于是 162px 的需求会被抬到 186px（多出
        24px 的死白），位数少时更亏。所以这里把 Label 的 width 钉成 1 字符、用
        sticky='we' 撑满格子，真正决定宽度的是 `grid_columnconfigure(1, minsize=...)`。
        注意 minsize 管的是**整格** = 控件 + 右侧 NUM_RIGHT_PAD（本机实测），所以预留
        里要把那 13px 加回去，否则最后一位数字会被切掉。
        """
        try:
            f = tkfont.Font(font=self.lb_frames.cget('font'))
            n = len(str(self.lb_frames.cget('text')).split('.')[0]) or 1
            widest = '8' * n                    # 最宽的数字字形：按它预留就不会切字
            self.fr_rule.configure(width=max(56, f.measure(widest) - 8))
            need = f.measure(widest + '.8') + NUM_RIGHT_PAD
            if need != self._rule_need:
                # 位数涨一位：整张卡一下子宽 45px，这一下就得让 _fit_window 跟着
                # 放宽，别等它自己那 0.5s 的节拍 —— 实测不管的话最右边那几个字
                # 会被切半秒（1000 那一下）。
                self._rule_need = need
                self._fit_at = 0.0
            self.card.grid_columnconfigure(1, minsize=need)
        except Exception:                    # noqa: BLE001  还没建出来/已销毁：忽略
            pass

    def _build_ui(self):
        pad = dict(padx=10, pady=4)

        # ---- 缩略态（Compact）：仅保留状态灯 + 帧数 + 开始/暂停 + 重置 + 切回正常/展开 ----
        self.fr_compact = tk.Frame(
            self.root, bg=CARD, highlightthickness=1, highlightbackground=CARD_BORDER,
        )
        cp_in = tk.Frame(self.fr_compact, bg=CARD)
        cp_in.pack(fill='both', expand=True, padx=8, pady=5)
        self.cv_compact_dot = tk.Canvas(cp_in, width=12, height=12, bg=CARD, highlightthickness=0)
        self.cv_compact_dot.pack(side='left', padx=(2, 6))
        self._compact_dot_color = None
        self._sync_compact_dot()
        self.lb_compact_frames = tk.Label(
            cp_in, text='0', bg=CARD, fg=UI_FG, font=(FONT_NUM, 24),
            anchor='w', width=5,
        )
        self.lb_compact_frames.pack(side='left', padx=(0, 8))
        self.btn_compact_start = self._pill(
            cp_in, '开始', self._primary_action, style='primary',
            size=9, padx=10, pady=4, parent_bg=CARD,
        )
        self.btn_compact_start.pack(side='left', padx=(0, 5))
        self.btn_compact_reset = self._pill(
            cp_in, '重置', self.clear_count, style='outline',
            size=9, padx=9, pady=4, parent_bg=CARD,
        )
        self.btn_compact_reset.pack(side='left', padx=(0, 8))
        self.btn_compact_normal = self._pill(
            cp_in, '正常', lambda: self.set_view_mode('normal'), style='ghost',
            size=8, padx=6, pady=3, parent_bg=CARD,
        )
        self.btn_compact_normal.pack(side='left', padx=1)
        self.btn_compact_expand = self._pill(
            cp_in, '展开', lambda: self.set_view_mode('expanded'), style='ghost',
            size=8, padx=6, pady=3, parent_bg=CARD,
        )
        self.btn_compact_expand.pack(side='left', padx=1)
        for dw in (self.fr_compact, cp_in, self.cv_compact_dot, self.lb_compact_frames):
            dw.bind('<Button-1>', self._drag_start)
            dw.bind('<B1-Motion>', self._drag_move)
            dw.bind('<ButtonRelease-1>', self._drag_end)

        # ---- 标题栏：左三态切换条（缩略 / 正常 / 展开），右展开图标 / 最小化 / 关闭 ----
        self.head = tk.Frame(self.root, bg=UI_BG, height=HEAD_H)
        self.head.pack(fill='x')
        self.head.pack_propagate(False)
        self.mode_bar = SegmentedModeBar(self.head, on_select=self.set_view_mode, initial='normal')
        self.mode_bar.pack(side='left', padx=(10, 4), pady=4)
        self.btn_close = self._btn(self.head, '×', self.quit, padx=10, pady=0, bd=0)
        self.btn_close.pack(side='right', padx=(2, 9))
        self.btn_min = self._btn(self.head, '−', self._minimize, padx=10, pady=0, bd=0)
        self.btn_min.pack(side='right', padx=2)
        self.btn_more = self._btn(self.head, '▴', self.toggle_more, padx=9, pady=0, bd=0)
        self.btn_more.pack(side='right', padx=2)
        self.head.bind('<Button-1>', self._drag_start)
        self.head.bind('<B1-Motion>', self._drag_move)
        self.head.bind('<ButtonRelease-1>', self._drag_end)
        self._head_sep = self._sep(self.root)

        # ---- 常驻①：大数字磨砂悬浮卡片 ----
        self.fr_nums = tk.Frame(self.root, bg=UI_BG)
        self.fr_nums.pack(fill='x', **pad)
        card = tk.Frame(self.fr_nums, bg=CARD, highlightthickness=1, highlightbackground=CARD_BORDER)
        card.pack(side='left')
        self.card = card
        self.cv_badge = tk.Canvas(card, width=44, height=44, bg=CARD, highlightthickness=0)
        self.cv_badge.grid(row=0, column=0, rowspan=2, padx=(11, 10), pady=(12, 0), sticky='n')
        self._draw_badge()
        self.lb_frames = tk.Label(card, text='0', bg=CARD, fg=UI_FG,
                                  font=(FONT_NUM, 40), anchor='w', width=1)
        self.lb_frames.grid(row=0, column=1, padx=(0, NUM_RIGHT_PAD), pady=(6, 0),
                            sticky='we')
        self.fr_rule = tk.Frame(card, height=4, bg=RULE)
        self.fr_rule.grid(row=1, column=1, padx=(0, NUM_RIGHT_PAD), pady=(2, 9),
                          sticky='w')
        self._sync_rule()

        right = tk.Frame(self.fr_nums, bg=UI_BG)
        right.pack(side='left', padx=8, pady=6)
        self.lb_time = self._label(right, '时间 00:00.00', 13, anchor='w')
        self.lb_time.pack(anchor='w')

        # ---- 常驻②：回费效率（减费 tag） ----
        rate_row = tk.Frame(self.root, bg=UI_BG, height=RATE_ROW_H)
        rate_row.pack(fill='x', **pad)
        rate_row.pack_propagate(False)
        self.fr_rate_row = rate_row
        self._label(rate_row, '回费效率', 10, UI_DIM).pack(side='left')
        self.rate_var = tk.StringVar(value=_rate_label(self._current_rate()))
        self.rate_display_var = tk.StringVar()
        self._rate_labels = {}
        for v, desc in COST_RATE_PRESETS:
            self._rate_labels[desc] = v
        items = list(self._rate_labels) + [RATE_CUSTOM_LABEL]
        self.rate_btn = tk.Menubutton(
            rate_row, textvariable=self.rate_display_var,
            indicatoron=False, bg=CARD, fg=UI_FG,
            activebackground=CARD_HI, activeforeground=UI_FG,
            relief='flat', highlightthickness=1, highlightbackground=RING,
            bd=0, font=(FONT_UI, 9), width=13, anchor='w',
            padx=6, pady=2, cursor='hand2',
        )
        self.rate_menu = tk.Menu(self.rate_btn, tearoff=0, bg=CARD, fg=UI_FG,
                                 activebackground=ACCENT_SOFT, activeforeground=UI_FG,
                                 relief='flat', font=(FONT_UI, 9))
        for item in items:
            self.rate_menu.add_command(label=item,
                                       command=lambda v=item: self._on_rate_pick(v))
        self.rate_btn.configure(menu=self.rate_menu)
        self.rate_btn.pack(side='left', padx=(8, 6))
        self.rate_var.trace_add('write', lambda *_a: self._refresh_rate_display())
        self._refresh_rate_display()
        self.fr_rate_custom = tk.Frame(rate_row, bg=UI_BG)
        self._label(self.fr_rate_custom, '自定义 %', 9, UI_DIM).pack(side='left')
        self.en_rate = tk.Entry(self.fr_rate_custom, width=5, bg=SUNKEN, fg=UI_FG,
                                relief='flat', insertbackground=ACCENT, justify='center',
                                font=(FONT_MONO, 10), highlightthickness=1,
                                highlightbackground=RING)
        self.en_rate.pack(side='left', padx=(4, 4))
        self._pill(self.fr_rate_custom, '应用', self.apply_rate_entry,
                   style='outline', size=8, padx=8, pady=2).pack(side='left', padx=3)
        self._show_rate_custom(False)

        # ---- 常驻④：圆角控制键行 ----
        ctrl = tk.Frame(self.root, bg=UI_BG)
        ctrl.pack(fill='x', **pad)
        self.fr_ctrl = ctrl
        self.btn_src = self._pill(ctrl, '校准：PC端▾',
                                  self._src_menu, style='outline', size=9, padx=10, pady=4)
        self.btn_src.pack(side='left', padx=(0, 6))
        self.btn_manual = self._pill(ctrl, '手动校准', self.manual_calib,
                                     style='ghost', size=9, padx=9, pady=4)
        self.btn_manual.pack(side='left', padx=(0, 4))
        self.btn_start = self._pill(ctrl, '开始', self._primary_action, style='primary',
                                    size=9, padx=12, pady=4)
        self.btn_start.pack(side='left', padx=3)
        self.btn_clear = self._pill(ctrl, '清零', self.clear_count, style='ghost',
                                    size=9, padx=9, pady=4)
        self.btn_clear.pack(side='left', padx=2)

        # ---- 常驻⑤：定高状态行 ----
        self.fr_note = tk.Frame(self.root, bg=UI_BG, height=NOTE_H)
        self.fr_note.pack(fill='x', padx=10, pady=(4, 6))
        self.fr_note.pack_propagate(False)
        self.lb_note = self._label(self.fr_note, '', 10, UI_DIM, anchor='w', justify='left',
                                   height=1)
        self.lb_note.place(relx=0, rely=0.5, anchor='w', relwidth=1.0)

        # ================= 展开区（向上展开打轴器） =================
        self.fr_more_top = tk.Frame(self.root, bg=UI_BG)

        prom = tk.Frame(self.fr_more_top, bg=UI_BG)
        prom.pack(fill='x', **pad)
        head = tk.Frame(prom, bg=UI_BG)
        head.pack(fill='x')
        self.lb_prom_title = self._label(head, '打轴器 · 未导入', 10, UI_FG)
        # 快速切换轴下拉菜单
        self.prom_menu = tk.Menu(head, tearoff=0, bg=CARD, fg=UI_FG,
                                 activebackground=ACCENT_SOFT, activeforeground=UI_FG,
                                 relief='flat', font=(FONT_UI, 9))
        self.prom_menu_btn = tk.Menubutton(
            head, text='切换轴 ▾', indicatoron=False, bg=CARD, fg=UI_DIM,
            activebackground=CARD_HI, activeforeground=UI_FG,
            relief='flat', highlightthickness=1, highlightbackground=RING,
            bd=0, font=(FONT_UI, 8), padx=4, pady=1, cursor='hand2',
            menu=self.prom_menu,
        )
        self.lb_prom_title.pack(side='left')
        self.prom_menu_btn.pack(side='left', padx=(4, 0))
        self._refresh_prom_menu()

        for text, style, cmd in (('重载', 'ghost', self.reload_timeline),
                                 ('轴库…', 'outline', self.open_axis_dialog),
                                 ('A+', 'ghost', lambda: self.adjust_scale_font(2)),
                                 ('A-', 'ghost', lambda: self.adjust_scale_font(-2))):
            self._pill(head, text, cmd, style=style, size=8, padx=5, pady=2).pack(
                side='right', padx=1)
        self.cv_scale = tk.Canvas(prom, width=self.scale_geom.width,
                                  height=self.scale_geom.height,
                                  bg=self.scale_theme.bg, highlightthickness=0)
        self.cv_scale.pack(anchor='w', pady=(6, 2))
        self._draw_scale_hint()

        # （「刻度缩放」那四个按钮 2026-10-11 删了：跨度固定 150 帧。）
        # 本来这里还有三行「状态描述」——「刻度表固定盖 150 帧（= 5 费，指针在正中）」
        # 「下一条 … 还差 N 帧」「轴文本 / 导入改在独立窗口里」。
        # 2026-10-11 按用户要求（「状态描述全部删掉」）一起删了：刻度表自己就把
        # 跨度、下一条、还差多少画出来了（指针 / 高亮行 / 指针下面的青柱），
        # 再拿三行灰字复述一遍纯属占地方。

        # （「回费速率」那一行 2026-10-11 按看板批注挪进收起态面板了，见 _build_ui
        #   常驻②那一块 —— 展开区不再重复。）

        # （「局内负费」那一行 2026-10-11 按用户要求删掉了：它**一直开着** ——
        #   费用数字左边出现减号就按一费 60 逻辑帧算（见 features.read_sign）。
        #   以前那个 auto / on / off 下拉框是给「认不出减号」时救计数用的，现在只保留命令行
        #   --negative（高级用法）；界面上不再有这个开关。
        #   「认得对不对」仍然看得到：下面「费用周期」那行里的「减号 run/thr」。

        # ---- 展开区最下面：手动校准（一个按钮，开二级窗口）----
        # 用户 2026-10-11：
        #     「诊断删掉，保存校准恢复默认删掉，改成手动校准，把手动校准的二级窗口图给我看」
        # 原来这里挤着 5 个控件、两行按钮 —— 诊断/预览（二级折叠）+ 保存校准 / 恢复默认 /
        # ROI 框 / 换窗口 + ROI 校准模式。全是「装好一次、换分辨率才再碰」的东西，
        # 现在一起收进 open_calib_dialog() 那个二级窗口，面板上只留这一个入口。
        # 这一块单独一个 Frame：展开时留在面板**最末尾**（默认 pack 就是追加），
        # 打轴器则在 fr_more_top 里、展开时插到大数字上面 —— 见 _pack_more。
        self.fr_more = tk.Frame(self.root, bg=UI_BG)

        # （那个「手动校准…」按钮 2026-10-11 按用户要求删了 —— 原话「原有的手动校准
        #   删除」。它开的是**自动模式**的 ROI 二级窗口（微调 delta / 存
        #   layout_calib.json），而读窗口那条链路的 ROI 走 window_calib.json，两边不是
        #   一回事，所以那个入口不该待在读窗口那一行、也不该再占一行。
        #   二级窗口本身没删：open_calib_dialog() 还在（自检第 8 组直接调它），要挂个
        #   入口回来只需在这儿摆一个按钮。）
        # 于是 fr_more 现在没有可见内容了（只剩不铺出来的 fr_diag）—— 见 _pack_more。

        # 下面这几行读数（费用条 / 暂停键 / 费用周期 / 性能 / 当前输入）**留着控件、
        # 不铺出来**：它们是查漏帧时唯一能看的原始证据，而用户要的是「面板上不要」。
        # 挂在 fr_diag 里 —— 这个 Frame 从头到尾**不 pack**，_tick_body 照旧往里写，
        # 界面上一格都不占。要真删得连同 _tick_body 里那十来处引用一起清，风险不值当。
        self.fr_diag = tk.Frame(self.fr_more, bg=UI_BG)
        diag = tk.Frame(self.fr_diag, bg=UI_BG)
        diag.pack(fill='x', **pad)
        # 这两行是从**常驻区**搬下来的（看板批注：主体只留帧数和时间）：
        #   费用条 fill/状态/通道/本费 —— 判断「这一拍读的是哪条通道」用
        #   暂停键 + 倍速 + 子弹 + conf/digit/glyph/ratio —— 判断「按钮认没认对」用
        self.lb_bar = self._label(diag, '费用条 —', 10, anchor='w', justify='left')
        self.lb_bar.grid(row=0, column=0, sticky='w')
        self.lb_pause = self._label(diag, '暂停键 —', 10, UI_DIM, anchor='w',
                                    justify='left')
        self.lb_pause.grid(row=1, column=0, sticky='w', pady=(2, 0))
        self.lb_cycle = self._label(diag, '费用周期 —', 10, anchor='w', justify='left')
        self.lb_cycle.grid(row=2, column=0, sticky='w', pady=(4, 0))
        self.lb_perf = self._label(diag, '性能 —', 9, UI_DIM, anchor='w', justify='left')
        self.lb_perf.grid(row=3, column=0, sticky='w', pady=(4, 0))
        self.lb_source = self._label(diag, '', 9, UI_DIM, anchor='w', justify='left')
        self.lb_source.grid(row=4, column=0, sticky='w', pady=(2, 0))

        # 右边缘缩放热区：不可见，鼠标移上去变左右箭头。位置在 _place 里跟随窗口尺寸。
        self.resize_grip = tk.Frame(self.root, bg=UI_BG, width=6,
                                    cursor='sb_h_double_arrow')
        self.resize_grip.bind('<Button-1>', self._resize_start)
        self.resize_grip.bind('<B1-Motion>', self._resize_move)
        self.resize_grip.bind('<ButtonRelease-1>', self._resize_end)

        # （2026-10-11 先删了「帮助行」那两行快捷键提示，2026-10-12 把键本身也删了 ——
        #   用户：「把快捷键删掉！！！游戏里有快捷键会冲突」。见 ui 顶部注释。）

        if self._more:                       # 默认收起：展开区先不 pack
            self._pack_more()

    def _redraw_scale(self):
        """重画刻度表（换轴 / 换条都走这里）。"""
        if self._prom_state is None:
            return
        frame_f, cues, done = self._prom_state
        # 这张图完全由下面这几个量决定（= build_scale 的入参），一模一样就**别重画**。
        # 为什么值得加这一道：这个函数是**每拍**被 _update_prompter 调的，而整张
        # 450x280 的 PIL 图（约 19 次 draw.text）+ 转 PhotoImage + 重贴实测约 6 ms/拍
        # —— 暂停 / 待命 / 费用条停住那些拍帧号压根不动，重画的都是同一张图。
        # 轴用「逐条内容」当指纹（Cue 是普通 dataclass，不可哈希）：几十条轴做一次
        # 元组比较只花几十微秒，比重画的 6 ms 便宜两个数量级。
        key = (float(frame_f), int(done),
               int(getattr(self.scale_geom, 'font_size', 18)),
               int(round(self.scale_geom.width)),
               tuple((c.frame, c.text) for c in cues))
        if key == self._scale_key:
            return
        self._scale_key = key
        self._draw_scale(build_scale(frame_f, cues, done, self.scale_geom))

    def _set_calib_mode(self, on: bool) -> None:
        """进出「微调 ROI」状态：进去就把屏幕上的 ROI 框亮出来，窗口一关就还原。

        2026-10-11 起它和「手动校准」那个二级窗口绑在一起（用户：「改成手动校准」）：
        窗口是唯一入口，一关就还原 —— 以前是一个常驻的「ROI 校准模式 ▸」开关。
        原来它管的是「哪几个键归我吃」，2026-10-12 键全删了，现在它只管两件事：
        亮 / 收屏幕上那个 ROI 框、给一句提示。
        """
        if self._calib == on:
            return
        self._calib = on
        if on:
            if self.overlay is None:
                self.toggle_overlay()          # 进微调就把屏幕上的框亮出来
        else:
            if self.overlay is not None:
                self.toggle_overlay()
        if self._more:
            self._refit()

    # ---------------- 手动校准（二级窗口） ----------------

    def open_calib_dialog(self):
        """手动校准：选 ROI / 微调 / 看预览 / 保存 / 恢复默认 / 换窗口。

        为什么收进一个独立窗口（用户 2026-10-11：「改成手动校准，把手动校准的二级
        窗口图给我看」）：这几样都是「装好一次、换了分辨率才再碰」的东西，常驻在
        展开区里就是两行按钮白占地方。窗口是**无模式**的（不 grab）—— 对着游戏画面
        挪 ROI 的时候得能同时看见游戏。
        """
        if self._calib_win is not None:
            self._calib_win.deiconify()
            self._calib_win.lift()
            return
        top = tk.Toplevel(self.root)
        self._calib_win = top
        top.configure(bg=UI_BG)
        top.attributes('-topmost', True)
        top.overrideredirect(True)
        # （title / resizable(False,False) / WM_DELETE_WINDOW 三条随系统标题栏一起去掉：
        #   标题和关闭都归 _dialog_header，位置由下面那段 geometry 摆。）
        _dialog_header(top, '手动校准', self.close_calib_dialog)

        # ---- 目标：三个 ROI 谁在调（当前那个反色）----
        row = tk.Frame(top, bg=UI_BG)
        row.pack(fill='x', padx=10, pady=(9, 0))
        self._label(row, '目标', 10).pack(side='left', padx=(0, 6))
        self.calib_tgt_btns = {}
        for name in ROI_ORDER:
            b = self._btn(row, ROI_LABELS[name], None, hover=False)
            b.configure(command=lambda n=name: self.set_target(n))
            b.pack(side='left', padx=3)
            self.calib_tgt_btns[name] = b

        # ---- 预览：真正取特征的那条带用红框标出来 ----
        prev = tk.Frame(top, bg=UI_BG)
        prev.pack(fill='x', padx=10, pady=(9, 0))
        # 预览画布 = 当前目标那个 ROI 的**真实像素**，等比放大到画布装得下为止 ——
        # 这就是用户要的「放大镜」（原来只画费用条那一条，调暂停 / 倍速时是盲挪）。
        # 高 200 是照着按钮 ROI 那一档定的（实测 200x160）：费用条只有 17 行高，放进这个
        # 画布会被横向放大到占满宽度。
        self.cv_bar = tk.Canvas(prev, width=430, height=200, bg=SUNKEN,
                                highlightthickness=0)
        self.cv_bar.pack(fill='x')
        self.lb_calib_pos = self._label(prev, '', 9, UI_DIM, anchor='w', justify='left')
        self.lb_calib_pos.pack(fill='x', pady=(4, 0))

        # ---- 微调：四个方向键 + 步长 ----
        pad2 = tk.Frame(top, bg=UI_BG)
        pad2.pack(fill='x', padx=10, pady=(9, 0))
        self._label(pad2, '微调', 10).pack(side='left', padx=(0, 6))
        for text, dx, dy in (('←', -1, 0), ('↑', 0, -1), ('↓', 0, 1), ('→', 1, 0)):
            b = self._btn(pad2, text, None, padx=11, pady=1)
            b.configure(command=lambda a=dx, c=dy: self.nudge(a, c))
            b.pack(side='left', padx=2)
        self._label(pad2, '步长', 9, UI_DIM).pack(side='left', padx=(12, 4))
        self.calib_step_btns = {}
        for step in (1, 5, 10):
            b = self._btn(pad2, '%dpx' % step, None, hover=False, padx=6)
            b.configure(command=lambda v=step: self.set_step(v))
            b.pack(side='left', padx=2)
            self.calib_step_btns[step] = b

        # ---- 动作 ----
        acts = tk.Frame(top, bg=UI_BG)
        acts.pack(fill='x', padx=10, pady=(10, 8))
        # 权重（2026-10-13）：原来四个键一模一样，等于没有主次。装好一次之后最常按的
        # 是「保存校准」，给它主键的白底深字；「恢复默认」会把手调过的框全丢掉 —— 危险键。
        for text, cmd, style in (('保存校准', self.save_calib, 'primary'),
                                 ('ROI 框', self.toggle_overlay, 'outline'),
                                 ('恢复默认', self.reset_calib, 'danger')):
            self._btn(acts, text, cmd, style=style).pack(side='left', padx=3)

        self._set_calib_mode(True)
        self._sync_calib_buttons()
        self._sync_calib_pos()
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        # 摆在主面板右边；右边装不下就摆左边。竖直方向跟着主面板走。
        scr_w, scr_h = top.winfo_screenwidth(), top.winfo_screenheight()
        x = self.root.winfo_x() + self.root.winfo_width() + 14
        if x + w > scr_w - 8:
            x = max(8, self.root.winfo_x() - w - 14)
        y = min(max(8, self.root.winfo_y()), max(8, scr_h - h - 70))
        top.geometry('%dx%d+%d+%d' % (w, h, x, y))

    def close_calib_dialog(self):
        """关掉手动校准窗口：顺手退微调、收掉屏幕上的 ROI 框。"""
        if self._calib_win is None:
            return
        self._calib_win.destroy()
        self._calib_win = None
        self.cv_bar = None
        # 位置读数那个 Label 跟着窗口一起没了 —— 缓存也得扔掉，否则下次开窗口
        # 时文本没变，_set_text 会以为「不用写」，新 Label 就空着（实测过一次）。
        self._memo.pop('calib_pos', None)
        self.calib_tgt_btns = {}
        self.calib_step_btns = {}
        self._set_calib_mode(False)
        self._refit()

    def set_target(self, name: str) -> None:
        """切换正在微调的 ROI（= 原来 Tab 键那件事，改成按按钮）。"""
        if name not in ROI_ORDER:
            return
        self.target = name
        self._sync_calib_buttons()
        self._sync_calib_pos()

    def set_step(self, step: int) -> None:
        self.calib_step = int(step)
        self._sync_calib_buttons()

    def nudge(self, dx: int, dy: int) -> None:
        """微调一下当前 ROI：挪 (dx, dy) x 步长。"""
        d = self.deltas[self.target]
        was = list(d)
        d[0] += dx * self.calib_step
        d[1] += dy * self.calib_step
        if not self._apply_deltas():
            # 应用失败就回滚这一下，别把无效偏移留在状态里、之后又被存进校准文件。
            d[:] = was
        self._sync_calib_pos()

    def _sync_calib_buttons(self) -> None:
        """目标 / 步长按钮的选中态（白底深字 = 当前）。只在切换时调，不要每拍调。"""
        for name, b in getattr(self, 'calib_tgt_btns', {}).items():
            if name == self.target:
                b.configure(bg=RULE, fg=UI_BG)
            else:
                b.configure(bg=CARD_HI, fg=UI_FG)
        for step, b in getattr(self, 'calib_step_btns', {}).items():
            if step == self.calib_step:
                b.configure(bg=RULE, fg=UI_BG)
            else:
                b.configure(bg=CARD_HI, fg=UI_FG)

    def _sync_calib_pos(self) -> None:
        """把当前 ROI 的位置 / 大小刷到窗口上（每拍调，靠 _set_text 的缓存省开销）。"""
        if self._calib_win is None:
            return
        lay = self.monitor.layout
        roi = getattr(lay, self.target, None) if lay is not None else None
        if roi is None:
            self._set_text('calib_pos', self.lb_calib_pos, '还没读到画面，ROI 未知')
        else:
            self._set_text('calib_pos', self.lb_calib_pos,
                           '%s   x=%d  y=%d   %dx%d' % (ROI_LABELS[self.target],
                                                        roi.x, roi.y, roi.w, roi.h))

    # （_base_keys / _calib_keys / _bind_keys / CALIB_SEQS 这一整套 2026-10-12 删了。
    #   用户：「把快捷键删掉！！！游戏里有快捷键会冲突」—— 常驻在游戏旁边的计数器
    #   不该抢任何键。每个动作在界面上都有按钮，见模块顶部注释。）

    # ---------------- 校准 ----------------

    def _load_calib(self):
        deltas, scale = load_calibration(self.calib_path)
        if deltas:
            # 只认现在还在的 ROI：老校准文件里可能留着已经删掉的通道
            self.deltas = {k: list(v) for k, v in deltas.items() if k in ROI_ORDER}
            for k in ROI_ORDER:
                self.deltas.setdefault(k, [0, 0, 0, 0])
            self.calib_scale = scale

    def _roi_names(self):
        '''当前 layout 里真有的 ROI 名字。'''
        lay = self.monitor.layout
        if lay is None:
            return ROI_ORDER
        return tuple(n for n in ROI_ORDER if getattr(lay, n, None) is not None)

    def _apply_deltas(self) -> bool:
        base = self._base_layout()
        if base is None:
            # 还没有可叠加的基准布局（例如演示链路）：偏移先记下，等有画面了再应用。
            # 这不是「偏移无效」，不能回滚，否则按钮在没窗口时完全挪不动。
            return True
        try:
            lay = apply_deltas(base, self.deltas, self.calib_scale)
        except ValueError as exc:
            print('校准偏移无法应用：%s' % exc, file=sys.stderr)
            return False
        self.monitor.set_layout(lay)
        return True

    def _base_layout(self):
        """方向键的 delta 加在谁身上。

        实时 = 按当前客户区算的预测（layout_for + 注册表里的 UI 缩放）；
        读窗口 = 监视器手里那份**刚校准出来**的布局（不是可能在面板上挪过的当前布局，
        否则挪一下再挪回去会越叠越远）。窗口那条链路不能用 layout_for —— 它的 ROI 在
        window_calib.json 里，按分辨率表算出来的位置是错的。
        """
        if self._src_kind == 'window':
            fn = getattr(self.monitor, 'base_layout', None)
            try:
                return fn() if callable(fn) else None
            except (ValueError, AttributeError):
                return None
        win = self.monitor.window
        if win is None:
            return None
        try:
            return layout_for(win.client[2], win.client[3], arknights_ui_scaler())
        except ValueError:
            return None

    def save_calib(self):
        current = self.monitor.layout
        if current is None:
            return                          # 还没读到画面，没什么可存的
        try:
            current.validate()
        except ValueError as exc:
            print('当前布局越界，未保存校准：%s' % exc, file=sys.stderr)
            return
        if self._src_kind == 'window':
            src = self.monitor.src
            what = '窗口'
            try:
                src.save_current(layout=current, source='面板校准',
                                note='面板上挪过 / 确认过的 ROI')
            except OSError as exc:
                print('%s存盘失败：%s' % (what, exc), file=sys.stderr)
                return
            self._set_note('应用完成')
            return
        base = self._base_layout()
        if base is None:
            return                          # 没找到窗口，没什么可存的
        try:
            final = apply_deltas(base, self.deltas, self.calib_scale)
            final.validate()
        except ValueError as exc:
            print('校准偏移越界，未保存：%s' % exc, file=sys.stderr)
            return
        data = {'client': [base.width, base.height], 'scale': base.scale,
                'deltas': self.deltas,
                'abs': final.to_dict()}
        with open(self.calib_path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        self._set_note('应用完成')

    def reset_calib(self):
        self.deltas = {'bar': [0, 0, 0, 0], 'pause': [0, 0, 0, 0], 'speed': [0, 0, 0, 0]}
        self.calib_scale = None
        self._apply_deltas()
        self._set_note('应用完成')

    # ---------------- ROI 叠加框 ----------------

    def toggle_overlay(self):
        if self.overlay is not None:
            self.overlay.destroy()
            self.overlay = None
            return
        if self.monitor.layout is None or self.monitor.window is None:
            return
        x, y, w, h = virtual_screen_bounds()
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes('-topmost', True)
        top.geometry('%dx%d+%d+%d' % (w, h, x, y))
        top.configure(bg='#010101')
        try:
            top.attributes('-transparentcolor', '#010101')
        except tk.TclError:
            pass
        cv = tk.Canvas(top, bg='#010101', highlightthickness=0)
        cv.pack(fill='both', expand=True)
        self.overlay = top
        self.overlay_canvas = cv
        top.update_idletasks()
        # 关键：Tk 的 -transparentcolor 是设在**包装窗口**（wm_frame）上的，winfo_id()
        # 拿到的是里面的子窗口。如果对子窗口设 WS_EX_LAYERED，子窗口会变成「不带透明色
        # 的」不透明分层窗口，直接把整屏盖黑（本机实测踩过）。所以必须作用在 wrapper 上。
        try:
            wrapper = int(top.wm_frame(), 16)
        except (ValueError, TypeError):
            wrapper = top.winfo_id()
        set_click_through(wrapper)
        self._draw_overlay()

    def _draw_overlay(self):
        if self.overlay is None:
            return
        cv = self.overlay_canvas
        cv.delete('all')
        lay, win = self.monitor.layout, self.monitor.window
        if lay is None or win is None:
            return
        ox, oy = win.client[0], win.client[1]
        for name in self._roi_names():
            r = getattr(lay, name, None)
            if r is None:
                continue
            color = ROI_COLORS[name] if name != self.target else '#ffffff'
            cv.create_rectangle(ox + r.x - 3, oy + r.y - 3, ox + r.x2 + 3, oy + r.y2 + 3,
                                outline=color, width=3)
            cv.create_text(ox + r.x, oy + r.y - 12, text='%s %dx%d' % (name, r.w, r.h),
                           fill=color, anchor='w', font=('Consolas', 12, 'bold'))

    # ---------------- 动作 ----------------

    def clear_count(self):
        """清零（C）：停采样 + 数字归零 + 主按钮回到「开始计数」。

        看板批注：「点清零后变成开始」。所以清零不只是把数字按回 0 —— 它还**停止
        计数**、并把手动暂停一起收掉，把那三态拉回第一态。打轴的流程就是
        「清零 -> 开始」。

        为什么还要自己把面板上的数字按回 0：`monitor.reset()` 之后，面板是靠下一拍
        采样读出的读数来刷新大数字的 —— 而「校准完还没点开始 / 已经点了停止 / 录像
        暂停」这几种情况根本没有下一拍，数字就挂着清零前的值（用户报的「清零要等
        开始计数才生效、暂停期间没用」）。计数器那边其实已经归零了，这里只是把面板的
        显示跟上。
        """
        self._reset_count()

    def _reset_count(self, note=None):
        """停采样 + 归零 + 主按钮回到「开始」（清零那个键和「切换模式」共用）。

        为什么要「切来源就清零」（用户 2026-10-11：「切换模式自动清零」）：
            1. 两个来源的帧号根本不是一个坐标系（PC端读游戏窗口、窗口读一个播放器 /
               录像），接在一起没有意义；
            2. 不清的话大数字会**挂着上一个来源数到的值**，看着像「已经数了 500 帧」，
               而其实这一拍什么都没数。
        语义和「清零」那个键完全一样（停止 + 归零 + 三态拉回第一态），只是提示语不同；
        note=None 表示「别动提示行」（调用方自己还要说别的话，见 _adopt_window）。
        """
        if self.monitor.alive:
            self.monitor.stop()
        self._counting_started = False
        self.monitor.set_manual_pause(False)
        self.monitor.reset()
        self._smooth_frame_f = 0.0
        self._smooth_target_f = 0.0
        self._smooth_running = False
        self._smooth_rate_fps = 0.0
        self._smooth_last_t = time.perf_counter()
        self._show_zero()
        if self.prompter.timeline is not None:
            p = self.prompter.update(0)
            self._set_text('prom_title', self.lb_prom_title, self._prom_title(p.done, p.total))
            self._prom_state = (0.0, self.prompter.timeline.cues, p.done)
            self._scale_key = None
            self._redraw_scale()
        self._sync_ctrl_row()
        # 刚停过：看门狗从这一刻重新计时，否则切完模式立刻报一次「采样已停」
        self._last_ticks = self.monitor.stats.ticks
        self._stall_since = 0.0
        self._stall_logged = False
        if note is not None:
            self._set_note(note, hold=6.0)

    def _set_text(self, key: str, label, text: str, fg=None) -> None:
        """写一个 Label，但**内容没变就一个 Tk 调用都不发**。

        为什么要单独一个函数：面板每 8ms 刷一拍，一拍拍下去原本要发十几二十次
        configure。Tk 每一次 configure 都要过一次 Tcl 解释器再触发布局计算 ——
        实测（cProfile，本机 150% DPI）200 拍里 2321 次 configure 占了 1.95s，
        是整拍耗时里最大的一块。文本没变就跳过之后，这一块直接归零。

        key 由调用方自己起：**同一个 Label 的每一处写入都必须走这里**，否则缓存
        会和界面对不上（现在这些 Label 都只有一两处写入，见各自的调用点）。
        """
        want = (text, fg)
        if self._memo.get(key) == want:
            return
        self._memo[key] = want
        if fg is None:
            label.configure(text=text)
        else:
            label.configure(text=text, fg=fg)

    def _show_zero(self):
        """立刻把大数字 / 时间按回 0（不等下一拍采样）。"""
        self._set_text('frames', self.lb_frames, '0')
        if hasattr(self, 'lb_compact_frames'):
            self._set_text('compact_frames', self.lb_compact_frames, '0')
        self._sync_rule()
        self._set_text('time', self.lb_time, '时间 00:00.00')

    def toggle_manual_pause(self):
        """手动「暂停计数」：数字按住不动，方便对着游戏/录像逐段核对。

        和游戏自己的暂停无关 —— 那条路一直按费用条算。这里只是让计数器不再往
        total 上加：读数、预览照常刷新，只是数字不动。再按一次恢复（恢复时重新起锚，
        按住的那一段既不会事后补进来、数字也不会跳）。符号画面变了的话是因为这个
        开关只管计数，不管特征提取。
        """
        self.monitor.toggle_manual_pause()
        self._sync_ctrl_row()          # 主按钮的字跟着三态走（开始 / 暂停 / 继续）

    def _show_rate_custom(self, on: bool) -> None:
        """「自定义」那一截（说明 + 输入框 + 应用）按需铺。

        2026-10-13 用户：「自定义不要一直写在外面，选择自定义再显示输入框」。
        只动这一个子 Frame（pack / pack_forget）：那一行的行高是定死的
        （RATE_ROW_H），所以铺与不铺面板尺寸、位置一模一样。
        """
        on = bool(on)
        self._rate_custom_open = on
        packed = self.fr_rate_custom.winfo_manager() != ''
        if on and not packed:
            self.fr_rate_custom.pack(side='left')
        elif not on and packed:
            self.fr_rate_custom.pack_forget()

    def _on_rate_pick(self, label):
        """下拉框选中某一项。选「自定义」不切档，只把输入框铺出来、光标丢进去。"""
        if label == RATE_CUSTOM_LABEL:
            self._show_rate_custom(True)
            self.en_rate.focus_set()
            self.en_rate.select_range(0, 'end')
            # 下拉框回显真实值，免得看上去像已经切过去了
            self.rate_var.set(_rate_label(self._current_rate()))
            return
        v = self._rate_labels.get(label)
        if v is not None:
            self.apply_cost_rate(v)

    def _current_rate(self) -> float:
        """此刻**真正在用**的「一费几个逻辑帧」。

        窗口模式刚起来时 monitor.counter 还是 None（Counter 要等第一次 set_layout 才建），
        而那时真正决定档位的是 monitor.cost_rate（run_monitor 从 cost_rate.json 读出来的
        存盘值）。旧代码这里直接回落到默认的 30，于是存盘值是 39 时面板写着「30 正常」、
        实际却在按 39 帧/费数 —— 用户 2026-10-12 报的「1 费却是 36 帧」就是这么来的
        （实测那段录像：30 帧/费 记 29/29/28/32 帧，39 帧/费 记 37/38/36/42 帧）。
        """
        if self.monitor.counter is not None:
            return self.monitor.counter.frames_per_cost
        rate = getattr(self.monitor, 'cost_rate', None)
        try:
            v = float(rate)
        except (TypeError, ValueError):
            return DEFAULT_FRAMES_PER_COST
        return clamp_frames_per_cost(v) if v > 0 else DEFAULT_FRAMES_PER_COST

    def _sync_rate_row(self):
        """把「回费效率」那一行刷成 _current_rate()。填过一次就不动（每拍都会调）。"""
        want = _rate_label(self._current_rate())
        if self.rate_var.get() != want:
            self.rate_var.set(want)

    def _refresh_rate_display(self) -> None:
        """Menubutton 的显示文字 = 当前档位 + 和校准键一致的倒三角。"""
        self.rate_display_var.set('%s ▾' % self.rate_var.get())

    def apply_rate_entry(self):
        """「应用」按钮：把输入框里的数当成**回费效率百分比**切档。"""
        text = self.en_rate.get().strip()
        if text.endswith('%'):
            text = text[:-1].strip()
        try:
            percent = float(text)
        except ValueError:
            return                      # 填的不是数：不切档（底部那行只留七个词）
        if not (percent > 0):
            return                      # 0 / 负数同样不切档
        self.apply_cost_rate(_percent_to_frames(percent))

    def apply_cost_rate(self, value):
        """切到某个回费速率：立刻生效 + **清零** + 写回设置文件。

        清零这一步是用户 2026-10-14 要的（「切换回费效率自动清零的优化」）：
        切档位意味着「从现在起按新档数」，把上一档已经数出来的帧接着往下算没有
        意义 —— 旧代码是按比例换算（30 -> 60 时已数的 30 帧变成 60 帧），数字
        会当场跳一下，看着像数错了。语义和「清零」那个键完全一样：停止 + 归零
        + 主按钮三态拉回「开始」（复用 _reset_count）。
        """
        v = clamp_frames_per_cost(value)
        self.monitor.set_cost_rate(v)
        self.rate_var.set(_rate_label(v))
        # 切到已知档位就把那一截收起来；要是填的百分比不在预设档位上（下拉自己会
        # 显示成「76.9%  自定义」）就留着，方便接着微调。
        self._show_rate_custom(not _is_preset_rate(v))
        self.en_rate.delete(0, 'end')
        try:
            save_cost_rate(self.settings_path, v)
        except OSError as exc:
            print('%s存盘失败：%s' % ('回费速率', exc), file=sys.stderr)
        self._reset_count('应用完成')      # 切档位 = 一次「应用」

    def recalibrate(self):
        """重新校准：把「从屏幕哪块读、当前相位对到哪一帧」重新对一遍。

        只有「校准」那个按钮走这里，真正的活在 LiveMonitor.recalibrate 里：重找窗口、
        按当前客户区重算 ROI、采样线程死了就拉起来。**已经数出来的帧数不动** ——
        它的语义是「重新对准」，不是「清零」（清零有单独那个按钮）。

        什么时候需要它：游戏窗口被拖走/改了大小、换了分辨率，或者采样线程因为某次
        异常停了 —— 那时状态行会红着告诉你（见 _tick_body 的看门狗）。
        """
        if self._src_kind == 'window':
            # 读窗口这条链路：重新抓一遍（自动对齐 + 量条槽）。校准表里有这个
            # (进程名, 客户区尺寸) 的那份就直接套用，几毫秒；没有才跑网格搜索。
            # 数出来的帧数保留（_adopt_window 里把 Counter 接过来），本来在数就接着数。
            note = '窗口：重新校准（几秒钟，帧数保留）'
            self.start_window_calib(self._window_win, note=note)
            return note
        note = self.monitor.recalibrate()
        # 让看门狗从这一刻重新计时：否则刚重开就会被「之前停了 8 秒」立刻再报一次。
        self._last_ticks = self.monitor.stats.ticks
        self._stall_since = 0.0
        self._stall_logged = False
        # monitor 那句结论（'重新校准完成…' / '没找到窗口'）不再往底部写（词表见
        # NOTE_WORDS）；**没找到窗口时不许写「校准完成请开始」** —— 原因只印控制台。
        if self.monitor.window is not None:
            self._set_note('校准完成请开始', hold=6.0)
        return note

    def back_to_live(self):
        """切回游戏窗口。原来那条实时链路整个留着，重新起线程就行。

        切走时把「我们钉上去的置顶」还回去 —— 否则播放器会一直盖在所有窗口最上面。
        """
        # 选窗口的对话框还开着时点了「PC端」：取消那个待切换状态，按钮立刻回 PC端。
        self._src_pending = None
        if self._src_kind == 'live':
            self._sync_ctrl_row()
            return
        try:
            self.monitor.stop()
        except Exception:                         # noqa: BLE001
            pass
        if self._window_src is not None:
            try:
                self._window_src.close()
            except Exception:                     # noqa: BLE001
                pass
            self._window_src = None
        self._release_pin()
        self._window_win = None
        self.monitor = self.live_monitor
        self._src_kind = 'live'
        self._sync_ctrl_row()
        self._load_calib()                        # 实时的 ROI 微调在 layout_calib.json 里
        self._apply_deltas()
        # 换来源 = 新计数（用户：「切换模式自动清零」）—— 切过去是**待命**态，
        # 点「开始」才数（和读窗口那条链路一个规矩，两边都一眼看得出没在数）。
        self._reset_count()
        self.lb_source.configure(text='PC端（实时游戏窗口）', fg=UI_DIM)

    # ---------------- 读窗口 ----------------
    #
    # 第 3 条需求「多样接口」的第二条路：读**屏幕上正在显示的一个窗口**（游戏，或者
    # 播放器里正在放的一段录屏）。和 video.py 那套基类只差「帧从哪来」这一环，
    # 所以采样 / 计数 / 打轴 / CSV 一行都不用改 —— 换成 window.WindowMonitor 就行。
    #
    # 用户要的顺序：打开录屏 → 置顶 → 点「读取窗口…」选它 → 自动校准（也可以
    # 「框选费用条」手动圈）→ **点「开始计数」**才起采样线程。

    def _window_dialog(self, title: str, on_pick, sub: str = '',
                       ok: str = '读这个窗口', on_cancel=None):
        """选窗口的对话框。只列客户区 >= 320x240 的（再小的就不是游戏画面了）。

        2026-10-13 重做（设计图 out/design/p53_ui_dialogs.png，用户：「都改成这一版吧」）。
        以前是一个 Listbox，一条 = str(WindowInfo)：进程名 / pid / 分辨率 / 坐标 / 标题
        全挤在一行里（实测「TextInputHost.exe [pid=22912] 2560x1600 @(0,0)  Windows
        输入体验」），扫一眼分不清哪个是哪个，标题长了还被 Listbox 从中间切断。
        现在自己画在 Canvas 上：一条两行（进程名 + 分辨率一行，窗口标题一行弱色），
        长的用 _elide 收尾；顺手补「刷新」（列表原来只有建窗那一刻的快照）和右上角的 ×。
        """
        from .win32 import list_windows
        top = tk.Toplevel(self.root)
        top.configure(bg=UI_BG)
        top.attributes('-topmost', True)
        top.overrideredirect(True)
        ROW, PAD = 62, 6           # 一条两行 62px；一屏四条
        cv_w, cv_h = 560, ROW * 4 + PAD * 2

        def close():
            top.destroy()
            if on_cancel is not None:
                on_cancel()

        _dialog_header(top, title, close)
        hint = tk.Frame(top, bg=UI_BG)
        hint.pack(fill='x', padx=10, pady=(7, 0))
        self._label(hint, sub or '客户区 ≥ 320×240 的窗口 · 双击可直接选中', 9,
                    UI_DIM).pack(side='left')
        cv = tk.Canvas(top, bg=SUNKEN, highlightthickness=0, width=cv_w, height=cv_h,
                       cursor='hand2')
        cv.pack(padx=10, pady=(6, 0))
        row = tk.Frame(top, bg=UI_BG)
        row.pack(fill='x', padx=10, pady=(8, 9))
        state = {'wins': [], 'sel': 0, 'first': 0}

        def visible():
            return max(1, (cv_h - PAD * 2) // ROW)

        def redraw():
            cv.delete('all')
            wins = state['wins']
            if not wins:
                cv.create_text(14, 12, anchor='nw', fill=UI_DIM, font=(FONT_UI, 10),
                               text='（没有找到可见的窗口 —— 把游戏 / 播放器窗口露出来，'
                                    '点「刷新」）')
                return
            vis = visible()
            state['first'] = max(0, min(state['first'], len(wins) - vis))
            for k in range(state['first'], min(len(wins), state['first'] + vis)):
                w = wins[k]
                y = PAD + (k - state['first']) * ROW
                if k == state['sel']:
                    cv.create_rectangle(4, y, cv_w - 4, y + ROW - 6, fill=CARD_HI,
                                        outline='')
                cv.create_text(16, y + 8, anchor='nw', fill=UI_FG,
                               font=(FONT_UI, 10, 'bold'), text=w.exe)
                off = _tkfont((FONT_UI, 10, 'bold')).measure(w.exe)
                cv.create_text(16 + off + 10, y + 9, anchor='nw', fill=UI_DIM,
                               font=(FONT_NUM, 10),
                               text='%d×%d' % (w.client[2], w.client[3]))
                cv.create_text(16, y + 30, anchor='nw', fill=UI_DIM, font=(FONT_UI, 9),
                               text=_elide(w.title or '（无标题）', (FONT_UI, 9),
                                           cv_w - 40))
            if len(wins) > vis:
                cv.create_text(cv_w - 12, cv_h - 10, anchor='se', fill=FAINT,
                               font=(FONT_UI, 8),
                               text='%d–%d / %d · 滚轮翻页'
                                    % (state['first'] + 1,
                                       min(len(wins), state['first'] + vis), len(wins)))

        def refresh():
            wins = [w for w in list_windows()
                    if w.client[2] >= 320 and w.client[3] >= 240]
            state['wins'] = wins
            state['sel'] = min(state['sel'], max(0, len(wins) - 1))
            redraw()

        def choose():
            wins = state['wins']
            if not wins:
                return
            win = wins[state['sel']]
            top.destroy()
            on_pick(win)

        def hit(e):
            k = state['first'] + (e.y - PAD) // ROW
            return k if 0 <= k < len(state['wins']) else None

        def click(e):
            k = hit(e)
            if k is not None and k != state['sel']:
                state['sel'] = k
                redraw()

        def dbl(e):
            if hit(e) is not None:
                choose()

        def wheel(e):
            state['first'] += -1 if e.delta > 0 else 1
            redraw()

        cv.bind('<Button-1>', click)
        cv.bind('<Double-Button-1>', dbl)
        cv.bind('<MouseWheel>', wheel)
        self._btn(hint, '刷新', refresh, style='ghost', padx=6, pady=1).pack(side='right')
        self._btn(row, ok, choose, style='primary').pack(side='left')
        self._btn(row, '取消', close, style='ghost').pack(side='left', padx=8)
        refresh()
        _place_dialog(top, self.root)

    def read_window(self):
        """读一个窗口：选窗口 -> 后台校准 -> 等用户点「开始计数」。"""
        if self._window_busy:
            return
        # 用户一选「窗口」这个模式，按钮就立刻写「校准：窗口▾」；校准失败或取消
        # 选窗口时再恢复（用户 2026-10-19：「应该一切换模式就变成校准：窗口」）。
        self._src_pending = 'window'
        self._sync_ctrl_row()
        self._window_dialog('读取窗口', self.start_window_calib,
                            sub='选中哪个就读它 · 校准完点「开始」才起采样',
                            ok='读这个窗口', on_cancel=self._cancel_source_switch)

    def _cancel_source_switch(self):
        """选窗口 / 校准没成：把按钮恢复成当前真正在用的输入源。"""
        self._src_pending = None
        self._sync_ctrl_row()

    def start_window_calib(self, win, box=None, force: bool = False, note: str = ''):
        """在后台线程里校准一个窗口。

        box 是用户框选的费用条（**客户区坐标**），给了就走「手动校准」那条路。
        进度写在 _window_stage 里，主线程在 _poll_window 里读（后台线程不碰 Tk）。
        """
        if self._window_busy:
            return
        self._window_busy = True
        self._window_stage = ('align', -1.0, '准备…')
        self._window_result = None
        # 目标窗口不能被盖住（盖住的那块抓到的是盖它的那个窗口）：选完窗口**就钉**
        # （用户 2026-10-11：「窗口模式置顶删除，默认置顶」）。校准本身也要看得见画面。
        self._pin_window(win)
        self._set_note('正在校准', hold=0.0)
        threading.Thread(target=self._window_worker, name='akframe-window', daemon=True,
                         args=(win, box, force)).start()

    def _window_worker(self, win, box, force: bool):
        """后台线程：算完把结果放进 _window_result，主线程下一拍取走。

        box 是「手动校准」交回来的东西：一个 Rect（只圈了费用条）或者
        {目标名: Rect}（按钮也是用户自己钉的，见 BoxPicker._apply）。给了它就**不做**
        自动对齐 / 量条槽 / 搜按钮 —— 用户已经把 ROI 指出来了（见 WindowSource）。
        """
        if isinstance(box, dict):
            bar_box, pause_box = box.get('bar'), box.get('pause')
            speed_box = box.get('speed')
        else:
            bar_box, pause_box, speed_box = box, None, None
        if bar_box is not None:
            self._window_progress('buttons', -1.0, '按框选钉住 ROI…')
        try:
            src = WindowSource(win, templates=self.templates,
                               progress=self._window_progress, use_profile=not force,
                               bar_box=bar_box, pause_box=pause_box, speed_box=speed_box)
            note = src.manual_note
        except BaseException as exc:           # noqa: BLE001  连崩溃也要报给界面看
            self._window_result = (None, exc, win, '')
        else:
            self._window_result = (src, None, win, note)

    def _window_progress(self, stage, frac, note=''):
        self._window_stage = (stage, frac, note or '')

    def _poll_window(self) -> bool:
        """主线程每拍看一眼窗口校准那道工序。返回 True = 这一拍只画进度。"""
        if self._window_result is not None:
            src, exc, win, note = self._window_result
            self._window_result = None
            self._window_busy = False
            if exc is not None:
                self._release_pin()        # 校准没成：把刚钉上去的置顶还回去
                self._src_pending = None   # 按钮回到真正在用的输入源
                self._sync_ctrl_row()
                print('读窗口失败：%s' % exc, file=sys.stderr)
            else:
                self._adopt_window(src, win, note)
            return False
        if not self._window_busy:
            return False
        stage, frac, note = self._window_stage
        pct = '' if frac < 0 else ' %.0f%%' % (frac * 100.0)
        self._set_text('perf', self.lb_perf,
                       '%s%s  %s' % (WINDOW_STAGES.get(stage, stage), pct,
                                                 note or '…'), fg=UI_DIM)
        self._set_note('正在校准', hold=0.0)
        # 看门狗在这段时间不能计时：否则校准一完就会被「之前停了 8 秒」立刻报一次
        self._last_ticks = self.monitor.stats.ticks
        self._stall_since = 0.0
        self._stall_logged = False
        return True

    def _adopt_window(self, src: WindowSource, win, note: str = ''):
        """校准好了：把面板切到这条窗口链路。**不自动起线程** —— 等用户点「开始计数」。

        只有「重新校准同一个窗口」才把数出来的帧数接过来（和 live.recalibrate 一个语义：
        重新对准，不是清零）。第一次读某个窗口时是一份全新的计数。
        """
        same = self._window_win is not None and self._window_win.hwnd == win.hwnd
        was_running = bool(same and self.monitor.alive)
        old = self.monitor
        rate = getattr(old, 'cost_rate', DEFAULT_FRAMES_PER_COST)
        neg = parse_negative(getattr(old, 'negative_mode', 'auto'))
        paused = bool(getattr(old, 'manual_pause', False))
        old_counter = old.counter if was_running else None
        try:
            old.stop()
        except Exception:                      # noqa: BLE001
            pass
        # 旧的帧来源要放掉。重校准同一个窗口时 self._window_src 就是 old.src，别关两遍。
        if not same and self._window_src is not None:
            try:
                self._window_src.close()
            except Exception:                  # noqa: BLE001
                pass
        if isinstance(old, WindowMonitor):
            try:
                old.src.close()
            except Exception:                  # noqa: BLE001
                pass
        elif not same:
            self.live_monitor = old             # 实时那条链路留着，等「切回实时」

        mon = WindowMonitor(win, source=src, layout=src.auto_layout,
                            templates=self.templates, cost_rate=rate,
                            negative=neg)
        mon.set_manual_pause(paused)            # 「暂停计数」是跨来源的开关，别被切没了
        if old_counter is not None:
            # 重新校准不该把数出来的帧数清掉；只搬 elapsed 会被下一拍覆盖，见 Counter.adopt
            mon.counter.adopt(old_counter)
            mon.counter.resync()
            # 时间基准也要接着走：新监视器是刚建的，_t0 比旧的大，不接过去的话
            # 计数器会看到一个**倒退**的时间戳（Counter.step 里 dt<=0 只能兑成 1/fps，
            # 白白丢一点时间）。start(reset_clock=False) 正是为这个语义准备的（见它的注释）。
            mon._t0 = old._t0
        self._window_src = src
        self._window_win = win
        self._src_pending = None
        self._src_kind = 'window'
        self.monitor = mon
        # 窗口的 ROI 是跟着「进程名 + 客户区尺寸」走的一份独立校准表（window_calib.json），
        # 和实时那套人工微调（layout_calib.json）不是一回事，切过来时清零
        self.deltas = {k: [0, 0, 0, 0] for k in ROI_ORDER}
        self.calib_scale = None
        if not same:
            # 换窗口 / 从 PC端 切过来 = 一份**全新**的计数（用户：「切换模式自动清零」）。
            # 重新校准同一个窗口则相反：帧数要接着数（见上面 adopt 那一段）。
            self._reset_count()
        self.lb_source.configure(
            text='手动校准：窗口 %s ｜ 客户区 %dx%d ｜ %s ｜ %s'
                 % (win.exe, win.client[2], win.client[3],
                    '自己框的' if src.manual else '自动试出来的',
                    ' ｜ '.join(src.notes[-2:])), fg=UI_FG)
        self._last_ticks = mon.stats.ticks
        self._stall_since = 0.0
        self._stall_logged = False
        if was_running:
            mon.start(reset_clock=False)     # 本来在数就接着数（时间基准不能倒退）
        # 顺序要放在起线程**之后**：_counting_started 是「用户点过开始」那一态，
        # 底部那一行和主按钮都看它。写在 mon.start() 前面的话，「本来在数、半路重新
        # 校准」这一刻它还是 False，而线程已经在跑了 —— 面板会写着「未开始」而数字
        # 在涨（用户 2026-10-17 收紧词表之后，这一拍不再有那句「已校准（帧数接着数）」
        # 盖着，当场就露出来了）。
        self._counting_started = mon.alive
        self._update_start_btn()
        # 校准的结论只用**提示行那一行**说（用户 2026-10-11：「下方的教程删除」）。
        # 细节（src.describe / src.notes）搬进「当前输入」那行读数（fr_diag，不铺出来），
        # 要排查时仍然看得到。
        if not src.verified and not src.manual:
            print('自动校准没把握（点「手动校准」）', file=sys.stderr)
        elif not was_running:
            # 本来就在数的话帧数接着走，状态行自己会写「正在计数」—— 不抢那一句
            self._set_note('校准完成请开始', hold=6.0)

    def toggle_count(self):
        """「开始计数」/「停止计数」（主按钮）：采样线程由这一下控制。

        两条链路都走这里。实时链路原来没有「停」的地方（run_monitor 一进来就 start），
        2026-10-10 照用户确认的示意图打通：停下来是真的把采样线程停掉（省 CPU、
        也不再读屏幕），再点就重新起来。

        停止期间画面照样在动，所以**恢复时必须重新起锚**（resync）—— 否则那一段
        没读到的条会被当成「条走了这么多帧」一次性补进计数里，而用户刚说的是别数了。
        已经数出来的帧数一直保留（要归零请按 C）。
        """
        mon = self.monitor
        if mon.alive:
            mon.stop()
        else:
            # reset_clock=True：停止这一段挂钟不算进来（t 从头来，dt<=0 只当一拍）。
            # resync / mark_zero_start 已经在 mon.start() 里做了：启动前的费用条相位
            # 不补帧（见 LiveMonitor.start）。
            mon.start()
        self._counting_started = mon.alive
        self._last_ticks = mon.stats.ticks
        self._stall_since = 0.0
        self._stall_logged = False
        self._update_start_btn()

    def _update_start_btn(self):
        """主按钮上的字（开始计数 / 停止计数 …）—— 统一由 _sync_ctrl_row 算。"""
        self._sync_ctrl_row()

    def manual_calib(self):
        """「手动校准」那个键：两种模式各有一套，按模式分派。

        PC端（实时游戏窗口）：ROI 是按分辨率的实测表**推算**出来的，人工那一步是挪
        格子（微调差值 -> layout_calib.json），所以开二级窗口，见 open_calib_dialog。
        窗口（录屏 / 播放器）：画面被缩放过（实测 VLC 里 2560x1600 缩到 0.4777 倍），
        推出来的框落不到条上，只能**对着参照图圈一遍**（box_bar -> window_calib.json）。

        两条路都有放大镜（用户 2026-10-11：「最好加一个放大镜，放大部分画面方便对齐」）：
        二级窗口里是**当前目标那个 ROI** 的原图放大（切目标就跟着换，见 _render_previews），
        取景器里是框内那一块放大（红线 = 特征真正取样的那几行）。
        两份校准表的键都不一样（分辨率 / 进程名 + 客户区尺寸），所以合不成一件事。
        """
        if self._src_kind == 'window':
            self.box_bar()
        else:
            self.open_calib_dialog()

    def _pin_window(self, win):
        """把目标窗口钉到最上层 —— **默认就这么干**（用户 2026-10-11：
        「窗口模式置顶删除，默认置顶」）。

        为什么敢默认钉：这条链路是抓**屏幕上那块像素**的，目标被盖住一角，压住的
        那块读到的就是别人的画面（费用条在右下角），等于整条链路瞎了。而第 39 轮
        已经把「每 0.7 秒无条件重钉」改成「先复核再动手」（见 _keep_pin）—— 钉上之后
        稳态一个系统调用都不发，所以不会再出现「窗口会闪」。

        钉失败（系统不让）不用在这儿报：_keep_pin 每 0.7 秒复核一次，失败只印控制台。
        """
        hwnd = int(win.hwnd)
        self._pinned_hwnd = hwnd
        self._pin_at = 0.0                  # 下一拍立刻复核一次
        try:
            ok = set_topmost(hwnd, True)
        except Exception:                      # noqa: BLE001
            ok = False
        if ok:
            self._raise_ours()              # 抬目标会把它压到我们所有窗上面，得抢回来

    def _release_pin(self):
        """把我们钉上去的置顶还回去（窗口已经关了就拉倒）。"""
        if not self._pinned_hwnd:
            return
        try:
            set_topmost(self._pinned_hwnd, False)
        except Exception:                      # noqa: BLE001
            pass
        self._pinned_hwnd = None

    # ---------- 置顶（读窗口那条链路）----------

    def _keep_pin(self, now):
        """**复核**目标窗口的置顶（每 PIN_KEEP_S 秒一次）—— 只在真丢了标记时才动手。

        为什么钉一次不够：这条链路是抓**屏幕上那块像素**的，目标窗口被压住一角，压住的
        那块读到的就是别人的画面（费用条在右下角、按钮在右上角，压住等于整条链路瞎了）。
        而置顶这个状态并不牢靠：播放器切全屏 / 换下一段视频会**重建窗口**，新窗口不带
        WS_EX_TOPMOST 标记。

        2026-10-11 改法（用户：「在读取视频时窗口会闪解决一下」）：先问一句再动手。
        旧写法无条件 set_topmost(HWND_TOPMOST) —— 它除了打标记，还顺手把目标抬到置顶层
        最上面，于是必须紧接着把我们自己的窗全抢回来（_raise_ours）。这一抬一抢每 0.7 秒
        来一次，全屏播放器就会盖住面板一下再让开，用户看到的就是「窗口会闪」。

        现在只有三种情况，且只有第二种会发系统调用：
            标记还在   -> 什么都不做（稳态零闪烁）
            标记丢了   -> 补钉 + 抬我们的窗（这一下会闪，但确实需要，否则目标会被盖住）
            系统不让钉 -> 报一次，让用户自己在播放器里勾「总在最前」

        每拍都被 _tick_body 调（拖面板期间除外），**不**看我们自己的对话框开没开 ——
        那道门是第 39~43 轮的写法，会让置顶在里面开着的时候整段停摆，见 _raise_ours。
        """
        if now - self._pin_at < PIN_KEEP_S:
            return
        self._pin_at = now
        hwnd = self._pinned_hwnd
        if hwnd is None:
            return                          # 没在读窗口：不钉（见 _pin_window）
        # 判据里**不**看 self._window_win：第一次校准那一整段（自动那条路是几十秒）
        # _window_win 还是 None，而那时窗口早就钉上了 —— 按老的写法这段复核是停摆的，
        # 目标在这期间丢了标记就再没人钉（第 44 轮顺手补上）。
        if not is_window(hwnd):
            # 窗口没了（被关掉 / 播放器重建了它）。不自动换一个 —— 换窗口要重新校准、
            # 帧号也得从头数，那是用户的决定；这里只在控制台说一声。
            self._pinned_hwnd = None
            print('目标窗口不见了，重新选一个（校准 → 窗口）', file=sys.stderr)
            return
        try:
            if is_topmost(hwnd):
                # 标记还在：不用动目标（动它就闪）。但**我们自己可能被它压住了** —— 见
                # _raise_if_covered 里的实测：用户点一下播放器，它就跑到置顶层最上面。
                self._raise_if_covered(hwnd)
                return
        except Exception:                   # noqa: BLE001
            pass
        try:
            ok = set_topmost(hwnd, True)
        except Exception:                   # noqa: BLE001
            ok = False
        if ok:
            self._raise_ours()              # 抬目标会把它压到我们所有窗上面，得抢回来
            return
        print('系统不让置顶（手动勾播放器「总在最前」）', file=sys.stderr)

    def _our_windows(self) -> list:
        """我们自己开着的顶层窗口：面板 + 所有还铺在屏幕上的 Toplevel。

        为什么两个用途共用一个列表（第 44 轮）：_own_dialog_open() 要知道「除了面板还有
        没有别的窗」，_raise_ours() 要挨个把它们抬起来。判据分开写就会账对不上 ——
        一边认为没开对话框、另一边却真有扇窗压着目标。

        Tk 的顶层窗有两块句柄（winfo_id() 给的是里面的 TkChild），要动 Z 序得先换成
        外面那个，见 win32.top_level。
        """
        out = [self.root]
        for w in self.root.winfo_children():
            if isinstance(w, tk.Toplevel):
                try:
                    if w.winfo_exists() and w.winfo_ismapped():
                        out.append(w)
                except tk.TclError:
                    continue
        return out

    def _own_dialog_open(self) -> bool:
        """我们自己有没有开着对话框 / 取景器（= 除了面板还有别的顶层窗）。"""
        return len(self._our_windows()) > 1

    def _raise_ours(self):
        """把我们自己的窗口全抬到目标窗口上面（同一置顶层里，最后抬上来的在最上面）。

        为什么不是只抬面板（第 44 轮改）：钉目标那一下（SetWindowPos 到 HWND_TOPMOST）
        除了打标记，还会把目标抬到**置顶层的最上面** —— 被它压下去的不只是面板，还有
        开着的对话框和取景器。第 39~43 轮的对策是「开着对话框就干脆别去钉」
        （_tick_body 里那道 _own_dialog_open 门），代价是那段时间置顶**整段停摆**：
        只要目标在这期间丢了标记（播放器自己重设窗口 / 换下一段视频 / 切全屏），就再也
        没人把它钉回去，而面板上什么都不会说 —— 用户报的「读取窗口无法保持置顶」就是它。

        现在门拆了，改成「钉完把自己人全抬回来」：既不丢置顶，取景器也照样盖在目标上面。
        抬不起来不算故障：这条链路唯一的硬要求是「目标窗口别被别的窗口盖住」，
        面板压不上去只影响用户看不看得见数字，不该因此把提示行刷红。
        """
        for w in self._our_windows():
            try:
                hwnd = top_level(w.winfo_id())
                if hwnd:
                    raise_window(hwnd)
            except Exception:                  # noqa: BLE001
                pass

    def _raise_if_covered(self, hwnd) -> bool:
        """目标跑到我们某个窗上面了吗？是就把我们自己抬回来（返回有没有抬）。

        为什么光看 WS_EX_TOPMOST 标记不够（第 44 轮的真 bug）：置顶是一**层**，同一层里
        最后被抬起来的在最上面 —— 用户点一下正在读的那个播放器，它就被系统抬到这一层的
        最上面，我们自己的面板 / 取景器当场被压到下面去，而标记还好好地挂着。实测真 VLC：

            钉完        VLC rank=17、面板 rank=13   （面板在上面）
            点一下 VLC   VLC rank=14、面板 rank=17   （面板被压下去）
            之后 189 拍  set_topmost 一次都没发      （标记还在，没人发现）

        所以每 PIN_KEEP_S 秒补一句 z 序的复核。抬的时候只动我们自己（raise_window），
        **不碰目标** —— 碰目标（SetWindowPos HWND_TOPMOST）就会闪一下，那正是第 39 轮
        用户报的「读视频时窗口会闪」。
        """
        try:
            for w in self._our_windows():
                h = top_level(w.winfo_id())
                if h and is_above(hwnd, h):
                    self._raise_ours()
                    return True
        except Exception:                      # noqa: BLE001
            pass
        return False

    def _roi_hits(self) -> list:
        """面板压住了哪几个**被读的 ROI**（费用条 / 暂停键 / 倍速键）。

        判据为什么不看整个客户区：读窗口的典型用法就是拿播放器放全屏录屏，客户区覆盖
        整块屏幕 —— 那时「面板和客户区相交」永远成立，天天报警等于没报警（实测
        Desktop 2026.10.09 20.13.34：媒体播放器客户区 2560x1539，面板怎么摆都在里面）。
        真正会把读数弄错的是**面板压住了 ROI 自己**：那块像素抓到的是面板的灰色，计数
        就卡在那个帧号上，而用户完全看不出为什么（冷启那段「莫名卡死」就是这么来的）。
        返回给人看的中文名，空列表 = 没压住任何 ROI。
        """
        win = self._window_win
        if win is None or self._src_kind != 'window':
            return []
        lay = getattr(self.monitor, 'layout', None)
        if lay is None:
            return []
        cx, cy = win.client[0], win.client[1]
        px, py = self.root.winfo_rootx(), self.root.winfo_rooty()
        pw, ph = self.root.winfo_width(), self.root.winfo_height()
        hits = []
        for name, label in (('bar', '费用条'), ('pause', '暂停键'), ('speed', '倍速键'),
                            ('sign', '减号框')):
            r = getattr(lay, name, None)
            if r is None:
                continue
            rx, ry = cx + r.x, cy + r.y
            if px < rx + r.w and rx < px + pw and py < ry + r.h and ry < py + ph:
                hits.append(label)
        return hits

    def _log_roi_overlap(self):
        """面板压住了 ROI 时只印控制台。

        压住的那块像素读到的是面板自己，计数会卡在那个帧号上；这条诊断仍然有用，
        但界面中间不再铺告警条（用户要求删掉）。状态没变就不重复印，免得刷屏。
        """
        hits = tuple(self._roi_hits())
        if hits == self._roi_hits_logged:
            return
        self._roi_hits_logged = hits
        if hits:
            print('面板压住了「%s」—— 挪开它，压住的那块读到的是面板自己'
                  % '」「'.join(hits), file=sys.stderr)

    def _log_res_warn(self, warn: str) -> None:
        """monitor 给的告警只印控制台；同一条连续出现时不重复印。"""
        warn = warn or ''
        if warn == self._res_warn_logged:
            return
        self._res_warn_logged = warn
        if warn:
            print('告警：' + warn, file=sys.stderr)

    # ---------- 框选费用条 ----------

    def box_bar(self):
        """框选 ROI（读窗口那条链路）：拿**参照图**让用户圈，不是蒙着屏幕凭手感拖。

        为什么换成参照图：窗口里的画面是缩放过、还可能带黑边的（实测 VLC 里
        2560x1600 缩到 0.4777 倍），屏幕上差两个像素就是好几个逻辑帧的相位误差 ——
        用户的原话是「手动截取不准确，需要参照物」。参照图上的刻度尺 + 放大镜（四条边 +
        平移 + 滚轮局部放大）把这一层误差压到 0，用的就是 BoxPicker 那套参照图取景器。

        2026-10-11 第二轮起三个 ROI 都能在这儿框（用户：「暂停键倍速键也会截取不到，
        需要手动校准；最好加一个放大镜，放大部分画面方便对齐」）：自动搜按钮搜不到时，
        暂停 / 倍速那两路只能靠用户自己指，放大镜就是给他对位置用的。
        """
        if self._src_kind != 'window' or self._window_win is None:
            return                      # 还没读窗口：先去「校准 -> 读取窗口」
        if self._picker is not None:
            return
        win = self._window_win
        size = (int(win.client[2]), int(win.client[3]))

        def fetch(_i):
            # 参照图 = 这个窗口客户区的**当前**一帧；刻度尺那层的预测位置只是参考
            return (grab_window_client(win, Rect(0, 0, size[0], size[1])),
                    build_window_layout(win.exe, size[0], size[1]))

        self._picker = BoxPicker(self.root, fetch, 1, 0, on_apply=self._apply_window_box,
                                 on_close=self._picker_closed)

    def _picker_closed(self):
        """取景器关掉了（应用 / 取消 都算）——把引用清掉。

        不清的后果是「手动校准」这个键**再也点不动**（box_bar 开头那句
        `if self._picker is not None: return` 会一直命中），用户报的
        「手动校准点取消后有时会无法再次手动校准」就是它。
        """
        self._picker = None

    def _apply_window_box(self, box):
        """用户框完了（客户区坐标）：按这些框重算三个 ROI，并记进窗口校准表。

        取景器交回来的可能是**一个框**（只圈了费用条，按钮留给后端去自动搜），也可能是
        {目标名: Rect}（费用条 + 用户自己钉的按钮，见 BoxPicker._apply）。
        """
        self._picker = None
        win = self._window_win
        if win is None:
            return
        what = '框了 %d 块' % len(box) if isinstance(box, dict) else '框了 %dx%d' % (box.w, box.h)
        self.start_window_calib(win, box=box, note='按框选校准（%s）' % what)

    # ---------------- 打轴器 ----------------

    def import_timeline(self):
        """选一个 md 轴文件（默认从项目里的 maps/ 开始找）。"""
        path = filedialog.askopenfilename(
            parent=self.root, title='选择轴文件（Markdown）', initialdir=self._maps_dir(),
            filetypes=[('Markdown 轴文件', '*.md'), ('文本文件', '*.txt'),
                       ('所有文件', '*.*')])
        if path:
            self.load_timeline(path)

    def load_timeline(self, path: str):
        try:
            with open(path, encoding='utf-8-sig') as fh:
                text = fh.read()
        except OSError:
            self._set_note('导入失败请重试')
            return
        self._timeline_path = os.path.abspath(path)
        self._set_axis_text(text)
        tl = parse_lines(text.splitlines(), source=self._timeline_path)
        if not tl.cues:
            self._set_note('导入失败请重试')
            return
        self._use_timeline(tl)
        self._refresh_prom_menu()
        if self._axis_dlg is not None:
            self._axis_dlg.set_active_path(self._timeline_path)
            self._axis_dlg.set_text(text, path=self._timeline_path)
        self._set_note('应用完成')

    def reload_timeline(self):
        """重新解析当前轴：来自文件就重读文件，来自面板就重新解析输入框。"""
        if self._timeline_path:
            self.load_timeline(self._timeline_path)
            return
        if self.prompter.timeline is not None:
            self.apply_axis_text()
            return

    def _refresh_prom_menu(self) -> None:
        menu = getattr(self, 'prom_menu', None)
        if menu is None:
            return
        menu.delete(0, 'end')
        entries = self.timeline_store.list_entries() if hasattr(self, 'timeline_store') else []
        if entries:
            for ent in entries[:20]:
                cur_mark = '● ' if (self._timeline_path and os.path.normcase(self._timeline_path) == os.path.normcase(ent.path)) else '   '
                stem = os.path.splitext(ent.name)[0]
                menu.add_command(
                    label=f'{cur_mark}{stem}  [{ent.cue_count}条]',
                    command=lambda p=ent.path: self.load_timeline(p),
                )
            menu.add_separator()
        menu.add_command(label='打开轴库与编辑器…', command=self.open_axis_dialog)

    def adjust_scale_font(self, delta: int) -> None:
        """调节打轴器滚动刻度字号（13..26），同步适配行高与防重叠间距并持久化。"""
        new_sz = max(13, min(26, int(getattr(self, '_scale_font_size', 18)) + int(delta)))
        if new_sz == getattr(self, '_scale_font_size', 18):
            return
        self._scale_font_size = new_sz
        self.scale_geom = self.scale_geom.with_font_size(new_sz)
        self._scale_key = None
        save_ui_prefs(self.settings_path, scale_font_size=new_sz)
        if self._prom_state is not None:
            self._redraw_scale()
        else:
            self._draw_scale_hint()

    def _on_editor_apply(self, text: str, path: str | None) -> bool:
        src = os.path.abspath(path) if path else '(轴窗口)'
        tl = parse_lines(text.splitlines(), source=src)
        if not tl.cues:
            self._set_note('导入失败请重试')
            return False
        self._timeline_path = os.path.abspath(path) if path else None
        self._axis_text = text
        self._use_timeline(tl)
        self._refresh_prom_menu()
        self._set_note('应用完成')
        return True

    def _on_editor_delete_active(self) -> None:
        self._timeline_path = None
        self.prompter.set_timeline(None)
        self._memo.pop('prom_title', None)
        self.lb_prom_title.configure(text=self._prom_title())
        self._prom_state = None
        self._draw_scale_hint()
        self._refresh_prom_menu()

    def _on_editor_font_change(self, size: int) -> None:
        self._editor_font_size = int(size)
        save_ui_prefs(self.settings_path, editor_font_size=self._editor_font_size)

    def open_axis_dialog(self):
        """打开分栏式「轴库与小型文件编辑器」独立窗口。"""
        if self._axis_dlg is not None and self._axis_win is not None:
            try:
                if self._axis_win.winfo_exists():
                    self._axis_dlg.lift()
                    return
            except tk.TclError:
                pass
            self._axis_dlg = None
            self._axis_win = None
            self.txt_axis = None

        dlg = TimelineEditorDialog(
            self.root,
            self.timeline_store,
            active_path=self._timeline_path,
            initial_text=self._axis_text,
            editor_font_size=self._editor_font_size,
            get_current_frame=lambda: self.monitor.counter.elapsed if self.monitor.counter else 0,
            on_apply=self._on_editor_apply,
            on_delete_active=self._on_editor_delete_active,
            on_list_change=self._refresh_prom_menu,
            on_font_change=self._on_editor_font_change,
            on_close=self._on_axis_dlg_closed,
            dnd_drop_cb=self._axis_drop,
        )
        self._axis_dlg = dlg
        self._axis_win = dlg.top
        self.txt_axis = dlg.txt_axis

    def _on_axis_dlg_closed(self, text: str) -> None:
        self._axis_text = text
        self.txt_axis = None
        self._axis_win = None
        self._axis_dlg = None

    def _close_axis_dialog(self):
        if self._axis_dlg is not None:
            self._axis_dlg.close()
        elif self._axis_win is not None:
            if self.txt_axis is not None:
                self._axis_text = self.txt_axis.get('1.0', 'end')
            self.txt_axis = None
            self._axis_win.destroy()
            self._axis_win = None

    def _axis_read(self) -> str:
        if self._axis_dlg is not None:
            return self._axis_dlg.get_text()
        if self.txt_axis is not None:
            return self.txt_axis.get('1.0', 'end')
        return self._axis_text

    def _axis_drop(self, event):
        try:
            files = self.txt_axis.tk.splitlist(event.data) if self.txt_axis is not None else []
        except Exception:                              # noqa: BLE001
            files = []
        if files:
            self.load_timeline(files[0])
        return getattr(event, 'action', 'copy')

    def apply_axis_text(self):
        """把轴窗口里的文本解析成轴，换掉当前提词用的轴。"""
        tl = parse_lines(self._axis_read().splitlines(), source='(轴窗口)')
        if not tl.cues:
            self._set_note('导入失败请重试')
            return
        self._timeline_path = None
        self._use_timeline(tl)
        self._refresh_prom_menu()
        self._set_note('应用完成')

    def save_axis_text(self):
        """把轴窗口里的文本存成 md 文件。"""
        if self._axis_dlg is not None:
            if self._axis_dlg._action_save_as():
                self._set_note('应用完成')
            return
        text = self._axis_read()
        if not text.strip():
            self._set_note('导入失败请重试')
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title='把轴保存成 md 文件', defaultextension='.md',
            initialdir=self._maps_dir(), initialfile='my_axis.md',
            filetypes=[('Markdown 轴文件', '*.md'), ('文本文件', '*.txt')])
        if not path:
            return
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text.rstrip('\n') + '\n')
        self._refresh_prom_menu()
        self._set_note('应用完成')

    def clear_axis_text(self):
        self._axis_text = ''
        if self._axis_dlg is not None:
            self._axis_dlg._action_clear()
        elif self.txt_axis is not None:
            self.txt_axis.delete('1.0', 'end')

    def _maps_dir(self) -> str:
        d = os.path.join(os.getcwd(), 'maps')
        os.makedirs(d, exist_ok=True)
        return d

    def _set_axis_text(self, text: str) -> None:
        self._axis_text = text
        if self._axis_dlg is not None:
            self._axis_dlg.set_text(text, path=self._timeline_path)
        elif self.txt_axis is not None:
            self.txt_axis.delete('1.0', 'end')
            self.txt_axis.insert('1.0', text)

    def _prom_title(self, done=None, total=None) -> str:
        tl = self.prompter.timeline
        if tl is None:
            return '打轴器 · 未导入'
        name = tl.name
        if name.startswith('('):
            name = '手写轴'
        n = len(tl) if total is None else total
        return '打轴器 · %s ｜ %s/%d' % (name, '0' if done is None else done, n)

    def _use_timeline(self, tl) -> None:
        self.prompter.set_timeline(tl)
        self._memo.pop('prom_title', None)
        self.lb_prom_title.configure(text=self._prom_title())
        self._prom_state = None
        if tl is not None and tl.cues:
            cur_f = self.monitor.counter.elapsed if self.monitor.counter is not None else 0
            p = self.prompter.update(cur_f)
            self._smooth_frame_f = float(cur_f)
            self._smooth_target_f = float(cur_f)
            self._smooth_last_t = time.perf_counter()
            self.lb_prom_title.configure(text=self._prom_title(p.done, p.total))
            self._prom_state = (float(cur_f), tl.cues, p.done)
            self._scale_key = None
            self._redraw_scale()
        else:
            self._draw_scale_hint()

    # ---------------- 刻度表 ----------------

    def _draw_scale_hint(self, text='导入一份轴文件，这里会显示按帧排布的刻度表'):
        cv = self.cv_scale
        g = self.scale_geom
        cv.delete('all')
        # 图元被删了，引用要一起清掉 —— 否则 _draw_scale 以为还能复用那个图元，
        # 往一个已经不存在的 id 上贴图会直接抛 TclError。
        self._scale_item = None
        self._scale_photo = None
        self._scale_drawn_w = g.width
        # 图元没了，那张缓存的图也必须一起作废 —— 不然下次 _redraw_scale 会以为
        # 「还是同一张图」直接 return，画布上就永远空着了。
        self._scale_key = None
        cv.create_text(g.width / 2, g.height / 2, text=text, width=g.width - 30,
                       font=(FONT_UI, 10), fill=self.scale_theme.faint)

    def _draw_scale(self, lay):
        """把一张 Layout 贴到 Canvas 上：整张图用 PIL 画好，只留**一个**图元。

        为什么不用 Canvas 的基本图元一格格画（刻度线 / 数字 / 标签 / 高亮约 95 个）：
        那样每帧要 delete('all') 再重建 95 个 item，记账开销全在 Tk 那边。
        改成贴一张 450x280 的图之后实测 `_draw_scale` 整体 **2.68 ms**（PIL 画 1.19 +
        转 PhotoImage 0.24 + 贴 0.00），Canvas 上只剩一个 item。Canvas 坐标和物理像素是
        1:1（highlightthickness=0 之后 reqwidth 就是 winfo_width），不会糊。

        别把这一条的收益想大了：面板真正的速率上限是「整窗口重绘约 14.7 ms」，跟刻度表
        贴不贴图关系不大；真正的瓶颈是定时器粒度，见 docs 14.2 的实测表。

        附带好处：离屏预览 tools/preview_scale.py 调的是同一个渲染器，
        「预览图」就是这里真正画出来的东西。
        """
        self._scale_photo = ImageTk.PhotoImage(
            render_scale(lay, self.scale_theme))
        self._scale_drawn_w = lay.geom.width
        cv = self.cv_scale
        if self._scale_item is None:
            cv.delete('all')
            self._scale_item = cv.create_image(0, 0, anchor='nw')
        cv.itemconfigure(self._scale_item, image=self._scale_photo)

    def _advance_smooth_frame(self, target_f: float, running: bool,
                              rate_fps: float, now: float | None = None) -> float:
        """平滑插值当前展示帧号，消除 30Hz/60Hz 采样节拍差引起的滚轴抖动。"""
        t = time.perf_counter() if now is None else float(now)
        self._smooth_target_f = float(target_f)
        self._smooth_running = bool(running)
        self._smooth_rate_fps = float(rate_fps) if running else 0.0

        cur = self._smooth_frame_f
        if cur is None or abs(target_f - cur) > 6.0:
            self._smooth_frame_f = float(target_f)
            self._smooth_last_t = t
            return self._smooth_frame_f

        dt = max(0.0, min(0.05, t - self._smooth_last_t))
        self._smooth_last_t = t
        if dt <= 0.0:
            return cur

        aim = float(target_f)
        if running and rate_fps > 0.0:
            aim += min(0.35, rate_fps * dt * 0.5)
        tau = 0.024 if running else 0.018
        alpha = 1.0 - math.exp(-dt / tau)
        nxt = cur + (aim - cur) * alpha
        if not running and abs(target_f - nxt) < 0.015:
            nxt = float(target_f)
        self._smooth_frame_f = nxt
        return nxt

    def _update_prompter(self, res):
        if self.prompter.timeline is None or res is None:
            return
        p = self.prompter.update(res.elapsed)
        tl = self.prompter.timeline
        self._set_text('prom_title', self.lb_prom_title, self._prom_title(p.done, p.total))

        raw_f = float(res.elapsed_f) if (res.mode.startswith('clock') or res.elapsed_f >= float(res.elapsed)) else float(res.elapsed)
        if res.running:
            m_val = float(res.m) if (res.m == res.m and res.m > 0) else 1.0
            rate_fps = 6.0 if res.bullet else 30.0 * m_val
        else:
            rate_fps = 0.0
        smooth_f = self._advance_smooth_frame(raw_f, bool(res.running), rate_fps)
        self._prom_state = (round(smooth_f, 2), tl.cues, p.done)
        self._redraw_scale()

    def quit(self):
        try:
            self.monitor.stop()
            if self._window_src is not None:
                self._window_src.close()
                self._window_src = None
            self._release_pin()
        finally:
            clear_timer_resolution(1)
            self.root.destroy()

    # ---------------- 每帧刷新 ----------------

    def _status_text(self) -> str:
        """底部那一行的**状态**（用户 2026-10-11：「下方的状态描述用一行简短的文字，
        比如正在校准。。。；正在计数。。。」）。

        为什么要它：那一行原来只在「刚点过什么」之后才有字，平时空着 —— 而真正
        **现在在干什么**反而没地方看。动作反馈说完（hold 到点）就让位给它；
        状态没变一个 Tk 调用都不发（_set_text 有记忆，见 _tick_body 里那一段）。

        2026-10-16 收敛成**只有四个词**（用户：「不需要这么多，只留下未开始，正在
        计数，暂停计数，正在校准」）：
            正在校准 / 未开始 / 暂停计数 / 正在计数

        两条改名 / 删除的理由：
        * 「采样已停」不再是状态 —— 它当初是为了把「数字不动」和「游戏暂停」分开，
          那件事现在只印控制台（界面中间的告警条已删），底部这一行不重复第二遍；
        * 「已暂停」改叫「暂停计数」：它指的是**你按了面板上那个暂停**（手动暂停计
          数），不是游戏自己暂停 —— 游戏里按暂停时这一行照旧写「正在计数」。
        """
        if self._window_busy or self._calib:
            return '正在校准'
        if not (self.monitor.alive and self._counting_started):
            return '未开始'
        return '暂停计数' if self._manual_paused() else '正在计数'

    def _set_note(self, text: str, hold: float = 3.0, color=None):
        """底部那一行：**状态**（NOTE_WORDS 里那七个词之一），别的字进不来。

        hold > 0：这句话留 `hold` 秒，然后让位给**状态**（见 _status_text）——
        不让位的话它会一直挂在那儿，看起来就像一行甩不掉的状态。
        hold = 0：一直留着，等下一个说话的人来盖。校准那道工序用它 —— 那段时间
        _tick_body 提前 return，轮不到状态那一段。
        color 留给「必须看一眼」的那几条用，默认是淡灰。

        2026-10-17 用户把这一行的词表钉死（见 NOTE_WORDS）。这里**卡表**：不在表里的
        字直接不写。卡表不只是少写几句 —— 「谁又随手加了一句提示」这件事从此在自检里
        查得住（第 12 组把 ui.py 里所有字面量扫一遍），不用靠人记。
        """
        if text and text not in NOTE_WORDS:
            return
        self._set_text('note', self.lb_note, text, color or UI_DIM)
        self._note_hold = (time.perf_counter() + hold) if hold > 0 else 0.0

    def _tick(self):
        """包一层：面板刷新出错绝不能让界面**冻死**。

        冻住的界面看起来就是「数字不动了」，用户会以为在漏帧/卡住 —— 而真实原因
        只是某一行抛了个异常（实测踩过：ROI 预览拿到 None，_tick 崩掉之后
        root.after 不再排下一次，整个面板就停在那儿，只有控制台里有 traceback）。
        所以这里兜住异常：只印到控制台（底部那一行只有七个状态词，不许写错误），
        然后照常排下一次刷新。
        """
        try:
            self._tick_body()
        except Exception:                            # noqa: BLE001
            traceback.print_exc()
        finally:
            self.root.after(self.poll_ms, self._tick)

    def _tick_body(self):
        # 面板自己的重绘速率，用来核对「显示跟不跟得上游戏」：
        # 1 倍速下游戏每秒走 30 个逻辑帧，面板必须显著高于 30 Hz 才可能每拍只跳 1 帧。
        # 实测过 60ms 的旧值（16.7 Hz）会每拍跳 2 帧，看着就像在漏帧。
        now = time.perf_counter()
        # 拖动窗口期间只做「轻活」：大数字 / 时间那几行照刷，但**跳过**刻度表重画、
        # ROI 预览、布局重算、置顶刷新。实测（cProfile，本机 150% DPI、展开态）一整拍
        # 16ms —— 其中刻度表的 PIL 重画 6.3ms、预览 1ms、十几次 Tk configure 约 10ms。
        # 不跳过的话事件循环被它塞满，鼠标移动消息只能排队，拖起来就是一顿一顿的
        # （用户报的「窗口拖拽卡顿」）。松手时 _drag_end 会补一次 _refit。
        dragging = self._dragging or self._resizing
        if not dragging:
            self._fit_window(now)
        self._sync_ctrl_row()
        # 读窗口那条链路：目标窗口必须一直在最上面（见 _keep_pin）。
        # 我们自己的对话框开着时**照样**复核（第 44 轮）：以前这里挂一道
        # _own_dialog_open() 的门，门一关置顶整段停摆，目标丢了标记就再也回不来。
        # 「别把取景器压下去」这件事改由 _raise_ours() 负责 —— 钉完把我们也全抬回来。
        if not dragging:
            self._keep_pin(now)
        if not dragging:
            self._log_roi_overlap()
        self._tick_times.append(now)
        if len(self._tick_times) > 30:
            self._tick_times.pop(0)
        ui_hz = 0.0
        if len(self._tick_times) >= 2:
            span = self._tick_times[-1] - self._tick_times[0]
            ui_hz = (len(self._tick_times) - 1) / span if span > 0 else 0.0
        # 后台正在校准窗口：这一拍只画进度（原来那条链路还在跑，预览照常刷新，
        # 面板是活的）。两个都要调用 —— 返回值的语义是「这一拍只画进度」。
        busy = self._poll_window()
        if busy:
            up = self.monitor.latest
            if not dragging:
                self._render_previews(up)
            return
        upd = self.monitor.latest
        st = self.monitor.stats
        # ---- 采样线程的存活看门狗 ----
        # 为什么必须有这条：采样跑在**另一个线程**里，它一旦死了，面板这边完全看不出来 ——
        # root.after 循环照常转（「面板 64 Hz」还在跳）、ROI 预览还挂着最后一帧，只有数字
        # 和「采样 N 次」一起冻住。用户看到的就是「莫名卡死」（2026-10-07 实测报上来）。
        # 所以盯 stats.ticks 这个心跳（每转一圈 +1，**读不到画面也会涨**）：
        #     ticks 不涨 -> 线程死了 / 卡住了，这是异常，必须吼出来；
        #     ticks 在涨 -> 只是这一拍没读到画面，那是另一回事，_unreadable 已经写在提示里。
        if st.ticks != self._last_ticks:
            self._last_ticks = st.ticks
            self._stall_since = 0.0
        elif self._stall_since == 0.0:
            self._stall_since = now
        stall_s = (now - self._stall_since) if self._stall_since else 0.0
        # 门限由监视器自己报（见 LiveMonitor.stall_warn_s）
        stall_thr = getattr(self.monitor, 'stall_warn_s', STALL_WARN_S)
        # 读窗口这条链路是「校准完等用户点开始」：没点的时候采样线程本来就该是停的，
        # 那不是故障，别按「采样已停」报警。
        # 「用户主动停的」不算故障 —— 实时链路现在也能停（见 toggle_count）。
        idle = not self._counting_started
        sampling_dead = (not idle) and ((not self.monitor.alive) or stall_s >= stall_thr)
        # 「最大间隔」的告警门限必须跟着当前倍速走：采样间隔一旦超过「一个逻辑帧在屏幕上
        # 停留的时长」就会整帧漏采。停留时长 = 1000 / (30 x 倍速)：1X -> 33.3ms、
        # 2X -> 16.7ms。门限写死 33.3ms 的话，2 倍速下明明在漏采也不会报警。
        # 倍速读不到时按 1X 算（保守，宁可多报也不漏报）。
        cur_m = 1.0
        if upd.result is not None and upd.result.m == upd.result.m and upd.result.m > 0:
            cur_m = float(upd.result.m)
        if upd.result is not None:
            res = upd.result
            # 满费期间大数字印两位小数：那是「已经过了几个逻辑帧」的精确值，不足一帧的
            # 余量也在里面（`elapsed_f`）；其余时间像素通道数出来的永远是整数，印整数。
            # 判据用**条的状态**，不是「这一拍走的哪条通道」—— 满费那些拍会在挂钟通道和
            # 「倍速未知 → 冻结」之间来回切，跟着通道走的话小数位会一拍一个样，看上去
            # 就是数字在 123 / 123.00 之间闪。
            if res.bar_state in FULL_COST_STATES:
                self._full_ticks = FULL_COST_HOLD_TICKS
            elif self._full_ticks > 0:
                self._full_ticks -= 1
            if self._full_ticks > 0:
                disp_f = '%.1f' % res.elapsed_f
            else:
                disp_f = str(res.elapsed)
            self._set_text('frames', self.lb_frames, disp_f)
            if hasattr(self, 'lb_compact_frames'):
                self._set_text('compact_frames', self.lb_compact_frames, disp_f)
            rule_col = ACCENT if (res.running and not self._manual_paused() and self._counting_started) else RULE
            if self._memo.get('rule_col') != rule_col:
                self._memo['rule_col'] = rule_col
                self.fr_rule.configure(bg=rule_col)
            self._sync_rule()      # 白线 / 数字那一格：只跟整数位数走
            self._set_text('time', self.lb_time,
                           '时间 %s' % _fmt_time(res.elapsed_f / 30.0))
            # 这里原来有一条十几行的「状态 …」文案链（运行中 / 已暂停 / 起锚 / 刚回费 /
            # 相位重锚 / 不在关卡里 …）。面板那一行 2026-10-09 按用户要求删掉了，文案的
            # 去处：跑动细节看下面「费用条」那行的「通道=」和「模式=」，真出事看控制台
            # （res.warn / 采样已停都只印 stderr），界面不再铺告警条。
            # 读数行 1：费用条 + 通道 + **本费**（照示意图把「本费」从展开区提到常驻区）
            counter = self.monitor.counter
            base_per = float(counter.frames_per_cost) if counter is not None else LOGICAL_FPS
            per = base_per * 2.0 if getattr(res, 'negative', False) else base_per
            into = int(round(res.phase * per))
            self._set_text(
                'bar', self.lb_bar,
                '费用条 fill=%d/%d  %s  通道=%s ｜ 本费 %d/%d 帧'
                % (res.fill, self.monitor.layout.bar_w, res.bar_state, res.mode,
                   into, int(round(per))))
            # 读数行 2：暂停键 + 倍速 + 子弹（原来的「按钮」「倍速」两行并到这里）。
            # 按钮没画出来时**不能**印「已暂停」：那正是「不在关卡里」的样子（见 features）。
            pause_text = ('未画出' if not res.pause_drawn
                          else ('运行中' if res.running else '已暂停'))
            # 子弹时间下倍速数字不在画面上（res.m 是 nan），别印成「倍速 nanX」。
            if res.bullet:
                speed_text = '子弹时间 6 帧/秒'
            elif res.m == res.m:
                speed_text = '倍速 %.0fX' % res.m
            else:
                speed_text = '倍速未画出（沿用上次）'
            # glyph = 「三个三角（>>>）」的形状分：子弹时间就是这么认出来的。
            # 认不出来时先看它离 GLYPH_NCC_MIN(0.55) 差多少（同「减号 run/thr」的路子）。
            # 并成两行之后这里不再印 corr（数字模板的相关系数）—— 它是 conf 的原始值，
            # 一行放不下三组数；要排查就展开「诊断 / 预览」看通道。
            self._set_text(
                'pause', self.lb_pause,
                '%s ｜ %s  conf=%s  digit=%.3f  glyph=%s ｜ ratio=%.3f'
                % (pause_text, speed_text,
                   'ok' if res.corr_2x == res.corr_2x else 'low', res.digit_ratio,
                   '%.3f' % res.glyph if res.glyph == res.glyph else '—',
                   res.pause_solid))
            self._log_res_warn(res.warn)
            if not dragging:
                self._update_cycle(res)
        else:
            # 这一拍没读到画面：清掉「上一条 res.warn」的记账，下次同一句还能再印。
            self._res_warn_logged = ''
        if not dragging:
            self._update_prompter(upd.result)
        # 「最大间隔」是漏帧的直接指标：采样间隔一旦超过一个逻辑帧的显示时长，
        # 就有可能整帧没被采到（表现：某一拍一次 +2）。门限见上面的 cur_m。
        # 这一行的内容按**来源**分：实时看采样率 / 有没有漏采（门限跟着倍速走，1X 33.3ms、
        # 2X 16.7ms —— 写死 33.3 的话 2 倍速下明明在漏采也不报警）。
        # 文本和「要不要标黄」都由 monitor.perf_line 给，界面只负责显示。
        if not dragging:
            perf_text, jam = self.monitor.perf_line(ui_hz, cur_m)
            self._set_text('perf', self.lb_perf, perf_text, WARN if jam else UI_DIM)
        # （这里原来每拍往提示行刷一句**状态描述**：读窗口时是
        #   「Arknights.exe  2558x1494 @(0,0) ｜ 通道 pixel」，演示里是
        #   「演示：1.0X ｜ 通道 wrap」。2026-10-11 按用户要求删掉 ——
        #   「状态描述全部删掉」。提示行现在只在用户点完一件事之后说一句话，
        #   说完就自己清空（见 _set_note / 下面那一段）。
        #   要排查「这一拍走的哪条通道」，仍然看得到：那行读数在 fr_diag 里
        #   （不铺出来，但 _tick_body 一直在往里写）。）
        # 底部那一行 = **状态**（用户 2026-10-11：「下方的状态描述用一行简短的文字，
        # 比如正在校准。。。；正在计数。。。」）。动作反馈说完（hold 到点）自己让位。
        if self._note_hold and now >= self._note_hold:
            self._note_hold = 0.0
        if not self._note_hold:
            self._set_note(self._status_text(), hold=0.0)

        if not dragging:
            self._render_previews(upd)
            self._sync_calib_pos()
        if self.overlay is not None and not dragging:
            self._draw_overlay()
        if self._src_kind == 'window':
            self._update_start_btn()      # 线程被停了/死了，按钮要跟着回到「开始计数」

        # 看门狗只在控制台报一次：界面中间的告警条已经删掉，底部那一行也只有七个
        # 状态词。「数字不动」和「游戏暂停」仍然能区分 —— 看控制台这句。
        if sampling_dead:
            if not self._stall_logged:
                self._stall_logged = True
                why = st.last_error or '采样线程已退出'
                print('采样已停 %.1fs（%s）→ 点「重新校准」'
                      % (stall_s, why), file=sys.stderr)
        else:
            self._stall_logged = False

    def _update_cycle(self, res):
        """更新「费用周期」那一行：一费几帧 + 本费走到第几帧。

        一费几帧由 Counter.frames_per_cost 给出：普通关卡 30，带了减回费的 tag 时是
        60 / 120（自动认，见 cost_rate.py；也可以用 --cost-rate 手工指定）。
        这里的「一费 N 帧（中位）」是**实测**值，正常应和它一致；
        稳定不一致才说明相位模型有问题。
        """
        counter = self.monitor.counter
        per = float(counter.frames_per_cost) if counter is not None else LOGICAL_FPS
        eff_per = per * 2.0 if getattr(res, 'negative', False) else per
        into = int(round(res.phase * eff_per))
        parts = []
        # 局内负费（费用条上出现减号）：这一拍按速度减半在算（一费 60 逻辑帧）。
        if getattr(res, 'negative', False):
            parts.append('局内负费（每逻辑帧只攒一半）')
        # 减号框的原始证据：run = 框里实测最长的纯白横杠，thr = 判定用的宽度阈值。
        # 自动档下这两个数就是「框对不对」唯一的凭据（认不出来时先看差多少，
        # 比猜阈值省事；见 docs 第 31 节）。
        if self.negative_mode == 'auto' and getattr(res, 'sign_thr', 0):
            parts.append('减号 %d/%d' % (res.sign_run, res.sign_thr))
        # 回费速率（减费 tag）：手工设置的档位，或「自动识别」认准后自动切的档
        est = getattr(self.monitor, 'rate_estimate', None)
        auto_ok = est is not None and est.frames_per_cost
        if self.rate_var.get() == AUTO_RATE_LABEL and self.monitor.rate_locked:
            # 认准了：下拉框也跟着切过去，免得显示和实际不一致
            self.rate_var.set(_rate_label(per))
            self._show_rate_custom(not _is_preset_rate(per))
        if counter is not None and abs(per - LOGICAL_FPS) > 1e-9:
            parts.append('回费效率 %s（%s）'
                         % (_rate_percent_text(per), '自动认定' if auto_ok else '设置档'))
        elif auto_ok:
            parts.append('回费效率 %s（自动认定）' % _rate_percent_text(est.frames_per_cost))
        n_cyc, med, lo, hi = counter.cycle_stats() if counter is not None else (0, 0, 0, 0)
        if n_cyc:
            parts.append('一费 %d 帧（中位）' % med)
            parts.append('上次 %d 帧' % counter.cycle_lengths[-1])
            if lo != hi:
                parts.append('范围 %d..%d' % (lo, hi))
            parts.append('共 %d 个' % n_cyc)
        else:
            parts.append('还没走完一个完整周期')
        parts.append('本费 %d/%d 帧' % (into, int(round(eff_per))))
        self._set_text('cycle', self.lb_cycle, '费用周期 ' + ' ｜ '.join(parts))

    def _render_previews(self, upd):
        """只画**当前校准目标**那一个 ROI 的预览（红框 = 特征真正取样的那条带）。

        为什么跟着目标变（2026-10-11 用户：「暂停键倍速键也会截取不到，需要手动校准；
        最好加一个放大镜，放大部分画面方便对齐」）：以前只有费用条那一张预览，挪按钮的
        时候看不见 ROI 罩没罩住按钮，只能盲挪。现在切到哪个目标就放大显示哪一个 ——
        40 倍放大之后，按钮在不在框里、条带压在按钮的哪一段，一眼就能判。
        判空是必须的：LiveUpdate 只保证「读到画面时」各字段有值，缺一路不该把整个
        _tick 打挂 —— _tick 一崩界面就冻住，报错还只在控制台里（踩过）。
        """
        if self.cv_bar is None:
            return
        img = {'bar': upd.bar_img, 'pause': upd.pause_img,
               'speed': upd.speed_img}.get(self.target)
        if img is None:
            return
        rows, cols = self._preview_marks(img.shape)
        self._show(self.cv_bar, img, mark_rows=rows, mark_cols=cols)

    def _preview_marks(self, shape):
        """预览上那两条红线（和蓝线）画在哪儿 —— 就是特征**真正取值**的那几行 / 几列。

        条带全是按 ROI 尺寸的**占比**定义的（geometry.PAUSE_SHAPE_BAND 等），所以这里
        拿一个同尺寸的空 Rect 换算，和 features.read_pause / read_speed 用的是同一套数。
        """
        h, w = int(shape[0]), int(shape[1])
        if self.target == 'bar':
            return (BAR_BAND_TOP, BAR_BAND_BOTTOM - 1), None
        r = Rect(0, 0, w, h)
        if self.target == 'pause':
            return r.band_rows(*PAUSE_SHAPE_BAND), None
        return r.band_rows(*SPEED_DIGIT_BAND), r.cols_range(*SPEED_DIGIT_COLS)

    def _show(self, canvas, arr, mark_rows=None, mark_cols=None):
        """把 ROI 灰度图**放大**画进固定大小的画布（等比缩放居中，不拉伸）。

        缩放倍数不再是整数：以前 `box_w // w` 一取整就只剩 1 倍 —— 费用条 253px 宽的
        ROI 放进 430 的画布只画 253px，按钮 ROI（200x160）放进 64 高的画布会被**裁掉**。
        现在按「长宽都比得进去」取浮点倍数（上限 8 倍，别让 1x1 的占位框撑爆画布），
        再交给 PIL 最近邻缩放 —— 像素块看着是方的，正好用来对条带。
        红线 = 特征提取真正使用的那条带（费用条是行 5..12；暂停键是形状条带；倍速键是
        数字条带），蓝线 = 倍速数字的横向范围。ROI 偏了一眼就能从预览上看出来。
        """
        h, w = arr.shape
        box_w = int(canvas['width'])
        box_h = int(canvas['height'])
        k = min(8.0, box_w / float(w), box_h / float(h))
        nw, nh = max(1, int(w * k)), max(1, int(h * k))
        ox = (box_w - nw) // 2
        oy = (box_h - nh) // 2
        img = Image.fromarray(arr, mode='L').convert('RGB').resize((nw, nh), Image.NEAREST)
        d = ImageDraw.Draw(img)
        if mark_rows:
            r0, r1 = mark_rows
            d.rectangle([0, int(r0 * k), nw - 1, max(int(r1 * k), int((r1 + 1) * k) - 1)],
                        outline=(230, 60, 60))
        if mark_cols:
            c0, c1 = mark_cols
            d.rectangle([int(c0 * k), 0, max(int(c1 * k), int((c1 + 1) * k) - 1), nh - 1],
                        outline=(60, 160, 255))
        photo = ImageTk.PhotoImage(img)
        self._photos[canvas] = photo
        canvas.delete('all')
        canvas.create_image(ox, oy, anchor='nw', image=photo)

    def run(self):
        self.root.mainloop()
