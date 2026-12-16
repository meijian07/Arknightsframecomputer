"""akframe.log 基础设施测试。"""

from __future__ import annotations

import logging
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

import akframe.log as aklog  # noqa: E402


class TestLoggingSetup(unittest.TestCase):
    def setUp(self):
        self._reset_logger()

    def tearDown(self):
        self._reset_logger()

    @staticmethod
    def _reset_logger():
        logger = logging.getLogger('akframe')
        for h in list(logger.handlers):
            h.close()
            logger.removeHandler(h)
        aklog._CONFIGURED = False

    def test_setup_writes_utf8_file_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / 'sub' / 'afc.log'
            lg1 = aklog.setup_logging(level=logging.DEBUG, log_file=log_path, console=False)
            n_handlers = len(lg1.handlers)
            lg2 = aklog.setup_logging(level=logging.DEBUG, log_file=log_path, console=False)
            self.assertEqual(len(lg2.handlers), n_handlers)

            child = aklog.get_logger('akframe.test_mod')
            child.info('测试中文日志落盘')
            for h in list(lg1.handlers):
                h.flush()
                h.close()
                lg1.removeHandler(h)
            aklog._CONFIGURED = False

            content = log_path.read_text(encoding='utf-8')
            self.assertIn('测试中文日志落盘', content)
            self.assertIn('akframe.test_mod', content)


if __name__ == '__main__':
    unittest.main()
