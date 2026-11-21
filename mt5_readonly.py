"""Read-only STARTRADER/MT5 candle exporter for the research FX scanner.

Never imports, calls, or provides any order-placement function.
Uses the account already logged into the local MT5 desktop terminal.
"""
from pathlib import Path
import argparse
import re
from datetime import datetime, timedelta, timezone
import pandas as pd
import MetaTrader5 as mt5

TIMEFRAMES = {"D1": mt5.TIMEFRAME_D1, "H4": mt5.TIMEFRAME_H4, "H1": mt5.TIMEFRAME_H1}


def infer_broker_utc_offset(symbol: str, now=None) -> timedelta:
    """Return an H1 BAR clock adjustment after checking the live quote.

    Important: Some MT5 broker configurations expose H1 candle opens and
    ``symbol_info_tick.time`` in different clock domains. Do not force the
    tick to use the H1 offset. Determine *each* independently from UTC now.

    This only works during an active market with a current forming H1 bar and
    a fresh quote. Otherwise fail closed: never generate an actionable signal.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("now must be UTC aware")

    forming = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 0, 1)
    if forming is None or len(forming) != 1:
        raise RuntimeError(f"{symbol}: forming H1 candle unavailable for broker clock check")

    raw_h1_open = datetime.fromtimestamp(int(forming[0]["time"]), timezone.utc)
    utc_hour_open = now.replace(minute=0, second=0, microsecond=0)
    bar_offset = raw_h1_open - utc_hour_open
    # Broker time is usually UTC+0/1/2/3; allow +4 for compatibility, but
    # never infer a fractional offset or accept an old forming H1 bar.
    allowed_offsets = tuple(timedelta(hours=h) for h in range(5))
    if bar_offset not in allowed_offsets:
        raise RuntimeError(
            f"{symbol}: H1 opening time {raw_h1_open.isoformat()} cannot be "
            f"reconciled with UTC {now.isoformat()}; no setup alerts"
        )

    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise RuntimeError(f"{symbol}: tick unavailable for broker clock check")
    raw_tick_time = datetime.fromtimestamp(int(tick.time), timezone.utc)

    # Do NOT subtract bar_offset unconditionally. On certain MT5 feeds the
    # bars can be UTC while tick.time is on a broker clock (or vice versa).
    # Accept a quote only if one plausible tick-clock offset makes it fresh.
    # The current STARTRADER configuration was observed at UTC+2 in winter.
    # Allow UTC, the measured bar offset, and the common UTC+2/UTC+3 broker
    # quote clocks. Do not accept arbitrary +1/+4 tick shifts, which could
    # accidentally turn an hour-old quote into an apparently fresh quote.
    possible_tick_offsets = {timedelta(0), bar_offset,
                             timedelta(hours=2), timedelta(hours=3)}
    tick_ages = [(now - (raw_tick_time - tick_offset)).total_seconds()
                 for tick_offset in possible_tick_offsets]
    if not any(-60 <= age <= 180 for age in tick_ages):
        raise RuntimeError(
            f"{symbol}: no fresh quote to verify broker clock "
            f"(tick {raw_tick_time.isoformat()}, UTC {now.isoformat()}); "
            "no setup alerts"
        )

    return bar_offset


def resolve_symbol(requested: str) -> str:
    available = mt5.symbols_get()
    if available is None:
        raise RuntimeError(f"Could not retrieve symbols: {mt5.last_error()}")
    names = [item.name for item in available]
    matches = [n for n in names if n.casefold() == requested.casefold()]
    if len(matches) == 1:
        return matches[0]
    # Do not silently assume a broker's .r, .pro, etc suffix.
    candidates = [n for n in names if n.upper().startswith(requested.upper())]
    raise ValueError(f"Exact symbol '{requested}' not found. Check Market Watch. Possible names: {candidates[:12]}")


def read_completed_candles(symbol: str, timeframe: str, count: int,
                           broker_offset=None) -> pd.DataFrame:
    # MT5 position 0 is the currently forming candle. We deliberately exclude it.
    if broker_offset is None:
        broker_offset = infer_broker_utc_offset(symbol)
    bars = mt5.copy_rates_from_pos(symbol, TIMEFRAMES[timeframe], 0, count + 1)
    if bars is None:
        raise RuntimeError(f"{symbol} {timeframe}: {mt5.last_error()}")
    if len(bars) < 202:
        raise RuntimeError(f"{symbol} {timeframe}: insufficient history ({len(bars)} bars)")
    df = pd.DataFrame(bars).sort_values("time").reset_index(drop=True)
    # Use the opening timestamp of the NEXT bar as an observable bar-end marker.
    # On weekends this is later than the physical Friday market close; the exported
    # last completed bars remain causal and are not treated as signals on Saturday.
    # Normalize server-clock values to UTC before freshness comparisons.
    df["timestamp"] = (pd.to_datetime(df["time"].shift(-1), unit="s", utc=True)
                       - broker_offset)
    df = df.iloc[:-1][["timestamp", "open", "high", "low", "close"]].copy()
    if df["timestamp"].isna().any():
        raise RuntimeError("Failed to obtain completed candle end times")
    # The last returned candle must have ended by the time of this read.
    # The test is deliberately tolerant of a one-minute MT5 rollover race,
    # but cannot make a future candle eligible for a setup.
    if df["timestamp"].iloc[-1] > pd.Timestamp.now(tz="UTC") + pd.Timedelta(seconds=60):
        raise RuntimeError(f"{symbol} {timeframe}: completed candle appears future-dated")
    return df


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="GBPUSD", help="Exact Market Watch symbol, e.g. GBPUSD or GBPUSD.r")
    parser.add_argument("--bars", type=int, default=1500, help="Candles per timeframe, 250 minimum")
    parser.add_argument("--outdir", default="data")
    args = parser.parse_args()
    if args.bars < 250:
        parser.error("--bars must be >= 250")
    if not mt5.initialize():
        raise SystemExit(f"Could not connect to the open MT5 terminal: {mt5.last_error()}")
    try:
        terminal = mt5.terminal_info()
        if terminal is None or not terminal.connected:
            raise RuntimeError("MT5 is not connected to its broker server")
        # Refuse to continue if the safety setting permits Python trade requests.
        if not terminal.tradeapi_disabled:
            raise RuntimeError("STOP: In MT5 Tools > Options > Expert Advisors, tick 'Disable automatic trading through the external Python API', then rerun.")
        symbol = resolve_symbol(args.symbol)
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"Unable to add {symbol} to Market Watch: {mt5.last_error()}")
        outdir = Path(args.outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        for name in ("D1", "H4", "H1"):
            df = read_completed_candles(symbol, name, args.bars)
            file = outdir / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', symbol)}_{name}.csv"
            df.to_csv(file, index=False)
            print(f"{name}: saved {len(df)} completed candles -> {file} (latest end {df.timestamp.iloc[-1]})")
        print("Export complete. NO ORDERS PLACED. Run scanner.py next.")
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
