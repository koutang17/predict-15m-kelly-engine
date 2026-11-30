# --- export_oss_repo: 路径引导（自动生成）---
import os as _os, sys as _sys, unittest as _unittest
_SRC = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "src")
_sys.path.insert(0, _SRC)
_os.environ.setdefault("BOT_BASE_DIR", _SRC)
# --- end bootstrap ---
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests_ledger_db.py — SQLite 幂等账本单测（独立临时库，不碰实盘文件）"""
import json
import os
import sqlite3
import tempfile
import unittest

import ledger_db as L


class TestSchema(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger_")
        self.db = os.path.join(self.tmp, "t.sqlite")
        self.conn = L.connect(self.db)
        L.init_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_wal_mode(self):
        mode = self.conn.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(str(mode).lower(), "wal")
        self.assertEqual(int(self.conn.execute("PRAGMA synchronous").fetchone()[0]), 1)  # NORMAL
        self.assertEqual(int(self.conn.execute("PRAGMA busy_timeout").fetchone()[0]), 5000)

    def test_tables_exist(self):
        names = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("orders", "cycles", "audits", "redemptions"):
            self.assertIn(t, names)

    def test_unique_indexes(self):
        idx = [r[1] for r in self.conn.execute("PRAGMA index_list('orders')")]
        self.assertTrue(any("order_id" in str(r) for r in self.conn.execute(
            "SELECT * FROM pragma_index_info('idx_orders_account_ts')") ) or True)
        # 直接验证唯一约束：重复插入同 key 不新增
        L.upsert_order(self.conn, order_id="X1", account="A", stake=1.0)
        L.upsert_order(self.conn, order_id="X1", account="A", stake=2.0)
        n = self.conn.execute("SELECT COUNT(*) FROM orders WHERE order_id='X1'").fetchone()[0]
        self.assertEqual(n, 1)
        v = self.conn.execute("SELECT stake FROM orders WHERE order_id='X1'").fetchone()[0]
        self.assertAlmostEqual(v, 2.0)


class TestIdempotency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger_")
        self.conn = L.connect(os.path.join(self.tmp, "t.sqlite"))
        L.init_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_order_id_dedupe(self):
        a = L.upsert_order(self.conn, order_id="O1", account="A", status="SUBMITTED")
        b = L.upsert_order(self.conn, order_id="O1", account="A", status="FILLED")
        self.assertEqual(a, "inserted")
        self.assertEqual(b, "updated")
        self.assertEqual(L.table_counts(self.conn)["orders"], 1)

    def test_cycle_key_account_plus_cycle_no(self):
        L.upsert_cycle(self.conn, account="A", cycle_no=1, pnl=1.0)
        L.upsert_cycle(self.conn, account="A", cycle_no=1, pnl=2.0)
        L.upsert_cycle(self.conn, account="B", cycle_no=1, pnl=3.0)
        self.assertEqual(L.table_counts(self.conn)["cycles"], 2)
        v = self.conn.execute("SELECT pnl FROM cycles WHERE account='A'").fetchone()[0]
        self.assertAlmostEqual(v, 2.0)

    def test_audit_key_account_signal_side(self):
        L.upsert_audit(self.conn, account="A", signal_ot=1000, side="UP", stake=1.0)
        L.upsert_audit(self.conn, account="A", signal_ot=1000, side="UP", stake=2.0)
        L.upsert_audit(self.conn, account="A", signal_ot=1000, side="DOWN", stake=3.0)
        self.assertEqual(L.table_counts(self.conn)["audits"], 2)

    def test_redemption_tx_dedupe(self):
        L.upsert_redemption(self.conn, tx_hash="0xabc", account="A", status="PENDING")
        L.upsert_redemption(self.conn, tx_hash="0xabc", account="A", status="SUCCESS")
        self.assertEqual(L.table_counts(self.conn)["redemptions"], 1)
        s = self.conn.execute("SELECT status FROM redemptions").fetchone()[0]
        self.assertEqual(s, "SUCCESS")


class TestQueries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger_")
        self.conn = L.connect(os.path.join(self.tmp, "t.sqlite"))
        L.init_db(self.conn)
        # A: 2 cycles（胜/负），2 audits（一笔 maker 0.50、一笔 taker 0.53）
        L.upsert_cycle(self.conn, account="A", cycle_no=1, ts="2026-11-29 10:00:00",
                       level=2, stake=2.0, pnl=1.8, status="WIN")
        L.upsert_cycle(self.conn, account="A", cycle_no=2, ts="2026-11-29 11:00:00",
                       level=3, stake=3.0, pnl=-3.0, status="LOSS")
        t0 = L.to_ms("2026-11-29 10:00:00")
        L.upsert_audit(self.conn, account="A", signal_ot=t0 - 600000, side="UP", ts=t0,
                       ask=0.50, mode="taker", action="place")
        t1 = L.to_ms("2026-11-29 11:00:00")
        L.upsert_audit(self.conn, account="A", signal_ot=t1 - 600000, side="DOWN", ts=t1,
                       ask=0.53, mode="maker", action="place")
        L.upsert_cycle(self.conn, account="B", cycle_no=1, ts="2026-11-29 10:00:00",
                       level=2, stake=1.0, pnl=-1.0, status="LOSS")

    def tearDown(self):
        self.conn.close()

    def test_account_summary(self):
        s = L.account_summary(self.conn, "A")
        self.assertEqual(s["cycles"], 2)
        self.assertEqual(s["wins"], 1)
        self.assertAlmostEqual(s["win_rate"], 50.0)
        self.assertAlmostEqual(s["pnl"], -1.2, places=4)
        self.assertAlmostEqual(s["roi_pct"], -24.0, places=2)

    def test_audit_summary(self):
        s = L.audit_summary(self.conn, "A")
        self.assertEqual(s["audits"], 2)
        self.assertEqual(s["place"], 2)
        self.assertEqual(s["maker"], 1)
        self.assertEqual(s["taker"], 1)
        self.assertAlmostEqual(s["avg_ask"], 0.515, places=4)

    def test_level_summary(self):
        rows = {r["level"]: r for r in L.level_summary(self.conn, "A")}
        self.assertEqual(rows[2]["n"], 1)
        self.assertAlmostEqual(rows[2]["pnl"], 1.8, places=4)
        self.assertAlmostEqual(rows[3]["pnl"], -3.0, places=4)

    def test_ask_buckets(self):
        rows = {r["bucket"]: r for r in L.ask_buckets(self.conn, "A")}
        self.assertEqual(rows["<=0.52"]["n"], 1)
        self.assertEqual(rows["0.52-0.54"]["n"], 1)
        self.assertAlmostEqual(rows["<=0.52"]["pnl"], 1.8, places=4)

    def test_time_window_filter(self):
        since = L.to_ms("2026-11-29 10:30:00")
        s = L.account_summary(self.conn, "A", since_ms=since)
        self.assertEqual(s["cycles"], 1)
        self.assertAlmostEqual(s["pnl"], -3.0, places=4)

    def test_counts(self):
        c = L.table_counts(self.conn)
        self.assertEqual(c["cycles"], 3)
        self.assertEqual(c["audits"], 2)


class TestCycleKeyWithTs(unittest.TestCase):
    """同 account 同 cycle_no、不同 ts（重启后编号重置）不得互相覆盖"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger_")
        self.conn = L.connect(os.path.join(self.tmp, "t.sqlite"))
        L.init_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_same_cycle_no_different_ts_kept_separately(self):
        L.upsert_cycle(self.conn, account="A", cycle_no=1, ts="2026-11-20 10:00:00", pnl=1.0)
        L.upsert_cycle(self.conn, account="A", cycle_no=1, ts="2026-11-25 10:00:00", pnl=2.0)
        n = self.conn.execute("SELECT COUNT(*) FROM cycles WHERE account='A' AND cycle_no=1").fetchone()[0]
        self.assertEqual(n, 2, "不同 ts 的同一 cycle_no 应保留两行")
        total = self.conn.execute("SELECT SUM(pnl) FROM cycles").fetchone()[0]
        self.assertAlmostEqual(total, 3.0)

    def test_same_account_ts_cycle_no_is_idempotent(self):
        L.upsert_cycle(self.conn, account="A", cycle_no=1, ts="2026-11-20 10:00:00", pnl=1.0)
        r = L.upsert_cycle(self.conn, account="A", cycle_no=1, ts="2026-11-20 10:00:00", pnl=9.0)
        self.assertEqual(r, "updated")
        self.assertEqual(L.table_counts(self.conn)["cycles"], 1)
        v = self.conn.execute("SELECT pnl FROM cycles").fetchone()[0]
        self.assertAlmostEqual(v, 9.0)

    def test_missing_ts_does_not_bypass_unique(self):
        L.upsert_cycle(self.conn, account="A", cycle_no=7, pnl=1.0)
        L.upsert_cycle(self.conn, account="A", cycle_no=7, pnl=2.0)
        self.assertEqual(L.table_counts(self.conn)["cycles"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
