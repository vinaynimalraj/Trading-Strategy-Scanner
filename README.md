# FX market-structure scanner — research prototype

This is a **manual-review screener**. It does not connect to a broker or place trades, and there is no claim that the strategy is profitable.

## Install and run

Install Python 3.10+ and pandas:

```bash
pip install pandas
python scanner.py --daily data/GBPUSD_D1.csv --h4 data/GBPUSD_H4.csv --h1 data/GBPUSD_H1.csv
python test_scanner.py
```

Each CSV must contain the column names:

```csv
timestamp,open,high,low,close
2026-01-02T22:00:00Z,1.2500,1.2540,1.2470,1.2520
```

The timestamp **must denote the candle close time** in UTC, not the opening time. Data should include *completed* candles only, in the same broker's time-zone convention across timeframes. For meaningful EMA results, preferably supply at least 500 hourly observations and a sufficiently long history on each of the other timeframes. Scan one currency pair at a time (or write an external loop over pair files).

## What it does

- Detect candidate highs and lows using the highest/lowest wick and two **consecutive** closes beyond the opposite wick.
- Replace a reference candle when an unconfirmed more extreme wick forms.
- Alternate confirmed swing highs and lows, compare them to the previous swing of the same type, and label HH, HL, LH, LL and equal levels.
- Establish an uptrend on two HH plus two HL labels in chronological alternation; reverse for a downtrend.
- Determine Phase 1 / Phase 2 from the last confirmed swing type in a confirmed trend.
- Invalidate the uptrend if any completed-input candle's low breaks the protected confirmed HL; mirror for downtrends.
- Also invalidate if a confirmed swing label violates the prevailing structure; after invalidation require a fresh trend sequence.
- Check daily Phase 1; align 4H and 1H overall trends; check 1H EMA 20/50/200 stacking; check most recently closed 1H candle for open/wick/close bounce against **its own completed-candle EMA20**.
- Print `SETUP`, `WATCHLIST`, or `NO_TRADE`, with details.

## Deliberate assumptions and limitations (verify against manually marked charts)

1. **Bootstrap:** The detector watches initial high and low candidates simultaneously, then alternates. If both candidate confirmations occur on the same bar, the first swing is ambiguous and skipped. The method of selecting the *first* reference candle has not been user-confirmed. Other pivot conventions could yield different swings.
2. **Phase transitions:** Last confirmed swing high means P2 in an uptrend, last confirmed swing low means P1; reversed for downtrend. If price reverses before swing confirmation, phase does not change yet.
3. **The protective-level rule is coded on available OHLC candle lows/highs.** When processing a CSV after the fact, it marks a wick break on that candle. A *live immediate* alert requires streaming intrabar quotes, an always-on process, and a careful time-of-day rule. This prototype is **not** live.
4. **Equality:** Exact equal swing extremes invalidate the prevailing trend, as discussed. In real data, decide whether to round to pip/tick size first.
5. **EMA implementation:** Uses close-price `ewm(span=N, adjust=False)`. EMA start-up, rounding, and candle boundaries might differ from TradingView or a broker.
6. **No time-window policy implemented:** You analyse Daily at 22:00 UK local time and lower timeframes in the morning. The code assumes its supplied CSVs are already filtered to the intended as-of cut-off. It does not perform London daylight-saving corrections or poll feeds.
7. **No historical backtester yet:** The code evaluates only the last completed 1H candle for a bounce. It does not estimate profitability, handle spreads/slippage, or evaluate overlapping alerts.
8. **After a failed trend, the scanner resets all swing comparison anchors** and waits for a *fresh* full sequence. This is deliberately strict, per the user's rule, but historical chart-marking should verify it.
9. **No trading or recommendations:** Output is technical-rule matching only, not a prediction of future prices.

## Next validation step

Take one or two weeks of manually annotated Daily/4H/1H charts (mark the reference candle, confirmation candles, protected swing, phase change, EMA bounce), and compare every event's timestamp against the scanner output. Fix any disagreement before considering a live data integration.

## New: D1-only night scanning (manual, read-only)

Keep STARTRADER MT5 open, connected, with **Disable algorithmic trading via external Python API** selected. Open Command Prompt in the `fx_scanner` directory and run:

```cmd
py -3.12 night_scan.py --symbols GBPUSD EURUSD USDJPY AUDUSD
```

This uses Vinay's established local MT5 path by default (override `--mt5-path` if it changes). It examines ONLY completed Daily candles, prints a short eligibility table, and saves `reports/night_scan_latest.csv`. It does not schedule itself or generate morning signals. The DAILY close time must be checked against the broker's timestamps before running at 10pm UK time. No trading API calls are present.

**Validation note:** The existing market-structure algorithm is a prototype with rules and edge cases to verify on annotated candles before trusting eligibility. A completed-candle scan cannot perform immediate intrabar invalidation; that needs a separate price monitor.

## V3: Morning scan

1. Leave STARTRADER MT5 open and logged in. Keep automatic execution disabled,
   especially **Disable algorithmic trading via external Python API** checked.
2. The previous night run `py -3.12 night_scan.py --symbols GBPUSD EURUSD USDJPY AUDUSD`.
3. In the morning, from this directory run `py -3.12 morning_scan.py`.
4. Read the simple statuses and `reports/morning_scan_latest.csv`.

The morning scanner only processes YES rows from `reports/night_scan_latest.csv`.
If the night scan has no qualifying pairs, morning scan reports NOT_SHORTLISTED
for each and never invents a trade signal. It rechecks completed Daily candles,
4H and 1H structure, and 1H EMA stack and bounce for shortlisted pairs.

**Important limitations:** Strategy swing-point classification is a research
prototype, not fully manually validated. This is a *one-time* scan, not a
continuous watcher. It checks one current live quote for the protected level,
not all intrabar ticks since the last D1 close: transient breaches might be
missed. The program rejects stale 1H readings rather than showing a stale
setup. The 10 pm UK routine is not automatically scheduled, and STARTRADER
Daily candle boundaries require further verification. No order functions are
included. Do not use the output alone to trade a live account.
