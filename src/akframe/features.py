"""逐帧特征提取：费用条 / 暂停键 / 倍速键。

全部基于「相对阈值 + 占比」而不是绝对像素数，这样才能免疫按钮的亮/暗两种渲染，
也不依赖分辨率。实测依据见 docs/费用条读取逻辑.md。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .geometry import (ARROW_MIN_CONTRAST, ARROW_REL, ARROW_SOLID_MIN,
                       CORR_2X_MIN, DIGIT_RATIO_MIN, PAUSE_GLYPH_MIN, PAUSE_SHAPE_BAND,
                       RUN_PAUSE_RATIO_MIN, SPEED_ARROW_BAND, SPEED_DIGIT_BAND,
                       SPEED_DIGIT_COLS, Layout)
from .synthesis import MIN_DETECTABLE_WIDTH

# ---- 阈值 ----
# 纯白下限：实测填充恒为 255，用 250 而不是 240（240 会把接近白的场景像素也算进去）
WHITE_MIN = 250
# 「整体被压暗」的白：游戏切场景时会给整个 HUD 蒙一层半透明遮罩，条变成 151..165 的灰白。
# 亮度超过 MASKED_WHITE_MAX 就说明场景是亮的、这帧不该按压暗处理。
MASKED_WHITE_MIN = 150
MASKED_WHITE_MAX = 165
GREY_MAX = 146       # 满费底色（不透明，实测精确等于 146）
GREY_FADE = 88       # 满费退出过渡底色，持续约 14 帧
GREY_TOL = 10
# 满费 / 遮罩判定用的「核心灰」容差。不能用 ±10：HUD 压暗后的正常白条实测
# 是 154，也落在 146±10 里，会把「暗态正常条」误判成满费。核心灰只认
# 143..149（真满费实测 145~146），154 的白条自然被排除。
GREY_CORE_TOL = 3
# 条宽不超过这么多像素就一律算空条（EMPTY）。**必须和 synthesis.MIN_DETECTABLE_WIDTH
# 对齐**：synthesis 那条相位-宽度曲线说「宽度小于 2px 就等于没画出来」，所以只有 0/1
# 才算空条。把这条线抬到 4 就等于人为丢掉 2~4px 的那几帧 —— 而一费开头本来就只有这么
# 几帧。前人 25% 回费（一费 120 帧）的实测宽度序列是 0 2 3 4 5…，2px 是真实可读的
# （见前人 cost_data 里 720p25% 的 cycles.csv）。抬到 4 的后果：回费越慢开头丢得越多
# （30 / 60 / 120 帧/费 -> 0 / 1 / 3 帧读不出来，详见 state.Counter.
# _unreadable_head_frames），用户报的「减费下开头几帧识别不到」就是它。
EMPTY_MAX_FILL = MIN_DETECTABLE_WIDTH - 1
# 判 MAX / MAX_FADE 时，落在目标灰度 ±10 的像素数下限。
# **必须是占条宽的比例，不能是绝对像素数**：离线验证时条宽 240，150 = 62.5%；
# 换到 120 宽的窗口上，如果还用 150 就永远判不出满费（实时链路实测踩到了这个坑）。
BAR_MIN_FRAC = 0.625
# 「条被遮罩压成灰底」的下限：只要左端还有一段白条、右侧有 >=5% 的 146 灰，
# 就说明灰是盖上去的（部署网格 / 拖拽遮罩），不是真满费。真满费左端没有白条，
# 仍走 BAR_MIN_FRAC 的满费判据。正常推进时 grey146 实测是 0，5% 留足了余量。
MAX_COVER_MIN_FRAC = 0.05
# 按钮「变亮」亮度门限：区分进关标题淡出时的灰暗按钮（实测 p95=108..144）
# 与战斗正式开始时的纯白按钮（实测全部 20 段真机切片首帧 p95=242..255）。
# 仅用于 idle -> battle 初次进关判定，不影响关内暗态部署遮罩。
ENTRY_BRIGHT_MIN = 190.0
REL_THR = 0.35       # 相对阈值：median + REL_THR * (max - median)

# ---- 亮度自适应（HDR / 整体压暗）----
# PC 端打开 HDR 之后，视频/抓屏的像素是 PQ 编码的，UI 白会从 255 掉到 ~122
# （实测用户两段 NVIDIA 录屏：白填充 122、轨道 51..68；同一天 SDR 录像里是 255 / 55..68）。
# 暂停键、倍速键读得到（它们本来就用相对阈值），只有费用条永远 EMPTY ——
# 因为费用条的判据全是绝对阈值（250 / 150..165 / 146 / 88）。费用条一 EMPTY，
# 状态机就退回挂钟通道，画面上的表现就是「不看条了，按 1 秒 30 帧瞎涨」。
# 处理办法：主路径（绝对阈值）完全读不到东西时，再按这一行自己的白电平抬回 255 试一次。
# 只在主路径读不到时才走这一步，所以已经标定过的 SDR 画面逐像素不变。
# 白/暗电平由 _row_levels() 统一给（1 / 99 分位，理由见那里）
DIM_HI_MIN = 100       # 行里没有这个亮度以上的高光，就不可能是被压暗的游戏 HUD
DIM_HI_MAX = MASKED_WHITE_MIN   # = 150。到这一档就当成 SDR 的半透明渲染（蒙遮罩/渐变），
                                # 不做 HDR 还原：实测 SDR 满费退出过渡那一行的亮点是 154，
                                # 只看「没有 255 的纯白」会把它误当成 HDR 去还原
DIM_MIN_CONTRAST = 25  # 还原之前要求行内本来就有这个对比度，否则是在放大噪声
WHITE_REF = 255.0
# HDR10 / PQ（SMPTE ST 2084）常数：把「被 PQ 压暗的码值」反变换回亮度要用
PQ_M1 = 0.1593017578125
PQ_M2 = 78.84375
PQ_C1 = 0.8359375
PQ_C2 = 18.8515625
PQ_C3 = 18.6875
SDR_BREAK = 0.0031308  # sRGB 编码的分段点
GRAY_TOL = 20        # 灰度校验：R/G/B 两两之差超过它就不算灰度像素

# ---- 局内负费：费用数字左边那个「减号」 ----
# 判据照抄前人（cost_bar.rs 的 is_cost_negative），只有三条：
#   ① 纯白：> WHITE_MIN(250)，或（画面被采集磨暗时）> 框内白电平 x SIGN_WHITE_FRAC。
#      数字的抗锯齿边只有「亮」，凑不出一条长纯白横杠；
#   ② 这条纯白横杠要**连续**够长（SIGN_MIN_RUN_UNIT）—— 数字的竖笔画只有 5~8px，
#      而减号本身就是一条横杠，整条都是纯白；
#   ③ 有一行满足就够（720p 下减号的纯白芯只有一行高，分辨率越高越厚）。
# 前人在 1280x720 上量出来的下限是 14px，换成 s = 1（1920x1080）就是 21px。
# 实测依据（用户截图 屏幕截图 2026-10-02 104850.png，客户区 1905x1085）：
# 「22」这两个数字最长的纯白横杠是 18px（y=804，阈值 21），判定为「不是负费」——
# 正常画面下留了 3px 余量，见 docs 第 31 节。
SIGN_MIN_RUN_UNIT = 21.0
SIGN_MIN_ROWS = 1
# 高分辨率下减号本身有 4~5 行厚，而费用数字（如单字「8」的横腰）也可能在
# 减号框里凑出 1 行同样长的横杠。2026-10-23 实测：2560x1600、手动校准把条
# 整体右移 10px 后，单字「8」连续 30 帧被判成负费，一费从 30 帧变成 60 帧，
# 正好多出一个周期。scale >= 1.2 时要求至少 2 行，既挡掉数字横腰，又保留真减号
# （真负费录像 `Desktop 2026.10.09 - 22.36.10.14.mp4` 全程 rows=4）。
SIGN_MIN_ROWS_SCALE = 1.2
SIGN_MIN_ROWS_WIDE = 2
# 减号「纯白芯」的**亮度**门限。正常画面直接用 WHITE_MIN(250)，但有损采集会把峰值磨下去：
# 减号是个细横杠（2560x1600 上只有 4~5px 高），h264 的去块/变换把它的峰值从 255 压到
# 240~243，而同一帧里费用数字的笔画还有 250~251。按 250 判的后果不是「少一帧」，是
# **整段负费一帧都认不出来** —— 相位模型按 1/30 往前推，一费 240 帧被数成 120 帧
# （用户 2026-10-15 报的「25% 的负费情况完全没做还是 120 帧，应该是 240 帧」）。
# 所以门限改成「这一小块自己的白电平 x SIGN_WHITE_FRAC」：白电平就是减号芯的峰值时，
# 门限正好落在峰值下方一点；画面本来就是 255 时退回 WHITE_MIN，逐像素与原来一致。
SIGN_WHITE_FRAC = 0.95
# 框里连这个亮度都没有，说明这一小块根本没有白（不在关卡里 / 被挡住）：不还原
# （还原等于把噪声放大），一律不判负费。
SIGN_WHITE_FLOOR = 220
VALIDITY_LEFT_INSET = 1   # 判「条还在不在」时跳过最左 1px（HUD 高光高发区）


@dataclass
class BarReading:
    """费用条读数。"""
    fill: int        # 条槽左端起、到最右侧白像素的宽度，0..bar_w
    grey146: int     # 落在 146±10 的像素数
    grey88: int      # 落在 88±10 的像素数
    state: str       # TRACK / MAX / MAX_FADE / MAX_COVER / EMPTY
    row: np.ndarray  # 逐列中位数（调试用）
    grey146_core: int = 0  # 落在 146±3 的像素数（判满费 / 遮罩用；154 不算）
    masked: bool = False   # 是不是按「整体压暗」那一遍扫出来的
    gray_ok: bool = True   # 彩色输入时的灰度校验有没有通过
    dim: bool = False      # 是不是靠「亮度自适应」那一遍读出来的（HDR / 压暗画面）
    confidence: float = 1.0  # 0.0..1.0，本拍观测置信度（供校准器权重判断）
    occluded: bool = False   # 前沿或大片条槽是否被光标等异物遮挡
    occluded_cols: int = 0   # 无法通过未遮挡行还原的强遮挡列数


@dataclass
class SignReading:
    """局内负费读数（费用数字左边那个减号）。

    negative 是给状态机用的那一个；run / rows / thr 是给面板调框用的原始证据 ——
    认不出负费时，先看 run 离 thr 差多少，比猜阈值省事。
    """
    negative: bool    # 扫框里出现了那条够长的纯白横杠
    run: int          # 扫框里实测的**最长**纯白连续段（像素）
    rows: int         # 有多少行出现了够长的横杠
    thr: int          # 这一拍用的宽度阈值（= SIGN_MIN_RUN_UNIT x scale，四舍五入）


@dataclass
class PauseReading:
    """暂停键读数。"""
    ratio: float     # 形状特征占比
    running: bool    # True = 正在运行，False = 已暂停
    # 这个键**画出来了没有**（实心字形在形状带里的占比，阈值见 PAUSE_GLYPH_MIN）。
    # 为什么必须有它：菜单 / 加载 / 桌面 / 切场景这些画面上，ROI 里根本没有按钮，
    # 形状占比只有 0.000~0.0146，和「已暂停」（0.064）分不开 —— 旧代码只能当成
    # 「已暂停」，于是分不清「关卡里按了暂停」和「压根不在关卡里」。
    # 默认 True：老调用方不知道这件事时，行为跟以前完全一样。
    drawn: bool = True
    solid: float = 0.0   # 上面那个判据用的**实心占比**（3x3 腐蚀一遍后的），
                         # 自检 / 面板显示用：ratio 到 0.24 也可能一个实心块都没有。
    # 鼠标光标等亮物遮挡/贴邻暂停键：ratio >= RUN_PAUSE_RATIO_MIN 但不符合运行态双竖条几何结构。
    # 门控器据此保持上一拍状态（不会把 ▶+光标 误判成运行中，也不会把 ❚❚+光标 误判成暂停）。
    occluded: bool = False
    # 按钮顶部条带 p95 是否达到亮白门限 ENTRY_BRIGHT_MIN（区分进关暗态标题期与真正开战）
    bright: bool = True


@dataclass
class SpeedReading:
    """倍速键读数。"""
    digit_ratio: float    # 数字条带亮点占比
    corr_2x: float        # 与 2X 模板的相关系数（无模板时为 nan）
    has_digit: bool       # 是否显示倍速数字
    m: float              # 倍速；子弹时间时沿用上一次已知值
    bullet: bool          # 是否子弹时间（>>>）
    conf: str             # 倍速判断的置信度：ok / low
    # 倍速键画出来了没有（有数字，或者箭头带里有**实心**箭头块）。默认 True，理由同上。
    drawn: bool = True
    solid: float = 0.0   # 箭头带的实心占比（判 drawn 用的那个数），自检用
    # 「三个三角（>>>）」的形状分：跟 templates/bullet.npy 的最大相关系数（见
    # GLYPH_NCC_MIN 那段）。子弹时间就是靠它认的；读得到数字时不算，是 nan。
    glyph: float = float('nan')
    # 按钮关键条带亮度是否达到亮白门限 ENTRY_BRIGHT_MIN（用于初次进关判定）
    bright: bool = True


def rel_threshold(roi: np.ndarray, robust: bool = False) -> float:
    """相对阈值：对亮度不敏感的「什么是亮点」判据。

    按钮有亮/暗两种渲染（暗态半透明、能透出场景），绝对值阈值会失效；
    用 median/max 归一化后，两种渲染下判据一致。
    """
    med = float(np.median(roi))
    if robust:
        # 暂停键专用：部署遮罩把整个 HUD 压暗时，双竖条本体只有 ~80，
        # 而 ROI 里某一个反光点仍有 190+。用 max 会把阈值抬到 86，
        # 双竖条（运行中）整块被当成「没画出来」，状态机于是把正在跑的
        # 拖拽段冻结。99 分位既保留「真的画了实心字形」这条判据，又不让
        # 单个噪点决定阈值。
        # **不要**给倍速键用：实测会让「有数字」多认 165 帧，把三角压掉。
        mx = float(np.percentile(roi, 99))
    else:
        mx = float(roi.max())
    return med + REL_THR * (mx - med)


def _left_white_run(row: np.ndarray, gap: int = 2) -> int:
    """从条槽左端起步，数连续白填充的宽度。

    和 _scan_fill 的「最右白像素」不同：这里只认**贴着左端**的那一段。
    部署网格 / 拖拽遮罩会把条槽右半段压成 146 灰，左半段的白条还在；
    真满费则是整条灰底、左端没有白条。两者都命中 grey146，只能靠
    「左端有没有白段」分开（见 read_bar 的 MAX_COVER）。

    白电平跟着这一行自己走（SDR 255 / 压暗白 154 / HDR ~122），
    条内部允许 2px 暗缝；隔 3px 以上的虚影不算（平台补帧）。
    """
    n = int(row.size)
    if n <= 0:
        return 0
    hi = float(row.max())
    if hi >= MASKED_WHITE_MIN:
        # 纯白 255 和「HUD 被压暗后的白」154 都算白段。
        # 必须同时认这两档：条 ROI 里只要别处有一块纯白，max 就会是 255；
        # 如果这时只按 >250 扫，部署段 154 的白条会被整段漏掉。
        # 灰色满费底是 146，故意卡在 150 起，不把灰底算成白条。
        ok = ((row >= WHITE_MIN)
              | ((row >= MASKED_WHITE_MIN) & (row <= MASKED_WHITE_MAX)))
    elif 80.0 <= hi < 138.0:
        # HDR / PQ 采集的白只有 ~122（远低于 SDR 满费灰底 146），按这一行自己的白电平取 96.5%。
        # 落在 [138, 150) 区间的是 SDR 146 灰底，既非 HDR 白条也非压暗白 154，必须返回 0。
        ok = row >= hi * 0.965
    else:
        return 0
    end = 0
    gap_run = 0
    for i in range(n):
        if ok[i]:
            end = i + 1
            gap_run = 0
        else:
            gap_run += 1
            # 条槽最左 1px 常是暗抗锯齿（实测 124，紧接着才是白条 154），
            # 所以开头允许最多 gap 个暗像素；真满费的灰底是**连续** 146，
            # 第 3 个暗像素就会把循环停掉，left 仍然是 0。
            if gap_run > gap:
                break
    return end


def erode3(mask: np.ndarray) -> np.ndarray:
    """3x3 全邻域腐蚀一次：只有「自己和周围八格都亮」的像素留下。

    为什么要这一步：rel_threshold 是跟着画面自己的电平走的，细笔画 / 噪点在暗画面上
    很容易被放大成「亮点」。腐蚀一遍之后细笔画全没了，只有**画上去的实心形状**
    （▶ / ❚❚ / 箭头 / 数字笔画）活得下来 —— 「这块地方到底画没画东西」才判得准。
    用切片实现，不依赖 scipy（打包出来的 exe 里只有 numpy）。
    """
    e = mask.copy()
    e[1:, :] &= mask[:-1, :]
    e[:-1, :] &= mask[1:, :]
    e[:, 1:] &= mask[:, :-1]
    e[:, :-1] &= mask[:, 1:]
    e[1:, 1:] &= mask[:-1, :-1]
    e[:-1, :-1] &= mask[1:, 1:]
    e[1:, :-1] &= mask[:-1, 1:]
    e[:-1, 1:] &= mask[1:, :-1]
    return e


def solid_frac(mask: np.ndarray, times: int = 1) -> float:
    """亮块占比：连续 times 次 3x3 腐蚀之后还剩多少像素（占整块面积的比例）。"""
    m = mask
    for _ in range(max(1, int(times))):
        m = erode3(m)
        if not m.any():
            return 0.0
    return float(m.mean())


def _band_is_grayscale(band: np.ndarray) -> bool:
    """彩色输入（BGRA）的灰度校验：R/G/B 两两之差都在 GRAY_TOL 内才算灰度像素。

    为什么需要：条槽右边紧挨着费用数字/装饰，非灰度像素混进来会把「白」判错。
    我们的链路正常都是先转灰度（离线 ffmpeg format=gray、实时 to_gray），
    这个校验只是给直接喂彩色的调用兜底。
    """
    lo = band.min(axis=2).astype(np.int16)
    hi = band.max(axis=2).astype(np.int16)
    return bool(((hi - lo) <= GRAY_TOL).all())


def _scan_fill(row: np.ndarray) -> tuple:
    """从右端往左扫出填充宽度，返回 (fill, masked)。

    两遍扫描：先按纯白（>250）找；找不到再按「整体压暗的白」（151..165）找。
    第二遍里如果在找到白像素之前先撞到 >165 的像素，就判这帧读不准（返回 0）——
    那是场景亮起来了，不是条被压暗。

    为什么从右往左而不是从左往右数连续白像素：左数只在「从条槽最左端起、白像素完全
    连续」时才成立，而实测里最左 1px 在满费转空的那一帧会沾上 HUD 高光、条中间偶尔
    也会有一两个暗像素，都会把左数打断 —— 那正是以前「一费只记到 22~28 帧」的来源之一。
    """
    n = int(row.size)
    if n <= 0:
        return 0, False
    left = min(VALIDITY_LEFT_INSET, n - 1)   # 判有效性时跳过的最左像素数

    # ---- 第一遍：纯白 ----
    if row[n - 1] > WHITE_MIN:
        return n, False
    if n > 1:
        hit = np.nonzero(row[left:n - 1] > WHITE_MIN)[0]
        if hit.size:
            return int(hit[-1]) + left + 1, False
    if left > 0 and row[0] > WHITE_MIN:
        return 1, False

    # ---- 第二遍：整体压暗的白 ----
    end = int(row[n - 1])
    if MASKED_WHITE_MIN < end <= MASKED_WHITE_MAX:
        return n, True
    if end > MASKED_WHITE_MAX:
        return 0, False
    if n > 1:
        seg = row[left:n - 1]
        too_bright = np.nonzero(seg > MASKED_WHITE_MAX)[0]
        masked = np.nonzero(seg > MASKED_WHITE_MIN)[0]
        if too_bright.size and (not masked.size or too_bright[-1] > masked[-1]):
            return 0, False
        if masked.size:
            return int(masked[-1]) + left + 1, True
    if left > 0 and MASKED_WHITE_MIN < row[0] <= MASKED_WHITE_MAX:
        return 1, True
    return 0, False


def fill_run(row: np.ndarray, gap: int = 2):
    """一行里「白填充」的列区间 (起, 止)，含两端；这一行没有填充时返回 None。

    与 _scan_fill 用同一套判据（绝对白 250，读不到就按「整体压暗」的白电平抬亮重扫），
    区别是它同时给出**左端** —— 校准工具要的是「白块铺在条槽的哪一段」，只有右端的话
    没法知道条槽左边缘在哪。

    取的是**最长的那一段连续白**（允许 gap 列空隙），不是「第一个白到最后一个白」：
    条槽左边紧挨着费用数字 / 场景里的高光，按首尾取会把区间拉到条槽外面去。
    """
    n = int(row.size)
    if n <= 0:
        return None
    for band in (row, brighten_row(row)):
        if band is None:
            continue
        hit = np.nonzero(band > WHITE_MIN)[0]
        if hit.size == 0:
            continue
        runs = []
        s = p = int(hit[0])
        for q in hit[1:]:
            q = int(q)
            if q - p <= gap + 1:
                p = q
            else:
                runs.append((s, p))
                s = p = q
        runs.append((s, p))
        s, e = max(runs, key=lambda t: t[1] - t[0])
        return (s, e)
    return None


ROW_DARK_PCTL = 1.0     # 暗电平（轨道）取 1 分位
ROW_WHITE_PCTL = 99.0   # 白电平（填充）取 99 分位


def _row_levels(row: np.ndarray) -> tuple:
    """行内「暗电平（轨道）/ 白电平（填充）」两个水位。

    **必须用 1 / 99 分位，不能用 5 / 95**：填充最多能占整行的 97%（一费最后一帧实测
    232~233 / 240），这时第 5 百分位已经落进填充里（暗电平 = 白电平，台阶判据和压暗
    判据都会自己判死自己）；反过来填充只有 3% 时第 95 百分位又落进轨道里。1 / 99
    在 240px 的条槽上只吃最边上 ~2px，两端都留得住。
    """
    return (float(np.percentile(row, ROW_DARK_PCTL)),
            float(np.percentile(row, ROW_WHITE_PCTL)))


def _row_is_step(row: np.ndarray, fill: int) -> bool:
    """条的形状检查：必须是「左亮右暗」的一个台阶。

    fill 左边（跳过最左 1px）至少 70% 是亮点、右边至少 70% 是暗点。
    阈值取自己暗/白电平（_row_levels，1 / 99 分位）的中点 —— 不能用中位数：
    填充超过半条时中位数本身就变成填充值了，也不能用 p5/p95：填充占 97%（一费最后
    一帧）时 p5 落进填充、只占 3%（一费第一帧）时 p95 落进轨道，两种极端都会把
    真台阶判掉。
    为什么必须有这道闸：亮度自适应把整行抬亮的同时，也把 UI 杂色抬成了假填充 ——
    实测一段暂停菜单录像被误判成「整条 TRACK」，于是那些帧进了像素通道。
    台阶形状是费用条独有的：场景再亮，也不会有 200px 宽的一整条台阶。
    """
    n = row.size
    lo, hi = _row_levels(row)
    thr = lo + 0.5 * (hi - lo)
    left = min(VALIDITY_LEFT_INSET, n - 1)
    lseg = row[left:fill]
    if lseg.size and float((lseg > thr).sum()) / lseg.size < 0.7:
        return False
    rseg = row[fill:]
    if rseg.size and float((rseg <= thr).sum()) / rseg.size < 0.7:
        return False
    return True


def _dim_anchor(row: np.ndarray):
    """判断这一行是不是「整体被压暗」，是就返回白电平（0..255），不是就返回 None。

    SDR 白是 255（不需要还原），HDR10 的白实测 ~122。两个都要先要求行里本来就有
    对比度：关卡外的暗场景（实测整行 9..24）如果只看「白电平低」就抬亮，
    整行会被抬到 88 —— 正好落进满费退出灰底的判据，于是关卡外也一秒 30 帧地涨。
    所以「有高光」本身就是必要条件：没有 >= DIM_HI_MIN 的高光，就不是被压暗的游戏 HUD。
    """
    lo, hi = _row_levels(row)
    if not (DIM_HI_MIN <= hi < DIM_HI_MAX) or hi - lo < DIM_MIN_CONTRAST:
        return None
    return hi


def brighten_row(row: np.ndarray, roi: np.ndarray = None):
    """按白电平等比抬亮一行（只抬不压）；判断为不需要时返回 None。

    只给「填充」判据用：填充就是白电平附近的一整块，等比抬亮之后阈值等价于
    0.965×白，比 PQ 还原稳 —— PQ 在白色附近斜率极大，编码上 122±2 的抖动
    还原出来是 214..255，填充边界会碎掉。

    roi 给了就多一条兜底（只在这一行自己判不出「被压暗」时才用）：**条画满的时候
    整行都是白，行内一点对比度都没有**（实测 HDR 录像里 226 列全是 124），
    _dim_anchor 的对比度闸会把这种行判掉 —— 于是「条正好画满」的那几帧读成 EMPTY。
    代价是实打实的：那几帧本来该按「相位贴在 1.0」处理（回费边界），读成空条之后
    会提前一拍触发 wrap 判定，边界归属就差 1 帧。
    兜底用整个 ROI 的电平：ROI 里除了条身还有上下那几行暗轨道/背景，对比度一直存在，
    所以满条也能判出来；而空条时整个 ROI 都是暗的（p99 < DIM_HI_MIN），照样不还原。
    """
    hi = _dim_anchor(row)
    if hi is None and roi is not None:
        hi = _dim_anchor(np.asarray(roi).ravel())
    if hi is None:
        return None
    return np.clip(row.astype(np.float32) * (WHITE_REF / hi), 0, 255).astype(np.int16)


def _pq_eotf(code):
    """PQ 码值(0..1) → 相对亮度(0..1，1.0 = 10000 cd/m²)。SMPTE ST 2084 反变换。"""
    p = np.power(np.clip(code, 0.0, 1.0), 1.0 / PQ_M2)
    return np.power(np.maximum(p - PQ_C1, 0.0) / (PQ_C2 - PQ_C3 * p), 1.0 / PQ_M1)


def _sdr_oetf(lum):
    """线性亮度(0..1) → sRGB 码值(0..1)。"""
    x = np.clip(lum, 0.0, 1.0)
    return np.where(x <= SDR_BREAK, x * 12.92,
                    1.055 * np.power(np.maximum(x, 1e-8), 1.0 / 2.4) - 0.055)


def restore_pq_row(row: np.ndarray):
    """把被 PQ 压暗的一行还原回 SDR 码值；判断为不需要时返回 None。

    只给「灰底」判据用。做法：白电平 hi 对应的亮度当作 SDR 白，逐像素先 PQ 反变换
    成亮度、除以白电平、再走 sRGB 编码。实测（HDR 白 122）：满费灰底 94 → ~146、
    满费退出过渡 70 → ~88，正好落回原来的绝对判据。
    等比抬亮做不到这件事：它会把 94 抬成 197，两个灰底判据都命中不了。
    """
    hi = _dim_anchor(row)
    if hi is None:
        return None
    white = float(_pq_eotf(hi / 255.0))
    if white <= 0.0:
        return None
    lum = _pq_eotf(row.astype(np.float64) / 255.0) / white
    return np.clip(_sdr_oetf(lum) * 255.0, 0, 255).astype(np.int16)


def read_bar(roi: np.ndarray, layout: Layout) -> BarReading:
    """读费用条。

    fill 的物理含义（和前人实现 ArknightsCostBarRuler 一致）：条槽左端起、
    到「最右侧那个白像素」为止的宽度，0..bar_w。做法见 _scan_fill。
    """
    r0, r1 = layout.bar_band
    band = roi[r0:r1 + 1, :]
    from .vision.bar import clean_bar_band, edge_is_occluded
    cleaned = clean_bar_band(band)
    gray_ok = cleaned.gray_ok
    row = cleaned.row
    occ_mask = cleaned.occluded_mask

    # 强遮挡列（如彩色/整列异物光标）置 0 后再扫填充，避免暗轨道上的光标尖端拉高 fill
    row_scan = row.copy() if cleaned.occluded_cols > 0 else row
    if cleaned.occluded_cols > 0:
        row_scan[occ_mask] = 0

    if gray_ok:
        fill, masked = _scan_fill(row_scan)
    else:
        fill, masked = 0, False

    grey146 = int((np.abs(row - GREY_MAX) <= GREY_TOL).sum())
    grey88 = int((np.abs(row - GREY_FADE) <= GREY_TOL).sum())
    grey146_core = int((np.abs(row - GREY_MAX) <= GREY_CORE_TOL).sum())

    min_count = max(8, int(round(BAR_MIN_FRAC * row.size)))
    cover_min = max(8, int(round(MAX_COVER_MIN_FRAC * row.size)))
    left_fill = _left_white_run(row_scan)
    dim = False
    if gray_ok and _dim_anchor(row) is not None:
        # 整幅画面被压暗（HDR / PQ 采集）时 146 / 88 这些绝对阈值没有意义：
        # 实测 HDR 下满费灰底是 94，正好落进「满费退出过渡 88±10」区间，
        # 真正的满费会被读成过渡态。先清零，交给下面的还原通道重读。
        grey146 = grey88 = grey146_core = 0
    if fill <= EMPTY_MAX_FILL and grey146 < min_count and grey88 < min_count \
            and not masked:
        # 主路径一点东西都没读到：可能整幅画面被压暗（HDR / PQ 采集）。
        # 填充按白电平等比抬亮再扫一遍；灰底按 PQ 曲线还原再数一遍；
        # 两边都读不到就维持原判（EMPTY）。
        bright = brighten_row(row, roi)
        if bright is not None:
            f2, m2 = _scan_fill(bright)
            # 台阶闸（_row_is_step）对「条画满」这一种情况天然判不过：整行都是白，
            # 行内没有对比度，阈值取在哪儿都会把亮点比例压到 70% 以下。可是
            # 「最右一列就是白的」本来就是主路径（SDR）认满条的判据（_scan_fill 直接
            # 返回 n），没道理在压暗兜底这条路上反而不认。所以 f2 铺满整行时放行，
            # 其余情况照旧要过台阶闸 —— 那道闸防的是「把场景杂色抬成假填充」，
            # 而能走到兜底，说明 ROI 的电平已经确认过是被压暗的游戏 HUD（见 brighten_row）。
            f2 = f2 if (f2 >= row.size or _row_is_step(bright, f2)) else 0
            fixed = restore_pq_row(row)
            if fixed is None:
                g146 = g88 = g146_core = 0
            else:
                g146 = int((np.abs(fixed - GREY_MAX) <= GREY_TOL).sum())
                g88 = int((np.abs(fixed - GREY_FADE) <= GREY_TOL).sum())
                # PQ 曲线经 8-bit 量化后还原到 sRGB，单步量化误差约 3~4 级（实测 94 -> 150），
                # 且 PQ 还原后白条已拉回 ~254，不存在 SDR 154 暗态白条混淆问题，因此直接沿用 g146。
                g146_core = g146
            if f2 > EMPTY_MAX_FILL or g146 >= min_count or g88 >= min_count:
                fill, masked = f2, m2
                grey146, grey88, grey146_core = g146, g88, g146_core
                dim = True
    # 灰底判定必须放在前面，而且要压过白像素读数：
    # 满费时条槽会被整条换成灰底，同时**在条槽里画出白色的费用数字（99）**——
    # 从右往左扫会把这个数字当成填充（实测读到 145px，而参考值是 0）。
    # 反过来，正常推进时条槽里只有白填充 + 暗轨道（实测 55..68），不会有灰底，
    # 所以「灰底占多数」只可能是满费/满费退出。
    # 灰底 + 左端还有白条 = **遮罩**，不是满费：
    #   部署 / 拖拽时游戏把整条槽盖上一层 146 灰，白条只露出左半段。
    #   这时相位信息并没有消失（白条宽度就是本费进度），只是右端被盖住。
    #   如果按 MAX 处理，状态机会走满费挂钟 / 冻结；遮罩消失后条从 146
    #   直接跳到 176，又会被当成 pixel-jump 丢掉 —— 用户看到的「部署干员
    #   计数停止」就是这条链。真满费左端是灰的（没有白条），仍走 MAX。
    # 整行都是白（压暗白 154）不是遮罩：left_fill 会铺满条槽，按 TRACK 读。
    # 用 core（146±3）而不是 broad（146±10）判灰底：压暗白条 154 只是
    # 「暗态正常条」，必须继续走像素通道，否则显示会冻结到遮罩结束。
    occluded = False
    confidence = cleaned.confidence
    if left_fill > EMPTY_MAX_FILL and grey146_core >= cover_min:
        state, fill = 'MAX_COVER', left_fill
        confidence = min(confidence, 0.3)
    elif grey146_core >= min_count:
        state, fill = 'MAX', 0
    elif left_fill > EMPTY_MAX_FILL and grey88 >= cover_min:
        state, fill = 'MAX_COVER', left_fill
        confidence = min(confidence, 0.3)
    elif grey88 >= min_count:
        state, fill = 'MAX_FADE', 0
    elif fill <= EMPTY_MAX_FILL:
        state = 'EMPTY'
    else:
        state = 'TRACK'

    # 仅在非满费常规态检查光标/异物强遮挡：若强遮挡压在推进前沿或覆盖大片条槽，
    # 明确标为 OCCLUDED，通知上层挂钟主驱动忽略本拍像素观测。
    if state in ('TRACK', 'EMPTY') and cleaned.occluded_cols > 0:
        if edge_is_occluded(fill, occ_mask):
            state = 'OCCLUDED'
            occluded = True
            confidence = min(confidence, 0.2)

    return BarReading(fill=fill, grey146=grey146, grey88=grey88, state=state,
                      row=row, grey146_core=grey146_core,
                      masked=masked, gray_ok=gray_ok, dim=dim,
                      confidence=confidence, occluded=occluded,
                      occluded_cols=cleaned.occluded_cols)


def _sign_white_level(band: np.ndarray):
    """这一小块自己的「纯白芯」亮度门限；框里根本没有白时返回 None（不判负费）。

    白电平取 99 分位：减号在框里占两成多的像素，99 分位稳稳落在它自己的芯上；
    框里没有减号时落在数字笔画上，同样是纯白。SDR 的 255 和「被压缩磨到 240 的白」
    因此走同一套判据，不用再维护两套常数。
    """
    hi = float(np.percentile(band, 99))
    if hi >= WHITE_MIN:
        return float(WHITE_MIN)
    if hi < SIGN_WHITE_FLOOR:
        return None
    return hi * SIGN_WHITE_FRAC


def read_sign(roi: np.ndarray, layout: Layout) -> SignReading:
    """读「费用数字左边的减号」—— 局内负费唯一的像素判据。

    为什么必须有它：负费期间每逻辑帧只攒一半，一费从 30 逻辑帧变成 60。不认出来的话
    相位模型会按 1/30 往前推，`_resync` 只能挑到真值一半的 k —— 计数器直接把那一段
    数成一半（不是「多记」也不是「少记一帧」，是整段 2 倍偏差）。见 docs 第 31 节。

    亮度门限不写死 255（见 SIGN_WHITE_FRAC）：减号是细横杠，有损采集会把它的峰值
    从 255 磨到 240 上下，而**同一条录像里**费用数字的笔画还有 250 —— 用绝对纯白判，
    负费段会整段认不出来（一费 240 帧被数成 120 帧，用户 2026-10-15 报的就是这个）。
    改成按框内白电平取 95% 之后，抗压缩，亮画面下逐像素与原来一致。

    roi 是 geometry.sign_rect 那个框的灰度图（一行一行扫，够小，不用向量化）。
    """
    thr = max(6, int(round(SIGN_MIN_RUN_UNIT * float(getattr(layout, 'scale', 1.0) or 1.0))))
    if roi is None or getattr(roi, 'size', 0) == 0:
        return SignReading(negative=False, run=0, rows=0, thr=thr)
    band = roi.mean(axis=2) if roi.ndim == 3 else roi
    level = _sign_white_level(band)
    if level is None:
        return SignReading(negative=False, run=0, rows=0, thr=thr)
    lit = band > level
    best_run, rows = 0, 0
    for y in range(lit.shape[0]):
        run = 0
        longest = 0
        for value in lit[y]:
            run = run + 1 if value else 0
            if run > longest:
                longest = run
        if longest > best_run:
            best_run = longest
        if longest >= thr:
            rows += 1
    min_rows = (SIGN_MIN_ROWS_WIDE
                if float(getattr(layout, 'scale', 1.0) or 1.0) >= SIGN_MIN_ROWS_SCALE
                else SIGN_MIN_ROWS)
    return SignReading(negative=rows >= min_rows, run=int(best_run), rows=rows,
                       thr=thr)


def _pause_has_two_bars(mask: np.ndarray) -> bool:
    """校验 PAUSE_SHAPE_BAND 二值掩码是否符合运行态 `❚❚` 的双平行竖条 + 暗缝几何结构。

    只看亮点占比（ratio）时，暂停态 `▶` 加上鼠标光标或浮层亮字很容易顶过 0.20 误判为运行。
    真 `❚❚` 在顶部条带的每一行都是两条宽度接近、间距固定且纵向平行的实心竖条。
    """
    n_rows, w = mask.shape
    if n_rows < 2 or w < 16:
        return False
    min_run = max(2, int(round(w * 0.02)))
    padded = np.zeros((n_rows, w + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    diff = np.diff(padded, axis=1)
    row_sums = mask.sum(axis=1)

    a0s, a1s, b0s, b1s, extras = [], [], [], [], []
    for y in range(n_rows):
        d = diff[y]
        starts = np.flatnonzero(d == 1)
        ends = np.flatnonzero(d == -1) - 1
        if starts.size < 2:
            continue
        keep = (ends - starts + 1) >= min_run
        starts = starts[keep]
        ends = ends[keep]
        if starts.size < 2:
            continue
        for i in range(starts.size - 1):
            a0 = int(starts[i])
            a1 = int(ends[i])
            b0 = int(starts[i + 1])
            b1 = int(ends[i + 1])
            wa = (a1 - a0 + 1) / w
            wb = (b1 - b0 + 1) / w
            gap = (b0 - a1 - 1) / w
            if 0.06 <= wa <= 0.19 and 0.06 <= wb <= 0.19 and 0.035 <= gap <= 0.14:
                if max(wa, wb) <= 1.65 * min(wa, wb):
                    a0s.append(a0)
                    a1s.append(a1)
                    b0s.append(b0)
                    b1s.append(b1)
                    pair_px = (a1 - a0 + 1) + (b1 - b0 + 1)
                    extras.append((int(row_sums[y]) - pair_px) / w)
                    break

    min_valid_rows = max(2, int(round(n_rows * 0.65)))
    if len(a0s) < min_valid_rows:
        return False

    a0a = np.array(a0s, dtype=np.float32)
    a1a = np.array(a1s, dtype=np.float32)
    b0a = np.array(b0s, dtype=np.float32)
    b1a = np.array(b1s, dtype=np.float32)
    was = (a1a - a0a + 1.0) / w
    wbs = (b1a - b0a + 1.0) / w
    gaps = (b0a - a1a - 1.0) / w
    ca = 0.5 * (a0a + a1a) / w
    cb = 0.5 * (b0a + b1a) / w
    dist = cb - ca
    px_tol = max(0.045, 2.5 / w)
    mean_extra = sum(extras) / len(extras)
    return bool(
        float(was.max() - was.min()) <= px_tol
        and float(wbs.max() - wbs.min()) <= px_tol
        and float(gaps.max() - gaps.min()) <= px_tol
        and float(dist.max() - dist.min()) <= px_tol
        and mean_extra <= 0.08
    )


def read_pause(roi: np.ndarray, layout: Layout) -> PauseReading:
    """读暂停键。

    只取字形顶部的条带：单三角（已暂停）顶部很窄，双竖条（运行中）顶部是两个整宽矩形，
    两者亮点数差约 4 倍（实测 0.063 vs 0.24）。同时校验「双平行竖条 + 暗缝」几何结构，
    避免鼠标光标或浮层亮块挡在 `▶` 上把占比顶过阈值而误判成运行中。

    除此之外还单独回答「这个键画出来了没有」（drawn）：见 PauseReading.drawn。
    """
    if not layout.buttons_visible:
        # 画面里根本没有暂停键（截屏 / 放大 / 裁剪录像只截了右下角）：这是「读不到」，
        # 不是「读到暂停」。返回「运行中」而不是猜「已暂停」，理由：
        #   - 条还在画面上，条不动时像素通道自己就不涨，「已暂停」并不能多保护什么；
        #   - 反过来，误判成「已暂停」会把满费挂钟通道整段掐掉 —— 那是系统性少记。
        # 代价：满费（没有相位信息、要走挂钟）期间真按暂停，挂钟会多走几帧。
        return PauseReading(ratio=1.0, running=True)
    r0, r1 = layout.pause.band_rows(*PAUSE_SHAPE_BAND)
    band = roi[r0:r1 + 1, :]
    med = float(np.median(roi))
    hi = float(np.percentile(roi, 99))
    if hi - med < ARROW_MIN_CONTRAST:
        return PauseReading(ratio=0.0, running=False, drawn=False, solid=0.0,
                            occluded=False, bright=False)
    thr = med + REL_THR * (hi - med)
    mask = band > thr
    ratio = float(mask.sum()) / float(mask.size)
    solid = solid_frac(mask, 1)
    drawn = solid >= PAUSE_GLYPH_MIN
    two_bars = bool(drawn and ratio >= RUN_PAUSE_RATIO_MIN and _pause_has_two_bars(mask))
    occluded = bool(drawn and not two_bars and ratio >= RUN_PAUSE_RATIO_MIN)
    bright = bool(float(np.percentile(band, 95)) >= ENTRY_BRIGHT_MIN)
    if not two_bars and not occluded:
        rh = roi.shape[0]
        for frac in (-0.04, 0.04, -0.08, 0.08):
            dy = int(round(rh * frac))
            if dy == 0 or r0 + dy < 0 or r1 + dy >= rh:
                continue
            sub_band = roi[r0 + dy:r1 + dy + 1, :]
            sub_mask = sub_band > thr
            sub_ratio = float(sub_mask.sum()) / float(sub_mask.size)
            if sub_ratio < RUN_PAUSE_RATIO_MIN:
                continue
            sub_solid = solid_frac(sub_mask, 1)
            if sub_solid >= PAUSE_GLYPH_MIN and _pause_has_two_bars(sub_mask):
                sub_bright = bool(float(np.percentile(sub_band, 95)) >= ENTRY_BRIGHT_MIN)
                return PauseReading(ratio=sub_ratio, running=True,
                                    drawn=True, solid=sub_solid, occluded=False,
                                    bright=sub_bright)
    return PauseReading(ratio=ratio, running=two_bars,
                        drawn=drawn, solid=solid, occluded=occluded, bright=bright)


# ---- 倍速键上的「三个三角（>>>）」= 子弹时间 ----
# 子弹时间下倍速键上**没有数字**，画的是三个三角（亮度不是纯白 255：实测块内 p90
# 234~238、峰值 236~239，画 1X / 2X 时才是 255）。真正坑人的是**位置**：三角最亮的
# 那一块落在 ROI 行 40..81，而旧判据只扫「箭头带」行 70..115 —— 只有最下面十来行
# 压进去，3x3 腐蚀一遍剩不下东西，于是同一套阈值在一个录像里靠**场景亮块**顶出
# 1277/1277 命中（实心占比恒 0.044）、在另一个录像里 0/583。见 docs 第 32 节。
#
# 现在改成认**形状**：把这一小块归一化之后跟录下来的模板（templates/bullet.npy，从
# 2026-10-09 那一帧裁的、连当时的场景背景一起）比相关系数（NCC）。模板带着当时的
# 背景，换一段录像、背景和半像素对位一变，固定在原位一个窗口就只有 0.598（余量
# 0.05）；在几档缩放 + 横纵平移里搜一遍是 0.686（余量 0.14）。
#
# 实测（两段录像共 3442 帧逐帧跑完，2026-10-10 复测；这条判据只在「读不到数字」时才走）：
#     三个三角    a 1186 帧 0.597..1.000（t>=7s 的那 1020 帧 >= 0.755）
#                 b  583 帧 0.686..0.698（旧判据在这一段 0/583，见 docs 第 32 节）
#     都没有      a   91 帧 0.360..0.548（全在 1.6~6.7s：进关卡按钮淡入）
#     有数字      a   717 帧 0.274..0.549 / b 865 帧 0.258..0.647
#                 —— 跟三角**重叠**！所以判据只能挂在「读不到数字」那一支上，
#                 它不去否决已经读到并匹配上的数字（那种情况有别的规则兜着）
# 阈值取 0.55：正好夹在 a 的负类最高 0.548 和正类最低 0.597 之间（两边各 ~0.05）。
# 那一段是按钮淡入、类别本身就在过渡，再调阈值也拉不开；稳定段（t>=7s）余量是 0.207。
SPEED_GLYPH_BAND = (30 / 159.0, 100 / 159.0)   # 三角所在条带（占 ROI 高度）
SPEED_GLYPH_COLS = (20 / 199.0, 180 / 199.0)   # 占 ROI 宽度
# 模板缩放的几档。注意条带只占 ROI 宽的 80%（SPEED_GLYPH_COLS），所以窗口比条带还宽
# 的时候（scale > 1.25）一个位置都摆不下 —— 1.3 / 1.45 这两档在 2560x1440 客户区上
# 实测是空的（真正跑起来的只有 1.0 / 1.15）。留着是为了别的 ROI 尺寸，代价只是两次
# 查表。
SPEED_GLYPH_SCALES = (1.0, 1.15, 1.3, 1.45)    # 模板缩放的几档
SPEED_GLYPH_SHIFTS = (-0.125, 0.0, 0.125)   # 横向平移（占条带宽度 = 参照分辨率 20px）
SPEED_GLYPH_ROWSHIFT = (-0.143, 0.0, 0.143)   # 纵向平移（占条带高度 = 参照分辨率 10px）
# 两边都先降采样一半再比：实测 _glyph_score 一次从 1.42ms 掉到 0.30ms（4.7 倍），
# 而形状分只差 +-0.014（三角 0.686 -> 0.672、淡入那一帧 0.548 -> 0.560）。实时链路
# 默认 120Hz 采样、一拍只有 8.3ms 预算，而这条路在子弹时间里是**每拍都走**的。
SPEED_GLYPH_DOWN = True
GLYPH_NCC_MIN = 0.55
# load_templates 给「形状模板」（不是倍速数字）的标记值：read_speed 把它当三角模板用。
BULLET_TEMPLATE_MARK = -1.0


def _glyph_templates(templates):
    """从 templates 里挑出形状模板（值是负数的那几个，见 BULLET_TEMPLATE_MARK）。"""
    return [arr for value, _name, arr in templates or () if value < 0]


def _half2(img: np.ndarray):
    """2x2 取均值降采样一半（奇数边丢掉最后一行 / 列；太小就返回 None）。

    自己写而不是用 PIL：features 只依赖 numpy（和 _resize_nearest 一个理由）。
    为什么要降：这一路在子弹时间里**每拍都走**，而实时链路默认 120Hz 采样（一拍 8.3ms）。
    """
    h, w = img.shape[0] // 2 * 2, img.shape[1] // 2 * 2
    if h < 2 or w < 2:
        return None
    # 四个错位相加再乘 0.25：同样的事 reshape(...,2,2).mean(axis=(1,3)) 要 0.27ms，
    # 这样写 0.03ms（实测；numpy 那两个轴一起规约很慢）。
    return (img[:h:2, :w:2] + img[1:h:2, :w:2]
            + img[:h:2, 1:w:2] + img[1:h:2, 1:w:2]) * 0.25


def _glyph_level(img: np.ndarray) -> float:
    """亮度基准 = 抽稀之后的中位数。

    为什么抽稀：全量 np.median 实测一次 0.2ms，而这条路每拍要算好几遍（一拍 8.3ms）。
    抽 1/4 的像素之后 0.02ms，对「减掉背景亮度」来说精度绰绰有余。
    """
    sample = img[::2, ::2] if img.ndim == 2 else img[::2]
    return float(np.median(sample))


def _glyph_norm(img: np.ndarray):
    """按自己的亮度基准 / 峰值归一化到 0..1（不借整个 ROI 的亮度，换 HDR 档也不用改）。"""
    med = _glyph_level(img)
    span = max(1.0, float(img.max()) - med)
    return np.clip((img - med) / span, 0.0, 1.0)


def _glyph_score(roi: np.ndarray, templates) -> float:
    """「三个三角（>>>）」的形状分：这一小块跟模板的最大相关系数（NCC）。

    为什么不能只看亮度 / 面积：倍速键是半透明的，三种状态都透场景 —— 实测「内容区
    实心占比」在有数字（p50 0.096）和三个三角（p50 0.102）之间根本分不开，场景亮块
    还能顶到 0.478。形状是唯一分得开的东西（见上面那张实测表）。

    模板只录了一个尺寸，所以要在几档缩放 + 横纵平移里取最大。实测（见 tools/fixtures
    的 7 张真帧）：只比原位一个窗口时 2026-10-06 那段三角是 0.598（余量 0.05），
    搜完 0.686（余量 0.14）；2026-10-09 那段一直是 0.755（模板就是从它身上裁的）。
    模板存的是**原始灰度**，跟这一拍一样在比对时按自己归一化 —— 免得出现「模板是按
    ROI 归一化的、这一拍是按条带归一化的」这种不对称。

    模板那一侧的归一化结果是常量，缓存在 _glyph_tpl_flat 里 —— 实测这一步本来就占
    一半（缓存前一次 1.9ms、缓存后 0.3ms）。
    """
    if not templates or roi is None or getattr(roi, 'size', 0) == 0:
        return float('nan')
    band = roi.mean(axis=2) if roi.ndim == 3 else roi
    band = band.astype(np.float32)
    if SPEED_GLYPH_DOWN:
        band = _half2(band)
        if band is None:
            return float('nan')
    h, w = band.shape
    r0 = int(round(h * SPEED_GLYPH_BAND[0]))
    r1 = max(r0 + 2, int(round(h * SPEED_GLYPH_BAND[1])))
    c0 = int(round(w * SPEED_GLYPH_COLS[0]))
    c1 = max(c0 + 2, int(round(w * SPEED_GLYPH_COLS[1])))
    band_h, band_w = r1 - r0, c1 - c0
    best = -2.0
    for tpl in templates:
        for scale in SPEED_GLYPH_SCALES:
            th = max(4, int(round(band_h * scale)))
            tw = max(4, int(round(band_w * scale)))
            # 降采样 / 缩放 / 归一化只跟 (模板, 窗口尺寸) 有关，跟这一拍的像素无关：
            # 第一次用到这个尺寸时算一遍存下来，之后每拍都是查表（见 _glyph_tpl_flat）。
            flat = _glyph_tpl_flat(tpl, th, tw)
            if flat is None:
                continue
            windows = []
            for dy in SPEED_GLYPH_ROWSHIFT:
                y0 = r0 + int(round(band_h * dy))
                if y0 < 0 or y0 + th > h:
                    continue
                for dx in SPEED_GLYPH_SHIFTS:
                    x0 = c0 + int(round(band_w * dx))
                    if x0 < 0 or x0 + tw > w:
                        continue
                    windows.append(band[y0:y0 + th, x0:x0 + tw].ravel())
            if not windows:
                continue
            # 一档里的几个平移**批量**算完，不逐个调用 _ncc：实测单次 _ncc 的调用开销
            # 就要 0.034ms，9 个平移 x 4 档缩放 = 36 次 = 1.2ms，而一拍只有 8.3ms。
            stack = _glyph_norm_flat(np.stack(windows))
            den = np.sqrt((stack * stack).sum(axis=1)) * float(np.sqrt((flat * flat).sum()))
            corr = np.zeros(stack.shape[0], dtype=np.float32)
            ok = den > 0
            corr[ok] = (stack[ok] @ flat) / den[ok]
            top = float(corr.max())
            if top > best:
                best = top
    return best


def _glyph_norm_flat(rows: np.ndarray):
    """按行归一化：每行减自己的亮度基准、除以自己的峰值-基准（给批量 NCC 用）。

    基准同样抽稀（每 4 个像素取一个）—— 见 _glyph_level。
    """
    med = np.median(rows[:, ::4], axis=1, keepdims=True)
    span = np.maximum(1.0, rows.max(axis=1, keepdims=True) - med)
    return np.clip((rows - med) / span, 0.0, 1.0)


# 模板那一侧的归一化结果缓存。键里用的是 id()，所以**值里必须回指模板对象本身** ——
# 否则对象被回收之后 id 会被复用，缓存就串到别的模板上去了（ndarray 不可哈希，不能
# 拿它本身当键）。模板是启动时从 templates/ 读一次、之后只读，缓存不会失效。
_GLYPH_TPL_CACHE = {}


def _glyph_tpl_flat(tpl, th: int, tw: int):
    """模板一侧归一化之后的扁平向量（给批量 NCC 用）；同一个 (模板, 尺寸) 只算一次。"""
    key = (id(tpl), th, tw)
    hit = _GLYPH_TPL_CACHE.get(key)
    if hit is not None and hit[0] is tpl:
        return hit[1]
    base = np.asarray(tpl, dtype=np.float32)
    if SPEED_GLYPH_DOWN:
        base = _half2(base)
        if base is None:
            return None
    base = _glyph_norm(base)
    if base.shape != (th, tw):
        base = _resize_nearest(base, th, tw)
        if base is None:
            return None
    flat = _glyph_norm_flat(base.reshape(1, -1))[0]
    _GLYPH_TPL_CACHE[key] = (tpl, flat)
    return flat


def read_speed(roi: np.ndarray, layout: Layout, templates=()) -> SpeedReading:
    """读倍速键。

    三种形态：
        2X + 双箭头   粗白、不透明
        1X + 单箭头   细、半透明
        >>>          只有**三个三角**，不显示数字（子弹时间）

    子弹时间下屏幕上根本没画倍速数字（只有那三个三角），读不到就只能沿用上一次已知值 ——
    这是信息缺失，不是实现问题。同理，字形处于过渡/异形状态（匹配不上任何模板）时也沿用
    上次值，并标记 conf='low'，绝不瞎猜一个倍速。

    templates: [(倍速值, 名字, 归一化模板数组), ...]，由 cli 从 templates/ 目录加载。
    """
    if not layout.buttons_visible:
        # 同 read_pause：倍速键不在画面里。返回「不知道倍速」（m=nan），
        # 让挂钟通道按既有规则冻结，而不是硬按 1 倍速补帧。
        return SpeedReading(digit_ratio=0.0, corr_2x=float('nan'), has_digit=False,
                            m=float('nan'), bullet=False, conf='low')
    med = float(np.median(roi))
    mx = float(roi.max())
    if mx - med < ARROW_MIN_CONTRAST:
        return SpeedReading(digit_ratio=0.0, corr_2x=float('nan'), has_digit=False,
                            m=float('nan'), bullet=False, conf='low',
                            drawn=False, solid=0.0, bright=False)
    thr = med + REL_THR * (mx - med)
    r0, r1 = layout.speed.band_rows(*SPEED_DIGIT_BAND)
    c0, c1 = layout.speed.cols_range(*SPEED_DIGIT_COLS)
    band = roi[r0:r1 + 1, c0:c1 + 1]

    digit_ratio = float((band > thr).sum()) / float(band.size)
    has_digit = digit_ratio >= DIGIT_RATIO_MIN

    corr = float('nan')
    if not has_digit:
        # 读不到数字有三条岔路，必须分开（这一段 2026-10-10 按两段录像的量重写过）：
        #   (a) 真子弹时间（>>>）：键上画着**三个三角**（半透明，峰值 236~239），没有数字
        #       —— 用户说的「这里有三个三角」。它扫不到的原因是**位置**：三角在 ROI
        #       行 40..81，而下面那条箭头带是行 70..115。得认形状（_glyph_score）。
        #   (b) 按钮淡出 / 整块变暗（进关卡淡入、过场、暂停遮罩）：什么都没画。
        #   (c) 旧判据「箭头带里有实心白块」在亮背景关卡上会被场景顶过去：同一套阈值
        #       在 2026-10-09 那段里 1277/1277 命中，在 2026-10-06 那段里 0/583 命中。
        #       现在它只用来判 drawn（这颗键画出来没有）。
        # 箭头带里「亮」的判据必须是相对的：绝对阈值 200 在 HDR 录像上命中率 0.0000
        # （实测 UI 白只有 122、箭头带 p99 只有 91），那样什么都认不出来。
        ar0, ar1 = layout.speed.band_rows(*SPEED_ARROW_BAND)
        arrow = roi[ar0:ar1 + 1, :]
        hi = float(np.percentile(roi, 99.0))
        bright = bool(hi >= ENTRY_BRIGHT_MIN)
        if hi - med >= ARROW_MIN_CONTRAST:
            thr_arrow = med + ARROW_REL * (hi - med)
            arrow_mask = arrow >= thr_arrow
            arrow_solid = solid_frac(arrow_mask, 1)
        else:
            # 整块 ROI 没有对比度（按钮淡出 / 被遮罩糊平）：画面上根本没画东西
            arrow_solid = 0.0
        # 子弹时间的判据：这三个三角的形状分（对缩放 / 平移不敏感）。
        glyph = _glyph_score(roi, _glyph_templates(templates))
        if glyph >= GLYPH_NCC_MIN:
            return SpeedReading(digit_ratio=digit_ratio, corr_2x=corr, has_digit=False,
                                m=float('nan'), bullet=True, conf='ok',
                                solid=arrow_solid, glyph=glyph, bright=bright)
        # 倍速信息这一刻根本不存在于画面上：沿用上次已知倍速，也不按 1/5 打折。
        # drawn 必须用**实心**判据，不能用占比：关卡外那些细笔画占比能到 0.09（见
        # ARROW_SOLID_MIN），拿占比当「按钮画着」等于给菜单开绿灯 —— 关卡判定就废了。
        return SpeedReading(digit_ratio=digit_ratio, corr_2x=corr, has_digit=False,
                            m=float('nan'), bullet=False, conf='low',
                            drawn=arrow_solid >= ARROW_SOLID_MIN, solid=arrow_solid,
                            glyph=glyph, bright=bright)

    digit_bright = bool(float(np.percentile(band, 95)) >= ENTRY_BRIGHT_MIN)

    # 归一化：按钮有亮/暗两种渲染，绝对值阈值和直接比较都会失效，
    # 复用已算好的 med / mx，Pass 1/2 仅归一化局部 33x111 切片，避免每拍分配整张 float32 ROI。
    span = max(1.0, mx - med)
    inv_span = 1.0 / span

    def _norm_patch(patch: np.ndarray) -> np.ndarray:
        return np.clip((patch.astype(np.float32) - med) * inv_span, 0.0, 1.0)

    norm = _norm_patch(band)
    bh, bw = norm.shape
    rh, rw = roi.shape

    # 先做零平移快路径（已对齐场景 0 额外开销）
    digit_tpls = []
    best_m = None
    best_corr = -2.0
    best_dy = 0
    best_dx = 0
    for m_val, _name, arr in templates:
        if m_val < 0:
            # 形状模板（三个三角）：形状跟数字条带完全不同，别拿它比数字。
            continue
        tpl = _tpl_for_shape(arr, bh, bw)
        if tpl is None:
            continue
        digit_tpls.append((m_val, tpl))
        c = _ncc(norm, tpl)
        if c > best_corr:
            best_m, best_corr = m_val, c

    # 若零平移全局最高分低于快接受门限 _SPEED_FAST_ACCEPT（0.72，常见于不同分辨率 / ui_scaler
    # 带来的 ±10~28px 偏移，零平移偶有另一数字蹭到 0.64）：先试同尺寸缓存偏移快路径，未达高置信度再走粗到细向量化 2D 搜索。
    if digit_tpls and best_corr < _SPEED_FAST_ACCEPT:
        cache_key = (rh, rw, bh, bw)
        cached_map = _SPEED_SHIFT_CACHE.get(cache_key)
        if cached_map:
            seen_shifts = set()
            for dy, dx in cached_map.values():
                if (dy == 0 and dx == 0) or (dy, dx) in seen_shifts:
                    continue
                seen_shifts.add((dy, dx))
                y0 = r0 + dy
                x0 = c0 + dx
                if y0 < 0 or y0 + bh > rh or x0 < 0 or x0 + bw > rw:
                    continue
                patch = _norm_patch(roi[y0:y0 + bh, x0:x0 + bw])
                for m_val, tpl in digit_tpls:
                    sc = _ncc(patch, tpl)
                    if sc > best_corr:
                        best_m, best_corr = m_val, sc
                        best_dy, best_dx = dy, dx
        if best_corr < _SPEED_FAST_ACCEPT:
            norm_roi = np.clip((roi.astype(np.float32) - med) * inv_span, 0.0, 1.0)
            s_m, s_corr, s_dy, s_dx = _search_speed_2d(
                norm_roi, r0, c0, bh, bw, digit_tpls
            )
            if s_m is not None and s_corr > best_corr:
                best_m, best_corr = s_m, s_corr
                best_dy, best_dx = s_dy, s_dx
                if s_corr >= CORR_2X_MIN and (s_dy != 0 or s_dx != 0):
                    if len(_SPEED_SHIFT_CACHE) >= 32 and cache_key not in _SPEED_SHIFT_CACHE:
                        _SPEED_SHIFT_CACHE.clear()
                    _SPEED_SHIFT_CACHE.setdefault(cache_key, {})[s_m] = (s_dy, s_dx)
    corr = best_corr if best_m is not None else float('nan')

    if best_m is not None:
        my0 = r0 + best_dy
        mx0 = c0 + best_dx
        if 0 <= my0 and my0 + bh <= rh and 0 <= mx0 and mx0 + bw <= rw:
            matched_band = roi[my0:my0 + bh, mx0:mx0 + bw]
            digit_bright = bool(float(np.percentile(matched_band, 95)) >= ENTRY_BRIGHT_MIN)

    if best_m is None or best_corr < CORR_2X_MIN:
        # 匹配不上：沿用上次已知倍速（由 state.Counter 负责），并标记低置信。
        # 若已提供数字模板仍未命中 1X/2X，说明只是加载页/菜单杂图，标记 drawn=False 以免误进关。
        return SpeedReading(digit_ratio=digit_ratio, corr_2x=corr,
                            has_digit=True, m=float('nan'), bullet=False, conf='low',
                            drawn=not bool(digit_tpls), bright=digit_bright)

    conf = 'low' if best_corr < CORR_2X_MIN + 0.15 else 'ok'

    return SpeedReading(digit_ratio=digit_ratio, corr_2x=corr,
                        has_digit=True, m=best_m, bullet=False, conf=conf,
                        bright=digit_bright)


def _resize_nearest(src: np.ndarray, h: int, w: int):
    """最近邻缩放（不依赖 PIL，保持 features 只依赖 numpy）。

    只留给三角模板用：那条路的缩放档位是 1.0~1.45（多数是放大），实测换面积平均
    分数反而在 0.75 倍下掉 0.026（三角 b：0.683 -> 0.657），所以不动它。
    """
    sh, sw = src.shape
    if sh <= 0 or sw <= 0 or h <= 0 or w <= 0:
        return None
    yi = np.clip((np.arange(h) * sh) // h, 0, sh - 1)
    xi = np.clip((np.arange(w) * sw) // w, 0, sw - 1)
    return src[yi][:, xi]


def _resize_area(src: np.ndarray, h: int, w: int):
    """面积平均缩放（就是 OpenCV 的 INTER_AREA 那个意思）。

    每个输出像素 = 它盖住的那一小块原图的平均值。最近邻是「抽点」：把 110 列缩到
    82 列时总有 28 列根本没人看，1px 宽的笔画抽不中就整根消失；面积平均按覆盖比例
    把亮度摊进去，细笔画至少不会凭空没了。

    实测（把 7 张真帧缩到 0.75 / 0.5 倍再跟数字模板比互相关）：
        1X      0.691 -> 0.791     2X  0.673 -> 0.772
        2X 最差  0.603 -> 0.703（0.5 倍那组）
    用积分图算：两次 cumsum 之后，任意矩形求和都只要 4 次加减，跟块大小无关。
    """
    sh, sw = src.shape[:2]
    if sh <= 0 or sw <= 0 or h <= 0 or w <= 0:
        return None
    if (h, w) == (sh, sw):
        return np.asarray(src, dtype=np.float32)
    a = np.asarray(src, dtype=np.float64)
    ii = np.pad(a.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    ys = np.linspace(0, sh, h + 1)
    xs = np.linspace(0, sw, w + 1)
    y0 = np.floor(ys[:-1]).astype(np.intp)
    y1 = np.minimum(sh, np.maximum(y0 + 1, np.ceil(ys[1:]).astype(np.intp)))
    x0 = np.floor(xs[:-1]).astype(np.intp)
    x1 = np.minimum(sw, np.maximum(x0 + 1, np.ceil(xs[1:]).astype(np.intp)))
    total = (ii[np.ix_(y1, x1)] - ii[np.ix_(y0, x1)]
             - ii[np.ix_(y1, x0)] + ii[np.ix_(y0, x0)])
    cnt = (y1 - y0)[:, None] * (x1 - x0)[None, :]
    return (total / cnt).astype(np.float32)


# 数字模板按「当前条带尺寸」缩放一次就存下来：键里带 id()，值里必须回指模板对象
# 本身（理由同 _GLYPH_TPL_CACHE：ndarray 不可哈希，id 会被回收复用）。
_TPL_SHAPE_CACHE = {}

# 倍速数字偏移快路径的高置信接受阈值：防止 1X/2X 首次切换时沿用旧偏移误命中低分而跳过 2D 搜索。
_SPEED_FAST_ACCEPT = CORR_2X_MIN + 0.12
# 按 (rh, rw, bh, bw) 缓存各倍速最近一次高分匹配的 (dy, dx)，上限 32 组。
_SPEED_SHIFT_CACHE: dict[tuple[int, int, int, int], dict[float, tuple[int, int]]] = {}


def clear_speed_shift_cache() -> None:
    """清空倍速数字偏移缓存（供测试隔离或重置状态使用）。"""
    _SPEED_SHIFT_CACHE.clear()


def _search_speed_2d(norm_roi: np.ndarray, r0: int, c0: int,
                     bh: int, bw: int, digit_tpls) -> tuple:
    """粗到细向量化 2D 平移搜索，返回 (best_m, best_corr, best_dy, best_dx)。"""
    rh, rw = norm_roi.shape
    dy_max = max(6, min(16, rh // 10))
    dx_max = max(10, min(28, rw // 7))
    step = 2
    ys = [r0 + dy for dy in range(-dy_max, dy_max + 1, step)
          if 0 <= r0 + dy and r0 + dy + bh <= rh]
    xs = [c0 + dx for dx in range(-dx_max, dx_max + 1, step)
          if 0 <= c0 + dx and c0 + dx + bw <= rw]

    best_m = None
    best_corr = -2.0
    best_dy = 0
    best_dx = 0

    if bh >= 4 and bw >= 4 and ys and xs:
        r_par = r0 & 1
        c_par = c0 & 1
        sub_roi = norm_roi[r_par::2, c_par::2]
        s_bh = (bh + 1) // 2
        s_bw = (bw + 1) // 2
        s_ys = [(y - r_par) // 2 for y in ys
                if (y - r_par) // 2 + s_bh <= sub_roi.shape[0]]
        s_xs = [(x - c_par) // 2 for x in xs
                if (x - c_par) // 2 + s_bw <= sub_roi.shape[1]]
        if s_ys and s_xs and sub_roi.shape[0] >= s_bh and sub_roi.shape[1] >= s_bw:
            sw = np.lib.stride_tricks.sliding_window_view(sub_roi, (s_bh, s_bw))
            patches = sw[np.ix_(s_ys, s_xs)].reshape(-1, s_bh * s_bw)
            p_c = patches - patches.mean(axis=1, keepdims=True)
            p_norm = np.sqrt((p_c * p_c).sum(axis=1))
            n_xs = len(s_xs)
            n_patches = patches.shape[0]
            top_n = min(5, n_patches)
            for m_val, tpl in digit_tpls:
                sub_t = tpl[::2, ::2]
                if sub_t.shape != (s_bh, s_bw):
                    continue
                tv = sub_t.ravel().astype(np.float32)
                tv = tv - float(tv.mean())
                tn = float(np.sqrt((tv * tv).sum()))
                if tn <= 0.0:
                    continue
                den = p_norm * tn
                scores = np.zeros(n_patches, dtype=np.float32)
                ok = den > 0
                scores[ok] = (p_c[ok] @ tv) / den[ok]
                if top_n < n_patches:
                    cand_idx = np.argpartition(scores, -top_n)[-top_n:]
                else:
                    cand_idx = range(n_patches)
                for k in cand_idx:
                    y0 = s_ys[int(k) // n_xs] * 2 + r_par
                    x0 = s_xs[int(k) % n_xs] * 2 + c_par
                    if y0 + bh <= rh and x0 + bw <= rw:
                        sc = _ncc(norm_roi[y0:y0 + bh, x0:x0 + bw], tpl)
                        if sc > best_corr:
                            best_m = m_val
                            best_corr = sc
                            best_dy = y0 - r0
                            best_dx = x0 - c0
            if best_m is not None:
                c_dy, c_dx = best_dy, best_dx
                for ddy in (-1, 0, 1):
                    for ddx in (-1, 0, 1):
                        if ddy == 0 and ddx == 0:
                            continue
                        dy = c_dy + ddy
                        dx = c_dx + ddx
                        if dy == 0 and dx == 0:
                            continue
                        y0 = r0 + dy
                        x0 = c0 + dx
                        if y0 < 0 or y0 + bh > rh or x0 < 0 or x0 + bw > rw:
                            continue
                        patch = norm_roi[y0:y0 + bh, x0:x0 + bw]
                        for m_val, tpl in digit_tpls:
                            sc = _ncc(patch, tpl)
                            if sc > best_corr:
                                best_m = m_val
                                best_corr = sc
                                best_dy = dy
                                best_dx = dx
                return best_m, best_corr, best_dy, best_dx

    # 极小 ROI 或降采样索引为空时的标量兜底
    for m_val, tpl in digit_tpls:
        for y0 in ys:
            dy = y0 - r0
            for x0 in xs:
                dx = x0 - c0
                if dy == 0 and dx == 0:
                    continue
                sc = _ncc(norm_roi[y0:y0 + bh, x0:x0 + bw], tpl)
                if sc > best_corr:
                    best_m = m_val
                    best_corr = sc
                    best_dy = dy
                    best_dx = dx
    return best_m, best_corr, best_dy, best_dx


def _tpl_for_shape(arr: np.ndarray, h: int, w: int):
    """把模板缩到 (h, w)；同一个 (模板对象, 尺寸) 只算一次。

    不缓存的话 120Hz 下每拍要给 1X / 2X 各缩一次面积平均（实测 ~0.06ms/次），
    而它们只在换分辨率 / 换 ROI 尺寸时才变。
    """
    key = (id(arr), h, w)
    hit = _TPL_SHAPE_CACHE.get(key)
    if hit is not None and hit[0] is arr:
        return hit[1]
    tpl = arr if arr.shape == (h, w) else _resize_area(arr, h, w)
    if tpl is None:
        return None
    _TPL_SHAPE_CACHE[key] = (arr, tpl)
    return tpl


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    """归一化互相关，范围 -1..1。对整体亮度缩放不敏感。"""
    av = a.ravel().astype(np.float32) - float(a.mean())
    bv = b.ravel().astype(np.float32) - float(b.mean())
    na = float(np.sqrt((av * av).sum()))
    nb = float(np.sqrt((bv * bv).sum()))
    if na <= 0 or nb <= 0:
        return 0.0
    return float((av * bv).sum() / (na * nb))


class RoiMemo:
    """同一块 ROI 的像素没变，就沿用上一拍结论。

    MaaAssistantArknights 的 hit_costs_cache 是同一个思路（它用相关系数 > 0.98 判
    「费用数字没变」，省掉一次 OCR）。我们直接逐像素相等：同一次抓屏里的同一帧本来
    就是逐字节相同的，比 NCC 更省也更严。

    为什么值得做：实时链路 120Hz 采样，而游戏只有 30/60fps —— 静止画面里一半以上的
    拍子是同一张图。重新分类不但白花时间，还会让「分数刚好压在阈值上」的那一帧有机会
    翻结论（面板上看着就是闪一下）。像素没变 → 结论必然相同，直接复用。

    只给**离散分类**用（暂停键 / 倍速键）。费用条不能缓存：fill 是连续量，每一拍都得
    重新量（见 live.LiveMonitor 的采样循环）。
    """

    __slots__ = ('_img', '_val')

    def __init__(self):
        self._img = None
        self._val = None

    def read(self, img: np.ndarray, fn, *args):
        prev = self._img
        if (prev is not None and prev.shape == img.shape
                and np.array_equal(prev, img)):
            return self._val
        val = fn(img, *args)
        self._img = np.array(img, copy=True)
        self._val = val
        return val

    def clear(self) -> None:
        """换 ROI / 重新校准之后调用：缓存的是按旧 ROI 读出来的结论。"""
        self._img = None
        self._val = None
