"""黄金 ROI 切片离线评测工具：同场对比 v2.0 挂钟主驱动引擎与 v1.x 像素引擎。

用法示例：
    python tools/eval_golden.py out/golden/02_1x_30.npz
    python tools/eval_golden.py out/golden/*.npz --check
    python tools/eval_golden.py out/golden/*.npz --fpc auto --json
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from akframe.cli import DEFAULT_TEMPLATES, load_templates  # noqa: E402
from akframe.cost_rate import RateEstimator  # noqa: E402
from akframe.engine import ClockFirstCounter  # noqa: E402
from akframe.features import read_bar, read_pause, read_sign, read_speed  # noqa: E402
from akframe.geometry import Layout, layout_for  # noqa: E402
from akframe.settings import DEFAULT_FRAMES_PER_COST  # noqa: E402
from akframe.state import Counter  # noqa: E402


def _restore_layout(meta: dict) -> Layout:
    """优先从 meta['layout'] 完整还原 Layout；兼容无 layout 字段的旧合成 .npz。"""
    raw_lay = meta.get('layout')
    if isinstance(raw_lay, dict):
        return Layout.from_dict(raw_lay)
    w, h = int(meta['width']), int(meta['height'])
    ui_scaler = float(meta.get('ui_scaler', 1.0))
    return layout_for(w, h, ui_scaler=ui_scaler)


def _parse_fpc_spec(fpc_override: str | float | None, meta: dict) -> tuple[str, float]:
    """解析回费速率配置，返回 (mode='fixed'|'auto', 初始 frames_per_cost)。"""
    if fpc_override is not None:
        if isinstance(fpc_override, str) and fpc_override.strip().lower() == 'auto':
            return 'auto', float(DEFAULT_FRAMES_PER_COST)
        val = float(fpc_override)
        if not (val > 0.0):
            raise ValueError(f'--fpc 必须为正数或 auto：{fpc_override!r}')
        return 'fixed', val
    raw_meta = meta.get('fpc', meta.get('frames_per_cost', DEFAULT_FRAMES_PER_COST))
    if isinstance(raw_meta, str) and raw_meta.strip().lower() == 'auto':
        return 'auto', float(DEFAULT_FRAMES_PER_COST)
    val = float(raw_meta)
    return 'fixed', (val if val > 0.0 else float(DEFAULT_FRAMES_PER_COST))


def evaluate_npz(
    npz_path: str | Path,
    templates=None,
    *,
    fpc: str | float | None = None,
    tol: int | None = None,
) -> dict:
    """加载 .npz 黄金切片并分别运行 ClockFirstCounter 与旧 Counter，返回完整汇总指标。"""
    npz_p = Path(npz_path)
    with np.load(npz_p, allow_pickle=False) as data:
        meta = json.loads(str(data['meta'].item()))
        bar_arr = np.array(data['bar'], copy=False)
        pause_arr = np.array(data['pause'], copy=False)
        speed_arr = np.array(data['speed'], copy=False)
        sign_arr = np.array(data['sign'], copy=False)
        has_ts = 'timestamps' in data.files
        ts_arr = np.asarray(data['timestamps'], dtype=np.float64) if has_ts else None

    fps = float(meta.get('fps', 60.0))
    lay = _restore_layout(meta)
    fpc_mode, fpc_init = _parse_fpc_spec(fpc, meta)

    gt_raw = meta.get('gt_elapsed')
    gt_elapsed = int(gt_raw) if gt_raw is not None else None
    eff_tol = int(tol) if tol is not None else int(meta.get('tol', 2))

    if templates is None:
        templates = load_templates(DEFAULT_TEMPLATES)

    c_new = ClockFirstCounter(
        lay.model_bar_w, fps=fps, frames_per_cost=fpc_init,
        bar_width_frac=lay.bar_width_f, visible_w=lay.bar.w,
    )
    if fpc_mode == 'auto':
        c_new.set_calibration_enabled(False)
    c_old = Counter(
        lay.model_bar_w, fps=fps, frames_per_cost=fpc_init,
        bar_width_frac=lay.bar_width_f, visible_w=lay.bar.w,
    )

    rate_est = (
        RateEstimator(lay.model_bar_w, lay.bar_width_f, lay.bar.w)
        if fpc_mode == 'auto' else None
    )
    auto_locked_fpc: float | None = None
    auto_lock_frame: int | None = None
    last_rate_est = None

    n = min(len(bar_arr), len(pause_arr), len(speed_arr), len(sign_arr))
    use_real_ts = ts_arr is not None and len(ts_arr) >= n

    occ_frames = 0
    sign_raw_hits = 0
    neg_hyst_new = 0
    neg_hyst_old = 0
    bar_still_freeze_frames = 0
    bar_still_freeze_events = 0
    in_freeze = False

    speed_dist = {
        '1x': 0, '2x': 0, 'bullet': 0, 'paused': 0, 'idle': 0,
        'raw_1x': 0, 'raw_2x': 0, 'raw_bullet': 0,
    }

    max_jump_new = 0
    max_jump_old = 0
    int_reg_new = 0
    flt_reg_new = 0
    int_reg_old = 0
    flt_reg_old = 0
    prev_en_i = 0
    prev_en_f = 0.0
    prev_eo_i = 0
    prev_eo_f = 0.0

    modes_new: dict[str, int] = {}
    modes_old: dict[str, int] = {}
    warns_new: dict[str, int] = {}
    warns_old: dict[str, int] = {}

    for i in range(n):
        t = float(ts_arr[i]) if use_real_ts else (i / fps)
        b = read_bar(bar_arr[i], lay)
        p = read_pause(pause_arr[i], lay)
        sp = read_speed(speed_arr[i], lay, templates)
        sg = read_sign(sign_arr[i], lay)

        if b.occluded or b.state == 'OCCLUDED':
            occ_frames += 1
        if sg.negative:
            sign_raw_hits += 1

        if sp.bullet:
            speed_dist['raw_bullet'] += 1
        elif sp.has_digit and not math.isnan(sp.m):
            if sp.m >= 1.5:
                speed_dist['raw_2x'] += 1
            else:
                speed_dist['raw_1x'] += 1

        rn = c_new.step(i, t, b, p, sp, sg)
        ro = c_old.step(i, t, b, p, sp, sg)

        if rate_est is not None and auto_locked_fpc is None:
            est = rate_est.feed(b.fill, b.state, neg=rn.negative, occluded=b.occluded)
            last_rate_est = est
            if est.conf == 'high' and est.frames_per_cost:
                auto_locked_fpc = float(est.frames_per_cost)
                auto_lock_frame = i
                c_new.set_frames_per_cost(auto_locked_fpc)
                c_new.set_calibration_enabled(True)
                if abs(auto_locked_fpc - c_old.frames_per_cost) > 1e-9:
                    c_old.set_frames_per_cost(auto_locked_fpc)

        if rn.negative:
            neg_hyst_new += 1
        if ro.negative:
            neg_hyst_old += 1

        if rn.mode == 'idle':
            speed_dist['idle'] += 1
        elif rn.mode in ('pause', 'manual-pause'):
            speed_dist['paused'] += 1
        elif rn.bullet:
            speed_dist['bullet'] += 1
        elif rn.m >= 1.5:
            speed_dist['2x'] += 1
        else:
            speed_dist['1x'] += 1

        is_freeze = rn.warn == 'bar-still-freeze'
        if is_freeze:
            bar_still_freeze_frames += 1
            if not in_freeze:
                bar_still_freeze_events += 1
        in_freeze = is_freeze

        if i > 0:
            if rn.elapsed < prev_en_i:
                int_reg_new += 1
            if rn.elapsed_f < prev_en_f - 1e-9:
                flt_reg_new += 1
            if ro.elapsed < prev_eo_i:
                int_reg_old += 1
            if ro.elapsed_f < prev_eo_f - 1e-9:
                flt_reg_old += 1
        prev_en_i, prev_en_f = rn.elapsed, rn.elapsed_f
        prev_eo_i, prev_eo_f = ro.elapsed, ro.elapsed_f

        max_jump_new = max(max_jump_new, rn.delta)
        max_jump_old = max(max_jump_old, ro.delta)
        modes_new[rn.mode] = modes_new.get(rn.mode, 0) + 1
        modes_old[ro.mode] = modes_old.get(ro.mode, 0) + 1
        if rn.warn:
            warns_new[rn.warn] = warns_new.get(rn.warn, 0) + 1
        if ro.warn:
            warns_old[ro.warn] = warns_old.get(ro.warn, 0) + 1

    cyc_new = c_new.cycle_stats()
    cyc_old = c_old.cycle_stats()
    err_new = (c_new.elapsed - gt_elapsed) if gt_elapsed is not None else None
    err_old = (c_old.elapsed - gt_elapsed) if gt_elapsed is not None else None

    failures: list[str] = []
    if int_reg_new > 0:
        failures.append(f'int_regressions={int_reg_new}')
    if flt_reg_new > 0:
        failures.append(f'float_regressions={flt_reg_new}')
    if err_new is not None and abs(err_new) > eff_tol:
        failures.append(f'elapsed_err={err_new:+d} (tol=±{eff_tol})')

    auto_est_dict = None
    if last_rate_est is not None:
        auto_est_dict = {
            'frames_per_cost': last_rate_est.frames_per_cost,
            'conf': last_rate_est.conf,
            'raw': last_rate_est.raw,
            'level_count': list(last_rate_est.level_count),
            'expected': last_rate_est.expected,
        }

    return {
        'path': str(npz_p),
        'name': npz_p.name,
        'meta': meta,
        'n_frames': n,
        'timestamps_source': 'timestamps' if use_real_ts else 'cfr',
        'fpc_mode': fpc_mode,
        'fpc_init': fpc_init,
        'fpc_used': float(c_new.frames_per_cost),
        'auto_locked_fpc': auto_locked_fpc,
        'auto_lock_frame': auto_lock_frame,
        'auto_estimate': auto_est_dict,
        'gt_elapsed': gt_elapsed,
        'tol': eff_tol,
        'occluded_frames': occ_frames,
        'sign_raw_hits': sign_raw_hits,
        'neg_hyst_frames': neg_hyst_new,
        'speed_dist': speed_dist,
        'bar_still_freeze_frames': bar_still_freeze_frames,
        'bar_still_freeze_events': bar_still_freeze_events,
        'check_passed': len(failures) == 0,
        'check_failures': failures,
        'new': {
            'elapsed': c_new.elapsed,
            'elapsed_f': round(c_new.elapsed_f, 3),
            'error': err_new,
            'max_jump': max_jump_new,
            'int_regressions': int_reg_new,
            'float_regressions': flt_reg_new,
            'cycles': cyc_new,
            'cycle_median': cyc_new[1],
            'cycle_lengths': list(c_new.cycle_lengths),
            'modes': modes_new,
            'warns': warns_new,
            'neg_hyst_frames': neg_hyst_new,
            'bar_still_freeze': bar_still_freeze_frames,
            'bar_still_freeze_events': bar_still_freeze_events,
        },
        'old': {
            'elapsed': c_old.elapsed,
            'elapsed_f': round(c_old.elapsed_f, 3),
            'error': err_old,
            'max_jump': max_jump_old,
            'int_regressions': int_reg_old,
            'float_regressions': flt_reg_old,
            'cycles': cyc_old,
            'cycle_median': cyc_old[1],
            'cycle_lengths': list(c_old.cycle_lengths),
            'modes': modes_old,
            'warns': warns_old,
            'neg_hyst_frames': neg_hyst_old,
        },
    }


def _expand_inputs(specs: list[str]) -> list[Path]:
    out: list[Path] = []
    for s in specs:
        if any(ch in s for ch in '*?['):
            matches = sorted(glob.glob(s))
            if not matches:
                raise FileNotFoundError(f'通配符未匹配到文件: {s}')
            out.extend(Path(m) for m in matches)
        else:
            p = Path(s)
            if p.is_dir():
                out.extend(sorted(p.glob('*.npz')))
            else:
                out.append(p)
    return out


def _fmt_err(err: int | None) -> str:
    return 'N/A' if err is None else f'{err:+d}'


def _print_report(rep: dict) -> None:
    m = rep['meta']
    gt = rep['gt_elapsed']
    gt_str = f"gt={gt} (tol=±{rep['tol']})" if gt is not None else 'gt=N/A'
    fpc_desc = (
        f"auto -> {rep['auto_locked_fpc']:g} (@f{rep['auto_lock_frame']})"
        if rep['fpc_mode'] == 'auto' and rep['auto_locked_fpc'] is not None
        else (f"auto -> unlocked (use {rep['fpc_used']:g})"
              if rep['fpc_mode'] == 'auto'
              else f"{rep['fpc_used']:g}")
    )
    status = 'PASS' if rep['check_passed'] else f"FAIL ({', '.join(rep['check_failures'])})"
    label = m.get('label') or m.get('note') or ''
    lbl_str = f' [{label}]' if label else ''

    print(
        f"切片: {rep['name']}{lbl_str} | {m['width']}x{m['height']} @{m['fps']:.2f}fps "
        f"| 帧数={rep['n_frames']} ({rep['timestamps_source']}) | fpc={fpc_desc} | {gt_str} | {status}"
    )
    sd = rep['speed_dist']
    print(
        f"  分布: 1X={sd['1x']} 2X={sd['2x']} 子弹={sd['bullet']} 暂停={sd['paused']} idle={sd['idle']} "
        f"(raw: 1X={sd['raw_1x']} 2X={sd['raw_2x']} bullet={sd['raw_bullet']})"
    )
    print(
        f"  特征: 负费(raw={rep['sign_raw_hits']}, hyst={rep['neg_hyst_frames']}) "
        f"| OCCLUDED={rep['occluded_frames']} "
        f"| bar-still-freeze={rep['bar_still_freeze_frames']}帧/{rep['bar_still_freeze_events']}次"
    )
    for title, key in [('v2.0 ClockFirst', 'new'), ('v1.x Legacy    ', 'old')]:
        r = rep[key]
        cyc_n, cyc_med, cyc_lo, cyc_hi = r['cycles']
        cyc_str = f"n={cyc_n} med={cyc_med:.1f} [{cyc_lo}..{cyc_hi}] list={r['cycle_lengths']}" if cyc_n else '无完整周期'
        print(
            f"  {title}: elapsed={r['elapsed']} ({r['elapsed_f']:.2f}) err={_fmt_err(r['error'])} "
            f"| max_jump={r['max_jump']} | 倒退(整/浮)={r['int_regressions']}/{r['float_regressions']} "
            f"| 周期({cyc_str})"
        )
        print(f"    modes={r['modes']} warns={r['warns']}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description='评测黄金 ROI 切片（新旧计数引擎对比）')
    ap.add_argument('npz', nargs='+', help='黄金切片 .npz 路径（支持多个文件、目录或通配符）')
    ap.add_argument('--fpc', default=None, help='覆盖回费速率（如 30 / 60 / 120 或 auto）')
    ap.add_argument('--tol', type=int, default=None, help='覆盖允许误差（帧）')
    ap.add_argument('--templates', default=DEFAULT_TEMPLATES, help='倍速模板目录')
    ap.add_argument('--check', action='store_true',
                    help='校验门限：若误差超 tol 或出现整/浮点倒退则返回非 0 退出码')
    ap.add_argument('--json', action='store_true', help='以 JSON 格式输出评测结果')
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    paths = _expand_inputs(args.npz)
    templates = load_templates(args.templates)

    reports = [evaluate_npz(p, templates=templates, fpc=args.fpc, tol=args.tol) for p in paths]
    all_passed = all(r['check_passed'] for r in reports)

    if args.json:
        payload = reports[0] if len(reports) == 1 else {'results': reports, 'all_passed': all_passed}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for idx, rep in enumerate(reports):
            if idx > 0:
                print()
            _print_report(rep)
        if len(reports) > 1:
            passed_cnt = sum(1 for r in reports if r['check_passed'])
            print(f"\n汇总: {passed_cnt}/{len(reports)} 通过 (mode={reports[0]['fpc_mode']})")

    if args.check and not all_passed:
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
