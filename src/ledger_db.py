#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 幂等账本（旁路模块，不依赖也不修改现有运行脚本）。

设计要点
- 仅用标准库 sqlite3；WAL + synchronous=NORMAL + busy_timeout=5000；
- 4 张核心表，严格 UNIQUE 幂等键：
    orders(order_id) / cycles(account, cycle_no) / audits(account, signal_ot, side) / redemptions(tx_hash)
- 写入一律 INSERT ... ON CONFLICT DO UPDATE，重复导入不会产生重复行；
- 提供只读统计：按账户/时间窗、ask 分层、档位汇总。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trading_ledger.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    TEXT NOT NULL UNIQUE,
    account     TEXT NOT NULL,
    ts          INTEGER,
    asset       TEXT,
    side        TEXT,
    mode        TEXT,
    price       REAL,
    stake       REAL,
    fee         REAL,
    status      TEXT,
    raw_json    TEXT,
    updated_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_orders_account_ts ON orders(account, ts);

CREATE TABLE IF NOT EXISTS cycles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account     TEXT NOT NULL,
    cycle_no    INTEGER NOT NULL,
    ts          INTEGER,
    asset       TEXT,
    level       INTEGER,
    side        TEXT,
    stake       REAL,
    pnl         REAL,
    bankroll    REAL,
    status      TEXT,
    raw_json    TEXT,
    updated_at  TEXT DEFAULT (datetime('now')),
    UNIQUE (account, ts, cycle_no)
);
CREATE INDEX IF NOT EXISTS idx_cycles_account_ts ON cycles(account, ts);

CREATE TABLE IF NOT EXISTS audits (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account      TEXT NOT NULL,
    signal_ot    INTEGER NOT NULL,
    side         TEXT NOT NULL,
    ts           INTEGER,
    asset        TEXT,
    level        INTEGER,
    p            REAL,
    ask          REAL,
    limit_price  REAL,
    mode         TEXT,
    c_eff        REAL,
    edge         REAL,
    stake        REAL,
    action       TEXT,
    skip_reason  TEXT,
    raw_json     TEXT,
    updated_at   TEXT DEFAULT (datetime('now')),
    UNIQUE (account, signal_ot, side)
);
CREATE INDEX IF NOT EXISTS idx_audits_account_ts ON audits(account, ts);

CREATE TABLE IF NOT EXISTS redemptions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tx_hash     TEXT NOT NULL UNIQUE,
    account     TEXT NOT NULL,
    ts          INTEGER,
    amount      REAL,
    status      TEXT,
    raw_json    TEXT,
    updated_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_redeem_account_ts ON redemptions(account, ts);
"""


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """打开连接并启用 WAL / NORMAL / busy_timeout。"""
    path = db_path or DEFAULT_DB
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=5000")
    conn.commit()
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def to_ms(value) -> int | None:
    """'YYYY-MM-DD HH:MM:SS'（北京时间）或 epoch 数字 → 毫秒时间戳。"""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            return int(v if v > 1e12 else v * 1000)
        s = str(value).strip()
        if s.isdigit():
            v = float(s)
            return int(v if v > 1e12 else v * 1000)
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _upsert(conn, table, keys, row):
    """按幂等键 upsert；返回 'inserted' 或 'updated'。"""
    cols = list(row.keys())
    placeholders = ",".join("?" for _ in cols)
    update_cols = [c for c in cols if c not in keys]
    sql = "INSERT INTO %s (%s) VALUES (%s) ON CONFLICT(%s) DO UPDATE SET %s" % (
        table, ",".join(cols), placeholders, ",".join(keys),
        ",".join("%s=excluded.%s" % (c, c) for c in update_cols) if update_cols else "updated_at=datetime('now')",
    )
    exists = False
    try:
        where = " AND ".join("%s=?" % k for k in keys)
        exists = conn.execute("SELECT 1 FROM %s WHERE %s LIMIT 1" % (table, where),
                              [row[k] for k in keys]).fetchone() is not None
    except Exception:
        exists = False
    conn.execute(sql, [row[c] for c in cols])
    return "updated" if exists else "inserted"


def upsert_order(conn, *, order_id, account, ts=None, asset=None, side=None, mode=None,
                 price=None, stake=None, fee=None, status=None, raw_json=None):
    return _upsert(conn, "orders", ["order_id"], {
        "order_id": str(order_id), "account": account, "ts": to_ms(ts), "asset": asset,
        "side": side, "mode": mode, "price": price, "stake": stake, "fee": fee,
        "status": status, "raw_json": raw_json,
    })


def upsert_cycle(conn, *, account, cycle_no, ts=None, asset=None, level=None, side=None,
                 stake=None, pnl=None, bankroll=None, status=None, raw_json=None):
    # ts 缺失时用 0 占位，保证 (account, ts, cycle_no) 的 UNIQUE 约束不被 NULL 绕过
    _ts = to_ms(ts)
    if _ts is None:
        _ts = 0
    return _upsert(conn, "cycles", ["account", "ts", "cycle_no"], {
        "account": account, "cycle_no": int(cycle_no), "ts": _ts, "asset": asset,
        "level": level, "side": side, "stake": stake, "pnl": pnl, "bankroll": bankroll,
        "status": status, "raw_json": raw_json,
    })


def upsert_audit(conn, *, account, signal_ot, side, ts=None, asset=None, level=None, p=None,
                 ask=None, limit_price=None, mode=None, c_eff=None, edge=None, stake=None,
                 action=None, skip_reason=None, raw_json=None):
    return _upsert(conn, "audits", ["account", "signal_ot", "side"], {
        "account": account, "signal_ot": int(signal_ot), "side": side, "ts": to_ms(ts),
        "asset": asset, "level": level, "p": p, "ask": ask, "limit_price": limit_price,
        "mode": mode, "c_eff": c_eff, "edge": edge, "stake": stake, "action": action,
        "skip_reason": skip_reason, "raw_json": raw_json,
    })


def upsert_redemption(conn, *, tx_hash, account, ts=None, amount=None, status=None, raw_json=None):
    return _upsert(conn, "redemptions", ["tx_hash"], {
        "tx_hash": str(tx_hash), "account": account, "ts": to_ms(ts), "amount": amount,
        "status": status, "raw_json": raw_json,
    })


# ---------------- 只读统计 ----------------

def _window_sql(account=None, since_ms=None, until_ms=None, col="ts", acct_col="account"):
    where, args = [], []
    if account:
        where.append("%s=?" % acct_col); args.append(account)
    if since_ms is not None:
        where.append("%s>=?" % col); args.append(int(since_ms))
    if until_ms is not None:
        where.append("%s<=?" % col); args.append(int(until_ms))
    return (" WHERE " + " AND ".join(where)) if where else "", args


def table_counts(conn) -> dict:
    out = {}
    for t in ("orders", "cycles", "audits", "redemptions"):
        out[t] = conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
    return out


def account_summary(conn, account=None, since_ms=None, until_ms=None) -> dict:
    w, a = _window_sql(account, since_ms, until_ms)
    row = conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(pnl),0) pnl, COALESCE(SUM(stake),0) stake,"
        " SUM(CASE WHEN status='WIN' THEN 1 ELSE 0 END) wins FROM cycles%s" % w, a).fetchone()
    n = row["n"] or 0
    stake = row["stake"] or 0.0
    return {"cycles": n, "wins": row["wins"] or 0,
            "win_rate": round(100.0 * (row["wins"] or 0) / n, 2) if n else 0.0,
            "pnl": round(row["pnl"], 4), "stake": round(stake, 2),
            "roi_pct": round(100.0 * row["pnl"] / stake, 2) if stake else 0.0}


def ask_buckets(conn, account=None, since_ms=None, until_ms=None) -> list:
    """按初始 ask 分层：<=0.52 / 0.52-0.54 / >0.54，统计笔数、胜率、净盈亏。"""
    w, a = _window_sql(account, since_ms, until_ms, col="a.ts", acct_col="a.account")
    sql = """
    SELECT CASE WHEN a.ask<=0.52 THEN '<=0.52' WHEN a.ask<=0.54 THEN '0.52-0.54' ELSE '>0.54' END bucket,
           COUNT(*) n,
           SUM(CASE WHEN c.status='WIN' THEN 1 ELSE 0 END) wins,
           COALESCE(SUM(c.pnl),0) pnl
    FROM audits a JOIN cycles c
      ON c.account=a.account AND c.ts BETWEEN a.signal_ot AND a.signal_ot + 1800000
    %s
    GROUP BY bucket ORDER BY bucket
    """ % w
    out = []
    for r in conn.execute(sql, a):
        n = r["n"] or 0
        out.append({"bucket": r["bucket"], "n": n, "wins": r["wins"] or 0,
                    "win_rate": round(100.0 * (r["wins"] or 0) / n, 1) if n else 0.0,
                    "pnl": round(r["pnl"], 4)})
    return out


def level_summary(conn, account=None, since_ms=None, until_ms=None) -> list:
    w, a = _window_sql(account, since_ms, until_ms)
    sql = """
    SELECT level, COUNT(*) n, SUM(CASE WHEN status='WIN' THEN 1 ELSE 0 END) wins,
           COALESCE(SUM(pnl),0) pnl
    FROM cycles%s GROUP BY level ORDER BY level
    """ % w
    out = []
    for r in conn.execute(sql, a):
        n = r["n"] or 0
        out.append({"level": r["level"], "n": n, "wins": r["wins"] or 0,
                    "win_rate": round(100.0 * (r["wins"] or 0) / n, 1) if n else 0.0,
                    "pnl": round(r["pnl"], 4)})
    return out


def audit_summary(conn, account=None, since_ms=None, until_ms=None) -> dict:
    w, a = _window_sql(account, since_ms, until_ms)
    row = conn.execute(
        "SELECT COUNT(*) n, SUM(CASE WHEN action='place' THEN 1 ELSE 0 END) placed,"
        " SUM(CASE WHEN mode='maker' THEN 1 ELSE 0 END) maker, AVG(ask) avg_ask"
        " FROM audits%s" % w, a).fetchone()
    n = row["n"] or 0
    return {"audits": n, "place": row["placed"] or 0, "skip": n - (row["placed"] or 0),
            "pass_rate": round(100.0 * (row["placed"] or 0) / n, 1) if n else 0.0,
            "maker": row["maker"] or 0, "taker": n - (row["maker"] or 0),
            "avg_ask": round(row["avg_ask"], 4) if row["avg_ask"] is not None else None}
