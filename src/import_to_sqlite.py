#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把现有 CSV / JSONL 历史数据导入 trading_ledger.sqlite（只读源文件，幂等）。

用法：
    python import_to_sqlite.py            # 导入并打印对账报告
可重复执行：第二次起新增行数应为 0。
"""
from __future__ import annotations

import csv
import glob
import json
import os
import sys

import ledger_db as L

WD = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(WD, "trading_ledger.sqlite")

SOURCES = {
    "orders": [("A", "live_orders_A.csv"), ("B", "live_orders_B.csv")],
    "cycles": [("A", "live_cycles_A.csv"), ("B", "live_cycles_B.csv")],
    "audits": [("A", "orderbook_audit_kelly_15m.jsonl"), ("B", "orderbook_audit_B_kelly_15m.jsonl")],
    "redemptions": [("A", "redeem_log_kelly_15m.jsonl"), ("B", "redeem_log_B_kelly_15m.jsonl")],
}


def read_csv_rows(path):
    """宽松读取 CSV：缺列/多列都不崩溃，返回 (row_dict, warn)。"""
    rows, warns = [], 0
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rd = csv.reader(fh)
        try:
            header = next(rd)
        except StopIteration:
            return rows, warns
        header = [h.strip() for h in header]
        for rec in rd:
            if not rec or all(not x.strip() for x in rec):
                continue
            if len(rec) != len(header):
                # B 历史 CSV 表头缺 level 列（多出 1 个数值）不算错误
                if not (len(rec) == len(header) + 1 and str(rec[-1]).strip().replace(".", "", 1).isdigit()):
                    warns += 1
            d = {}
            for i, h in enumerate(header):
                d[h] = rec[i] if i < len(rec) else None
            extra = rec[len(header):]
            if extra:
                d["_extra"] = extra
            rows.append(d)
    return rows, warns


def read_jsonl(path):
    rows, warns = [], 0
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    warns += 1
    except FileNotFoundError:
        pass
    return rows, warns


def fnum(v):
    try:
        return float(v)
    except Exception:
        return None


def inum(v):
    try:
        return int(float(v))
    except Exception:
        return None


def import_orders(conn, account, path, stats):
    rows, warns = read_csv_rows(path)
    stats["warnings"] += warns
    stats["source"] += len(rows)
    for r in rows:
        oid = r.get("order_id")
        if not oid:
            stats["skipped"] += 1
            continue
        try:
            res = L.upsert_order(
                conn, order_id=oid, account=account, ts=r.get("order_time"),
                asset=None, side=r.get("side"), mode=r.get("mode"),
                price=fnum(r.get("limit_price")), stake=fnum(r.get("stake")), fee=None,
                status=r.get("status"), raw_json=json.dumps(r, ensure_ascii=False))
            stats[res] += 1
        except Exception:
            stats["skipped"] += 1
    conn.commit()


def import_cycles(conn, account, path, stats):
    rows, warns = read_csv_rows(path)
    stats["warnings"] += warns
    stats["source"] += len(rows)
    seen = set()
    for r in rows:
        cno = inum(r.get("cycle_no"))
        if cno is None:
            stats["skipped"] += 1
            continue
        if cno in seen:
            stats["duplicates"] = stats.get("duplicates", 0) + 1
        seen.add(cno)
        lv = inum(r.get("level"))
        if lv is None and r.get("_extra"):
            lv = inum(r["_extra"][0])   # B 的历史 CSV 表头缺 level 列
        try:
            res = L.upsert_cycle(
                conn, account=account, cycle_no=cno, ts=r.get("start_time"), asset=None,
                level=lv, side=r.get("direction"), stake=fnum(r.get("total_stake")),
                pnl=fnum(r.get("pnl")), bankroll=None, status=r.get("category"),
                raw_json=json.dumps(r, ensure_ascii=False))
            stats[res] += 1
        except Exception:
            stats["skipped"] += 1
    conn.commit()


def import_audits(conn, account, path, stats):
    rows, warns = read_jsonl(path)
    stats["warnings"] += warns
    stats["source"] += len(rows)
    for r in rows:
        ot, side = r.get("signal_ot"), r.get("side")
        if ot is None or not side:
            stats["skipped"] += 1
            continue
        try:
            res = L.upsert_audit(
                conn, account=account, signal_ot=ot, side=side, ts=r.get("ts"),
                asset=r.get("asset"), level=r.get("L"), p=fnum(r.get("p")), ask=fnum(r.get("ask")),
                limit_price=fnum(r.get("limit_price")), mode=r.get("mode"),
                c_eff=fnum(r.get("c_eff")), edge=fnum(r.get("edge")), stake=fnum(r.get("stake")),
                action=r.get("action"), skip_reason=r.get("skip_reason") or "",
                raw_json=json.dumps(r, ensure_ascii=False))
            stats[res] += 1
        except Exception:
            stats["skipped"] += 1
    conn.commit()


def import_redemptions(conn, account, path, stats):
    rows, warns = read_jsonl(path)
    stats["warnings"] += warns
    stats["source"] += len(rows)
    for r in rows:
        results = (((r.get("resp") or {}).get("data") or {}).get("results")) or []
        if not results:
            stats["skipped"] += 1
            continue
        for x in results:
            tx = x.get("txHash")
            if not tx:
                stats["skipped"] += 1
                continue
            try:
                res = L.upsert_redemption(
                    conn, tx_hash=tx, account=account, ts=r.get("ts"), amount=None,
                    status=x.get("status"), raw_json=json.dumps(r, ensure_ascii=False))
                stats[res] += 1
            except Exception:
                stats["skipped"] += 1
    conn.commit()


def main():
    conn = L.connect(DB)
    L.init_db(conn)
    counts_before = L.table_counts(conn)
    report = {}

    for kind, pairs in SOURCES.items():
        fn = {"orders": import_orders, "cycles": import_cycles,
              "audits": import_audits, "redemptions": import_redemptions}[kind]
        for account, name in pairs:
            path = os.path.join(WD, name)
            if not os.path.exists(path):
                report["%s/%s" % (kind, name)] = {"missing": True}
                continue
            stats = {"source": 0, "inserted": 0, "updated": 0, "skipped": 0, "warnings": 0}
            fn(conn, account, path, stats)
            report["%s/%s" % (kind, name)] = stats

    counts_after = L.table_counts(conn)

    # ---- 对账 ----
    src_orders = sum(v.get("source", 0) for k, v in report.items() if k.startswith("orders/"))
    src_cycles = sum(v.get("source", 0) for k, v in report.items() if k.startswith("cycles/"))
    src_audits = sum(v.get("source", 0) for k, v in report.items() if k.startswith("audits/"))
    src_redeem = sum(v.get("source", 0) for k, v in report.items() if k.startswith("redemptions/"))

    src_pnl, db_pnl = 0.0, 0.0
    uniq_cycles = 0
    dup_cycles = 0
    for account, name in SOURCES["cycles"]:
        path = os.path.join(WD, name)
        if not os.path.exists(path):
            continue
        rows, _ = read_csv_rows(path)
        keys = set()
        for r in rows:
            cno = inum(r.get("cycle_no"))
            if cno is None:
                continue
            ts_ms = L.to_ms(r.get("start_time")) or 0
            key = (account, ts_ms, cno)
            if key in keys:
                dup_cycles += 1
            keys.add(key)
            src_pnl += fnum(r.get("pnl")) or 0.0
        uniq_cycles += len(keys)
    db_pnl = conn.execute("SELECT COALESCE(SUM(pnl),0) FROM cycles").fetchone()[0]

    new_rows = {k: counts_after[k] - counts_before.get(k, 0) for k in counts_after}

    print("== 导入结果 ==")
    for k in sorted(report):
        v = report[k]
        if v.get("missing"):
            print("  %-32s 源文件缺失" % k)
        else:
            print("  %-32s 源 %5d | 新增 %5d | 更新 %5d | 跳过 %4d | 告警 %3d"
                  % (k, v["source"], v["inserted"], v["updated"], v["skipped"], v["warnings"]))

    print("\n== 对账 ==")
    pairs = [("orders", src_orders, counts_after["orders"]),
             ("cycles(唯一键)", uniq_cycles, counts_after["cycles"]),
             ("audits", src_audits, counts_after["audits"]),
             ("redemptions", src_redeem, counts_after["redemptions"])]
    ok = True
    for name, src, db in pairs:
        mark = "OK" if src == db else "DIFF"
        if src != db:
            ok = False
        print("  %-12s 源 %5d | SQLite %5d | %s" % (name, src, db, mark))
    print("  cycles 源行数 %d / 唯一键(account,ts,cycle_no) %d / 完全重复键 %d 行" % (src_cycles, uniq_cycles, dup_cycles))
    print("  cycles 累计净盈亏 源(全量求和) %.4f | SQLite %.4f | %s"
          % (src_pnl, db_pnl, "OK" if abs(src_pnl - db_pnl) < 1e-6 else "DIFF"))
    print("  本次新增行数:", new_rows)
    if not ok or abs(src_pnl - db_pnl) > 1e-6:
        sys.exit(1)


if __name__ == "__main__":
    main()
