"""从实机短录屏提取极小黄金 ROI 切片（.npz），供离线反复评测新旧计数引擎。

用法示例：
    python tools/extract_golden.py input.mp4 -o out/golden/02_1x_30.npz ^
        --client 2560x1483 --roi-offset 0,45 --fpc 30 --gt-elapsed 253 --label 1x_30

说明：
- 仅裁剪 bar（保留 3 通道 BGR 彩色以与实机 LiveMonitor 100% 一致并测试抗彩色光标遮挡）、
  pause、speed、sign 四个小 ROI；
- 滤镜严格按 format=<pix_fmt>,crop=... 顺序执行，避免 yuv420p 上奇数高度（如 h=17）被取偶花屏；
- 兼容 ffmpeg 9（每路 -map 输出各自带 -fps_mode passthrough）与旧版 ffmpeg（自动回退 -vsync 0）；
- 记录每帧真实 pts_time（float64 timestamps 数组）及完整 Layout 元数据。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from akframe.capture import (SNAP_FRAMES, SNAP_LPAD, SNAP_MAX, SNAP_MIN_HITS,  # noqa: E402
                             SNAP_MIN_RUN, SNAP_SEEKS, find_ffmpeg, probe_video)
from akframe.features import fill_run  # noqa: E402
from akframe.geometry import (BAR_BAND_BOTTOM, BAR_BAND_TOP, Layout, Rect,  # noqa: E402
                              UI_SCALER_DEFAULT, layout_for, reframe_layout)

_PTS_SHOWINFO_RE = re.compile(r'pts_time:([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)')
_PASSTHROUGH_CACHE: dict[str, list[str]] = {}


def resolve_ffmpeg(explicit: str | None = None) -> str:
    """解析 ffmpeg 路径：显式参数 > AKFRAME_FFMPEG > PATH（优先现代 ffmpeg 9） > find_ffmpeg 兜底。"""
    if explicit:
        return find_ffmpeg(explicit)
    env = os.environ.get('AKFRAME_FFMPEG')
    if env and os.path.isfile(env):
        return env
    in_path = shutil.which('ffmpeg')
    if in_path and os.path.isfile(in_path):
        return in_path
    return find_ffmpeg(None)


def find_ffprobe(ffmpeg: str) -> str | None:
    """查找与 ffmpeg 配套或在 PATH 中的 ffprobe 可执行文件。"""
    ff_dir = os.path.dirname(os.path.abspath(ffmpeg))
    for name in ('ffprobe.exe', 'ffprobe'):
        cand = os.path.join(ff_dir, name)
        if os.path.isfile(cand):
            return cand
    found = shutil.which('ffprobe')
    if found and os.path.isfile(found):
        return found
    return None


def passthrough_args(ffmpeg: str) -> list[str]:
    """返回该 ffmpeg 版本支持的直通帧时间戳参数（ffmpeg 5.1+/9 用 -fps_mode passthrough）。"""
    key = os.path.abspath(ffmpeg)
    cached = _PASSTHROUGH_CACHE.get(key)
    if cached is not None:
        return list(cached)
    try:
        proc = subprocess.run([ffmpeg, '-h', 'long'],
                              capture_output=True, text=True,
                              encoding='utf-8', errors='replace')
        help_text = (proc.stdout or '') + (proc.stderr or '')
        if '-fps_mode' in help_text:
            res = ['-fps_mode', 'passthrough']
        else:
            res = ['-vsync', '0']
    except OSError:
        res = ['-fps_mode', 'passthrough']
    _PASSTHROUGH_CACHE[key] = res
    return list(res)


def _registry_ui_scaler() -> float:
    """从注册表读取游戏内 UI 缩放；非 Windows 或读不到时回退默认值 1.0。"""
    try:
        from akframe.win32 import arknights_ui_scaler
        return float(arknights_ui_scaler())
    except Exception:  # noqa: BLE001
        return UI_SCALER_DEFAULT


def _parse_wh(spec: str) -> tuple[int, int]:
    parts = re.split(r'[xX×,\s]+', spec.strip())
    if len(parts) != 2:
        raise ValueError(f'分辨率格式非法（期望 WxH）：{spec!r}')
    w, h = int(parts[0]), int(parts[1])
    if w <= 0 or h <= 0:
        raise ValueError(f'分辨率必须为正整数：{spec!r}')
    return w, h


def _parse_xy(spec: str) -> tuple[int, int]:
    parts = re.split(r'[,\s]+', spec.strip())
    if len(parts) != 2:
        raise ValueError(f'偏移格式非法（期望 X,Y）：{spec!r}')
    return int(parts[0]), int(parts[1])


def _extract_gray_strip(ffmpeg: str, video: str, rect: Rect, frames: int,
                        seek: float = 0.0) -> np.ndarray:
    """抽 rect 一小块前 frames 帧灰度图（兼容 ffmpeg 9）。"""
    vf = f'format=gray,{rect.crop_filter()}'
    cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error']
    if seek > 0.0:
        cmd += ['-ss', f'{seek:.3f}']
    cmd += ['-i', str(video), '-vf', vf, '-frames:v', str(int(frames))]
    cmd += passthrough_args(ffmpeg)
    cmd += ['-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    proc = subprocess.run(cmd, capture_output=True, check=True)
    raw = np.frombuffer(proc.stdout, dtype=np.uint8)
    per = rect.pixels
    n = raw.size // per
    if n <= 0:
        return np.zeros((0, rect.h, rect.w), dtype=np.uint8)
    return raw[:n * per].reshape(n, rect.h, rect.w)


def snap_bar_left_compat(ffmpeg: str, video: str, layout: Layout,
                         duration: float = 0.0, start: float = 0.0,
                         frames: int = SNAP_FRAMES) -> tuple[Layout, str]:
    """与 capture.snap_bar_left 同口径的左端吸附（兼容 ffmpeg 9 与片段起始偏移）。"""
    x0 = max(0, int(layout.bar.x) - SNAP_LPAD)
    x1 = min(int(layout.width), int(layout.bar.x2) + 1)
    if x1 - x0 < 8 or layout.bar.h <= BAR_BAND_BOTTOM:
        return layout, '条框太窄/太矮，跳过左端吸附'
    rect = Rect(x0, layout.bar.y, x1 - x0, layout.bar.h)
    left_col = int(layout.bar.x) - x0
    band0 = BAR_BAND_TOP
    band1 = min(BAR_BAND_BOTTOM, rect.h)
    offs: list[float] = []
    span = max(0.0, float(duration))
    for frac in SNAP_SEEKS:
        seek = max(0.0, float(start)) + frac * span
        try:
            strip = _extract_gray_strip(ffmpeg, video, rect, frames, seek=seek)
        except Exception as exc:  # noqa: BLE001
            return layout, f'左端吸附失败（{exc}），保留预测框'
        offs = []
        for img in strip:
            row = np.median(img[band0:band1, :], axis=0).astype(np.int16)
            run = fill_run(row)
            if run is None or run[1] - run[0] + 1 < SNAP_MIN_RUN:
                continue
            offs.append(float(run[0] - left_col))
        if len(offs) >= SNAP_MIN_HITS:
            break
    if len(offs) < SNAP_MIN_HITS:
        return layout, '抽样帧未检测到白块，保留预测框'
    med = int(round(float(np.median(offs))))
    if med == 0:
        return layout, '费用条左端已精确对齐白块起点（0px 偏移）'
    if abs(med) > SNAP_MAX:
        return layout, f'白块起点偏移 {med:+d}px（超过 ±{SNAP_MAX}px），保留预测框'
    x = int(layout.bar.x) + med
    true_w = float(layout.bar_width_f)
    w = min(int(round(true_w)), int(layout.width) - x)
    if x < 0 or w < 8 or true_w < 8.0:
        return layout, f'吸附后越界（{med:+d}px），保留预测框'
    out = dataclasses.replace(layout, bar=Rect(x, int(layout.bar.y), w, int(layout.bar.h)),
                              bar_width_frac=true_w)
    try:
        out.validate()
    except ValueError:
        return layout, '吸附后 ROI 校验失败，保留预测框'
    return out, f'费用条左端吸附 {med:+d}px（x {layout.bar.x} -> {x}，宽 {w}）'


def probe_pts_ffprobe(ffprobe: str | None, video: str) -> np.ndarray | None:
    """用 ffprobe 提取整段视频主视频流每帧真实 pts_time（按呈现序排序）。"""
    if not ffprobe:
        return None
    cmd = [
        ffprobe, '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'packet=pts_time',
        '-of', 'csv=p=0', str(video),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    vals: list[float] = []
    for line in proc.stdout.splitlines():
        s = line.strip().rstrip(',')
        if not s or s.upper() == 'N/A':
            continue
        try:
            vals.append(float(s))
        except ValueError:
            continue
    if not vals:
        return None
    arr = np.asarray(vals, dtype=np.float64)
    # 若存在 B 帧导致 packet 顺序非单调，按呈现时间戳排序对齐解码输出帧序
    if arr.size >= 2 and np.any(np.diff(arr) < -1e-9):
        arr = np.sort(arr)
    return arr


def _extract_all_rois_single_pass(
    ffmpeg: str,
    video: str,
    layout: Layout,
    *,
    bar_pix_fmt: str = 'bgr24',
    start: float = 0.0,
    duration: float | None = None,
) -> tuple[dict[str, np.ndarray], np.ndarray | None]:
    """单次 ffmpeg -filter_complex 同时抽取 4 路 ROI 与每帧 showinfo pts_time。

    所有输出段均各自携带 -fps_mode passthrough（旧版 ffmpeg 为 -vsync 0），
    且滤镜严格按 format=<pix_fmt>,crop=... 执行，防止奇数高度在 yuv420p 上被取偶。
    """
    pt_args = passthrough_args(ffmpeg)
    specs = (
        ('bar', layout.bar, bar_pix_fmt, 3 if bar_pix_fmt in ('bgr24', 'rgb24') else 1),
        ('pause', layout.pause, 'gray', 1),
        ('speed', layout.speed, 'gray', 1),
        ('sign', layout.sign, 'gray', 1),
    )

    # 先转换像素格式再裁剪：bar 路转 bgr24；pause/speed/sign 共用一次 format=gray 再 split 裁剪提速
    graph = (
        '[0:v]split=2[vc][vg];'
        f'[vc]format={bar_pix_fmt},{layout.bar.crop_filter()}[b];'
        '[vg]format=gray,split=3[g1][g2][g3];'
        f'[g1]{layout.pause.crop_filter()}[p];'
        f'[g2]{layout.speed.crop_filter()}[s];'
        f'[g3]{layout.sign.crop_filter()},showinfo[g]'
    )
    labels = {'bar': 'b', 'pause': 'p', 'speed': 's', 'sign': 'g'}

    with tempfile.TemporaryDirectory(prefix='ak_golden_') as td:
        cmd = [ffmpeg, '-hide_banner', '-loglevel', 'info']
        if start and start > 0.0:
            cmd += ['-ss', f'{start:.6f}']
        cmd += ['-i', str(video)]
        if duration is not None and duration > 0.0:
            cmd += ['-t', f'{duration:.6f}']
        cmd += ['-filter_complex', graph]

        paths: dict[str, str] = {}
        for name, _rect, pix_fmt, _ch in specs:
            out_raw = os.path.join(td, f'{name}.raw')
            paths[name] = out_raw
            cmd += [
                '-map', f'[{labels[name]}]',
                *pt_args,
                '-f', 'rawvideo',
                '-pix_fmt', pix_fmt,
                '-y', out_raw,
            ]

        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding='utf-8', errors='replace')
        if proc.returncode != 0:
            tail = '\n'.join((proc.stderr or '').splitlines()[-12:])
            raise RuntimeError(f'ffmpeg 抽流失败 (rc={proc.returncode}):\n{tail}')

        arrays: dict[str, np.ndarray] = {}
        counts: dict[str, int] = {}
        for name, rect, _pix_fmt, ch in specs:
            raw = np.fromfile(paths[name], dtype=np.uint8)
            frame_bytes = rect.h * rect.w * ch
            if raw.size % frame_bytes != 0:
                raise RuntimeError(
                    f'{name}.raw 大小 {raw.size} 不是单帧字节 {frame_bytes} 的整数倍')
            n = raw.size // frame_bytes
            if n <= 0:
                raise RuntimeError(f'提取 ROI 失败，帧数为 0: {name}={rect}')
            counts[name] = n
            if ch == 1:
                arrays[name] = raw.reshape(n, rect.h, rect.w)
            else:
                arrays[name] = raw.reshape(n, rect.h, rect.w, ch)

        if len(set(counts.values())) > 1:
            raise RuntimeError(f'各路 ROI 帧数不一致：{counts}')

        pts_matches = _PTS_SHOWINFO_RE.findall(proc.stderr or '')
        pts_arr = (np.asarray([float(v) for v in pts_matches], dtype=np.float64)
                   if pts_matches else None)
        return arrays, pts_arr


def build_layout(
    video_size: tuple[int, int],
    *,
    client_size: tuple[int, int] | None = None,
    roi_offset: tuple[int, int] | None = None,
    ui_scaler: float = UI_SCALER_DEFAULT,
) -> Layout:
    """根据视频尺寸、客户区尺寸、客户区偏移与 UI 缩放构造精确 Layout。"""
    vw, vh = int(video_size[0]), int(video_size[1])
    cw, ch = client_size if client_size is not None else (vw, vh)
    lay = layout_for(cw, ch, ui_scaler=ui_scaler)
    if roi_offset is not None or (cw, ch) != (vw, vh):
        ox, oy = roi_offset if roi_offset is not None else (0, 0)
        lay = reframe_layout(lay, int(ox), int(oy), vw, vh)
    lay.validate()
    return lay


def extract_golden(
    video: str | Path,
    output: str | Path,
    *,
    ffmpeg: str | None = None,
    client_size: tuple[int, int] | None = None,
    roi_offset: tuple[int, int] | None = None,
    ui_scaler: float | None = None,
    fpc: float = 30.0,
    gt_elapsed: int | None = None,
    tol: int = 2,
    label: str = '',
    start: float = 0.0,
    duration: float | None = None,
    no_snap: bool = False,
) -> dict:
    """从视频抽取黄金 ROI 切片并写入 .npz，返回 meta 字典。"""
    video_path = str(video)
    exe = resolve_ffmpeg(ffmpeg)
    info = probe_video(exe, video_path)
    if info.size is None:
        raise RuntimeError(f'probe_video 未能解析视频分辨率：{video_path}')
    vw, vh = int(info.size[0]), int(info.size[1])
    fps = float(info.fps) if (info.fps and info.fps > 0) else 60.0
    vid_dur = float(info.duration) if (info.duration and info.duration > 0) else 0.0

    scaler = float(ui_scaler) if ui_scaler is not None else _registry_ui_scaler()
    cw, ch = client_size if client_size is not None else (vw, vh)
    ox, oy = roi_offset if roi_offset is not None else (0, 0)

    lay = build_layout((vw, vh), client_size=(cw, ch),
                       roi_offset=(ox, oy) if (roi_offset is not None or (cw, ch) != (vw, vh)) else None,
                       ui_scaler=scaler)

    snap_note = '已禁用吸附 (--no-snap)'
    if not no_snap:
        eff_dur = float(duration) if (duration and duration > 0) else max(0.0, vid_dur - float(start or 0.0))
        lay, snap_note = snap_bar_left_compat(exe, video_path, lay, duration=eff_dur, start=float(start or 0.0))

    dur_arg = float(duration) if (duration is not None and duration > 0) else None
    start_arg = float(start) if (start is not None and start > 0) else 0.0

    arrays, showinfo_pts = _extract_all_rois_single_pass(
        exe, video_path, lay, bar_pix_fmt='bgr24',
        start=start_arg, duration=dur_arg,
    )
    bar = arrays['bar']
    pause = arrays['pause']
    speed = arrays['speed']
    sign = arrays['sign']
    n = min(len(bar), len(pause), len(speed), len(sign))
    bar, pause, speed, sign = bar[:n], pause[:n], speed[:n], sign[:n]

    # 优先使用精确逐帧 pts_time：全片时校验 ffprobe 与 showinfo，截取片段时以 showinfo 为准
    pts_source = 'cfr-fallback'
    timestamps: np.ndarray | None = None
    if start_arg <= 0.0 and dur_arg is None:
        fp_pts = probe_pts_ffprobe(find_ffprobe(exe), video_path)
        if fp_pts is not None and len(fp_pts) == n:
            timestamps = fp_pts
            pts_source = 'ffprobe'
    if timestamps is None and showinfo_pts is not None and len(showinfo_pts) == n:
        timestamps = showinfo_pts
        pts_source = 'showinfo'
    if timestamps is None:
        timestamps = np.arange(n, dtype=np.float64) / fps
        pts_source = 'cfr-fallback'
    timestamps = np.asarray(timestamps[:n], dtype=np.float64)

    layout_meta = lay.to_dict()
    layout_meta['bar_width_f'] = float(lay.bar_width_f)
    layout_meta['visible_w'] = int(lay.bar.w)
    layout_meta['model_bar_w'] = int(lay.model_bar_w)

    meta = {
        'source': Path(video_path).name,
        'width': vw,
        'height': vh,
        'client': [int(cw), int(ch)],
        'roi_offset': [int(ox), int(oy)],
        'ui_scaler': float(scaler),
        'fps': float(fps),
        'fpc': float(fpc),
        'frames_per_cost': float(fpc),
        'gt_elapsed': int(gt_elapsed) if gt_elapsed is not None else None,
        'tol': int(tol),
        'label': str(label or ''),
        'note': str(label or ''),
        'n_frames': int(n),
        'duration': float(timestamps[-1] - timestamps[0]) if n >= 2 else vid_dur,
        'start': float(start_arg),
        'bar_pix_fmt': 'bgr24',
        'pts_source': pts_source,
        'snap_note': snap_note,
        'layout': layout_meta,
    }

    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        bar=bar,
        pause=pause,
        speed=speed,
        sign=sign,
        timestamps=timestamps,
        meta=json.dumps(meta, ensure_ascii=False),
    )
    return meta


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description='从实机短录屏裁剪黄金 ROI 测试切片 (.npz)')
    ap.add_argument('video', help='输入录屏视频路径')
    ap.add_argument('-o', '--output', required=True, help='输出 .npz 路径')
    ap.add_argument('--client', default=None, help='游戏客户区尺寸，如 2560x1483（默认同视频尺寸）')
    ap.add_argument('--roi-offset', default=None, help='客户区原点在视频中的偏移 X,Y，如 0,45')
    ap.add_argument('--ui-scaler', type=float, default=None,
                    help='游戏内 UI 缩放（默认自动从注册表读取，读不到按 1.0）')
    ap.add_argument('--fpc', type=float, default=30.0, help='真值基础逻辑帧/费（如 30/60/120，默认 30）')
    ap.add_argument('--gt-elapsed', type=int, default=None, help='真值总逻辑帧数（可选）')
    ap.add_argument('--tol', type=int, default=2, help='允许误差（帧，默认 2）')
    ap.add_argument('--label', '--note', dest='label', default='', help='场景标签/备注')
    ap.add_argument('--start', '--ss', dest='start', type=float, default=0.0, help='截取起始秒数（默认 0）')
    ap.add_argument('--duration', '--t', dest='duration', type=float, default=0.0,
                    help='截取时长秒数（默认 0 表示全片）')
    ap.add_argument('--ffmpeg', default=None, help='显式指定 ffmpeg 可执行文件路径')
    ap.add_argument('--no-snap', action='store_true', help='禁用费用条左端自动吸附')
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    client_size = _parse_wh(args.client) if args.client else None
    roi_offset = _parse_xy(args.roi_offset) if args.roi_offset else None
    dur = args.duration if args.duration and args.duration > 0 else None

    meta = extract_golden(
        args.video,
        args.output,
        ffmpeg=args.ffmpeg,
        client_size=client_size,
        roi_offset=roi_offset,
        ui_scaler=args.ui_scaler,
        fpc=args.fpc,
        gt_elapsed=args.gt_elapsed,
        tol=args.tol,
        label=args.label,
        start=args.start,
        duration=dur,
        no_snap=args.no_snap,
    )
    out_path = Path(args.output)
    kb = out_path.stat().st_size / 1024.0
    lay = meta['layout']
    bar = lay['bar']
    gt_str = f", gt={meta['gt_elapsed']}" if meta['gt_elapsed'] is not None else ''
    print(
        f"已生成黄金切片: {out_path} ({meta['n_frames']} 帧, "
        f"{meta['width']}x{meta['height']} @{meta['fps']:.2f}fps, "
        f"bar=Rect({bar['x']},{bar['y']},{bar['w']},{bar['h']}), "
        f"fpc={meta['fpc']:g}{gt_str}, pts={meta['pts_source']}, {kb:.1f} KB)"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
