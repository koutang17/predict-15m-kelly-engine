# Predict-15m Kelly Engine

[![CI](https://github.com/koutang17/predict-15m-kelly-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/koutang17/predict-15m-kelly-engine/actions/workflows/ci.yml)
[![Python 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/downloads/release/python-3130/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A production-hardened, 7x24 automated trading and microstructure research framework for 15-minute binary prediction markets (BTC/ETH Up-or-Down contracts), built with **zero-dependency Python 3.13 standard library**, **SQLite WAL idempotent ledgering**, **Fail-Closed risk controls**, and an **automated 48-test verification suite**.

> **Disclaimer**: This repository is an open-source quantitative engineering framework and empirical microstructure study. It is not financial advice and makes no guarantee of future profitability.

---

## Core Engineering Highlights

- **Exact External-Fee Kelly Sizing**: Dynamically prices live orderbook `ask` against external 2% Taker fees (`r = 0.02`) and 0% Maker fees (`r = 0.0`), skipping negative-expectation entries before order submission.  
- **Conditional Probability Modeling**: Computes streak-reversal probabilities conditioned on an EMA24 counter-trend filter (`COND_TREND=1`), eliminating unconditional probability dilution (Simpson's paradox).  
- **Fail-Closed Execution & Security**: Fail-Closed order locks, Fail-Closed dashboard authentication (`master` / `viewer` role separation with anonymized viewer mode), K-line freshness guards (`> 2 × TF`), cancel-vs-late-fill 3x re-verification, and rise-only high-water-mark drawdown stops.  
- **Idempotent SQLite WAL Ledger**: Pure-stdlib `sqlite3` ledger (`orders`, `cycles`, `audits`, `redemptions`) with composite unique keys preventing duplicate writes or restart-induced cycle overwrites.  
- **Zero-Dependency Configuration & Anti-Leak Tests**: Pure-stdlib `.env` loader (`config_env.py`) with automated static unit tests asserting zero hardcoded paths or plaintext credentials across tracked modules.  
- **Empirical Architecture Discipline**: Every architectural choice is backed by benchmarks (including empirically rejecting WebSocket kline ingestion after measuring 1.40s push cadence and proxy drop rates vs. REST).

---

## Repository Layout

```
predict-15m-kelly-engine/
├── README.md
├── LICENSE                      # MIT License
├── .env.example                 # Sanitized environment template (copy to .env)
├── .gitignore                   # Blocks .env, *.sqlite*, state/log/CSV/JSONL artifacts
├── src/
│   ├── .env.example             # Identical sanitized template (test fixture target)
│   ├── account_config.example.json # Sanitized per-account config template
│   ├── config_env.py            # Zero-dependency .env + os.environ config loader
│   ├── ledger_db.py             # SQLite WAL idempotent ledger (orders/cycles/audits/redemptions)
│   ├── import_to_sqlite.py      # Lossless, strictly idempotent CSV/JSONL -> SQLite importer
│   ├── lifecycle.py             # Settlement bankroll resolution (guards post-redeem claimable race)
│   ├── update_kelly_p.py        # Conditional probability table generator (BTC/ETH 15m)
│   ├── update_kelly_daily.py    # Daily dual-asset freshness validator
│   ├── backtest_kelly_15m_honest.py # Zero-leakage 365-day backtest engine (95d warmup)
│   ├── dashboard_server.py      # Fail-Closed local/tunneled status & config API server
│   ├── dashboard.html           # Dual-account cockpit UI (master/viewer role separation)
│   ├── notify.py                # Pluggable webhook alerting via env vars
│   ├── watchdog.py              # Read-only health monitor (--check-only mode)
│   └── ws_kline_bench.py        # Empirical Binance WebSocket vs. REST latency benchmark
├── tests/
│   ├── tests_phase2.py          # Fee gate, orderbook audit, Fail-Closed lock, daily stop, shadow mode
│   ├── tests_config_merge.py    # Incremental /api/config persistence without dropping new fields
│   ├── tests_dashboard_levels.py# Dual-asset fee-adjusted level tables & liveness checks
│   ├── tests_fix3.py            # Dual-table validation, post-redeem bankroll, rise-only peak
│   ├── tests_ledger_db.py       # SQLite WAL, composite unique keys, idempotency, aggregations
│   └── tests_config_env.py      # Env precedence, .env parsing, static secret/path leak scan
└── docs/
    ├── CASE_STUDY_EN.md         # Full microstructure & engineering postmortem (English)
    └── CASE_STUDY_ZH.md         # Full microstructure & engineering postmortem (Chinese)
```

> This open-source package intentionally excludes the live execution engine (`predict_live_bot_kelly.py`) and runtime artifacts. Tests that depend on unexported modules or data are automatically skipped and listed in the test output.

---

## System Architecture

```
Binance Spot REST (/api/v3/klines)     Daily 09:10 Scheduler
               │                                │
               ▼                                ▼
  K-line Freshness Guard (>2×TF)     update_kelly_p.py (BTC & ETH)
               │                       (EMA24 Conditional Tables)
               ▼                                │
  ┌─────────────────────────────────────────────┘
  ▼
predict_live_bot_kelly.py (Account A: ETH | Account B: BTC)
  ├── Dynamic Fee-Adjusted Kelly Gate (Taker 2% / Maker 0%)
  ├── Fail-Closed Order Lock & Market-Open Wait / Retry
  ├── Cancel-vs-Late-Fill 3x Recheck & Post-Redeem Wallet-Only Reconcile
  ├── Risk Guards: 8% Daily Loss Stop | 25% Rise-Only Peak Drawdown Stop
  └── Dual Audit Trail: JSONL/CSV + SQLite WAL Idempotent Ledger (ledger_db.py)
               │
               ▼
  dashboard_server.py + dashboard.html (Fail-Closed master/viewer + PID liveness)
```

---

## Mathematical Formulation (External Fee Model)

For a binary contract paying `1.000 USDT` on win and `0` on loss, with nominal order price $q\in (0,1)$, external fee rate $r$ ($r=0.02$ for Taker, $r=0.00$ for Maker), and estimated win probability $p$:

- **Effective Cost**: $$c_{\text{eff}} = q \cdot (1 + r)$$
- **Net Edge Gate** (skipped if below minimum edge threshold $\epsilon =0.006$): $$\text{edge} = p - c_{\text{eff}} \ge \epsilon$$
- **Exact External-Fee Kelly Fraction** (applied to nominal stake `--amount`, scaled by per-level fractional Kelly multiplier $k(L, \text{side})$): $$f = \max\!\left(0,\; \frac{p - c_{\text{eff}}}{(1 + r)(1 - c_{\text{eff}})}\right) \cdot k(L, \text{side})$$

---

## 365-Day Honest Backtest Results

Evaluated over **365 days (`2025-11-27` to `2026-11-27`)** with a **95-day warmup window**, zero lookahead leakage, external **2% Taker fee**, and `0.516` conservative fill-price baseline:

| Group | Configuration | Bets | Win Rate | Cumulative PnL | ROI / Bet | Max Drawdown |
| :---- | :---- | ----: | ----: | ----: | ----: | ----: |
| G1 | 0.510 / No filter / Streak ≥ 2 (BTC) | 10,001 | 53.8% | \+5,962U | \+3.30% | 25.9% |
| G2 | 0.516 / No filter / Streak ≥ 2 (BTC) | 8,749 | 53.8% | \+2,481U | \+1.73% | 30.7% |
| G3 | 0.516 / EMA24 / Unconditional table (BTC) | 6,455 | 54.7% | \+3,918U | \+3.59% | 24.2% |
| G4 | 0.516 / EMA24 / Streak ≥ 3 (BTC) | 3,584 | 54.7% | \+1,650U | \+2.69% | 27.8% |
| G3s | Unconditional table \+ α=20 shrinkage | 5,879 | 54.7% | \+2,766U | \+3.04% | 26.1% |
| G3c | EMA24 Conditional table / Pure 90d (BTC) | 8,511 | 54.8% | \+5,209U | \+3.55% | 36.3% |
| **G3c\_blend** | **EMA24 Conditional / 14-90d Blend (BTC)** | **7,863** | **54.8%** | **\+4,826U** | **\+3.39%** | **27.0%** |
| G3c\_eth | EMA24 Conditional / Pure 90d (ETH) | 8,868 | 55.6% | \+8,739U | \+5.62% | 24.9% |
| **G3c\_blend\_eth** | **EMA24 Conditional / 14-90d Blend (ETH)** | **8,086** | **56.1%** | **\+9,871U** | **\+6.66%** | **35.6%** |

---

## Key Empirical Engineering Decisions

### 1\. Eliminating Two-Leg Adverse Selection

Early live versions split orders across two limit legs (`0.54` / `0.48`). A 42-window controlled comparison proved severe adverse selection—winners filled only the upper half-leg while losers crashed through both legs at full size:

- **Single High Leg**: `+9.15U` (`+9.3%`)  
- **Two-Leg Split**: `-13.69U` (`-14.7%`)

### 2\. Fixing Conditional Probability Dilution (Simpson's Paradox)

Under an unconditional probability table, BTC L3 UP (`-718U`) and L5 UP (`-220U`) appeared to be structural losing buckets. Switching to an EMA24-conditioned table (`COND_TREND=1`) revealed the loss was an artifact of probability dilution: L3 UP normalized to `-1.02U` and L5 UP flipped positive to `+173.9U`.

### 3\. Why We Rejected WebSocket Klines (`ws_kline_bench.py`)

Before rewriting market ingestion from REST to WebSocket, we ran a 6-boundary dual-asset benchmark (`BTC` \+ `ETH`, 12 boundary events) under production proxy conditions:

| Metric | WebSocket (`k.x == true`) | REST (Initial Poll) | Operational Finding |
| :---- | ----: | ----: | :---- |
| P50 Latency | 1,400 ms | 265 ms | REST returns earlier, but 10/12 samples were not yet finalized |
| P95 Latency | 1,416 ms | 288 ms | Close price finalizes at \~1.4s; WS & final REST match 10/10 |
| Boundary Drops | 2 / 12 (10:35 missed) | 0 / 12 | Proxy WS drop risk with zero latency gain inside 4.3s window |

**Decision**: Keep REST ingestion and avoid unnecessary WebSocket reconnect complexity.

---

## Quickstart

1. **Configure environment**:

```sh
cp .env.example .env
# Populate local paths, dashboard credentials, and webhook keys in .env
```

2. **Run the unit test suite**:

```sh
# PowerShell
$env:PYTHONPATH="src"; python -m unittest discover -s tests -p "tests_*.py" -v
# bash
PYTHONPATH=src python -m unittest discover -s tests -p "tests_*.py" -v
```

3. **Generate conditional probability tables**:

```sh
python src/update_kelly_p.py 15m
```

4. **Import historical CSV/JSONL logs into the idempotent SQLite ledger**:

```sh
python src/import_to_sqlite.py
```

5. **Run the 365-day honest backtest**:

```sh
python src/backtest_kelly_15m_honest.py
```

### Test Suite Status

- **Standalone open-source package (this repo)**: `Ran 29 tests ... OK (skipped=3)` — 0 failures / 0 errors. The 3 skipped modules (`tests_phase2`, `tests_dashboard_levels`, `tests_fix3`) depend on unexported runtime artifacts (`predict_live_bot_kelly.py`, `kelly_p_table_*.json`) and are skipped by design.
- **Full live suite (private)**: `48 passed` — the same tests plus the live execution engine and runtime data fixtures.

---

## License

MIT License. See [LICENSE](LICENSE).
