"""Diagnose and request fresh H1/H4 chart history for 28 STARTRADER pairs.

Read-only: does not place, amend, close or calculate any trade orders.
This is an experiment to see whether explicit Python history requests can warm
MT5's local timeseries cache without opening individual charts manually.
It never declares stale bars current just by shifting their clock.
"""
import csv
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import MetaTrader5 as mt5
from night_scan import DEFAULT_MT5_PATH, DEFAULT_SYMBOLS

TIMEFRAMES = {'H1': (mt5.TIMEFRAME_H1, timedelta(hours=1)),
              'H4': (mt5.TIMEFRAME_H4, timedelta(hours=4))}
REPORT = Path('reports/mt5_history_refresh_check.csv')


def find_tick_clock_offset(symbol, now):
    """Identify a plausible UTC offset using a FRESH tick, never old bars."""
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise RuntimeError('Quote unavailable')
    raw_tick = datetime.fromtimestamp(int(tick.time), timezone.utc)
    candidates = []
    for hours in range(5):
        age = (now - (raw_tick - timedelta(hours=hours))).total_seconds()
        if -60 <= age <= 180:
            candidates.append((abs(age), hours, age))
    if not candidates:
        raise RuntimeError(f'Quote stale or clock ambiguous: {raw_tick.isoformat()}')
    _, hours, age = min(candidates)
    return timedelta(hours=hours), round(age, 1)


def current_candle_open(symbol, timeframe):
    bars = mt5.copy_rates_from_pos(symbol, timeframe, 0, 1)
    if bars is None or len(bars) != 1:
        return None
    return datetime.fromtimestamp(int(bars[-1]['time']), timezone.utc)


def freshness(raw_open, offset, now, duration):
    if raw_open is None:
        return 'MISSING', ''
    age = (now - (raw_open - offset)).total_seconds()
    # Allow up to ten minutes of connection/rollover delay. Do not accept
    # a bar older than one full timeframe, or a date in the far future.
    status = 'FRESH' if -60 <= age <= duration.total_seconds() + 600 else 'STALE'
    return status, f'{age/60:.1f}'


def request_recent_history(symbol, timeframe, now):
    """Make small, bounded requests intended to initiate MT5 history sync."""
    end = now + timedelta(hours=6)  # Includes broker +2/+3/+4 raw times.
    start = now - timedelta(days=3)
    # The API may return a stale local cache. That is why we check again.
    mt5.copy_rates_range(symbol, timeframe, start, end)
    mt5.copy_rates_from(symbol, timeframe, end, 12)


def main():
    if not mt5.initialize(path=DEFAULT_MT5_PATH):
        raise SystemExit(f'MT5 not connected: {mt5.last_error()}')
    rows = []
    try:
        terminal = mt5.terminal_info()
        if terminal is None or not terminal.connected:
            raise RuntimeError('MT5 is not connected to the broker')
        if not terminal.tradeapi_disabled:
            raise RuntimeError('STOP: Disable external Python API trading in MT5 first')
        print('READ-ONLY MT5 HISTORY REFRESH CHECK — NO ORDERS PLACED')
        print('Requesting small H1/H4 history windows for all 28 currency pairs.\n')
        for symbol in DEFAULT_SYMBOLS:
            row = {'symbol': symbol, 'status': '', 'clock_offset_h': '',
                   'tick_age_seconds': '', 'h1_before': '', 'h1_after': '',
                   'h1_before_status': '', 'h1_after_status': '',
                   'h4_before': '', 'h4_after': '',
                   'h4_before_status': '', 'h4_after_status': '',
                   'error': ''}
            try:
                if not mt5.symbol_select(symbol, True):
                    raise RuntimeError(f'Cannot select symbol: {mt5.last_error()}')
                now = datetime.now(timezone.utc)
                offset, quote_age = find_tick_clock_offset(symbol, now)
                row['clock_offset_h'] = int(offset.total_seconds() / 3600)
                row['tick_age_seconds'] = quote_age
                for name, (tf, duration) in TIMEFRAMES.items():
                    raw_before = current_candle_open(symbol, tf)
                    before, _ = freshness(raw_before, offset, now, duration)
                    row[f'{name.lower()}_before'] = raw_before.isoformat() if raw_before else ''
                    row[f'{name.lower()}_before_status'] = before
                    if before != 'FRESH':
                        request_recent_history(symbol, tf, now)
                        time.sleep(0.35)  # Give terminal an opportunity to sync.
                        # One additional modest request, not an unbounded loop.
                        request_recent_history(symbol, tf, now)
                    raw_after = current_candle_open(symbol, tf)
                    after, _ = freshness(raw_after, offset, datetime.now(timezone.utc), duration)
                    row[f'{name.lower()}_after'] = raw_after.isoformat() if raw_after else ''
                    row[f'{name.lower()}_after_status'] = after
                row['status'] = 'BOTH_FRESH' if (row['h1_after_status'] == 'FRESH' and
                                                  row['h4_after_status'] == 'FRESH') else 'STILL_STALE'
            except Exception as ex:
                row['status'], row['error'] = 'ERROR', str(ex)
            rows.append(row)
            print(f"{symbol:8} H1 {row['h1_before_status'] or '-':>7} -> {row['h1_after_status'] or '-':<7}"
                  f" H4 {row['h4_before_status'] or '-':>7} -> {row['h4_after_status'] or '-':<7}"
                  f" {row['status']}")
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        with REPORT.open('w', newline='', encoding='utf-8') as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        print(f'\nSaved report: {REPORT.resolve()}')
        print('Current H1 fresh:', sum(r['h1_after_status'] == 'FRESH' for r in rows), '/ 28')
        print('Current H4 fresh:', sum(r['h4_after_status'] == 'FRESH' for r in rows), '/ 28')
        print('NO ORDERS PLACED. Results are data diagnostics, NOT trade signals.')
    finally:
        mt5.shutdown()


if __name__ == '__main__':
    main()
