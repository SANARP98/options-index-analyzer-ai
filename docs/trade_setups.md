# trade_setups.py — Trade Setup Persistence and Evaluation

## Purpose

Manages the full lifecycle of AI-generated trade setups: creation from AI output, revision detection, supersession of stale setups, evaluation against live prices, and serving setup/analysis history via API endpoints.

## Trade Setup Lifecycle

```
AI analysis → _save_analysis_and_setups()
                    ↓
        No active setups for ATM?
        YES → create up to 4 original rows (is_revision=0)
        NO  → compare directions + pct with latest active
                    ↓
              Changed meaningfully?
              YES → mark old setup(s) as SUPERSEDED (evaluated=1, outcome_note='SUPERSEDED')
                    → create revision row (is_revision=1, parent_id=original.id)
              NO  → skip setup creation, only save analysis record
                    ↓
Every SSE tick → _evaluate_pending_setups(symbol)
  (also called after market close to finalise open setups)
                    ↓
        Fetch latest LTP from oi_snapshots.strikes_json
                    ↓
        PASS 1 — For each evaluated=0 setup:
          - price >= target (BUY) or price <= target (SELL) → HIT TARGET  (evaluated=1)
          - price <= stop  (BUY) or price >= stop  (SELL)  → HIT STOP    (evaluated=1)
          - eval_at timestamp reached (time horizon expired) → TIME EXIT  (evaluated=1)
          - market closed (now_ist >= 15:30)               → MARKET CLOSE (evaluated=1)
          - Otherwise → leave as RUNNING (evaluated=0)
                    ↓
        PASS 2 — Late-hit tracking (market still open):
          For each evaluated=1, outcome_note='TIME EXIT', late_hit_target=0,
          late_hit_stop=0, DATE(created_at)=today:
          - price >= target (BUY) or price <= target (SELL) → late_hit_target=1
          - price <= stop  (BUY) or price >= stop  (SELL)  → late_hit_stop=1
          - Records late_price and late_hit_at timestamp
          - No change to evaluated/outcome_note — setup stays closed, late fields added
```

## DB Table Schema: trade_setups

See `docs/db.md` for full column reference. Key lifecycle columns:

| Column | Meaning |
|--------|---------|
| `evaluated` | 0 = open/running, 1 = closed |
| `hit_target` | 1 if target was reached within the time window |
| `hit_stop` | 1 if stop was reached within the time window |
| `pnl_pct` | `(price_at_eval - entry_price) / entry_price * 100` (negated for SELL) |
| `outcome_note` | `HIT TARGET` / `HIT STOP` / `TIME EXIT` / `MARKET CLOSE` / `SUPERSEDED` |
| `is_revision` | 1 if this row replaces a prior setup due to direction/target change |
| `parent_id` | Points to original setup if is_revision=1 |
| `revision_note` | Description of what changed (e.g. "Direction BUY→SELL, Target 15→22%") |
| `eval_at` | Datetime when the setup's time horizon expires (used for TIME EXIT) |
| `late_hit_target` | 1 if target was hit after TIME EXIT, same trading day |
| `late_hit_stop` | 1 if stop was hit after TIME EXIT, same trading day |
| `late_price` | LTP at the moment of late hit |
| `late_hit_at` | IST timestamp when late hit was detected |

## Function Call Chain

```
_save_analysis_and_setups(validated, body, enriched_strikes, provider, mode, algo_features)
    ├── _ensure_analysis_tables(con)      # idempotent guard
    ├── INSERT INTO ai_analyses           # persist analysis record, including new algo+gating columns
    │         (flow_bias, structural_bias, pin_score from algo_features;
    │          algo_confidence, confluence_score, trend_bonus, gating_note from validated)
    ├── SELECT active setups for ATM      # check existing open positions (fetches entry_price)
    ├── if no active: _insert_setup_row() × up to 4  # fresh originals
    ├── if active + changed:
    │       → UPDATE old setup(s) as SUPERSEDED with P&L at current LTP
    │       → _insert_setup_row(is_revision=1, parent_id=...) for each changed key
    └── invalidate _perf_cache[sym] and _outputs_cache[sym] on every code path

_insert_setup_row(con, analysis_id, sym, now_str, now, tf, dur_min, inst, ltp, atm, spot, s, ...)
    └── _calc_prices(ltp, direction, target_pct, stop_pct)
            → computes target_price and stop_price
        INSERT INTO trade_setups

_evaluate_pending_setups(symbol)
    ├── _ensure_analysis_tables(con)
    ├── SELECT evaluated=0 setups (includes eval_at)
    ├── SELECT latest oi_snapshots (rowid, strikes_json, spot_price)
    │     → if rowid unchanged: reuse _ltp_cache_m[symbol] (no JSON re-parse)
    │     → if new rowid: parse strikes_json, update _ltp_cache_m[symbol] + _ltp_snap_id[symbol]
    ├── PASS 1 — for each evaluated=0 setup:
    │     UPDATE evaluated=1 if HIT TARGET / HIT STOP / TIME EXIT / MARKET CLOSE
    └── PASS 2 — late-hit tracking (skipped if market_closed):
          SELECT evaluated=1, outcome_note='TIME EXIT', late_hit_target=0,
                 late_hit_stop=0, DATE(created_at)=today
          → UPDATE late_hit_target/late_hit_stop + late_price + late_hit_at if hit
```

`_setup_key(inst, tf)` — helper that returns the canonical key string, e.g. `_setup_key("CE", "15min")` → `"atm_ce_15min"`. Used internally to avoid repeated inline string formatting.

## Performance Payload (`_build_performance_payload`)

Returns a structured dict used by `ai_analysis._apply_trade_gating()` to compute the performance multiplier and by the AI prompt as `performance_feedback`.

**Signature**: `_build_performance_payload(symbol, n_analyses=30) -> dict`

**Structure**:
```json
{
  "symbol": "NIFTY",
  "sample_size_analyses": 25,
  "sample_size_setups": 68,
  "overall": {
    "total": 68,
    "evaluated": 52,
    "running": 16,
    "hit_target": 31,
    "hit_stop": 12,
    "time_exit": 5,
    "market_close": 3,
    "superseded": 1,
    "target_hit_rate_pct": 59.6,
    "stop_hit_rate_pct": 23.1,
    "avg_realized_pnl_pct": 4.2
  },
  "by_setup": {
    "CE_15min_SELL": { ... same fields ... },
    "PE_15min_BUY":  { ... same fields ... }
  },
  "confidence_buckets": {
    "lt_40":  { ... },
    "40_70":  { ... },
    "gt_70":  { ... }
  },
  "recent_analyses": [
    {
      "analysis_id": 42,
      "created_at": "2026-03-11 10:45:00",
      "bias": "Bearish",
      "confidence": 62.0,
      "setups": [
        {"key": "CE_15min", "direction": "SELL", "status": "HIT TARGET", "pnl_pct": 11.2}
      ]
    }
  ]
}
```

### Caching

Both `_build_performance_payload` and `_build_previous_outputs` cache their results in module-level dicts (`_perf_cache`, `_outputs_cache`) keyed by symbol:

- **TTL**: 300 seconds (5 minutes). After expiry the next call recomputes from DB.
- **Invalidation**: `_save_analysis_and_setups` pops the cache entry for the symbol on every code path (fresh setups, revision setups, and analysis-only saves). This ensures the next request always reflects newly saved data.
- **Effect**: Eliminates repeated DB queries + O(n²) aggregation on every `/api/analyse-with-history` and `/api/analyse-all` button press within the same 5-minute window.

```python
_CACHE_TTL    = 300.0
_perf_cache:    dict[str, tuple[float, dict]] = {}  # symbol → (monotonic_time, payload)
_outputs_cache: dict[str, tuple[float, list]] = {}  # symbol → (monotonic_time, list)
```

### LTP Cache

`_evaluate_pending_setups` uses a module-level LTP cache to avoid re-parsing the full `strikes_json` blob on every 5-minute evaluation tick:

```python
_ltp_snap_id: dict[str, int]  = {}  # symbol → last snapshot rowid parsed
_ltp_cache_m: dict[str, dict] = {}  # symbol → {(strike, inst): ltp}
```

The snapshot query now fetches `rowid` alongside `strikes_json`. If the rowid is unchanged from the previous tick, the existing cached dict is reused directly. Only a new rowid triggers a JSON parse and cache rebuild.

`_build_performance_context(symbol, n)` is a backward-compatible wrapper that returns a compact summary string by calling `_build_performance_payload` internally (benefits from the same cache).

## API: GET /trade-setups

**Query params**: `symbol` (default: NIFTY), `limit` (default: 40)

**Response**: List of trade setup rows with extra computed fields:

| Field | Description |
|-------|-------------|
| All `trade_setups` columns | Raw DB values |
| `bias`, `bull_score`, `bear_score`, `confidence` | Joined from `ai_analyses` |
| `current_price` | Live LTP from latest oi_snapshots (null if unavailable) |
| `current_pnl_pct` | Live P&L % for open setups (null if evaluated or no price) |
| `pct_to_target` | % distance remaining to target price (null if evaluated) |

Example response item:
```json
{
  "id": 42,
  "symbol": "NIFTY",
  "timeframe": "15min",
  "instrument": "CE",
  "direction": "SELL",
  "strike": 24950,
  "entry_price": 85.5,
  "target_price": 74.5,
  "stop_price": 90.6,
  "target_pct": 12.0,
  "stop_pct": 6.0,
  "evaluated": 0,
  "outcome_note": null,
  "bias": "Bearish",
  "confidence": 62.0,
  "current_price": 80.2,
  "current_pnl_pct": 6.2,
  "pct_to_target": 7.2
}
```

## API: GET /analysis-history

**Query params**: `symbol` (default: NIFTY), `limit` (default: 20)

**Response**: List of recent AI analyses, newest first:

```json
[
  {
    "id": 18,
    "created_at": "2026-03-11 10:45:00",
    "provider": "anthropic",
    "spot": 24937.5,
    "atm": 24950,
    "bias": "Bearish",
    "bias_strength": "Moderate",
    "bull_score": 28.5,
    "bear_score": 45.2,
    "range_score": 26.3,
    "confidence": 62.0,
    "support_zones": "[24800, 24850, 24900]",
    "resistance_zones": "[25000, 25050, 25100]",
    "atm_classification": "CE writers capping 24950",
    "short_term_signal": "Bearish Bias (Calls building faster)",
    "scenarios_json": "{\"break_up\": \"...\", \"break_down\": \"...\", \"range_hold\": \"...\"}"
  }
]
```

Note: `support_zones`, `resistance_zones`, and `scenarios_json` are stored and returned as JSON strings (not parsed).
