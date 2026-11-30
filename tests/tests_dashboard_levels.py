# --- export_oss_repo: 路径引导（自动生成）---
import os as _os, sys as _sys, unittest as _unittest
_SRC = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "src")
_sys.path.insert(0, _SRC)
_os.environ.setdefault("BOT_BASE_DIR", _SRC)
if not _os.path.exists(_os.path.join(_SRC, 'kelly_p_table_BTC_15m.json')):
    raise _unittest.SkipTest("依赖未导出: kelly_p_table_BTC_15m.json")
# --- end bootstrap ---
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gate 2.2 单测：双标的含费率 p_levels 与审计汇总"""
import importlib.util, os, sys, unittest

LIVE = _SRC
DASH = os.path.join(LIVE, "dashboard_server.py")


def load_dash():
    sys.path.insert(0, LIVE)
    spec = importlib.util.spec_from_file_location("dash_lv", DASH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class TestLevelsPerAsset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = load_dash()

    def test_both_assets_loaded(self):
        for a in ("ETH", "BTC"):
            lv = self.d.p_levels("15m", a)
            self.assertTrue(lv, "%s 表为空" % a)
            self.assertGreaterEqual(len(lv), 2)

    def test_fee_aware_flags(self):
        lv = {x["L"]: x for x in self.d.p_levels("15m", "ETH")}
        x = lv[2]
        # ETH L2: p_down≈0.5439 > c_eff(0.51*1.02=0.5202) → 可交易；p_up≈0.4714 → 不可
        self.assertAlmostEqual(x["c_eff"], 0.5202, places=4)
        self.assertTrue(x["trade_down"])
        self.assertFalse(x["trade_up"])
        self.assertIsNotNone(x["stake_down"])
        self.assertIsNone(x["stake_up"])

    def test_audit_suffix_paths(self):
        for acc in self.d.ACCOUNTS:
            sfx = self.d.acc_suffix(acc)
            self.assertTrue(sfx.startswith("_"), sfx)
            self.assertNotIn(":", sfx)      # 不得包含盘符
            self.assertNotIn("\\", sfx)


class TestLiveness(unittest.TestCase):
    """T4.1b：无心跳文件时 proc_alive 必须返回 False（用于 OFFLINE 判定）"""

    @classmethod
    def setUpClass(cls):
        cls.d = load_dash()

    def test_proc_alive_false_without_heartbeat(self):
        import tempfile
        old = self.d.WORK
        try:
            with tempfile.TemporaryDirectory() as d:
                self.d.WORK = d
                self.assertFalse(self.d.proc_alive(self.d.ACCOUNTS[0]))
                self.assertGreater(self.d.heartbeat_age(self.d.ACCOUNTS[0]), 1000)
        finally:
            self.d.WORK = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
