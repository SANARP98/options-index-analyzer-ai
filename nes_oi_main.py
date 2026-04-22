#!/usr/bin/env python3
from __future__ import annotations

import csv
import time
from datetime import datetime, timedelta

from nse_tracker import (
    NSETrendingOITracker, PollState,
    SYMBOLS, CSV_FILE, MARKET_START, MARKET_END,
    ACTIVE_INTERVAL_MIN, BACKOFF_LADDER_MIN, NO_CHANGE_THRESHOLD_MIN
)


def append_to_csv(filename: str, row: dict) -> None:
    fieldnames = [
        "timestamp", "symbol", "expiry", "spot_price", "strike_step", "atm", "rows_used",
        "total_call_oi", "total_put_oi", "difference",
        "total_call_chg", "total_put_chg", "chg_difference",
        "filtered_pcr", "direction_change_pct", "difference_trend", "sentiment"
    ]
    write_header = False
    try:
        with open(filename, "r", newline="", encoding="utf-8"):
            pass
    except FileNotFoundError:
        write_header = True

    with open(filename, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        if write_header:
            w.writeheader()
        w.writerow({k: row.get(k) for k in fieldnames})


def pretty_print(res: dict, interval_min: int, active: bool) -> None:
    mode = "ACTIVE" if active else "BACKOFF"
    print("=" * 95)
    print(
        f"{res['timestamp']} | {res['symbol']} | {mode} (next ~{interval_min}m) | "
        f"Exp: {res['expiry']} | Spot: {res['spot_price']:.2f} | ATM: {res['atm']}"
    )
    print(
        f"PutOI {res['total_put_oi']:,} / CallOI {res['total_call_oi']:,} | "
        f"Diff {res['difference']:,} | PCR {res['filtered_pcr']}"
    )
    print(
        f"PutChg {res['total_put_chg']:,} / CallChg {res['total_call_chg']:,} | "
        f"ChgDiff {res['chg_difference']:,} | Dir% {res['direction_change_pct']} | "
        f"Trend {res['difference_trend']}"
    )
    print(f"Sentiment: {res['sentiment']}")


def in_market_hours(now: datetime) -> bool:
    start = now.replace(hour=MARKET_START[0], minute=MARKET_START[1], second=0, microsecond=0)
    end = now.replace(hour=MARKET_END[0], minute=MARKET_END[1], second=0, microsecond=0)
    return start <= now <= end


def sleep_until(target: datetime) -> None:
    while True:
        now = datetime.now()
        if now >= target:
            return
        time.sleep(min(5, (target - now).total_seconds()))


def main():
    tracker = NSETrendingOITracker()
    state = PollState()

    first_run = True
    while True:
        now = datetime.now()

        # If outside market hours: sleep until next day's 09:15
        if not first_run and not in_market_hours(now):
            next_day = now
            # if it's after market end, move to next day
            if now.hour > MARKET_END[0] or (now.hour == MARKET_END[0] and now.minute > MARKET_END[1]):
                next_day = now + timedelta(days=1)

            next_start = next_day.replace(hour=MARKET_START[0], minute=MARKET_START[1], second=0, microsecond=0)
            print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] Outside market hours. Sleeping until {next_start}.")
            sleep_until(next_start)
            # Reset state at market open
            state = PollState()
            continue

        first_run = False
        any_symbol_changed = False

        for sym in SYMBOLS:
            try:
                res = tracker.analyze_symbol(sym)
                changed = tracker.has_meaningful_change(sym, res["signature"])
                any_symbol_changed = any_symbol_changed or changed

                append_to_csv(CSV_FILE, res)
                pretty_print(res, state.interval_min, active=(state.interval_min == ACTIVE_INTERVAL_MIN))
            except Exception as e:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {sym} ERROR: {e}")

        # State machine for adaptive polling
        now = datetime.now()
        if any_symbol_changed:
            # Market active again → revert to 5-min mode
            state.interval_min = ACTIVE_INTERVAL_MIN
            state.no_change_since = None
            state.backoff_index = 0
        else:
            # No change detected
            if state.no_change_since is None:
                state.no_change_since = now

            no_change_for = (now - state.no_change_since).total_seconds() / 60.0

            if state.interval_min == ACTIVE_INTERVAL_MIN and no_change_for >= NO_CHANGE_THRESHOLD_MIN:
                # switch to backoff ladder
                state.backoff_index = 0
                state.interval_min = BACKOFF_LADDER_MIN[state.backoff_index]
            elif state.interval_min in BACKOFF_LADDER_MIN:
                # move to the next backoff step if still no change at next check
                if state.backoff_index < len(BACKOFF_LADDER_MIN) - 1:
                    state.backoff_index += 1
                    state.interval_min = BACKOFF_LADDER_MIN[state.backoff_index]
                else:
                    state.interval_min = BACKOFF_LADDER_MIN[-1]  # stay at 60

        # schedule next run
        next_run = datetime.now() + timedelta(minutes=state.interval_min)
        # but don't run past market close — instead sleep until next day
        market_close = datetime.now().replace(hour=MARKET_END[0], minute=MARKET_END[1], second=0, microsecond=0)
        if next_run > market_close:
            next_run = market_close + timedelta(seconds=1)

        print(f"Next check at ~{next_run.strftime('%Y-%m-%d %H:%M:%S')} (interval {state.interval_min}m)")
        sleep_until(next_run)


if __name__ == "__main__":
    main()
