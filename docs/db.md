# db.py — Database Layer

## Purpose

All SQLite operations for the NSE OI Analyser. Handles schema creation and migration, snapshot persistence, data pruning, and loading historical data into the in-memory ring buffer on startup.

## Table Schemas

### oi_snapshots

Primary storage for every option chain poll result.

| Column | Type | Description |
|--------|------|-------------|
| id | INTEGER PK | Auto-increment |
| timestamp | TEXT | `YYYY-MM-DD HH:MM:SS` |
| symbol | TEXT | NIFTY or BANKNIFTY |
| expiry | TEXT | Nearest expiry date string |
| spot_price | REAL | Underlying index price |
| strike_step | INTEGER | Step size between strikes (e.g. 50, 100) |
| wings | INTEGER | Number of strikes each side of ATM |
| atm | INTEGER | At-the-money strike |
| rows_used | INTEGER | Number of strikes included |
| total_put_oi | INTEGER | Sum of put OI across selected strikes |
| total_call_oi | INTEGER | Sum of call OI across selected strikes |
| difference | INTEGER | total_put_oi - total_call_oi |
| total_put_chg | INTEGER | Sum of put OI change since open |
| total_call_chg | INTEGER | Sum of call OI change since open |
| chg_difference | INTEGER | total_put_chg - total_call_chg |
| filtered_pcr | REAL | Put/Call OI ratio |
| direction_change_pct | REAL | % dominance of put change over call change |
| difference_trend | TEXT | Strengthening / Weakening / Flat / ⚠ Continuously Weakening |
| sentiment | TEXT | Classified market sentiment string |
| total_put_price_chg | REAL | Sum of put LTP change since open |
| total_call_price_chg | REAL | Sum of call LTP change since open |
| pre_analysis | INTEGER | 1 if snapshot taken before 9:45 AM |
| total_call_volume | INTEGER | Sum of call traded volume |
| total_put_volume | INTEGER | Sum of put traded volume |
| atm_ce_iv | REAL | ATM call implied volatility |
| atm_pe_iv | REAL | ATM put implied volatility |
| strikes_json | TEXT | JSON array of per-strike data dicts |

### ai_analyses

One row per AI analysis call result.

| Column | Type | Description |
|--------|------|-------------|
| id | INTEGER PK | Auto-increment |
| created_at | TEXT | Timestamp of analysis |
| symbol | TEXT | NIFTY or BANKNIFTY |
| provider | TEXT | anthropic or openai |
| spot | REAL | Spot price at time of analysis |
| atm | INTEGER | ATM strike used |
| bias | TEXT | Bullish / Bearish / Neutral / Indecision |
| bias_strength | TEXT | Strong / Moderate / Weak |
| bull_score | REAL | 0–100 |
| bear_score | REAL | 0–100 |
| range_score | REAL | 0–100 |
| confidence | REAL | 0–100 (spread between top two scores) |
| support_zones | TEXT | JSON array of 3 strike integers |
| resistance_zones | TEXT | JSON array of 3 strike integers |
| atm_classification | TEXT | ATM behavior description |
| fresh_money_zone | TEXT | Where new OI is concentrated |
| writer_buyer_summary | TEXT | Call/put writing vs buying counts |
| key_risk | TEXT | Primary structural risk |
| short_term_signal | TEXT | 30–60 min outlook |
| scenarios_json | TEXT | JSON: break_up, break_down, range_hold |
| raw_json | TEXT | Full validated AI output JSON |
| mode | TEXT | `standard` or other mode tag |
| flow_bias | TEXT | Deterministic OI-flow direction (`Bullish`/`Bearish`/`Neutral`) from `algo_features` |
| structural_bias | TEXT | Structural bias from writer/builder counts from `algo_features` |
| pin_score | REAL | ATM concentration score 0–100 from `algo_features` |
| algo_confidence | REAL | Deterministic score-gap metric used in confluence formula |
| confluence_score | REAL | Final weighted confluence that drives TAKE_TRADE/WAIT decision |
| trend_bonus | REAL | Momentum bonus added to confluence (0 if Fix 2 did not fire) |
| gating_note | TEXT | Explanation when Fix 3 soft-gate override fires; empty string otherwise |

**Note:** `flow_bias`, `structural_bias`, `pin_score`, `algo_confidence`, `confluence_score`, `trend_bonus`, and `gating_note` were previously only embedded in `raw_json`. They are now stored as queryable columns so trade outcomes can be correlated with gating decisions over time.

### trade_setups

One row per individual trade recommendation (4 per analysis: CE/PE × 15min/1hr).

| Column | Type | Description |
|--------|------|-------------|
| id | INTEGER PK | Auto-increment |
| analysis_id | INTEGER | FK → ai_analyses.id |
| created_at | TEXT | Timestamp |
| symbol | TEXT | NIFTY or BANKNIFTY |
| timeframe | TEXT | 15min or 1hr |
| instrument | TEXT | CE or PE |
| direction | TEXT | BUY or SELL |
| strike | INTEGER | ATM strike |
| entry_price | REAL | LTP at time of setup creation |
| target_price | REAL | Computed from entry × (1 ± target_pct/100) |
| stop_price | REAL | Computed from entry × (1 ∓ stop_pct/100) |
| target_pct | REAL | Target % from AI |
| stop_pct | REAL | Stop % from AI |
| spot_at_entry | REAL | Underlying price at creation |
| rationale | TEXT | AI rationale text |
| eval_at | TEXT | When the timeframe expires (metadata only) |
| evaluated | INTEGER | 0=open, 1=closed |
| price_at_eval | REAL | LTP when closed |
| spot_at_eval | REAL | Spot when closed |
| hit_target | INTEGER | 1 if target was reached |
| hit_stop | INTEGER | 1 if stop was hit |
| pnl_pct | REAL | Realised P&L % |
| outcome_note | TEXT | HIT TARGET / HIT STOP / TIME EXIT / MARKET CLOSE / SUPERSEDED |
| is_revision | INTEGER | 1 if this row revises a previous setup |
| parent_id | INTEGER | FK → original trade_setups.id |
| revision_note | TEXT | What changed (e.g. "Direction BUY→SELL") |
| late_hit_target | INTEGER | 1 if target was hit after TIME EXIT, within same trading day |
| late_hit_stop | INTEGER | 1 if stop was hit after TIME EXIT, within same trading day |
| late_price | REAL | LTP at the moment of late hit |
| late_hit_at | TEXT | IST timestamp when late hit was detected |

## Function Signatures

```python
def init_db() -> None
```
Creates all three tables and indexes if they don't exist. Runs ALTER TABLE migrations for new columns on existing DBs. Sets WAL journal mode for concurrent access. Called once at app startup from `app.py`.

```python
def save_to_db(res: dict) -> None
```
Inserts one row into `oi_snapshots`. Extracts `atm_ce_iv`/`atm_pe_iv` from nested `atm_iv` dict. Serialises `strikes` list to JSON in `strikes_json`.

```python
def _prune_old_data(days: int = 60) -> None
```
Deletes `oi_snapshots` rows older than `days` days. VACUUMs the DB if any rows were deleted. Called once at startup after `init_db()`.

```python
def _ensure_analysis_tables(con) -> None
```
Idempotent: creates `ai_analyses` and `trade_setups` if absent, and runs ALTER TABLE migrations for all new columns added after initial schema. Migration list includes the three revision columns, four late-hit columns, and seven algo/gating columns (`flow_bias`, `structural_bias`, `pin_score`, `algo_confidence`, `confluence_score`, `trend_bonus`, `gating_note`). Called inside every DB write/read function in `trade_setups.py` so it never assumes the tables exist.

```python
def _load_today_history(history: dict) -> None
```
Populates the in-memory `history` dict from the DB on startup. Tries today's market-hours rows first; falls back to the most recent MAX_HISTORY rows from any date. Called once at module load time in `stream.py`.

## When Each Function Is Called

- `init_db()` — once at app startup (`app.py`)
- `_prune_old_data()` — once at app startup after init (`app.py`)
- `_ensure_analysis_tables()` — every time `trade_setups.py` functions open a DB connection (idempotent guard)
- `save_to_db()` — on every successful poll tick in `stream._poll_and_broadcast()`
- `_load_today_history()` — at `stream.py` module import time to warm the in-memory buffer
