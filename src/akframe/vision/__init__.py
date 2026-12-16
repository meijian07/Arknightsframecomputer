"""HUD 特征与图像处理子包统一导出层。

将 features.py 按视觉职责对外分层（bar 抗遮挡 + hud 按钮/负费），
同时保持原 akframe.features 导入路径 100% 兼容。
"""

from .bar import BandCleanResult, clean_bar_band, edge_is_occluded
from ..features import (
    BarReading,
    PauseReading,
    RoiMemo,
    SignReading,
    SpeedReading,
    fill_run,
    read_bar,
    read_pause,
    read_sign,
    read_speed,
)

__all__ = [
    'BandCleanResult',
    'BarReading',
    'PauseReading',
    'RoiMemo',
    'SignReading',
    'SpeedReading',
    'clean_bar_band',
    'edge_is_occluded',
    'fill_run',
    'read_bar',
    'read_pause',
    'read_sign',
    'read_speed',
]
