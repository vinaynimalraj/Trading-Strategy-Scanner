"""Historical Validation v2.1: event-level 4H trend diagnostics (READ ONLY).

Uses the already-created v2 details CSV and the H4 price export. It does NOT
connect to MetaTrader 5, change scanner.py, or submit any orders.

Goals:
  - Identify the candle on which each 4H trend confirmation/invalidation occurred.
  - Distinguish a single old invalidation from its repeated presence in morning rows.
  - Count 1H agreement with Daily independently of the 4H qualification gate.
  - Check that event tracing reproduces scanner.analyse_structure exactly.

Important historical limitations: 4H and H1 are *completed-bar* observations,
not live forming-candle wick events. The v2 exporter timestamp convention and
assumed Europe/Helsinki broker timezone are inherited, not independently proven.
Event lists are sampled from rolling 1,500-bar H4 replays of Daily-qualified
mornings; they are not a complete broker-wide log of every historical event.

Run from the fx_scanner folder (once v2 has completed):
    py -3.12 historical_validation_v21.py --symbol GBPUSD

Requires:
  scanner.py, historical_validation_v2.py
  data/GBPUSD_H4.csv
  reports/historical_v2_details.csv

Writes:
  reports/historical_v21_summary.csv
  reports/historical_v21_candidates.csv
  reports/historical_v21_events.csv
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import scanner
from historical_validation_v2 import load_export


CANDIDATE_FIELDS = [
    'symbol','asof_utc','asof_uk','morning_d1_trend','morning_daily_ok',
    'h4_available_utc','h4_trend','h4_phase','h4_invalidation_reason',
    'h4_last_invalidated_utc','h4_last_invalidated_trigger',
    'h4_last_invalidated_direction','h4_last_invalidated_price',
    'h4_last_invalidated_protected_price','h4_bars_since_invalidation',
    'h4_last_trend_confirmed_utc','h4_bars_since_confirmation',
    'h1_trend','h1_matches_daily_independent','v2_status',
]
EVENT_FIELDS = [
    'symbol','event_time_utc','event_type','trigger','direction_before',
    'direction_after','reason','price','protected_price','swing_label',
    'first_observed_asof_utc','last_observed_asof_utc',
    'distinct_h4_snapshots_observed',
]
SUMMARY_FIELDS = [
    'symbol','morning_observations_total','morning_daily_qualified_rows',
    'unique_daily_qualified_dates','unique_h4_snapshots_replayed',
    'h4_matches_daily_rows','h4_no_trend_rows','h4_opposite_direction_rows',
    'h1_matches_daily_independently_rows',
    'h1_opposite_direction_rows','h1_no_trend_rows',
    'unique_h4_invalidation_events_seen','unique_h4_confirmation_events_seen',
    'unique_last_invalidation_events_explaining_rejected_rows',
    'invalidated_by_wick_rows','invalidated_by_swing_rows',
    'clock_mode','broker_time_zone_assumption',
]


def _event(time, kind, trigger='', before='', after='', reason='', price='',
           protected='', swing_label='', index=-1):
    return {'event_time_utc': time, 'event_type': kind, 'trigger': trigger,
            'direction_before': before, 'direction_after': after,
            'reason': reason, 'price': price, 'protected_price': protected,
            'swing_label': swing_label, '_bar_index': index}


def trace_structure(frame: pd.DataFrame):
    """Trace the exact scanner state machine, using its existing swing helpers.

    The control flow mirrors scanner.analyse_structure. If it ever diverges,
    the caller aborts instead of publishing misleading event timestamps.
    """
    s = scanner.MarketState()
    events = []
    for index, r in enumerate(frame.itertuples(index=False)):
        stamp = r.timestamp.isoformat()
        # Protected-level wick checks are intentionally performed first.
        if s.trend == 'up' and s.protected_price is not None and r.low < s.protected_price:
            events.append(_event(stamp, 'TREND_INVALIDATED', 'WICK_BREACH',
                'up', 'none', f'Low {r.low} breached protected HL {s.protected_price}',
                float(r.low), s.protected_price, index=index))
            s.clear_after_invalidation(events[-1]['reason'])
        elif s.trend == 'down' and s.protected_price is not None and r.high > s.protected_price:
            events.append(_event(stamp, 'TREND_INVALIDATED', 'WICK_BREACH',
                'down', 'none', f'High {r.high} breached protected LH {s.protected_price}',
                float(r.high), s.protected_price, index=index))
            s.clear_after_invalidation(events[-1]['reason'])

        if s.seek in ('both','high'):
            s.candidate_high, got_high = scanner._advance_candidate('high', s.candidate_high, r)
        else:
            got_high = False
        if s.seek in ('both','low'):
            s.candidate_low, got_low = scanner._advance_candidate('low', s.candidate_low, r)
        else:
            got_low = False
        if got_high and got_low:
            continue
        if got_high or got_low:
            kind = 'high' if got_high else 'low'
            candidate = s.candidate_high if got_high else s.candidate_low
            direction_before = s.trend
            protected_before = s.protected_price
            swing_price = float(candidate['price'])
            accepted = scanner._record_swing(s, kind, candidate, stamp)
            if accepted:
                swing = s.swings[-1]
                events.append(_event(stamp, 'SWING_CONFIRMED', kind.upper(),
                    direction_before, s.trend, '', swing_price,
                    s.protected_price if s.protected_price is not None else '',
                    swing.label, index))
                if direction_before != s.trend and s.trend in ('up','down'):
                    events.append(_event(stamp, 'TREND_CONFIRMED', 'SWING_PATTERN',
                        direction_before, s.trend, f'Four-swing pattern confirms {s.trend}',
                        swing_price, s.protected_price if s.protected_price is not None else '',
                        swing.label, index))
                if got_high:
                    s.seek, s.candidate_high, s.candidate_low = (
                        'low', None, scanner._new_candidate('low', r))
                else:
                    s.seek, s.candidate_low, s.candidate_high = (
                        'high', None, scanner._new_candidate('high', r))
            else:
                events.append(_event(stamp, 'TREND_INVALIDATED', 'CONFIRMED_SWING',
                    direction_before, 'none', s.invalidation_reason,
                    swing_price, protected_before if protected_before is not None else '',
                    '', index))
    return s, events


def event_key(event):
    # Event time + trigger + prices identify an event independently of the
    # number of times the same 1,500-bar window is replayed.
    return (event['event_time_utc'], event['event_type'],event['trigger'],
            event['direction_before'], event['direction_after'],
            event['reason'],str(event['price']),str(event['protected_price']),
            event['swing_label'])


def same_state(expected, actual):
    # Compare the complete dataclass state: candidate swing streaks as well as
    # the headline trend/invalidation fields.
    return expected == actual


def flag(value):
    return str(value).strip().lower() in ('true','1','yes')


def nonempty(value):
    return '' if pd.isna(value) else str(value)


def write_rows(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def diagnose(symbol: str, details_path: Path, h4_path: Path, out_dir: Path,
             clock_mode: str, server_timezone: str, window: int):
    if not details_path.is_file():
        raise FileNotFoundError(f'Missing {details_path}; run historical_validation_v2.py first')
    detail = pd.read_csv(details_path, dtype=str, keep_default_na=False)
    needed = {'symbol','asof_utc','asof_uk','morning_daily_ok',
              'morning_d1_trend','h4_trend','h4_phase','h4_invalidation_reason',
              'h1_trend','status','h4_available_utc'}
    if not needed.issubset(detail.columns):
        raise ValueError(f'v2 details missing columns: {sorted(needed-set(detail.columns))}')
    detail = detail[detail.symbol.str.upper() == symbol].copy()
    if detail.empty:
        raise ValueError(f'No {symbol} rows in {details_path}; run v2 for this symbol')
    detail['asof_dt'] = pd.to_datetime(detail['asof_utc'], utc=True, errors='raise')
    if detail['asof_dt'].duplicated().any():
        raise ValueError('Repeated decision time in historical_v2_details.csv')
    detail = detail.sort_values('asof_dt').reset_index(drop=True)
    candidates = detail[detail['morning_daily_ok'].map(flag)].copy()
    h4, starts, gaps = load_export(h4_path, 'H4', clock_mode, server_timezone)
    # Different clock settings must not silently be mixed with the v2 detail CSV.
    if not candidates.empty:
        cutoffs = candidates['asof_dt'].map(
            lambda t: int(h4['timestamp'].searchsorted(t, side='right')))
        positions = sorted(set(int(v) for v in cutoffs))
    else:
        positions = []
    by_position = {}
    asof_by_position = defaultdict(list)
    for rec in candidates.to_dict('records'):
        asof_by_position[int(h4['timestamp'].searchsorted(rec['asof_dt'], side='right'))].append(rec['asof_dt'])
    unique_events = {}
    counts = defaultdict(set)
    for pos in positions:
        if pos < 200:
            raise ValueError('Insufficient H4 history for a v2 qualified morning')
        start = max(0, pos-window, starts[pos-1])
        if pos-start < 200:
            raise ValueError('H4 segment shorter than 200 bars at qualified morning')
        slice_ = h4.iloc[start:pos]
        actual, events = trace_structure(slice_)
        expected = scanner.analyse_structure(slice_)
        if not same_state(expected, actual):
            raise AssertionError('Event tracer does not match scanner.analyse_structure; no report saved')
        if slice_['timestamp'].iloc[-1] > candidates['asof_dt'].max():
            raise AssertionError('Unexpected candle time beyond candidate dates')
        recent = {kind: next((e for e in reversed(events) if e['event_type'] == kind), None)
                  for kind in ('TREND_INVALIDATED','TREND_CONFIRMED')}
        by_position[pos] = (start, actual, recent)
        # Record all event occurrences as distinct candle-level events; a
        # single event replayed by 50 mornings remains one row in the event CSV.
        for e in events:
            if e['event_type'] not in ('TREND_CONFIRMED','TREND_INVALIDATED'):
                continue
            key = event_key(e)
            if key not in unique_events:
                unique_events[key] = dict(e, symbol=symbol,
                    first_observed_asof_utc='', last_observed_asof_utc='')
            counts[key].add(pos)
    enriched = []
    last_event_keys = set()
    for r in candidates.to_dict('records'):
        instant = r['asof_dt']
        pos = int(h4['timestamp'].searchsorted(instant, side='right'))
        start, state, last = by_position[pos]
        if r['h4_available_utc'] != h4['timestamp'].iloc[pos-1].isoformat():
            raise ValueError('v2 and v2.1 H4 clock interpretations disagree; check --clock-mode and --server-timezone')
        if (state.trend != r['h4_trend'] or state.phase != r['h4_phase'] or
                state.invalidation_reason != r['h4_invalidation_reason']):
            raise AssertionError('H4 snapshot disagrees with v2 details; check original exported data and parameters')
        last_invalidation = last['TREND_INVALIDATED']
        last_confirmation = last['TREND_CONFIRMED']
        if last_invalidation is not None and state.invalidated:
            if state.invalidation_reason != last_invalidation['reason']:
                raise AssertionError('Last event reason differs from active scanner state')
        if last_invalidation is not None:
            last_event_keys.add(event_key(last_invalidation))
        agree = r['h1_trend'] == r['morning_d1_trend']
        enriched.append({
            'symbol':symbol,'asof_utc':r['asof_utc'],'asof_uk':r['asof_uk'],
            'morning_d1_trend':r['morning_d1_trend'],'morning_daily_ok':r['morning_daily_ok'],
            'h4_available_utc':r['h4_available_utc'],'h4_trend':r['h4_trend'],
            'h4_phase':r['h4_phase'],'h4_invalidation_reason':r['h4_invalidation_reason'],
            'h4_last_invalidated_utc':last_invalidation['event_time_utc'] if last_invalidation else '',
            'h4_last_invalidated_trigger':last_invalidation['trigger'] if last_invalidation else '',
            'h4_last_invalidated_direction':last_invalidation['direction_before'] if last_invalidation else '',
            'h4_last_invalidated_price':last_invalidation['price'] if last_invalidation else '',
            'h4_last_invalidated_protected_price':last_invalidation['protected_price'] if last_invalidation else '',
            'h4_bars_since_invalidation':(pos-start-1-last_invalidation['_bar_index']
                                         if last_invalidation else ''),
            'h4_last_trend_confirmed_utc':last_confirmation['event_time_utc'] if last_confirmation else '',
            'h4_bars_since_confirmation':(pos-start-1-last_confirmation['_bar_index']
                                          if last_confirmation else ''),
            'h1_trend':r['h1_trend'],
            'h1_matches_daily_independent':agree,
            'v2_status':r['status'],
        })
    # Determine which snapshots actually contain an event. One observation can
    # be associated with an old event without creating a new event that morning.
    for key, e in unique_events.items():
        poses = sorted(counts[key])
        first_time = min(min(asof_by_position[pos]) for pos in poses).isoformat()
        last_time = max(max(asof_by_position[pos]) for pos in poses).isoformat()
        e['first_observed_asof_utc'] = first_time
        e['last_observed_asof_utc'] = last_time
        e['distinct_h4_snapshots_observed'] = len(poses)
    event_rows = [
        {f: e.get(f, '') for f in EVENT_FIELDS}
        for e in sorted(unique_events.values(), key=lambda x: (x['event_time_utc'], x['event_type']))
    ]
    invalidations = [e for e in unique_events.values() if e['event_type']=='TREND_INVALIDATED']
    confirmations = [e for e in unique_events.values() if e['event_type']=='TREND_CONFIRMED']
    summary = {
        'symbol':symbol,'morning_observations_total':len(detail),
        'morning_daily_qualified_rows':len(enriched),
        'unique_daily_qualified_dates':len({r['asof_uk'][:10] for r in enriched}),
        'unique_h4_snapshots_replayed':len(positions),
        'h4_matches_daily_rows':sum(r['h4_trend']==r['morning_d1_trend'] for r in enriched),
        'h4_no_trend_rows':sum(r['h4_trend']=='none' for r in enriched),
        'h4_opposite_direction_rows':sum(r['h4_trend'] not in ('none',r['morning_d1_trend']) for r in enriched),
        'h1_matches_daily_independently_rows':sum(r['h1_matches_daily_independent'] for r in enriched),
        'h1_opposite_direction_rows':sum(r['h1_trend'] not in ('none',r['morning_d1_trend']) for r in enriched),
        'h1_no_trend_rows':sum(r['h1_trend']=='none' for r in enriched),
        'unique_h4_invalidation_events_seen':len(invalidations),
        'unique_h4_confirmation_events_seen':len(confirmations),
        'unique_last_invalidation_events_explaining_rejected_rows':len(last_event_keys),
        'invalidated_by_wick_rows':sum(r['h4_last_invalidated_trigger']=='WICK_BREACH' for r in enriched),
        'invalidated_by_swing_rows':sum(r['h4_last_invalidated_trigger']=='CONFIRMED_SWING' for r in enriched),
        'clock_mode':clock_mode,'broker_time_zone_assumption':server_timezone,
    }
    write_rows(out_dir/'historical_v21_candidates.csv', enriched, CANDIDATE_FIELDS)
    write_rows(out_dir/'historical_v21_events.csv', event_rows, EVENT_FIELDS)
    write_rows(out_dir/'historical_v21_summary.csv',[summary],SUMMARY_FIELDS)
    return summary


def self_test():
    # Three directional patterns with intentionally deterministic candidate
    # construction. The equivalence assertion catches drift in control flow.
    stamps = pd.date_range('2025-01-01', periods=120, freq='h', tz='UTC')
    rising = [1.10+0.0003*i+0.0015*((i//6)%2) for i in range(120)]
    falling = [1.50-0.0004*i-0.001*((i//7)%2) for i in range(120)]
    flat = [1.2+0.001*(i%4==0)-0.001*(i%4==2) for i in range(120)]
    for values in (rising,falling,flat):
        frame = pd.DataFrame({
            'timestamp':stamps,'open':values,'close':values,
            'high':[v+0.001 for v in values],
            'low':[v-0.001 for v in values],
        })
        for n in (15,40,90,120):
            s, events = trace_structure(frame.iloc[:n]); exp = scanner.analyse_structure(frame.iloc[:n])
            assert same_state(s, exp), 'Trace diverged from core scanner'
            assert all(e['event_time_utc'] <= frame['timestamp'].iloc[n-1].isoformat()
                       for e in events), 'Future event timestamp'
    print('Self-test passed: 12 synthetic replay comparisons against scanner.analyse_structure')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--symbol',default='GBPUSD',help='Symbol previously included in v2 details')
    p.add_argument('--data-dir',default='data')
    p.add_argument('--out-dir',default='reports')
    p.add_argument('--v2-details',default='reports/historical_v2_details.csv')
    p.add_argument('--clock-mode',choices=['server-wall-clock','already-utc'],
                   default='server-wall-clock')
    p.add_argument('--server-timezone',default='Europe/Helsinki')
    p.add_argument('--window',type=int,default=1500)
    p.add_argument('--self-test',action='store_true')
    a=p.parse_args()
    self_test()
    if a.self_test:
        return
    if a.window<200:
        p.error('--window must be >= 200')
    symbol=a.symbol.upper()
    print(f'HISTORICAL VALIDATION V2.1 — {symbol} (READ ONLY; NO MT5 CONNECTION)')
    print('Checking individual 4H events and independent 1H agreement...')
    result=diagnose(symbol,Path(a.v2_details),Path(a.data_dir)/f'{symbol}_H4.csv',
                    Path(a.out_dir),a.clock_mode,a.server_timezone,a.window)
    print(f'v2 morning observations: {result["morning_observations_total"]}')
    print(f'Daily-qualified morning rows: {result["morning_daily_qualified_rows"]} '
          f'over {result["unique_daily_qualified_dates"]} dates')
    print(f'H4 snapshots replayed and cross-checked: {result["unique_h4_snapshots_replayed"]}')
    print(f'4H aligned with Daily: {result["h4_matches_daily_rows"]}')
    print(f'1H aligned with Daily independently: {result["h1_matches_daily_independently_rows"]}')
    print(f'Distinct last-invalidation events referenced by candidate rows: '
          f'{result["unique_last_invalidation_events_explaining_rejected_rows"]}')
    print('Saved: reports/historical_v21_summary.csv')
    print('Saved: reports/historical_v21_candidates.csv')
    print('Saved: reports/historical_v21_events.csv')
    print('No broker connection, orders, or modifications to your live scanner.')


if __name__ == '__main__':
    main()
