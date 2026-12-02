# FX Trading Strategy Scanner

**A Python-based, read-only foreign exchange market scanner using MetaTrader 5, multi-timeframe technical analysis and automated market-data processing.**

## Project Overview

This project automates the identification of potential trading setups across 28 currency pairs using live market data from STARTRADER MetaTrader 5.

The scanner evaluates market structure across Daily, 4-hour and 1-hour timeframes, combining trend confirmation with exponential moving average (EMA) conditions.

The objective is to transform a rules-based trading strategy into a systematic, reproducible scanning process, reducing the need for manual chart analysis.

The system is strictly read-only and does not execute trades.

## Key Features

- **28 currency pairs:** Covers the major and cross-currency combinations of USD, EUR, GBP, JPY, CHF, CAD, AUD and NZD.
- **Multi-timeframe analysis:** Evaluates Daily, 4H and 1H market structure.
- **Market structure detection:** Identifies confirmed higher highs, higher lows, lower highs and lower lows.
- **Trend invalidation:** Monitors protected swing levels and wick breaches.
- **EMA-based filtering:** Evaluates EMA 20, 50 and 200 alignment alongside EMA 20 bounce conditions.
- **Live MT5 integration:** Retrieves market prices and historical candle data.
- **Automated data refreshing:** Requests updated historical candles before morning scans.
- **Scheduled execution:** Uses Windows Task Scheduler to automate scanning.
- **CSV reporting:** Records trend classifications, rejected pairs and qualifying setups.
- **Read-only safeguards:** No automated order placement, modification or cancellation.

## Trading Strategy

The scanner follows a two-stage process.

### Stage 1 — Night Scan

The Night Scanner examines Daily market structure across all 28 currency pairs.

An uptrend requires two confirmed higher highs and two confirmed higher lows. A downtrend requires two confirmed lower lows and two confirmed lower highs.

Swing confirmation uses consecutive candle closes, while breaks of protected swing levels invalidate the existing trend.

Pairs meeting the required Daily Phase 1 conditions are identified for further analysis.

### Stage 2 — Morning Scan

The Morning Scanner independently reassesses Daily market structure and evaluates the 4H and 1H timeframes.

For a potential setup:

1. The Daily trend must satisfy the required conditions.
2. Daily, 4H and 1H trends must agree.
3. The EMA 20, 50 and 200 must be correctly aligned.
4. A completed 1H candle must satisfy the EMA 20 bounce conditions.
5. The setup must remain valid under the market-structure invalidation rules.

Pairs that fail these conditions are rejected, with reasons recorded in the output.

## Technical Architecture

| File | Purpose |
|---|---|
| `scanner.py` | Core market-structure and EMA analysis |
| `night_scan.py` | Daily trend analysis and nightly reporting |
| `morning_scan.py` | Multi-timeframe confirmation and morning reporting |
| `mt5_readonly.py` | MT5 data retrieval and timestamp handling |
| `refresh_mt5_history.py` | Market-data history refresh and freshness checks |
| `run_morning_with_refresh.cmd` | Combined automated morning workflow |
| `historical_scan.py` | Historical strategy-condition analysis |
| `validate_fx_scanner.py` | Synthetic strategy-validation tests |
| `requirements.txt` | Python dependencies |

## Technologies Used

- Python
- MetaTrader 5 Python API
- pandas and NumPy
- Technical analysis and time-series processing
- Windows Task Scheduler
- CSV-based reporting
- Git and GitHub

## Installation and Execution

**Requirements:** Windows, Python 3.12, a connected MetaTrader 5 terminal and the Python dependencies listed in `requirements.txt`.

Install the dependencies:

`py -3.12 -m pip install -r requirements.txt`

Run a Night Scan:

`py -3.12 night_scan.py`

Run the Morning Scanner with historical data refreshing:

`run_morning_with_refresh.cmd`

Reports are generated locally in the `reports` directory.

The scanner requires access to an active MT5 terminal and does not run independently in the cloud.

## Testing and Current Status

The scanner has undergone synthetic rule-validation tests and live-data processing checks.

As of December 2026:

- All 28 currency pairs have been successfully processed in a complete morning scan.
- Automated history refreshing has recovered previously stale hourly data.
- A scheduled morning run completed with zero processing errors.
- Broker timestamp handling and completed-candle freshness checks have been tested.

**Strategy profitability has not been established.** Historical analysis and more comprehensive end-to-end validation remain areas for further development.

## Future Improvements

- Expand historical backtesting and strategy validation.
- Analyse setup frequency and subsequent price behaviour.
- Introduce more comprehensive diagnostic logging.
- Improve robustness during MT5 disconnections and market-data interruptions.
- Explore additional reporting and visualisation capabilities.

## Disclaimer

This project is intended for educational, research and technical portfolio purposes.

It does not provide financial advice or guarantee trading performance. The software does not automatically execute trades.
