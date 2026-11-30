#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令跑完全部离线测试：python3 tests/run.py

不需要 pytest，不需要网络，不需要 ERP token。缺 PIL 时相关用例自动跳过。
"""
import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

# 测试不写真实耗时账本（2026-11-30）：必须在任何 scripts/* 被 import 之前设置，
# 因为 timing.py 在 import 时就固化了 LEDGER_DIR。
os.environ.setdefault("TT_TIMING_DIR", os.path.join(tempfile.gettempdir(), "tll_test_timing"))
os.environ.setdefault("TT_RUN", "unittest")

# 测试数缓存：docs/README 里的「N 项测试」由 doc_consistency.py 从这里读，
# 不靠人记、不靠 LLM 改文案（2026-11-30）。
TEST_COUNT_PATH = os.path.join(ROOT, "erp_data", "_run", "test_count.json")


def _write_test_count(result):
    try:
        os.makedirs(os.path.dirname(TEST_COUNT_PATH), exist_ok=True)
        json.dump(dict(tests=result.testsRun,
                       skipped=len(result.skipped),
                       failures=len(result.failures),
                       errors=len(result.errors),
                       ok=result.wasSuccessful(),
                       generated=time.strftime("%Y-%m-%dT%H:%M:%S")),
                  open(TEST_COUNT_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except OSError:
        pass


def main():
    suite = unittest.defaultTestLoader.discover(start_dir=HERE, pattern="test_*.py",
                                                top_level_dir=HERE)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    _write_test_count(result)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
