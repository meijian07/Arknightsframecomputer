"""把一张刻度表的 Layout 画成位图（PIL）。界面和离屏预览**共用这一份**。

阶段三升级：
1. 分层字号（数字/正文/副说明三级比例）且支持通过 ScaleGeom.font_size 动态调整；
2. 30 帧主刻度辅助网格线 + 刻度栏右侧细轨，让连续平滑滚动更有空间参照感；
3. 「下一条」圆角磨砂卡片 + 冰蓝侧边条 + 右侧「-N帧」倒计时胶囊，即将执行（<=3帧）反色高亮；
4. 缓存顶部/底部渐隐遮罩与光感「现在」胶囊读数，兼顾质感与 60fps 帧率。
"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from .scale import Theme, one_line

FONT_NUM = r'C:\Windows\Fonts\bahnschrift.ttf'
FONT_CJK = r'C:\Windows\Fonts\msyh.ttc'
FONT_CJK_BD = r'C:\Windows\Fonts\msyhbd.ttc'

_fonts = {}
_vignette_cache: dict[tuple, Image.Image] = {}


def _font(path: str, size: int):
    """按 (文件, 字号) 缓存字体对象。找不到就用 PIL 的默认位图字体，不抛异常。"""
    key = (path, size)
    if key not in _fonts:
        try:
            f = ImageFont.truetype(path, size)
        except OSError:
            f = ImageFont.load_default()
        _fonts[key] = f
    return _fonts[key]


def font_sizes(scale: float = 1.0, base_size: int = 18) -> tuple:
    """三档分级字号（刻度数字 / 轴动作标题 / 轴补充说明），随基准字号与放大倍数走。"""
    bs = max(13, min(26, int(round(base_size))))
    n_num = max(9, int(round(bs * 0.72 * scale)))
    n_act = max(11, int(round(bs * scale)))
    n_nm = max(10, int(round(bs * 0.84 * scale)))
    return (n_num, n_act, n_nm)


def _clip_px(dr, text: str, font, room: float) -> str:
    """按像素宽度截断一行文字，超宽加省略号。"""
    if not text or room <= 4:
        return ''
    if dr.textlength(text, font=font) <= room:
        return text
    ell = '…'
    keep, ell_w = '', dr.textlength(ell, font=font)
    for ch in text:
        if dr.textlength(keep + ch, font=font) + ell_w > room:
            break
        keep += ch
    return keep + ell if keep else ''


def split_action(dr, text: str, f_head, f_rest, room: float, gap: float = 6.0) -> tuple:
    """把一条轴拆成「动作 / 内容」两段，并按可用宽度截断。"""
    head, _, rest = one_line(text).partition(' ')
    head_room = room if not rest else room * 0.56
    head = _clip_px(dr, head, f_head, head_room)
    if not rest:
        return head, ''
    rest_room = max(0.0, room - dr.textlength(head, font=f_head) - gap)
    return head, _clip_px(dr, rest, f_rest, rest_room)


def _hex_rgb(color: str) -> tuple[int, int, int]:
    c = (color or '#15171b').lstrip('#')
    if len(c) == 3:
        c = ''.join(ch * 2 for ch in c)
    if len(c) != 6:
        return (21, 23, 27)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _vignette_overlay(w: int, h: int, bg_color: str, band: int) -> Image.Image:
    """生成并缓存上下渐隐半透明遮罩（只在尺寸或底色变化时重建）。"""
    key = (w, h, bg_color, band)
    cached = _vignette_cache.get(key)
    if cached is not None:
        return cached
    r, g, b = _hex_rgb(bg_color)
    ov = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(ov)
    band = max(4, min(band, h // 4))
    for i in range(band):
        alpha = int(round(195 * (1.0 - i / float(band)) ** 1.4))
        if alpha <= 0:
            continue
        dr.line([(0, i), (w - 1, i)], fill=(r, g, b, alpha))
        dr.line([(0, h - 1 - i), (w - 1, h - 1 - i)], fill=(r, g, b, alpha))
    if len(_vignette_cache) > 32:
        _vignette_cache.clear()
    _vignette_cache[key] = ov
    return ov


def render(lay, theme: Theme = None, scale: float = 1) -> Image.Image:
    """把一个 Layout 渲染成灰黑磨砂风 PIL 图像（RGBA 复合后转 RGB）。"""
    g = lay.geom
    th = theme or Theme()
    W, H = max(16, int(round(g.width * scale))), max(16, int(round(g.height * scale)))
    img = Image.new('RGB', (W, H), th.bg)
    dr = ImageDraw.Draw(img)

    base_size = getattr(g, 'font_size', 18)
    n_num, n_act, n_nm = font_sizes(scale, base_size)
    n_badge = max(9, int(round(base_size * 0.68 * scale)))
    f_num = _font(FONT_NUM, n_num)
    f_act = _font(FONT_CJK_BD, n_act)
    f_nm = _font(FONT_CJK, n_nm)
    f_small = _font(FONT_CJK_BD, max(9, int(round(base_size * 0.72 * scale))))
    f_badge = _font(FONT_NUM, n_badge)

    def S(v):
        return v * scale

    ruler_right = S(g.ruler_w)
    # ---- 刻度栏底色 + 右侧细轨 ----
    dr.rectangle([0, 0, max(0, ruler_right - 1), H - 1], fill=th.ruler_bg)
    dr.line([ruler_right - 1, 0, ruler_right - 1, H - 1], fill=th.rail)

    # ---- 小/大刻度线、辅助横网格与帧号 ----
    _num_w = dr.textlength('8888', font=f_num)
    tick_x_major = min(ruler_right - S(4), S(4) + _num_w + S(4))
    tick_x_minor = min(ruler_right - S(2), tick_x_major + S(7))
    for f, y, major in lay.ticks:
        sy = S(y)
        if major:
            dr.line([ruler_right + 1, sy, W - 2, sy], fill=th.grid_major)
        dr.line(
            [tick_x_major if major else tick_x_minor, sy, ruler_right - 1, sy],
            fill=th.tick_major if major else th.tick,
        )
        if major:
            dr.text((S(5), sy), str(f), font=f_num, fill=th.num, anchor='lm')

    # ---- 轴点卡片与标签 ----
    x_act = S(g.ruler_w + 10)
    card_left = ruler_right + S(1)
    card_right = W - S(4)
    rad = max(3, int(round(6 * scale)))

    for m in lay.marks:
        col = {'past': th.mark_past, 'next': th.mark_next}.get(m.state, th.mark_future)
        sty = S(m.tick_y)
        dr.line([max(0, tick_x_minor - S(3)), sty, ruler_right - 1, sty], fill=col)
        if m.spread:
            dr.line(
                [ruler_right - S(2), S(min(m.tick_y, m.label_y)),
                 ruler_right - S(2), S(max(m.tick_y, m.label_y))],
                fill=th.connector,
            )

        hit = m.active
        top = S(m.label_y - g.label_h / 2.0) + S(2)
        bot = S(m.label_y + g.label_h / 2.0) - S(2)

        if hit:
            dr.rounded_rectangle(
                [card_left, top, card_right, bot],
                radius=rad,
                fill=th.active_fill,
            )
        elif m.state == 'next':
            dr.rounded_rectangle(
                [card_left, top, card_right, bot],
                radius=rad,
                fill=th.next_fill,
                outline=th.card_stroke,
                width=max(1, int(round(scale))),
            )
            bar_w = max(2, int(round(2.5 * scale)))
            dr.rounded_rectangle(
                [card_left, top + S(3), card_left + bar_w, bot - S(3)],
                radius=max(1, bar_w // 2),
                fill=th.accent,
            )

        # 右侧倒计时胶囊（仅 next 且未进入 active 反色时展示，提示还有几帧）
        cd_text = ''
        cd_w = 0.0
        if m.state == 'next' and not hit and 0.0 < m.delta < 999.0:
            cd_text = '-%df' % max(1, int(round(m.delta)))
            cd_w = dr.textlength(cd_text, font=f_badge) + S(10)

        frame_txt = '%d' % round(m.cue.frame)
        frame_x = W - S(g.pad_right + 3)
        frame_w = dr.textlength(frame_txt, font=f_num)
        room_right = frame_x - frame_w - S(10) - (cd_w + S(6) if cd_text else 0.0)
        room_all = max(0.0, room_right - x_act)

        head, rest = split_action(dr, m.cue.text, f_act, f_nm, room_all, S(6))
        txt_col = th.active_fg if hit else col
        dr.text((x_act, S(m.label_y)), head, font=f_act, fill=txt_col, anchor='lm')
        if rest and head:
            x_rest = x_act + dr.textlength(head, font=f_act) + S(6)
            rest_col = (
                th.active_fg if hit else (
                    th.faint if m.state == 'past'
                    else (th.dim if m.state == 'next' else th.dim)
                )
            )
            dr.text((x_rest, S(m.label_y)), rest, font=f_nm, anchor='lm', fill=rest_col)

        if cd_text:
            bx1 = frame_x - frame_w - S(7)
            bx0 = bx1 - cd_w
            bh = max(S(14), (bot - top) * 0.62)
            by0 = S(m.label_y) - bh / 2.0
            dr.rounded_rectangle(
                [bx0, by0, bx1, by0 + bh],
                radius=max(3, int(round(4 * scale))),
                fill=th.badge_bg,
            )
            dr.text(((bx0 + bx1) / 2.0, S(m.label_y)), cd_text,
                    font=f_badge, fill=th.badge_fg, anchor='mm')

        dr.text((frame_x, S(m.label_y)), frame_txt,
                font=f_num, fill=txt_col, anchor='rm')

    # ---- 「现在」中线与光感胶囊 ----
    py = S(lay.pointer_y)
    dr.line([0, py, W, py], fill=th.accent, width=max(1, int(round(1.5 * scale))))
    dr.polygon(
        [(ruler_right - S(8), py - S(4)),
         (ruler_right - S(8), py + S(4)),
         (ruler_right - S(1), py)],
        fill=th.accent,
    )

    lbl, val = '现在', '%.1f' % lay.frame
    w_lbl = dr.textlength(lbl, font=f_small)
    w_val = dr.textlength(val, font=f_num)
    x1 = W - S(g.now_pad_right)
    nx = x1 - w_lbl - S(5) - w_val
    pill_pad_x = S(6)
    pill_h = max(S(18), n_num + S(7))
    dr.rounded_rectangle(
        [nx - pill_pad_x, py - pill_h / 2.0, x1 + pill_pad_x, py + pill_h / 2.0],
        radius=max(4, int(round(pill_h / 2.0))),
        fill=th.now_pill_bg,
        outline=th.accent,
        width=max(1, int(round(scale))),
    )
    dr.text((nx, py), lbl, font=f_small, fill=th.now_pill_fg, anchor='lm')
    dr.text((nx + w_lbl + S(5), py), val, font=f_num, fill='#ffffff', anchor='lm')

    # ---- 上下边缘渐隐（缓存贴图） ----
    ov = _vignette_overlay(W, H, th.bg, int(round(18 * scale)))
    img = Image.alpha_composite(img.convert('RGBA'), ov).convert('RGB')

    # ---- 四边 1px 玻璃描边 ----
    dr2 = ImageDraw.Draw(img)
    dr2.rectangle([0, 0, W - 1, H - 1], outline=th.stroke,
                  width=max(1, int(round(scale))))
    return img
