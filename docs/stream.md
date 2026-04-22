# stream.py — SSE Streaming and In-Memory State

## Purpose

Owns the live in-memory option chain history, manages SSE subscriber queues, runs the background polling loop, and exposes the root, data, and stream HTTP endpoints.

## Module-Level State

```python
_history: dict       # symbol → deque(maxlen=200) of result dicts
_tracker             # NSETrendingOITracker singleton
_sse_queues: dict    # (sym, wings, strike) → list[asyncio.Queue]
```

`_history` is populated at import time by calling `_load_today_history(_history)` from `db.py`. This ensures charts and the strike table have data immediately on app restart without waiting for the first poll.

## `_history` Dict Structure

```python
{
    "NIFTY": deque([
        {
            "timestamp": "2026-03-11 09:45:00",
            "symbol": "NIFTY",
            "spot_price": 24937.5,
            "atm": 24950,
            "strikes": [...],   # list of per-strike dicts
            "atm_iv": {"ce_iv": 12.5, "pe_iv": 13.1},
            # ... all other fields from analyze_symbol()
        },
        ...
    ], maxlen=200),
    "BANKNIFTY": deque([...], maxlen=200)
}
```

## SSE Architecture

### Queues

`_sse_queues` is keyed by `(sym, wings, strike)` tuples. Each key maps to a list of `asyncio.Queue` objects — one per connected browser client. This allows multiple clients watching the same symbol/wings combination to share a single background task.

### `_poll_and_broadcast(sym, wings, strike)`

Asyncio background task started on first subscriber connection for a key:

1. Checks if current IST time is within market hours (09:15 – 15:30)
2. If market open: runs `_tracker.analyze_symbol()` in thread executor, appends to `_history`, calls `save_to_db()`, triggers `_evaluate_pending_setups()` in executor
3. If market closed: sends `{"market_closed": True, "time": "HH:MM IST"}`
4. Pushes JSON payload to all queues in `_sse_queues[key]`
5. Sleeps 300 seconds (5 minutes)
6. Exits loop when `_sse_queues.get(key)` is empty (all clients disconnected)

### `_tracker` and `_evaluate_pending_setups` per tick

On each successful market-hours poll:
```python
res = _tracker.analyze_symbol(sym, strike_override=strike, wings=wings)
_history[sym].append(res)
save_to_db(res)
loop.run_in_executor(_executor, lambda: _evaluate_pending_setups(sym))
```

When market is **closed** (outside 09:15–15:30), `_evaluate_pending_setups` is also called:
```python
loop.run_in_executor(_executor, lambda: _evaluate_pending_setups(sym))
payload = json.dumps({"market_closed": True, "time": "..."})
```

This ensures setups that were open at 15:30 are closed with `MARKET CLOSE` or `TIME EXIT` outcomes even after the market session ends, without waiting for the next market-hours tick.

`_evaluate_pending_setups` runs in the thread pool to avoid blocking the event loop while doing SQLite reads/writes.

## API: GET /stream

**Query params**:

| Param | Default | Description |
|-------|---------|-------------|
| `symbol` | NIFTY | Symbol to subscribe to |
| `strike` | None | ATM override (int); None = auto from spot |
| `wings` | 7 | Number of strikes each side of ATM |

**Response**: `text/event-stream` with headers `Cache-Control: no-cache`, `X-Accel-Buffering: no`

**SSE Event format**:
```
data: <json>\n\n
```

Each event is one JSON object — either a full option chain snapshot (same shape as `analyze_symbol()` return dict) or:
- `{"market_closed": true, "time": "15:35 IST"}` when outside market hours
- `{"error": "<message>"}` on fetch failure

On connect, the last 30 history snapshots are replayed immediately before live events begin.

On disconnect, the client's queue is removed from `_sse_queues[key]`. If the list becomes empty, the key is deleted (background task exits on next iteration).

## API: GET /api/data

**Query params**: `symbol` (default: NIFTY)

Returns `list(_history.get(symbol.upper(), []))` — the full in-memory history for the symbol as a JSON array. Used by the frontend to initialise charts without waiting for an SSE connection.

## API: GET /api/max-pain

**Query params**: `symbol` (default: NIFTY)

Computes the max-pain strike from the latest in-memory snapshot. For each candidate closing price (each strike in the chain), sums writer losses across all strikes:

```
pain = Σ max(0, candidate - strike) × ce_oi   # call writer losses
     + Σ max(0, strike - candidate) × pe_oi   # put writer losses
```

Returns the candidate with minimum total pain.

**Response**:
```json
{ "symbol": "NIFTY", "max_pain": 24950, "spot": 24937.5, "atm": 24950, "timestamp": "..." }
```

Returns `{"error": "No data"}` if `_history` is empty.

## API: GET /api/oi-summary

**Query params**: `symbol` (default: NIFTY)

Compares first vs latest snapshot in `_history` for the session. For each strike, computes:
- `ce_delta = latest.ce_oi - first.ce_oi`
- `pe_delta = latest.pe_oi - first.pe_oi`

Returns top 5 and bottom 5 sorted by delta for both CE and PE.

**Response**:
```json
{
  "symbol": "NIFTY",
  "from_ts": "2026-03-11 09:15:00",
  "to_ts":   "2026-03-11 14:45:00",
  "snapshots_compared": 23,
  "ce_builders":  [{"strike": 25000, "delta": 450000, "current_oi": 1200000, "ltp": 45.5}, ...],
  "pe_builders":  [...],
  "ce_unwinders": [...],
  "pe_unwinders": [...]
}
```

Returns `{"error": "Not enough data — need at least 2 snapshots"}` if fewer than 2 snapshots exist.

## API: GET /

Serves `static/index.html` as an `HTMLResponse`. No caching headers.
