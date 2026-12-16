"""统一核心回归测试套（unittest / pytest 双兼容）。

把 tools/check_*.py 中可在干净克隆上独立运行的非 GUI 回归收拢到一个入口，
避免每次改动都要手工敲十几条命令。
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools'

# 干净克隆上无需私有本地录像、无需 Tkinter 弹窗的核心回归脚本
CORE_CHECK_SCRIPTS = [
    'check_boxpick.py',
    'check_cost_rate.py',
    'check_cycle_anchor.py',
    'check_demo.py',
    'check_features_scale.py',
    'check_full_anchor.py',
    'check_layout_bounds.py',
    'check_recover.py',
    'check_resolutions.py',
    'check_scale.py',
    'check_sign_box.py',
    'check_speed_mix.py',
    'check_start_anchor.py',
    'check_state_synth.py',
    'check_video.py',
]


def _run_tool(script_name: str, timeout: int = 90) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONPATH'] = str(ROOT / 'src') + os.pathsep + env.get('PYTHONPATH', '')
    return subprocess.run(
        [sys.executable, str(TOOLS / script_name)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )


class TestLegacyRegressionSuite(unittest.TestCase):
    """逐项运行仓库自带的核心回归脚本。"""


def _make_test(script_name: str):
    def _test(self: unittest.TestCase):
        proc = _run_tool(script_name)
        if proc.returncode != 0:
            tail = (proc.stdout + '\n' + proc.stderr).strip().splitlines()[-25:]
            self.fail(f'{script_name} 退出码 {proc.returncode}:\n' + '\n'.join(tail))

    _test.__name__ = f'test_{script_name[:-3]}'
    return _test


for _script in CORE_CHECK_SCRIPTS:
    setattr(TestLegacyRegressionSuite, f'test_{_script[:-3]}', _make_test(_script))


if __name__ == '__main__':
    unittest.main()
