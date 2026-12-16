"""AFC 统一日志基础设施。

PyInstaller 打包为 GUI（console=False）后，裸 print() 输出会完全丢失。
本模块提供开箱即用的滚动文件日志（默认落盘至 out/afc.log）与可选控制台输出，
且对只读目录或无权限环境安全降级，绝不因日志初始化失败影响主程序启动。
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from .paths import app_dir

_ROOT_NAME = 'akframe'
_CONFIGURED = False
_DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
_DEFAULT_BACKUP_COUNT = 3


def default_log_path() -> Path:
    """默认日志路径：<app_dir>/out/afc.log。"""
    return Path(app_dir()) / 'out' / 'afc.log'


def setup_logging(
    level: int = logging.INFO,
    log_file: Optional[os.PathLike | str] = None,
    console: Optional[bool] = None,
) -> logging.Logger:
    """初始化 akframe 根日志器（幂等，重复调用不会叠加 Handler）。"""
    global _CONFIGURED
    logger = logging.getLogger(_ROOT_NAME)
    logger.setLevel(level)

    if _CONFIGURED:
        return logger

    fmt = logging.Formatter(
        '%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    # 文件日志：目录创建或打开失败时静默降级，避免阻塞启动
    target = Path(log_file) if log_file is not None else default_log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            target,
            maxBytes=_DEFAULT_MAX_BYTES,
            backupCount=_DEFAULT_BACKUP_COUNT,
            encoding='utf-8',
        )
        fh.setFormatter(fmt)
        fh.setLevel(level)
        logger.addHandler(fh)
    except OSError:
        pass

    # 控制台日志：有可用 stderr 且非静默时输出 WARNING 以上（或显式开启）
    use_console = (sys.stderr is not None) if console is None else bool(console)
    if use_console and sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh.setLevel(logging.WARNING if console is None else level)
        logger.addHandler(sh)

    logger.propagate = False
    _CONFIGURED = True
    return logger


def get_logger(name: str) -> logging.Logger:
    """获取模块级日志器；首次调用自动完成基础配置。"""
    if not _CONFIGURED:
        setup_logging()
    if name == _ROOT_NAME or name.startswith(_ROOT_NAME + '.'):
        return logging.getLogger(name)
    return logging.getLogger(f'{_ROOT_NAME}.{name}')
