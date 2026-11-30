# Microstructure Traps and Production Hardening in 15-Minute Binary Prediction Markets

**A quantitative engineering postmortem from running a 7x24 automated BTC/ETH prediction-market engine—covering two-leg adverse selection, Simpson's paradox in probability tables, external-fee Kelly sizing, empirical WebSocket benchmarking, and 48 automated unit tests.**

---

## Executive Summary

Building a profitable short-horizon prediction market bot rarely fails because of a lack of indicators. It fails in the gap between **naive backtest assumptions** and **live orderbook microstructure \+ production failure modes**.

Over multiple live iterations on 15-minute BTC/ETH Up-or-Down binary contracts (`1.000 USDT` payout on win, `0` on loss), we diagnosed and fixed five concrete failure modes:

1. **Two-leg passive order splitting caused severe adverse selection** (`-14.7%` vs. `+9.3%` single-leg across a 42-window controlled test).  
2. **Unconditional probability tables suffered from Simpson's paradox**, creating phantom losing buckets that disappeared once conditioned on the EMA24 trend filter.  
3. **Unadjusted Kelly thresholds ignored the external 2% Taker fee**, passing hundreds of negative-expectation trades until replaced by an exact fee-adjusted dynamic gate.  
4. **Empirical benchmarking saved days of over-engineering**: a 12-sample dual-asset benchmark proved migrating klines to WebSocket saved `0 ms` while introducing proxy drop risk.  
5. **Production edge cases silently corrupted risk controls**: post-redeem `claimable` double-counting, restart-induced drawdown peak resets, cancel-vs-late-fill race conditions, and `cycle_no` collisions in SQLite were each eliminated and locked down with 48 unit tests.

---

## 1\. The Adverse Selection Trap in Two-Leg Limit Orders

Our first live version tried to improve average entry price by splitting each signal into two limit orders: a higher leg at `0.54` and a lower passive leg at `0.48`.

In live trading, the strategy bled `-91.40U` across 353 bets (`47.0%` win rate). A 42-window side-by-side comparison isolated the exact microstructure mechanism:

| Execution Mode | 42-Window Net PnL | Return on Stake | Mechanism |
| :---- | ----: | ----: | :---- |
| **Single High Leg** | **\+9.15U** | **\+9.3%** | Symmetric sizing on winners and losers |
| **Two-Leg Split (0.54 / 0.48)** | **\-13.69U** | **\-14.7%** | Winners fill 50% size; losers crash through both legs at 100% size |

**Takeaway**: In short-horizon binary markets, passive lower legs are negatively correlated with win probability. When price immediately moves in your favor, the lower leg expires unfilled; when price moves against you, informed flow sweeps your lower leg right before expiration. We permanently disabled split orders (`split_enabled = false`).

---

## 2\. Simpson's Paradox: Why Unconditional Probability Tables Lied

Our core signal is deliberately low-degree-of-freedom: short-term 15m streak mean reversion (`MIN_STREAK = 2`) filtered to counter-trend entries (`EMA24`).

Even after building a zero-leakage 365-day backtest (`2025-11-27` to `2026-11-27`, 95-day warmup, `0.516` conservative fill price, external 2% fee), two BTC buckets looked toxic under the original table:

- **BTC L3 UP**: `-718U`  
- **BTC L5 UP**: `-220U`

The tempting shortcut was to blacklist those buckets—a textbook overfitting trap. Instead, we checked how the probability table was constructed and found a classic **Simpson's paradox**:

- The **execution rule** only traded **counter-trend (against EMA24)** setups.  
- The **probability table** was estimating $P(\text{win} \mid L, \text{side})$ across **all** historical streaks (mixing trend-following and counter-trend regimes).

Once we rebuilt the table strictly conditioned on the EMA24 filter (`COND_TREND=1, PURE90=0, ALPHA=0, MIN_N14=20`):

- **BTC L3 UP** moved from `-718U` to `-1.02U`  
- **BTC L5 UP** flipped from `-220U` to `+173.9U`  
- **ETH 15m** generalized cleanly without per-asset tuning (`56.1%` win rate, `+6.66%` ROI/bet vs. BTC `54.8%`, `+3.39%` ROI/bet)

All directional bucket switches were re-enabled—zero manual cherry-picking.

---

## 3\. Exact External-Fee Kelly Sizing and Live Fee Asymmetry

On this venue, Taker fees are charged **externally** (`2%` on nominal stake, total outlay `stake * 1.02`), while Maker orders pay `0%`, with no redemption fee on winning shares.

Using a hardcoded `p - 0.51 >= 0.006` gate ignored both live ask slippage (mean `0.516`) and the 2% fee. We replaced it with the exact external-fee Kelly formulation evaluated **after** quoting the live orderbook:

$$c_{\text{eff}} = \text{price} \cdot (1 + r), \qquad \text{edge} = p - c_{\text{eff}} \ge 0.006$$
$$f = \max\!\left(0,\; \frac{p - c_{\text{eff}}}{(1 + r)(1 - c_{\text{eff}})}\right) \cdot k(L, \text{side})$$

### Initial 25.5-Hour Live Microstructure Audit (Out-of-Sample)

After deploying dual single-leg live accounts (Account A on ETH, Account B on BTC, small capped stakes), our first 25.5-hour audit (`55` settled fills across both accounts) revealed an unexpected execution advantage:

| Metric | Account A (ETH) | Account B (BTC) | Implication |
| :---- | ----: | ----: | :---- |
| Settled Fills / Expired | 25 / 1 (3.8% expiry) | 30 / 1 (3.2% expiry) | \~96.5% fill rate on `LIMIT @0.51` |
| Maker vs. Taker Split | 74% Maker (0.04% avg) | 50% Maker (0.08% avg) | Weighted fee \~0.57%–1.06% vs. 2.0% backtest |
| Window Win Rate | 60.0% (15/25) | 60.0% (18/30) | \+1σ above \~55% true rate; small-sample noise |
| Ledger Reconciliation Diff | `0.000000` | `0.000000` | Exact wallet \+ in-transit match |

**Statistical Discipline**: A 60.0% win rate over 55 fills is still within one standard deviation ($\sigma \approx 6.7\%$) of a 55% baseline. Rather than scaling size prematurely or over-fitting `ask` sub-buckets on 3–9 samples, we locked strategy parameters for a 7-day silent out-of-sample run targeting `>= 300` fills.

---

## 4\. Why We Rejected WebSocket Klines After Benchmarking

Our live dashboard reported \~`8.3s` total boundary-to-order latency (`~4.3s` wait \+ `~2.0s` quote \+ `~2.0s` place). The obvious intuition was: *"Replace REST kline polling with Binance WebSocket to shave seconds off latency."*

Before touching production code, we ran a 6-boundary sidecar benchmark (`ws_kline_bench.py`, 12 BTC+ETH samples) through the production proxy:

| Metric | WebSocket (`k.x == true`) | REST (Initial Poll) | Key Observation |
| :---- | ----: | ----: | :---- |
| P50 Arrival Delay | 1,400 ms | 265 ms | WS pushes on a \~2s cadence (\~1.40s after close) |
| P95 / Max Delay | 1,416 ms / 1,416 ms | 288 ms / 288 ms | 10/12 initial REST polls returned **unfinalized** close prices |
| Missed Boundaries | 2 / 12 (10:35 dropped) | 0 / 12 | Proxy long-lived WS dropped a boundary without firing reconnect |

**Result**: Final REST closes matched WS 10/10 once \~1.4s elapsed. Because the bot's existing wait window already cleared 1.4s—and the true latency bottleneck was CLI subprocess cold start \+ quote/place—**migrating klines to WebSocket saved zero latency while adding reconnect failure risk**. We kept REST and avoided days of unnecessary complexity.

---

## 5\. Production Hardening: The Silent Bugs That Kill Live Bots

Real 7x24 trading exposed subtle state and race-condition bugs that never appear in backtests:

1. **Post-Redeem `claimable` Double-Counting (`+5.88U` Ghost Equity)**: Immediately after auto-redemption, wallet USDT reflected the payout while the API's `claimable` endpoint still cached the old value. Summing `wallet + claimable` inflated `bankroll`. **Fix**: `resolve_bankroll()` trusts wallet-only after a confirmed redeem and only adds `claimable` on unredeemed positions.  
2. **Drawdown Peak Reset on Restart**: A naive startup reconciliation rule lowered `eq_peak_bal` whenever `eq_peak_bal > real_equity`. If a bot restarted during a 15% drawdown, that rule would silently reset the 25% hard-stop watermark to zero. **Fix**: High-water mark is strictly **rise-only** (`eq_peak_bal = max(eq_peak_bal, real_equity)`), locked down with a negative unit test.  
3. **Cancel-vs-Late-Fill Race**: A Taker order filled and won (`+2.36U`), but delayed fill reporting caused the bot to log `SKIP(0)`. **Fix**: Extended fill wait window and added a mandatory 3x post-cancel status re-check (`FILLED` / `filledShareQty > 0` routes directly to settlement).  
4. **SQLite Idempotency Key Collision**: Historical CSV logs reset `cycle_no` on restarts; keying `cycles` on `(account, cycle_no)` collapsed 510 historical cycles into 220 rows. **Fix**: Upgraded composite unique key to `UNIQUE(account, ts, cycle_no)` (with `ts=0` fallback preventing SQLite `NULL` uniqueness bypass), achieving lossless 510/510 ingestion and zero new rows on repeated imports.  
5. **Fail-Closed Security & Anti-Leak Governance**: Converted order locks and dashboard auth to Fail-Closed, centralized all credentials/paths into a zero-dependency `.env` loader (`config_env.py`), and added static unit tests asserting zero hardcoded paths or plaintext keys across tracked source files (**48/48 unit tests passing**).

---

## Closing Thought

In retail-scale automated trading, **microstructure awareness and defensive systems engineering** compound much faster than chasing exotic alpha signals. A simple, cross-asset-validated edge—protected by fee-accurate sizing, idempotent accounting, Fail-Closed risk guards, and empirical benchmarking—turns a fragile script into a reproducible engineering system.