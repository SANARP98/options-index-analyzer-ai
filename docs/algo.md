# algo.py — Pure Computation

## Purpose

All deterministic computation logic with zero DB or HTTP dependencies. Takes raw option chain data as input and returns enriched strike rows and analytical feature dicts. Designed to be importable anywhere without side effects.

## Function Signatures

```python
def _safe_int(v: Any, default: int = 0) -> int
```
Coerces any value to int via float conversion. Returns `default` on None or error.

```python
def _safe_float(v: Any, default: float = 0.0) -> float
```
Coerces any value to float. Returns `default` on None or error.

```python
def _classify_action(price_chg: float, oi_chg: int) -> str
```
Maps price and OI direction to one of: `Long Build`, `Short Build`, `Short Covering`, `Long Unwinding`, `Neutral`.

```python
def _build_strike_index(strikes: list[dict]) -> dict[int, dict]
```
Builds a dict keyed by `strike` integer from a list of strike dicts. Used to look up prior-snapshot data by strike when computing interval deltas.

```python
def _select_prev_snapshot(history: list[dict], current_timestamp: str | None) -> dict | None
```
Finds the most recent snapshot in `history` whose timestamp differs from `current_timestamp`. Falls back to `history[-2]` if timestamp matching fails. Returns None if history is empty or has only one entry.

```python
def _enrich_strikes_for_ai(
    current_strikes: list[dict],
    prev_snapshot: dict | None,
    atm: int,
    strike_step: int,
) -> list[dict]
```
Transforms raw strike rows into enriched rows suitable for the AI prompt and algo scoring. Returns sorted list by strike key `k`.

```python
def _effective_action(strike_row: dict, side: str) -> str
```
Returns `{side}_act_interval` if available (not N/A), else falls back to `{side}_act_cum`. Prefers interval-level data over cumulative data.

```python
def _compute_algo_features(strikes: list[dict], atm: int, agg: dict) -> dict
```
Deterministic scoring of support/resistance zones, bias, and scenario narrative from enriched strike rows and aggregate snapshot data.

## What `_enrich_strikes_for_ai()` Adds

Each input strike dict (from `analyze_symbol().strikes`) is transformed to add:

| Field | Description |
|-------|-------------|
| `k` | Strike integer (renamed from `strike`) |
| `dist_steps` | Distance from ATM in strike steps |
| `ce_oi_delta` | CE OI change vs previous snapshot (null if first reading) |
| `pe_oi_delta` | PE OI change vs previous snapshot (null if first reading) |
| `ce_ltp_delta` | CE LTP change vs previous snapshot (null if first reading) |
| `pe_ltp_delta` | PE LTP change vs previous snapshot (null if first reading) |
| `ce_act_cum` | Cumulative action since 9:15 AM (from ce_price_chg + ce_chg) |
| `pe_act_cum` | Cumulative action since 9:15 AM |
| `ce_act_interval` | Action since last snapshot (N/A if no previous) |
| `pe_act_interval` | Action since last snapshot (N/A if no previous) |
| `ce_vol` | CE total traded volume (renamed from ce_volume) |
| `pe_vol` | PE total traded volume |

## What `_compute_algo_features()` Returns

Key fields in the output dict:

| Field | Type | Description |
|-------|------|-------------|
| `support_zones` | list[int] | 3 strike levels below/at spot with strongest put writing |
| `resistance_zones` | list[int] | 3 strike levels above/at spot with strongest call writing |
| `expected_range` | str | `"<support>–<resistance>"` based on top candidates |
| `weighted_dominance` | int | Weighted put_chg minus call_chg (positive = bullish) |
| `bias` | str | Bullish / Bearish / Neutral / Indecision |
| `bias_strength` | str | Strong / Moderate / Weak |
| `bull_score` | float | 0–100, proportional share of bullish evidence |
| `bear_score` | float | 0–100, proportional share of bearish evidence |
| `range_score` | float | 0–100, proportional share of range-bound evidence |
| `confidence` | float | Spread between top two scores (0 = tied, 100 = dominant) |
| `flow_bias` | str | Interval OI flow direction (Bullish/Bearish/Neutral) |
| `structural_bias` | str | Cumulative chg_difference direction |
| `pin_score` | float | 0 / 0.5 / 1.0 — how strongly writers are pinning ATM |
| `atm_classification` | str | Describes ATM CE + PE action |
| `fresh_money_zone` | str | Strikes with highest combined OI activity |
| `writer_buyer_summary` | str | Counts of writing vs buying activity chain-wide |
| `key_risk` | str | Put OI unwind above ATM if detected, else "No unwind" |
| `short_term_signal` | str | Passes through aggregate `sentiment` |
| `scenarios` | dict | break_up, break_down, range_hold narrative strings |

### Scoring Formula

```
bull_raw  = dom_pct×35 + chg_pct×30 + flow_pct×25 + (put_writers/n)×10
bear_raw  = -dom_pct×35 + -chg_pct×30 + -flow_pct×25 + (call_writers/n)×10
range_raw = (1-|chg_pct|)×20 + (1-|dom_pct|)×15 + build_balance×25 + pin_score×20 + (1-|flow_pct|)×20
```

Scores are normalised to sum to 100.

### Bias Rules
- `range_score >= 40` and `|bull - bear| <= 12` → Indecision
- `bull >= bear + 8` and `bull >= range` → Bullish
- `bear >= bull + 8` and `bear >= range` → Bearish
- `range >= max(bull, bear)` → Indecision
- Otherwise → Neutral
