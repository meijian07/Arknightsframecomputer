"""费用条抗遮挡预处理（基于彩色饱和度剔除与局部行还原）。

实机像素测量结论（2560x1483 等分辨率 bar_band=5..12）：
- 真实干净的费用条在 bar_band 顶部 1~2 行压着条槽上缘暗灰过渡，下部 5~6 行是纯白，
  因此干净费用条的纵向极差（col_max - col_min）天生可达 150+，绝不能用纵向极差把
  正常灰白条判成遮挡！
- 真实游戏费用条、暗轨道、满费灰底全都是严格无彩色灰白（R≈G≈B）；而游戏自绘光标、
  部署高亮特效往往带明显色彩饱和度（chroma > CHROMA_TOL）。

因此清洗策略为：
1. 彩色输入（3D BGR/RGB）：逐像素计算 chroma = max(c) - min(c)，标记 chroma > CHROMA_TOL
   为彩色污染像素；
2. 若某列仅部分行被彩色污染，剔除彩色像素后对剩余干净行取中位数还原该列；
3. 若某列超过 55% 行被彩色污染，标为强遮挡列 occluded_mask[c] = True，供上层屏蔽
   假白块并在强遮挡压到白条推进前沿时输出 OCCLUDED；
4. 2D 灰度输入（如离线灰度抽流）保持干净中位数，不误杀上下抗锯齿渐变行。
"""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np

# 单像素 RGB 极差超过此值判为彩色污染（光标/技能特效）
CHROMA_TOL = 24
# 某列内彩色污染像素占比超过此值，认为整列被强遮挡无法还原
COL_COLOR_OCC_FRAC = 0.55
# 整条带内强遮挡列占比超过该值，认为本拍费用条整体不可靠
OCCLUDED_RATIO_THR = 0.12
# 白条前沿左右各多少像素内的强遮挡列会直接判定前沿被遮
EDGE_GUARD_PX = 5


@dataclass(frozen=True)
class BandCleanResult:
    """费用条采样带清洗结果。"""
    row: np.ndarray            # 清洗后的逐列亮度 (W,), int16
    gray_ok: bool              # 整体是否仍属于灰度游戏条（非彩色非关卡画面）
    occluded_mask: np.ndarray  # (W,) bool，无法还原的强遮挡列
    repaired_cols: int         # 通过未遮挡行成功还原的局部遮挡列数
    occluded_cols: int         # 无法还原的强遮挡列数
    confidence: float          # 0.0..1.0，供校准器评估本拍观测可信度


def clean_bar_band(band: np.ndarray) -> BandCleanResult:
    """清洗费用条采样带（支持 2D 灰度或 3D BGR/RGB）。"""
    if band.ndim == 3:
        rgb = band[:, :, :3].astype(np.int16)
        chroma = rgb.max(axis=2) - rgb.min(axis=2)
        color_px = chroma > CHROMA_TOL
        gray2d = rgb.mean(axis=2).astype(np.int16)
        # 整条带超过 45% 像素是强彩色，大概率已离开关卡或被技能立绘整块盖住
        color_frac = float(color_px.mean())
        gray_ok = color_frac < 0.45
    else:
        gray2d = band.astype(np.int16, copy=False)
        color_px = np.zeros(gray2d.shape, dtype=bool)
        gray_ok = True

    h, w = gray2d.shape
    if h == 0 or w == 0:
        return BandCleanResult(
            row=np.zeros(w, dtype=np.int16),
            gray_ok=False,
            occluded_mask=np.ones(w, dtype=bool),
            repaired_cols=0,
            occluded_cols=w,
            confidence=0.0,
        )

    row = np.median(gray2d, axis=0).astype(np.int16)
    occluded_mask = np.zeros(w, dtype=bool)
    repaired_cols = 0

    col_color_cnt = color_px.sum(axis=0)
    if np.any(col_color_cnt > 0):
        max_color_rows = int(np.floor(h * COL_COLOR_OCC_FRAC))
        idxs = np.flatnonzero(col_color_cnt > 0)
        for c in idxs:
            if int(col_color_cnt[c]) > max_color_rows:
                occluded_mask[c] = True
            else:
                vals = gray2d[~color_px[:, c], c]
                if vals.size > 0:
                    row[c] = int(round(float(np.median(vals))))
                    repaired_cols += 1
                else:
                    occluded_mask[c] = True

    occluded_cols = int(occluded_mask.sum())
    occ_ratio = occluded_cols / float(w)
    rep_ratio = repaired_cols / float(w)
    if not gray_ok:
        conf = 0.0
    else:
        conf = max(0.0, 1.0 - 3.0 * occ_ratio - 0.5 * rep_ratio)

    return BandCleanResult(
        row=row,
        gray_ok=gray_ok,
        occluded_mask=occluded_mask,
        repaired_cols=repaired_cols,
        occluded_cols=occluded_cols,
        confidence=conf,
    )


def edge_is_occluded(fill: int, occluded_mask: np.ndarray,
                     guard: int = EDGE_GUARD_PX) -> bool:
    """判断强遮挡列是否压在白条推进前沿附近，或整体遮挡比例过高。"""
    w = int(occluded_mask.size)
    if w <= 0:
        return True
    occ_cols = int(occluded_mask.sum())
    if occ_cols == 0:
        return False
    if occ_cols / float(w) >= OCCLUDED_RATIO_THR:
        return True
    lo = max(0, fill - guard)
    hi = min(w, fill + guard + 1)
    return bool(np.any(occluded_mask[lo:hi]))
