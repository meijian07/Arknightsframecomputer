"""高精度非负挂钟逻辑帧积分器。

按当前逻辑速率（1X=30, 2X=60, 子弹时间/拖拽=6, 暂停=0）与时间步长 dt 积分逻辑帧，
严格保持小数余量 frac >= 0.0，避免浮点 eps 导致借位成负值或帧号倒退。
"""

from __future__ import annotations

import math

CLOCK_ROUND_EPS = 1e-6
MAX_BRAKE_F = 6.0


class ClockIntegrator:
    """单调非负的逻辑帧挂钟积分器。"""

    def __init__(self) -> None:
        self.total_f: float = 0.0
        self.total_int: int = 0
        self.frac: float = 0.0
        # 负向漂移吸收桶：当费用条校准判断挂钟略微偏快时，不让已显示的整数帧倒退，
        # 而是把需要减速的余量暂存到这里，在后续几拍的自然推进中平滑消化。
        self._brake_f: float = 0.0

    def reset(self) -> None:
        self.total_f = 0.0
        self.total_int = 0
        self.frac = 0.0
        self._brake_f = 0.0

    def clear_brake(self) -> None:
        """清除过期/冲突的负向刹车余量（例如短步进被费用条确认偏慢并正向补齐时）。"""
        self._brake_f = 0.0

    def adopt(self, elapsed_int: int, elapsed_f: float = None) -> None:
        self.total_int = max(0, int(elapsed_int))
        if elapsed_f is not None and elapsed_f >= self.total_int:
            self.total_f = float(elapsed_f)
            self.frac = max(0.0, self.total_f - self.total_int)
        else:
            self.total_f = float(self.total_int)
            self.frac = 0.0
        self._brake_f = 0.0

    def step(self, rate_fps: float, dt: float) -> tuple[int, float]:
        """推进 dt 秒，返回 (本拍新增整数帧, 本拍浮点增量)。"""
        if dt <= 0.0 or rate_fps <= 0.0:
            return 0, 0.0
        raw_df = rate_fps * dt
        # 如果校准器此前挂了减速刹车，按不超过本拍增量 50% 的速度平滑消化，保持画面顺滑
        if self._brake_f > 0.0:
            absorb = min(self._brake_f, raw_df * 0.5)
            self._brake_f -= absorb
            raw_df -= absorb

        acc = self.frac + raw_df
        whole = int(math.floor(acc + CLOCK_ROUND_EPS))
        if whole < 0:
            whole = 0
        rem = acc - whole
        # 严格保证 frac >= 0.0，绝不留微负值给后续计算
        self.frac = 0.0 if rem < 0.0 else rem
        self.total_int += whole
        self.total_f = self.total_int + self.frac
        return whole, raw_df

    def apply_correction(self, corr_f: float) -> int:
        """应用来自费用条校准器的平滑残差修正，返回额外增补的整数帧（>= 0）。

        corr_f > 0：挂钟偏慢，立刻正向补齐；
        corr_f < 0：挂钟偏快，先扣减当前小数余量，超出部分记入 _brake_f 后续平滑消化，
                    绝不让 total_int 倒退。
        """
        if abs(corr_f) < 1e-6:
            return 0
        if corr_f > 0.0:
            acc = self.frac + corr_f
            whole = int(math.floor(acc + CLOCK_ROUND_EPS))
            self.frac = max(0.0, acc - whole)
            self.total_int += whole
            self.total_f = self.total_int + self.frac
            return whole
        # corr_f < 0：全部记入 _brake_f 在后续自然推进中平滑消化，
        # 不直接倒扣 self.frac，保证 total_int 与 total_f 均严格单调非降、显示时间绝不倒退。
        need = -corr_f
        self._brake_f = min(MAX_BRAKE_F, self._brake_f + need)
        return 0
