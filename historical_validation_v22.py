"""Historical Validation v2.2 — chronological H4 event audit (READ ONLY).

Replays each continuous H4 history segment once and records the exact candle
availability time of trend confirmation/invalidation. It compares the resulting
chronology with v2.1's rolling 1,500-candle candidate snapshots without changing
scanner.py or the live scripts. Requires historical_validation_v2.py and
historical_validation_v21.py, plus their CSV outputs.

Important limitations: CSV bar availability and broker timezone convention are
inherited from v2/v2.1; Europe/Helsinki remains an assumption. Full-segment
replay is a different history-initialisation choice from the live scanner's
1,500-bar rolling window; mismatches MUST be investigated, not silently ignored.
No MT5 connection, order placement, or profitability calculations.

Run from fx_scanner folder:
    py -3.12 historical_validation_v22.py --symbol GBPUSD
"""
from __future__ import annotations

import argparse
import bisect
import csv
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import scanner
from historical_validation_v2 import load_export
from historical_validation_v21 import trace_structure, same_state

EVENT_FIELDS = [
    'symbol','segment','event_available_utc','event_bar_open_utc','event_type',
    'trigger','direction_before','direction_after','reason','price',
    'protected_price','swing_label',
]
JOIN_FIELDS = [
    'symbol','asof_utc','morning_d1_trend','h4_trend','h1_trend',
    'v21_invalidation_utc','v21_invalidation_trigger',
    'chronological_last_invalidation_utc','chronological_last_invalidation_trigger',
    'chronological_last_trend_event_utc','chronological_last_trend_event_type',
    'same_last_invalidation','h4_bars_since_v21_invalidation',
]
SUMMARY_FIELDS = [
    'symbol','history_h4_bars','history_segments','chronological_h4_confirmations',
    'chronological_h4_invalidations','chronological_h4_wick_invalidations',
    'chronological_h4_swing_invalidations','daily_qualified_candidate_rows',
    'candidate_rows_matching_last_invalidation','candidate_rows_differing_last_invalidation',
    'candidate_rows_without_prior_chronological_invalidation',
    'clock_mode','broker_time_zone_assumption',
]


def write_csv(file: Path, rows: list[dict], fields: list[str]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open('w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def run(symbol: str, h4_path: Path, candidates_path: Path, out_dir: Path,
        clock_mode: str, server_timezone: str) -> dict:
    h4, segment_starts, gaps = load_export(h4_path, 'H4', clock_mode, server_timezone)
    if not candidates_path.is_file():
        raise FileNotFoundError(f'Missing {candidates_path}; run v2.1 first')
    with candidates_path.open(newline='', encoding='utf-8-sig') as fh:
        candidates = [r for r in csv.DictReader(fh) if r.get('symbol','').upper()==symbol]
    if not candidates:
        raise ValueError(f'No {symbol} candidates found in {candidates_path}')
    if len({r['asof_utc'] for r in candidates}) != len(candidates):
        raise ValueError('Repeated candidate decision timestamps')

    groups = [(int(k), sub.copy()) for k,sub in h4.groupby('_segment', sort=True)]
    timeline = {}
    event_rows = []
    for segment, block in groups:
        block = block.reset_index(drop=True)
        state, events = trace_structure(block)
        # Prove the event tracer has the identical final state to scanner.py.
        if not same_state(state, scanner.analyse_structure(block)):
            raise AssertionError(f'Tracer disagrees with scanner.py in H4 segment {segment}')
        dates = {ts.isoformat(): op.isoformat() for ts,op in
                 zip(block['timestamp'], block['bar_open_utc'])}
        only_trends=[]
        for e in events:
            if e['event_type'] not in ('TREND_CONFIRMED','TREND_INVALIDATED'):
                continue
            ts = e['event_time_utc']
            if ts not in dates:
                raise AssertionError('Event timestamp missing from H4 availability markers')
            row = {
                'symbol':symbol, 'segment':segment, 'event_available_utc':ts,
                'event_bar_open_utc':dates[ts],
                'event_type':e['event_type'], 'trigger':e['trigger'],
                'direction_before':e['direction_before'],
                'direction_after':e['direction_after'], 'reason':e['reason'],
                'price':e['price'], 'protected_price':e['protected_price'],
                'swing_label':e['swing_label'],
            }
            only_trends.append(row)
            event_rows.append(row)
        timeline[segment] = (
            [pd.Timestamp(e['event_available_utc']) for e in only_trends], only_trends
        )

    candidate_rows=[]
    for c in sorted(candidates,key=lambda r:r['asof_utc']):
        instant = pd.Timestamp(c['asof_utc'])
        pos = int(h4['timestamp'].searchsorted(instant, side='right'))
        if pos <= 0:
            raise ValueError(f'Candidate {instant} precedes H4 history')
        seg = int(h4['_segment'].iloc[pos-1])
        instants, records = timeline[seg]
        end = bisect.bisect_right(instants, instant)
        known = records[:end]
        invalidation = next((e for e in reversed(known)
                             if e['event_type']=='TREND_INVALIDATED'), None)
        last_trend_event = known[-1] if known else None
        v21_time = c['h4_last_invalidated_utc']
        v21_trigger = c['h4_last_invalidated_trigger']
        chrono_time = invalidation['event_available_utc'] if invalidation else ''
        chrono_trigger = invalidation['trigger'] if invalidation else ''
        match = (v21_time == chrono_time and v21_trigger == chrono_trigger)
        candidate_rows.append({
            'symbol':symbol,'asof_utc':c['asof_utc'],
            'morning_d1_trend':c['morning_d1_trend'],
            'h4_trend':c['h4_trend'], 'h1_trend':c['h1_trend'],
            'v21_invalidation_utc':v21_time,
            'v21_invalidation_trigger':v21_trigger,
            'chronological_last_invalidation_utc':chrono_time,
            'chronological_last_invalidation_trigger':chrono_trigger,
            'chronological_last_trend_event_utc':last_trend_event['event_available_utc'] if last_trend_event else '',
            'chronological_last_trend_event_type':last_trend_event['event_type'] if last_trend_event else '',
            'same_last_invalidation':match,
            'h4_bars_since_v21_invalidation':c['h4_bars_since_invalidation'],
        })
    summary = {
        'symbol':symbol,'history_h4_bars':len(h4),
        'history_segments':len(groups),
        'chronological_h4_confirmations':sum(r['event_type']=='TREND_CONFIRMED' for r in event_rows),
        'chronological_h4_invalidations':sum(r['event_type']=='TREND_INVALIDATED' for r in event_rows),
        'chronological_h4_wick_invalidations':sum(r['trigger']=='WICK_BREACH' and r['event_type']=='TREND_INVALIDATED' for r in event_rows),
        'chronological_h4_swing_invalidations':sum(r['trigger']=='CONFIRMED_SWING' and r['event_type']=='TREND_INVALIDATED' for r in event_rows),
        'daily_qualified_candidate_rows':len(candidate_rows),
        'candidate_rows_matching_last_invalidation':sum(r['same_last_invalidation'] for r in candidate_rows),
        'candidate_rows_differing_last_invalidation':sum(not r['same_last_invalidation'] for r in candidate_rows),
        'candidate_rows_without_prior_chronological_invalidation':sum(not r['chronological_last_invalidation_utc'] for r in candidate_rows),
        'clock_mode':clock_mode,'broker_time_zone_assumption':server_timezone,
    }
    write_csv(out_dir/'historical_v22_chronological_events.csv',event_rows,EVENT_FIELDS)
    write_csv(out_dir/'historical_v22_candidate_comparison.csv',candidate_rows,JOIN_FIELDS)
    write_csv(out_dir/'historical_v22_summary.csv',[summary],SUMMARY_FIELDS)
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--symbol',default='GBPUSD')
    p.add_argument('--data-dir',default='data')
    p.add_argument('--out-dir',default='reports')
    p.add_argument('--v21-candidates',default='reports/historical_v21_candidates.csv')
    p.add_argument('--clock-mode',choices=['server-wall-clock','already-utc'],default='server-wall-clock')
    p.add_argument('--server-timezone',default='Europe/Helsinki')
    args=p.parse_args()
    symbol=args.symbol.upper()
    result=run(symbol,Path(args.data_dir)/f'{symbol}_H4.csv',
               Path(args.v21_candidates),Path(args.out_dir),
               args.clock_mode,args.server_timezone)
    print('HISTORICAL VALIDATION V2.2 — CHRONOLOGICAL H4 EVENTS — READ ONLY')
    print(f'History: {result["history_h4_bars"]} H4 bars, {result["history_segments"]} segments')
    print(f'Confirmed trends: {result["chronological_h4_confirmations"]}')
    print(f'Invalidated trends: {result["chronological_h4_invalidations"]}')
    print(f'Candidate rows: {result["daily_qualified_candidate_rows"]}')
    print(f'Rolling versus continuous last invalidation matches: '
          f'{result["candidate_rows_matching_last_invalidation"]} / '
          f'{result["daily_qualified_candidate_rows"]}')
    print('Saved reports/historical_v22_chronological_events.csv, '
          'historical_v22_candidate_comparison.csv, historical_v22_summary.csv')
    print('Clock conversion is a hypothesis; no broker connection or orders.')

if __name__=='__main__':
    main()
