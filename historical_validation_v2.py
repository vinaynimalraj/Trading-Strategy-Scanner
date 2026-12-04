"""Historical Validation v2 for the read-only FX Trading Strategy Scanner.

Purpose: audit signal filters and diagnostic reasons, NOT performance or trade fills.
This file does not import MetaTrader5, connect to a broker, or submit orders.
It imports scanner.py and uses its existing market-structure and EMA rules unchanged.

Expected export: mt5_export_v2.py CSVs containing
    timestamp,bar_open_utc,open,high,low,close
where `timestamp` is the next *available* bar's opening stamp (a conservative
availability marker), NOT the opening of the bar in that row.

IMPORTANT TIME ASSUMPTION: STARTRADER broker chart times seen in February/November
2025/26 appear to be server wall-clock times tagged '+00:00' by the exporter.
By default, interpret them as Europe/Helsinki wall-clock (UTC+2/+3 DST) before
calculating UK session times. This is a HYPOTHESIS, not a verified broker policy.
Use --clock-mode already-utc only if your export timestamps really represent UTC.
DST boundary results need further spot-checks against MT5.

Historical limitations:
- Only completed bars are visible; no forming-bar wick or live tick checking.
- No live fills, spread, slippage, exit rules, profitability or trade execution.
- Uses 1,500 most recent completed candles per timeframe by default.
- Nightly state is recorded for comparison but the morning Daily is independently
  assessed, as in the latest live morning_scan.py (night eligibility is NOT a gate).
- Historical checks sample the completed H1 candles at 08:00-12:59 UK by default;
  actual scheduled-task latency can differ.
- Long data gaps are detected and the model will not bridge across them.

Run from the fx_scanner folder:
    py -3.12 historical_validation_v2.py --symbols GBPUSD
    py -3.12 historical_validation_v2.py

Files written (without overwriting the original audit):
    reports/historical_v2_details.csv
    reports/historical_v2_summary.csv
    reports/historical_v2_chart_checks.csv
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
from scanner import analyse_structure, ema_bounce, load_candles

DEFAULT_SYMBOLS = ('GBPUSD', 'EURUSD', 'USDJPY', 'AUDUSD')
OUTPUT_FIELDS = [
    'symbol', 'asof_utc', 'asof_uk', 'night_check_uk',
    'night_d1_available_utc', 'morning_d1_available_utc',
    'h4_available_utc', 'h1_available_utc',
    'night_d1_trend', 'night_d1_phase', 'morning_d1_trend', 'morning_d1_phase',
    'morning_d1_protected_price', 'morning_d1_last_swing_label',
    'morning_d1_last_swing_confirmed_utc', 'morning_d1_recent_swings',
    'morning_d1_invalidation_reason',
    'h4_trend', 'h4_phase', 'h4_protected_price', 'h4_last_swing_label',
    'h4_last_swing_confirmed_utc', 'h4_recent_swings',
    'h4_invalidated', 'h4_invalidation_reason',
    'h1_trend', 'h1_phase', 'h1_protected_price', 'h1_last_swing_label',
    'h1_last_swing_confirmed_utc', 'h1_recent_swings',
    'h1_invalidated', 'h1_invalidation_reason',
    'night_daily_ok', 'morning_daily_ok', 'both_daily_ok', 'h4_aligned', 'h1_aligned',
    'ema20', 'ema50', 'ema200', 'ema_stacked', 'ema_bounce',
    'status', 'reason',
]


def _localise_series(labels: pd.Series, clock_mode: str, broker_zone: str) -> pd.Series:
    parsed = pd.to_datetime(labels, utc=True, errors='raise')
    if parsed.isna().any():
        raise ValueError('Missing date in export')
    if clock_mode == 'already-utc':
        return parsed
    # The exporter marked server wall-time with a UTC suffix, so remove the
    # incorrect timezone label and reinterpret it in the *assumed* broker zone.
    # Strict ambiguous/nonexistent checks deliberately reject unsafe DST labels.
    return parsed.dt.tz_localize(None).dt.tz_localize(
        broker_zone, ambiguous='raise', nonexistent='raise').dt.tz_convert('UTC')


def load_export(path: Path, tf: str, clock_mode: str, broker_zone: str):
    if not path.is_file():
        raise FileNotFoundError(f'Missing: {path}; export {tf} using mt5_export_v2.py')
    raw = pd.read_csv(path)
    required = {'timestamp', 'bar_open_utc', 'open', 'high', 'low', 'close'}
    if not required.issubset(raw.columns):
        raise ValueError(f'{path}: requires exporter columns {sorted(required)}')
    if raw['timestamp'].duplicated().any() or raw['bar_open_utc'].duplicated().any():
        raise ValueError(f'{path}: duplicate candle times')
    # Validate OHLC and sort by availability using the exact core loader.
    frame = load_candles(path)
    raw = raw.sort_values('timestamp').reset_index(drop=True)
    if len(raw) != len(frame):
        raise ValueError(f'{path}: input length changed unexpectedly')
    frame['timestamp'] = _localise_series(raw['timestamp'], clock_mode, broker_zone)
    frame['bar_open_utc'] = _localise_series(raw['bar_open_utc'], clock_mode, broker_zone)
    if not frame['timestamp'].is_monotonic_increasing or frame['timestamp'].duplicated().any():
        raise ValueError(f'{path}: availability times invalid after timezone correction')
    if not frame['bar_open_utc'].is_monotonic_increasing:
        raise ValueError(f'{path}: bar opening times invalid after timezone correction')
    if not (frame['bar_open_utc'] < frame['timestamp']).all():
        raise ValueError(f'{path}: export contains a candle available before it opened')
    # Exporter says every completed candle becomes observable no earlier than
    # the *next* bar's opening. Verify that relationship where next row exists.
    if len(frame) > 1 and not (
        frame['timestamp'].iloc[:-1].reset_index(drop=True)
        == frame['bar_open_utc'].iloc[1:].reset_index(drop=True)
    ).all():
        raise ValueError(f'{path}: availability times differ from subsequent bar opens')
    # Don't let a multi-month/year data hole silently connect swing states.
    gap_days = 14 if tf == 'D1' else 7
    breaks = frame['bar_open_utc'].diff().gt(pd.Timedelta(days=gap_days)).fillna(False)
    frame['_segment'] = breaks.cumsum().astype('int64')
    group_starts = frame.groupby('_segment').head(1).index.to_list()
    segment_starts = [0] * len(frame)
    for i, start in enumerate(group_starts):
        end = group_starts[i + 1] if i + 1 < len(group_starts) else len(frame)
        segment_starts[start:end] = [start] * (end-start)
    return frame, segment_starts, int(breaks.sum())


def latest_night(local: pd.Timestamp, night_hour: int, night_minute: int) -> pd.Timestamp:
    uk = ZoneInfo('Europe/London')
    hhmm = time(night_hour, night_minute)
    candidate = pd.Timestamp(datetime.combine(local.date(), hhmm), tz=uk)
    # The comparison is strict: a night scan at precisely the morning candle's
    # availability time could not have completed before the candle became known.
    if candidate >= local:
        candidate = pd.Timestamp(datetime.combine(local.date() - timedelta(days=1), hhmm), tz=uk)
    return candidate


def _last_label(state):
    return state.swings[-1].label if state.swings else ''


def _last_confirmed(state):
    return state.swings[-1].confirmed_time if state.swings else ''


def _recent_swings(state):
    # The timestamp here is a *confirmation availability marker*, not the
    # historical swing wick time; it is causal under the export convention.
    return '; '.join(f'{s.kind}:{s.label or "initial"}({s.price})@{s.confirmed_time}'
                     for s in state.swings[-4:])


def audit_symbol(symbol: str, data: dict, starts: dict, window: int,
                 morning_start: int, morning_end: int, night_hour: int, night_minute: int):
    d1, h4, h1 = data['D1'], data['H4'], data['H1']
    cache = {'D1': {}, 'H4': {}}

    def at(tf: str, n: int):
        frame = data[tf]
        if n <= 0:
            return None
        start = max(0, n-window, starts[tf][n-1])
        if n-start < 200:
            return None
        if tf == 'H1':
            return analyse_structure(frame.iloc[start:n])
        if n not in cache[tf]:
            cache[tf][n] = analyse_structure(frame.iloc[start:n])
        return cache[tf][n]

    output = []
    skip_not_enough = 0
    for i, instant in enumerate(h1['timestamp']):
        local = instant.tz_convert('Europe/London')
        if local.weekday() >= 5 or not (morning_start <= local.hour < morning_end):
            continue
        night = latest_night(local, night_hour, night_minute)
        night_utc = night.tz_convert('UTC')
        di_n = int(d1['timestamp'].searchsorted(night_utc, side='right'))
        di_now = int(d1['timestamp'].searchsorted(instant, side='right'))
        hi = int(h4['timestamp'].searchsorted(instant, side='right'))
        h1_n = i + 1
        states = [at('D1', di_n), at('D1', di_now), at('H4', hi), at('H1', h1_n)]
        if any(s is None for s in states):
            skip_not_enough += 1
            continue
        night_d, morning_d, four, one = states
        # Explicit causal invariants for every historical decision.
        for frame, n, cutoff in ((d1,di_n,night_utc),(d1,di_now,instant),
                                  (h4,hi,instant),(h1,h1_n,instant)):
            if frame['timestamp'].iloc[n-1] > cutoff:
                raise AssertionError('Future candle leaked into historical decision')
            if n < len(frame) and frame['timestamp'].iloc[n] <= cutoff:
                raise AssertionError('Historical replay excluded an available candle')
        night_ok = night_d.trend in ('up', 'down') and night_d.phase == 'phase_1'
        # IMPORTANT: the CURRENT live morning scanner independently rechecks
        # Daily and does NOT gate candidates using the previous night's YES/NO.
        day_ok = bool(morning_d.trend in ('up', 'down') and morning_d.phase == 'phase_1')
        both_daily_ok = bool(night_ok and day_ok and morning_d.trend == night_d.trend)
        h4_ok = bool(day_ok and four.trend == morning_d.trend)
        h1_ok = bool(h4_ok and one.trend == morning_d.trend)
        ema = ema_bounce(h1.iloc[max(starts['H1'][i],h1_n-window):h1_n],morning_d.trend) if h1_ok else {}
        if not day_ok:
            status, reason = 'MORNING_DAILY_FAIL', 'Morning Daily not confirmed Phase 1'
        elif not h4_ok:
            status, reason = 'H4_MISMATCH', '4H does not confirm morning Daily direction'
        elif not h1_ok:
            status, reason = 'H1_MISMATCH', '1H does not confirm morning Daily direction'
        elif not ema.get('stacked', False):
            status, reason = 'EMA_STACK_FAIL', '1H EMA20/50/200 not correctly stacked'
        elif ema.get('bounce', False):
            status, reason = 'SETUP', 'Completed 1H EMA20 bounce with all filters met'
        else:
            status, reason = 'WATCHLIST', 'Trend and EMAs aligned; no completed H1 bounce'
        output.append({
            'symbol': symbol, 'asof_utc': instant.isoformat(), 'asof_uk': local.isoformat(),
            'night_check_uk': night.isoformat(),
            'night_d1_available_utc': d1['timestamp'].iloc[di_n-1].isoformat(),
            'morning_d1_available_utc': d1['timestamp'].iloc[di_now-1].isoformat(),
            'h4_available_utc': h4['timestamp'].iloc[hi-1].isoformat(),
            'h1_available_utc': h1['timestamp'].iloc[i].isoformat(),
            'night_d1_trend': night_d.trend, 'night_d1_phase': night_d.phase,
            'morning_d1_trend': morning_d.trend, 'morning_d1_phase': morning_d.phase,
            'morning_d1_protected_price': morning_d.protected_price,
            'morning_d1_last_swing_label': _last_label(morning_d),
            'morning_d1_last_swing_confirmed_utc': _last_confirmed(morning_d),
            'morning_d1_recent_swings': _recent_swings(morning_d),
            'morning_d1_invalidation_reason': morning_d.invalidation_reason,
            'h4_trend': four.trend, 'h4_phase': four.phase,
            'h4_protected_price': four.protected_price,
            'h4_last_swing_label': _last_label(four),
            'h4_last_swing_confirmed_utc': _last_confirmed(four),
            'h4_recent_swings': _recent_swings(four),
            'h4_invalidated': four.invalidated,
            'h4_invalidation_reason': four.invalidation_reason,
            'h1_trend': one.trend, 'h1_phase': one.phase,
            'h1_protected_price': one.protected_price,
            'h1_last_swing_label': _last_label(one),
            'h1_last_swing_confirmed_utc': _last_confirmed(one),
            'h1_recent_swings': _recent_swings(one),
            'h1_invalidated': one.invalidated,
            'h1_invalidation_reason': one.invalidation_reason,
            'night_daily_ok': night_ok, 'morning_daily_ok': day_ok,
            'both_daily_ok': both_daily_ok, 'h4_aligned': h4_ok, 'h1_aligned': h1_ok,
            'ema20': ema.get('ema20'), 'ema50': ema.get('ema50'),
            'ema200': ema.get('ema200'), 'ema_stacked': ema.get('stacked',False),
            'ema_bounce': ema.get('bounce',False),
            'status': status, 'reason': reason,
        })
    return output, skip_not_enough


def build_chart_check(symbol: str, h4: pd.DataFrame):
    # A user independently verified this H4 candle in the MT5 Data Window:
    # 2025-02-19 12:00 SERVER TIME, low 1.25747, O/H/C as shown.
    if symbol != 'GBPUSD':
        return None
    match = h4.loc[(h4['open'].sub(1.26039).abs() < 1e-6) &
                   (h4['low'].sub(1.25747).abs() < 1e-6) &
                   (h4['high'].sub(1.26051).abs() < 1e-6) &
                   (h4['close'].sub(1.25906).abs() < 1e-6)]
    found = len(match) == 1
    return {
        'symbol': symbol, 'chart_date_broker': '2025-02-19 12:00',
        'expected_ohlc': '1.26039 / 1.26051 / 1.25747 / 1.25906',
        'found_exact_price_candle': found,
        'normalised_open_utc': match['bar_open_utc'].iloc[0].isoformat() if found else '',
        'normalised_available_utc': match['timestamp'].iloc[0].isoformat() if found else '',
        'note': ('Prices match broker screenshot; timezone interpretation remains an assumption'
                 if found else 'Candle not found, check export version'),
    }


def _write_csv(path: Path, rows: list[dict], fields: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--symbols', nargs='+', default=list(DEFAULT_SYMBOLS),
                   help='Forex symbols; default GBPUSD EURUSD USDJPY AUDUSD')
    p.add_argument('--data-dir', default='data')
    p.add_argument('--out-dir', default='reports')
    p.add_argument('--clock-mode', choices=['server-wall-clock','already-utc'],
                   default='server-wall-clock')
    p.add_argument('--server-timezone', default='Europe/Helsinki',
                   help='ASSUMED broker DST zone, to be independently checked')
    p.add_argument('--window',type=int,default=1500)
    p.add_argument('--start-hour',type=int,default=8,help='UK morning first hour (inclusive)')
    p.add_argument('--end-hour',type=int,default=13,help='UK morning last hour (exclusive)')
    p.add_argument('--night-hour',type=int,default=22)
    p.add_argument('--night-minute',type=int,default=10)
    a = p.parse_args()
    if a.window < 200:
        p.error('--window must be >=200')
    if not 0 <= a.start_hour < a.end_hour <= 24:
        p.error('--start-hour/--end-hour must be inside 0..24 and start < end')
    if not 0 <= a.night_hour < 24 or not 0 <= a.night_minute < 60:
        p.error('Night time out of range')
    try:
        ZoneInfo(a.server_timezone)
    except ZoneInfoNotFoundError:
        if a.clock_mode == 'server-wall-clock':
            p.error('Broker timezone unavailable; install tzdata: py -3.12 -m pip install tzdata')
    data_dir, out_dir = Path(a.data_dir), Path(a.out_dir)
    symbols = tuple(dict.fromkeys(map(str.upper, a.symbols)))
    missing = [str(data_dir / f'{symbol}_{tf}.csv') for symbol in symbols
               for tf in ('D1','H4','H1')
               if not (data_dir / f'{symbol}_{tf}.csv').is_file()]
    if missing:
        p.error('Missing historical CSVs: ' + ', '.join(missing) +
                '. To run only one exported pair, use --symbols GBPUSD')
    all_rows, summary, checks = [], [], []
    print('HISTORICAL VALIDATION V2 - READ ONLY / NO MT5 / NO ORDERS')
    print(f'Clock mode: {a.clock_mode}; assumed broker zone: {a.server_timezone}; window: {a.window}')
    print('WARNING: Broker daylight-saving convention is unverified historically.')
    print(f'UK morning observation hours: {a.start_hour:02d}:00 to {a.end_hour-1:02d}:59')
    for symbol in symbols:
        print(f'Analysing {symbol}...', flush=True)
        frames, starts, breaks = {}, {}, {}
        for tf in ('D1','H4','H1'):
            frames[tf], starts[tf], breaks[tf] = load_export(
                data_dir / f'{symbol}_{tf}.csv',tf,a.clock_mode,a.server_timezone)
        rows, skips = audit_symbol(symbol, frames, starts, a.window, a.start_hour,
                                   a.end_hour, a.night_hour,a.night_minute)
        all_rows.extend(rows)
        counts = pd.Series([r['status'] for r in rows]).value_counts() if rows else pd.Series(dtype=int)
        nightly = sum(r['night_daily_ok'] for r in rows)
        morning = sum(r['morning_daily_ok'] for r in rows)
        both_daily = sum(r['both_daily_ok'] for r in rows)
        h4_match = sum(r['h4_aligned'] for r in rows)
        h1_match = sum(r['h1_aligned'] for r in rows)
        item = {
            'symbol':symbol,'morning_observations':len(rows),
            'skipped_insufficient_history':skips,
            'night_daily_pass':nightly,'morning_daily_pass':morning,
            'both_daily_pass':both_daily,
            'daily_plus_h4_pass':h4_match,'daily_h4_h1_pass':h1_match,
            'ema_watchlist':int(counts.get('WATCHLIST',0)),
            'full_setups':int(counts.get('SETUP',0)),
            'night_daily_fail':int(counts.get('NIGHT_DAILY_FAIL',0)),
            'morning_daily_fail':int(counts.get('MORNING_DAILY_FAIL',0)),
            'h4_mismatch':int(counts.get('H4_MISMATCH',0)),
            'h1_mismatch':int(counts.get('H1_MISMATCH',0)),
            'ema_stack_fail':int(counts.get('EMA_STACK_FAIL',0)),
            'daily_large_gaps':breaks['D1'],'h4_large_gaps':breaks['H4'],
            'h1_large_gaps':breaks['H1'],
            'first_asof_uk':rows[0]['asof_uk'] if rows else '',
            'last_asof_uk':rows[-1]['asof_uk'] if rows else '',
            'clock_mode':a.clock_mode,'assumed_broker_zone':a.server_timezone,
        }
        summary.append(item)
        check = build_chart_check(symbol, frames['H4'])
        if check:
            checks.append(check)
            if not check['found_exact_price_candle']:
                print('WARNING: GBPUSD February 2025 MT5 chart candle not located in export')
        print(f'{symbol}: {len(rows)} observations | Morning Daily {morning} | '
              f'Both Daily {both_daily} | Daily+H4 {h4_match} | all trends {h1_match} | setups {item["full_setups"]}')
        if any(breaks.values()):
            print(f'  Export history gaps over threshold (D1/H4/H1): '
                  f'{breaks["D1"]}/{breaks["H4"]}/{breaks["H1"]}')
    _write_csv(out_dir/'historical_v2_details.csv',all_rows,OUTPUT_FIELDS)
    _write_csv(out_dir/'historical_v2_summary.csv',summary,list(summary[0]))
    _write_csv(out_dir/'historical_v2_chart_checks.csv',checks,
               ['symbol','chart_date_broker','expected_ohlc','found_exact_price_candle',
                'normalised_open_utc','normalised_available_utc','note'])
    print(f'Saved: {out_dir / "historical_v2_summary.csv"}')
    print(f'Saved: {out_dir / "historical_v2_details.csv"}')
    print(f'Saved: {out_dir / "historical_v2_chart_checks.csv"}')
    print('NO trading results calculated. No live scanner or strategy code modified.')


if __name__ == '__main__':
    main()
