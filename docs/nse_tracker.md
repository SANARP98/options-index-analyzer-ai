# nse_tracker.py — NSE Option Chain Tracker

## Purpose

Fetches live NSE option chain data via the NSE website API endpoints. Handles Akamai bot-protection bypass via session cookie seeding, manages session lifecycle, parses raw chain data, and computes per-symbol metrics. No project imports — fully standalone.

## NSETrendingOITracker Class Overview

A stateful class that:
- Maintains a `requests.Session` seeded with NSE cookies (Akamai bypass)
- Fetches expiry dates then option chain data for a given symbol
- Infers strike step, selects ATM ± wings strikes, computes OI aggregates
- Tracks previous metrics and signatures to detect meaningful market change
- Classifies market sentiment from OI flow patterns

## Key Methods

### `fetch_option_chain(symbol: str) -> tuple[dict, str]`

Two-step fetch:
1. `GET /api/option-chain-contract-info?symbol={symbol}` — retrieves available expiry dates
2. `GET /api/option-chain-v3?type=Indices&symbol={symbol}&expiry={nearest_expiry}` — fetches full chain for nearest expiry

Both requests carry the NSE Referer header and session cookies. On 401/403, empty body, or HTML content-type response (`_is_blocked()`), the session is refreshed and the request retried once. Raises `ValueError` if blocked after retry.

Returns `(chain_data_dict, nearest_expiry_string)`.

### `analyze_symbol(symbol: str, strike_override: int | None = None, wings: int = 7) -> dict`

Full analysis pipeline:
1. Calls `fetch_option_chain()`
2. Infers `strike_step` from all available strikes via `infer_strike_step()` (median of sorted diffs)
3. Computes ATM as nearest strike to spot (or uses `strike_override`)
4. Filters to ATM ± wings strikes
5. Aggregates CE/PE OI, OI change, price change, volume, IV
6. Classifies sentiment via `classify_sentiment()`
7. Tracks `difference_trend` (Strengthening/Weakening/Flat) using `prev_metrics`
8. Detects "⚠ Continuously Weakening" if difference has dropped for ≥3 consecutive readings
9. Computes `pre_analysis` flag if before 9:45 AM

Returns dict with all aggregated fields plus `strikes` list and `signature` dict.

Return dict key fields:

| Key | Description |
|-----|-------------|
| `timestamp` | `YYYY-MM-DD HH:MM:SS` |
| `symbol` | NIFTY or BANKNIFTY |
| `expiry` | Nearest expiry date |
| `spot_price` | Underlying index value |
| `atm` | At-the-money strike used |
| `strike_step` | Inferred step size |
| `wings` | Wings parameter used |
| `total_put_oi` / `total_call_oi` | Sum of OI across selected strikes |
| `difference` | total_put_oi - total_call_oi |
| `total_put_chg` / `total_call_chg` | Cumulative OI change since open |
| `chg_difference` | total_put_chg - total_call_chg |
| `filtered_pcr` | Put/Call OI ratio (None if call OI = 0) |
| `direction_change_pct` | % dominance of put chg over call chg |
| `difference_trend` | Strengthening / Weakening / Flat / ⚠ Continuously Weakening |
| `sentiment` | Human-readable market sentiment |
| `pre_analysis` | Bool — True if before 9:45 AM |
| `atm_iv` | `{"ce_iv": float, "pe_iv": float}` for ATM strike |
| `strikes` | Sorted list of per-strike dicts |
| `signature` | Dict used for meaningful-change detection |

### `has_meaningful_change(symbol: str, new_sig: dict) -> bool`

Decides whether the market is "active" using threshold-based heuristics (not exact equality, which was always True in live markets):

1. First reading → always True
2. Expiry rollover or ATM shift → True
3. Spot moved beyond symbol noise floor (10 pts for NIFTY, 25 for BANKNIFTY) → True
4. Total OI activity (|call_chg| + |put_chg|) < 10,000 → False (market asleep)
5. ChgDiff shifted by ≥15% relative to previous → True
6. Otherwise → False

Always updates `prev_signature[symbol]` to `new_sig`.

## Session Management / Akamai Bypass Strategy

NSE uses Akamai Bot Manager which sets `bm_sz` and related cookies via the initial page load. The strategy:

1. `_ensure_session()` creates a new `requests.Session` and immediately fetches the NSE option-chain page (`self.base_page`) to seed all cookies
2. Session is reused for all subsequent API calls (cookies are sent automatically by `requests`)
3. Sessions are proactively refreshed after 25 minutes (`SESSION_MAX_AGE_MIN`) before Akamai invalidates the cookies
4. `_is_blocked()` detects stale/blocked sessions: status 401/403, empty body, or HTML content-type in API response
5. On block detection, `_refresh_session()` creates a new session (fetches the page again) and retries once

## PollState Fields

Used by `nes_oi_main.py`'s adaptive polling state machine:

| Field | Type | Description |
|-------|------|-------------|
| `interval_min` | int | Current polling interval in minutes |
| `no_change_since` | datetime or None | When "no change" streak started |
| `backoff_index` | int | Current position in BACKOFF_LADDER_MIN |

## Adaptive Polling State Machine (nes_oi_main.py)

Operates on `PollState` to adjust polling frequency:

```
Initial state: interval_min=5 (ACTIVE), no_change_since=None, backoff_index=0

After each poll cycle:
  IF any_symbol_changed:
    → revert to interval_min=5, reset no_change_since=None, backoff_index=0

  ELSE (no change):
    → set no_change_since = now (if not already set)
    → if currently active (5 min) AND no change for ≥15 min:
         switch to backoff, backoff_index=0, interval=15
    → elif currently in backoff ladder:
         advance backoff_index, interval = BACKOFF_LADDER_MIN[index]
         (ladder: [15, 30, 60]; stays at 60 once reached)

Next run time = now + interval_min
  → capped at market close (15:30:01) to avoid polling past close
  → after market hours: sleep until next day's 09:15
  → reset PollState at market open
```
