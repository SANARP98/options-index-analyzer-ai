# OI Analyser — ML Database Guide

This document is the authoritative reference for training ML models on `oi_data.db`. It covers every table, every column, the exact data types and value ranges, how data is collected and written, and practical Python recipes for loading and building feature matrices.

---

## 1. Database Overview

**File:** `oi_data.db` (SQLite 3)
**Journal mode:** WAL (Write-Ahead Logging) — safe for concurrent reads
**Retention:** 60 days of `oi_snapshots` (pruned at app startup)
**Size as of Mar 2026:** ~2 MB (grows ~100–200 KB per trading day)

### Three tables

| Table | Rows per day (approx) | Purpose |
|---|---|---|
| `oi_snapshots` | ~18 (1 per 5 min × 9:15–15:30) | Raw OI chain snapshots — primary training data |
| `ai_analyses` | 0–N (user-triggered) | AI model outputs — optional label / feature source |
| `trade_setups` | 0–4 per analysis | Trade recommendations with real outcomes — labeled dataset |

---

## 2. Table: `oi_snapshots`

### What it is

One row is written every time `stream._poll_and_broadcast()` successfully fetches the NSE option chain during market hours (09:15–15:30 IST). The polling interval is **5 minutes**. Data outside market hours is never written.

### Schema

```sql
CREATE TABLE oi_snapshots (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp            TEXT,
    symbol               TEXT,
    expiry               TEXT,
    spot_price           REAL,
    strike_step          INTEGER,
    wings                INTEGER,
    atm                  INTEGER,
    rows_used            INTEGER,
    total_put_oi         INTEGER,
    total_call_oi        INTEGER,
    difference           INTEGER,
    total_put_chg        INTEGER,
    total_call_chg       INTEGER,
    chg_difference       INTEGER,
    filtered_pcr         REAL,
    direction_change_pct REAL,
    difference_trend     TEXT,
    sentiment            TEXT,
    total_put_price_chg  REAL,
    total_call_price_chg REAL,
    pre_analysis         INTEGER,
    total_call_volume    INTEGER,
    total_put_volume     INTEGER,
    atm_ce_iv            REAL,
    atm_pe_iv            REAL,
    strikes_json         TEXT
)
```

### Column-by-column reference

#### Identity & time

| Column | Type | Example | Notes |
|---|---|---|---|
| `id` | INTEGER | 1, 2, 3 | Auto-increment PK. Not a feature. |
| `timestamp` | TEXT | `2026-03-11 09:20:00` | Local IST time, `YYYY-MM-DD HH:MM:SS`. Use as index. |
| `symbol` | TEXT | `NIFTY` | `NIFTY` or `BANKNIFTY` |
| `expiry` | TEXT | `13-Mar-2026` | Nearest weekly expiry at time of fetch |
| `pre_analysis` | INTEGER | 0 or 1 | **1** if snapshot was before 09:45 AM — early readings have noisy OI data; exclude from ML training or flag separately |

#### Underlying & chain config

| Column | Type | Example | Notes |
|---|---|---|---|
| `spot_price` | REAL | 22547.80 | NSE index spot price at fetch time |
| `atm` | INTEGER | 22550 | At-the-money strike = nearest strike to spot (rounded to `strike_step`) |
| `strike_step` | INTEGER | 50 | Step between strikes. NIFTY=50, BANKNIFTY=100 typically |
| `wings` | INTEGER | 7 | Strikes fetched each side of ATM (default 7 → 15 strikes total) |
| `rows_used` | INTEGER | 15 | Actual number of strikes processed |

#### Aggregate OI — absolute (cumulative from trade day open)

These are **sums across `rows_used` strikes** for the selected window around ATM.

| Column | Type | Notes |
|---|---|---|
| `total_put_oi` | INTEGER | Total open interest across all Put strikes in the window |
| `total_call_oi` | INTEGER | Total open interest across all Call strikes in the window |
| `difference` | INTEGER | `total_put_oi − total_call_oi`. Positive = more put OI (bullish positioning signal) |
| `total_put_chg` | INTEGER | Sum of put OI change since 09:15 AM open across selected strikes |
| `total_call_chg` | INTEGER | Sum of call OI change since 09:15 AM open across selected strikes |
| `chg_difference` | INTEGER | `total_put_chg − total_call_chg`. Positive = put writers dominant → bullish signal |

#### Derived aggregate metrics

| Column | Type | Example | Notes |
|---|---|---|---|
| `filtered_pcr` | REAL | 0.9821 | Put/Call OI ratio = `total_put_oi / total_call_oi`. PCR > 1 = more put OI = bullish (contrarian). Null if `total_call_oi = 0` |
| `direction_change_pct` | REAL | 34.5 | `(chg_difference / (|total_put_chg| + |total_call_chg|)) × 100`. Measures directional dominance of OI change flow. Range: −100 to +100. Positive = put-side dominant |
| `difference_trend` | TEXT | `Strengthening` | Trajectory of `difference` vs prior snapshot. Values: `Strengthening`, `Weakening`, `Flat`, `⚠ Continuously Weakening`, `N/A` (first reading) |
| `sentiment` | TEXT | `Bullish Bias (Puts building faster)` | Rule-based sentiment string derived from `total_put_chg`, `total_call_chg`, and `chg_difference`. See §2.1 below for all possible values |

#### Price change aggregates

| Column | Type | Notes |
|---|---|---|
| `total_put_price_chg` | REAL | Sum of LTP change since open across all put strikes in window |
| `total_call_price_chg` | REAL | Sum of LTP change since open across all call strikes in window |

#### Volume

| Column | Type | Notes |
|---|---|---|
| `total_call_volume` | INTEGER | Sum of total traded volume (calls) across selected strikes today |
| `total_put_volume` | INTEGER | Sum of total traded volume (puts) across selected strikes today |

#### ATM Implied Volatility

| Column | Type | Notes |
|---|---|---|
| `atm_ce_iv` | REAL | ATM call strike implied volatility % (0–200 typical range) |
| `atm_pe_iv` | REAL | ATM put strike implied volatility % (0–200 typical range) |

IV skew: `atm_pe_iv > atm_ce_iv` = hedging/fear bias. `atm_ce_iv > atm_pe_iv` = upside speculation.

#### Per-strike data blob

| Column | Type | Notes |
|---|---|---|
| `strikes_json` | TEXT | JSON array of per-strike dicts. See §2.2 for full structure |

---

### 2.1 Sentiment value enumeration

All possible values of the `sentiment` column (rule-based, deterministic):

```
"Bullish (Put writing + Call unwinding)"
"Bullish Bias (Puts building faster)"
"Bullish Lean"
"Bearish (Call writing + Put unwinding)"
"Bearish Bias (Calls building faster)"
"Bearish Lean"
"Indecision (Both building — wait for dominance)"
"Neutral / No clear dominance"
```

For ML: encode as ordinal (-3 to +3) or one-hot.

---

### 2.2 `strikes_json` — per-strike structure

Each element in the JSON array represents one strike price and contains raw NSE data. The array is **sorted ascending by strike price**.

```json
[
  {
    "strike":    22500,
    "ce_ltp":    85.50,
    "ce_oi":     1234567,
    "ce_chg":    45000,
    "ce_price_chg": 12.50,
    "ce_volume":  89000,
    "ce_iv":     14.23,
    "pe_oi":     987654,
    "pe_chg":    -12000,
    "pe_price_chg": -5.75,
    "pe_volume":  56000,
    "pe_iv":     15.10,
    "pe_ltp":    62.30
  },
  ...
]
```

#### Per-strike column meanings

| Field | Type | Description |
|---|---|---|
| `strike` | int | Strike price |
| `ce_ltp` | float | Call Last Traded Price (₹) |
| `ce_oi` | int | Call Open Interest (absolute, not delta) |
| `ce_chg` | int | Call OI change since 09:15 AM open |
| `ce_price_chg` | float | Call LTP change since open (₹) |
| `ce_volume` | int | Call total traded volume today |
| `ce_iv` | float | Call Implied Volatility (%) |
| `pe_ltp` | float | Put Last Traded Price (₹) |
| `pe_oi` | int | Put Open Interest (absolute) |
| `pe_chg` | int | Put OI change since open |
| `pe_price_chg` | float | Put LTP change since open (₹) |
| `pe_volume` | int | Put total traded volume today |
| `pe_iv` | float | Put Implied Volatility (%) |

#### Action classification (derived, not stored — computed at runtime)

The app computes these derived labels at runtime (not stored in DB) using:

```
Long Build     = price_chg > 0 AND oi_chg > 0   (buyers adding)
Short Build    = price_chg < 0 AND oi_chg > 0   (writers adding — key resistance/support)
Short Covering = price_chg > 0 AND oi_chg < 0   (writers closing)
Long Unwinding = price_chg < 0 AND oi_chg < 0   (longs exiting)
Neutral        = anything else
```

For ML: derive these labels per-strike by computing `ce_price_chg × sign(ce_chg)` etc.

---

### 2.3 Indexes on `oi_snapshots`

```sql
CREATE INDEX idx_oi_symbol_ts ON oi_snapshots(symbol, timestamp);
CREATE INDEX idx_oi_ts ON oi_snapshots(timestamp);
```

---

## 3. Table: `ai_analyses`

### What it is

One row per AI analysis call (triggered by user from the frontend or via `/api/analyse`). These are NOT written on every poll tick — only when a human (or automated script) requests analysis. Contains the output of Claude/GPT-4o after interpreting an OI snapshot.

### Schema

```sql
CREATE TABLE ai_analyses (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at           TEXT,
    symbol               TEXT,
    provider             TEXT,
    spot                 REAL,
    atm                  INTEGER,
    bias                 TEXT,
    bias_strength        TEXT,
    bull_score           REAL,
    bear_score           REAL,
    range_score          REAL,
    confidence           REAL,
    support_zones        TEXT,
    resistance_zones     TEXT,
    atm_classification   TEXT,
    fresh_money_zone     TEXT,
    writer_buyer_summary TEXT,
    key_risk             TEXT,
    short_term_signal    TEXT,
    scenarios_json       TEXT,
    raw_json             TEXT
)
```

### Column reference

| Column | Type | Values / Notes |
|---|---|---|
| `id` | INTEGER | PK |
| `created_at` | TEXT | IST timestamp `YYYY-MM-DD HH:MM:SS` |
| `symbol` | TEXT | `NIFTY` or `BANKNIFTY` |
| `provider` | TEXT | `anthropic` or `openai` |
| `spot` | REAL | Spot price at analysis time |
| `atm` | INTEGER | ATM strike |
| `bias` | TEXT | `Bullish`, `Bearish`, `Neutral`, `Indecision` |
| `bias_strength` | TEXT | `Strong`, `Moderate`, `Weak` |
| `bull_score` | REAL | 0–100. AI's bullish conviction score |
| `bear_score` | REAL | 0–100. AI's bearish conviction score |
| `range_score` | REAL | 0–100. AI's range/sideways conviction score |
| `confidence` | REAL | 0–100. Spread between top 2 scores. High = clear bias |
| `support_zones` | TEXT | JSON array of 3 strike integers, e.g. `[22400, 22450, 22500]` |
| `resistance_zones` | TEXT | JSON array of 3 strike integers, e.g. `[22550, 22600, 22650]` |
| `atm_classification` | TEXT | Free text description of ATM behavior |
| `fresh_money_zone` | TEXT | Where new OI is concentrated |
| `writer_buyer_summary` | TEXT | Call/put writing vs buying counts across chain |
| `key_risk` | TEXT | Primary structural risk the AI identified |
| `short_term_signal` | TEXT | 30–60 min directional outlook |
| `scenarios_json` | TEXT | JSON: `{"break_up": "...", "break_down": "...", "range_hold": "..."}` |
| `raw_json` | TEXT | Full validated AI output including all trade setups and confluence data |

### ML use of `ai_analyses`

- `bias` + `bias_strength` + `confidence` = AI prediction labels that can be compared against actual market movement
- `bull_score`, `bear_score`, `range_score` = soft probability estimates (sum to ~100) useful as training features or targets
- `support_zones`, `resistance_zones` = can be compared against subsequent price action to measure accuracy
- Join with `trade_setups` via `id = analysis_id` to get outcome labels for each AI call

---

## 4. Table: `trade_setups`

### What it is

The most valuable table for supervised ML. Each AI analysis generates up to **4 trade setup rows** (ATM CE 15min, ATM PE 15min, ATM CE 1hr, ATM PE 1hr). Each setup is then automatically evaluated against live price data:
- Target hit → closed with `HIT TARGET`
- Stop hit → closed with `HIT STOP`
- Market closes without either → `MARKET CLOSE` exit
- Timeframe elapsed → `TIME EXIT`
- Superseded by a direction-change revision → `SUPERSEDED`

This gives you a **labeled dataset of option trade outcomes** with entry/exit prices and P&L.

### Schema

```sql
CREATE TABLE trade_setups (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    analysis_id   INTEGER,          -- FK → ai_analyses.id
    created_at    TEXT,
    symbol        TEXT,
    timeframe     TEXT,
    instrument    TEXT,
    direction     TEXT,
    strike        INTEGER,
    entry_price   REAL,
    target_price  REAL,
    stop_price    REAL,
    target_pct    REAL,
    stop_pct      REAL,
    spot_at_entry REAL,
    rationale     TEXT,
    eval_at       TEXT,
    evaluated     INTEGER DEFAULT 0,
    price_at_eval REAL,
    spot_at_eval  REAL,
    hit_target    INTEGER,
    hit_stop      INTEGER,
    pnl_pct       REAL,
    outcome_note  TEXT,
    is_revision   INTEGER DEFAULT 0,
    parent_id     INTEGER,
    revision_note TEXT
)
```

### Column reference

#### Setup definition (written at creation)

| Column | Type | Values | Notes |
|---|---|---|---|
| `id` | INTEGER | PK | |
| `analysis_id` | INTEGER | FK | Links to `ai_analyses.id` |
| `created_at` | TEXT | IST timestamp | When setup was created |
| `symbol` | TEXT | `NIFTY`, `BANKNIFTY` | |
| `timeframe` | TEXT | `15min`, `1hr` | Duration class |
| `instrument` | TEXT | `CE`, `PE` | Call or Put |
| `direction` | TEXT | `BUY`, `SELL` | BUY=long option; SELL=write option |
| `strike` | INTEGER | e.g. 22550 | ATM strike at time of setup |
| `entry_price` | REAL | e.g. 85.50 | Option LTP at creation moment |
| `target_price` | REAL | e.g. 98.33 | `entry × (1 + target_pct/100)` for BUY; `entry × (1 − target_pct/100)` for SELL |
| `stop_price` | REAL | e.g. 78.66 | `entry × (1 − stop_pct/100)` for BUY; `entry × (1 + stop_pct/100)` for SELL |
| `target_pct` | REAL | 5–50 | % gain from entry to target |
| `stop_pct` | REAL | 3–20 | % loss from entry to stop |
| `spot_at_entry` | REAL | e.g. 22547.80 | Underlying index price at creation |
| `rationale` | TEXT | Free text | AI rationale for the trade |
| `eval_at` | TEXT | IST timestamp | Scheduled evaluation time (entry + timeframe) |

#### Lifecycle / outcome (written at evaluation)

| Column | Type | Values | Notes |
|---|---|---|---|
| `evaluated` | INTEGER | 0, 1 | 0 = still active/running; 1 = closed |
| `price_at_eval` | REAL | e.g. 92.00 | Option LTP when setup was closed |
| `spot_at_eval` | REAL | e.g. 22610.50 | Underlying price when closed |
| `hit_target` | INTEGER | 0, 1 | 1 = target was reached |
| `hit_stop` | INTEGER | 0, 1 | 1 = stop was hit |
| `pnl_pct` | REAL | e.g. 7.60 | Realized P&L %: `(price_at_eval − entry) / entry × 100` for BUY; negated for SELL |
| `outcome_note` | TEXT | see below | How the setup was closed |

#### `outcome_note` values

| Value | Meaning |
|---|---|
| `HIT TARGET` | Option price reached `target_price` |
| `HIT STOP` | Option price hit `stop_price` |
| `TIME EXIT` | `eval_at` timestamp elapsed without target/stop |
| `MARKET CLOSE` | 15:30 IST market close without prior exit |
| `SUPERSEDED` | AI revised direction/targets; old setup replaced by new one |

#### Revision tracking

| Column | Type | Notes |
|---|---|---|
| `is_revision` | INTEGER | 1 if this row replaces a prior setup due to direction/target change |
| `parent_id` | INTEGER | FK → the original `trade_setups.id` this revision supersedes |
| `revision_note` | TEXT | Description of what changed, e.g. `"Direction BUY→SELL, Target 15→22%"` |

### When is a setup revised?

A new revision is created when a subsequent AI analysis on the same ATM shows:
- Direction flip (BUY → SELL or vice versa), **or**
- Target % changed by > 3 percentage points, **or**
- Stop % changed by > 3 percentage points

The old active setup is marked `evaluated=1, outcome_note='SUPERSEDED'` with a snapshot P&L.

---

## 5. Indexes

```sql
-- oi_snapshots
CREATE INDEX idx_oi_symbol_ts ON oi_snapshots(symbol, timestamp);
CREATE INDEX idx_oi_ts ON oi_snapshots(timestamp);

-- ai_analyses
CREATE INDEX idx_ai_sym ON ai_analyses(symbol, created_at);

-- trade_setups
CREATE INDEX idx_setup_eval ON trade_setups(evaluated, eval_at);
CREATE INDEX idx_setup_sym  ON trade_setups(symbol, created_at);
```

---

## 6. Data Collection Pipeline

Understanding exactly how data flows into the DB is important for feature engineering.

```
NSE India API (option-chain-v3)
  ↓  fetch every 5 min, market hours 09:15–15:30 IST
NSETrendingOITracker.analyze_symbol()     [nse_tracker.py]
  → returns dict with aggregate stats + strikes list
  ↓
stream._poll_and_broadcast()              [stream.py]
  → appends to in-memory ring buffer (maxlen=200 per symbol)
  → calls save_to_db(res)
  ↓
db.save_to_db()                           [db.py]
  → extracts atm_ce_iv, atm_pe_iv from nested atm_iv dict
  → serializes strikes list to JSON → strikes_json
  → INSERT INTO oi_snapshots
```

**Key facts for ML:**

1. `timestamp` is local IST, no timezone suffix — treat all times as Asia/Kolkata
2. `ce_chg`, `pe_chg` in `strikes_json` are **cumulative since 09:15 AM**, not since last snapshot. To get per-5-min delta, subtract the prior snapshot's value for the same strike.
3. `total_put_chg`, `total_call_chg` are also cumulative — the same subtraction applies.
4. First snapshot of the day (09:15–09:20) will have `pre_analysis=1` if before 09:45. Exclude from training or treat as a separate phase.
5. Expiry rolls typically happen mid-week (Thursday). After rollover, `expiry` changes and OI resets — this creates a discontinuity. Always check `expiry` when computing cross-snapshot deltas.

---

## 7. Python Loading Recipes

### Basic load with pandas

```python
import sqlite3
import pandas as pd
import json

DB_PATH = "oi_data.db"

def load_snapshots(symbol="NIFTY", exclude_pre_analysis=True):
    con = sqlite3.connect(DB_PATH)
    query = """
        SELECT *
        FROM oi_snapshots
        WHERE symbol = ?
        AND TIME(timestamp) >= '09:15:00'
        AND TIME(timestamp) <= '15:30:00'
    """
    if exclude_pre_analysis:
        query += " AND (pre_analysis = 0 OR pre_analysis IS NULL)"
    query += " ORDER BY timestamp ASC"

    df = pd.read_sql_query(query, con, params=(symbol,))
    con.close()

    # Parse timestamp as IST-aware datetime
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.set_index("timestamp")
    return df

df = load_snapshots("NIFTY")
```

### Parse strikes_json into a long-form table

```python
def load_strikes_long(symbol="NIFTY"):
    df = load_snapshots(symbol)
    rows = []
    for ts, row in df.iterrows():
        strikes = json.loads(row["strikes_json"] or "[]")
        spot = row["spot_price"]
        atm  = row["atm"]
        for s in strikes:
            s["timestamp"] = ts
            s["symbol"]    = symbol
            s["spot"]      = spot
            s["atm"]       = atm
            s["dist_from_atm"] = s["strike"] - atm
            rows.append(s)
    return pd.DataFrame(rows)

strikes_df = load_strikes_long("NIFTY")
```

### Compute per-interval OI deltas

```python
def add_interval_deltas(df):
    """Add 5-min OI delta columns to snapshot dataframe."""
    df = df.copy()
    df["put_chg_delta"]  = df["total_put_chg"].diff()
    df["call_chg_delta"] = df["total_call_chg"].diff()
    df["chg_diff_delta"] = df["chg_difference"].diff()
    df["spot_change"]    = df["spot_price"].diff()

    # Zero out first row of each day (where diff crosses midnight)
    day_boundary = df.index.date != pd.Series(df.index.date).shift(1).values
    df.loc[day_boundary, ["put_chg_delta", "call_chg_delta", "chg_diff_delta"]] = None
    return df

df = add_interval_deltas(df)
```

### Load trade setups with AI analysis context

```python
def load_evaluated_setups(symbol="NIFTY"):
    con = sqlite3.connect(DB_PATH)
    query = """
        SELECT
            t.id, t.created_at, t.timeframe, t.instrument, t.direction,
            t.strike, t.entry_price, t.target_price, t.stop_price,
            t.target_pct, t.stop_pct, t.spot_at_entry,
            t.evaluated, t.price_at_eval, t.spot_at_eval,
            t.hit_target, t.hit_stop, t.pnl_pct, t.outcome_note,
            t.is_revision, t.parent_id,
            a.bias, a.bias_strength, a.bull_score, a.bear_score,
            a.range_score, a.confidence, a.provider
        FROM trade_setups t
        LEFT JOIN ai_analyses a ON a.id = t.analysis_id
        WHERE t.symbol = ?
          AND t.evaluated = 1
          AND t.outcome_note != 'SUPERSEDED'
        ORDER BY t.created_at ASC
    """
    df = pd.read_sql_query(query, con, params=(symbol,))
    con.close()
    df["created_at"] = pd.to_datetime(df["created_at"])
    return df

setups = load_evaluated_setups("NIFTY")
```

---

## 8. Feature Engineering Guide

### From `oi_snapshots`

#### Aggregate features (directly from columns)

| Feature | Column(s) | Notes |
|---|---|---|
| PCR | `filtered_pcr` | Put/Call OI ratio. >1 bullish contrarian |
| OI dominance | `difference` | Raw put−call OI gap |
| Change dominance | `chg_difference` | More important intraday signal |
| Directional flow % | `direction_change_pct` | −100 to +100 |
| IV skew | `atm_pe_iv − atm_ce_iv` | Positive = fear/hedging bias |
| Volume imbalance | `total_put_volume / total_call_volume` | >1 = more put activity |
| Price pressure | `total_put_price_chg − total_call_price_chg` | Premium direction signal |

#### Time-derived features

```python
df["hour"]         = df.index.hour
df["minute"]       = df.index.minute
df["time_fraction"] = (df["hour"] - 9) / 6.25  # 0.0 at 9:15, 1.0 at 15:30
df["day_of_week"]  = df.index.dayofweek         # 0=Mon, 4=Fri
```

#### Rolling window features (trend confirmation)

```python
for window in [3, 6, 12]:  # 15min, 30min, 1hr lookback
    df[f"pcr_ma{window}"]     = df["filtered_pcr"].rolling(window).mean()
    df[f"chgdiff_ma{window}"] = df["chg_difference"].rolling(window).mean()
    df[f"spot_ma{window}"]    = df["spot_price"].rolling(window).mean()
    df[f"chgdiff_std{window}"] = df["chg_difference"].rolling(window).std()
```

#### Momentum features

```python
df["chgdiff_momentum_3"]  = df["chg_difference"].diff(3)   # 15 min momentum
df["chgdiff_momentum_6"]  = df["chg_difference"].diff(6)   # 30 min momentum
df["spot_return_1"]       = df["spot_price"].pct_change(1)
df["spot_return_3"]       = df["spot_price"].pct_change(3)
```

### From `strikes_json` (per-strike features)

For each snapshot, extract cross-sectional features across the strike chain:

```python
def extract_chain_features(strikes_json_str, atm, strike_step):
    strikes = json.loads(strikes_json_str or "[]")
    features = {}

    above_atm = [s for s in strikes if s["strike"] > atm]
    below_atm = [s for s in strikes if s["strike"] < atm]

    # Max call OI strike (strongest resistance)
    if strikes:
        max_ce = max(strikes, key=lambda x: x["ce_oi"])
        max_pe = max(strikes, key=lambda x: x["pe_oi"])
        features["max_ce_oi_strike"] = max_ce["strike"]
        features["max_pe_oi_strike"] = max_pe["strike"]
        features["max_ce_oi_dist"]   = (max_ce["strike"] - atm) / strike_step
        features["max_pe_oi_dist"]   = (max_pe["strike"] - atm) / strike_step

    # Call/Put writing ratio (Short Build counts)
    def classify(price_chg, oi_chg):
        if price_chg < 0 and oi_chg > 0: return "Short Build"
        if price_chg > 0 and oi_chg > 0: return "Long Build"
        if price_chg > 0 and oi_chg < 0: return "Short Covering"
        if price_chg < 0 and oi_chg < 0: return "Long Unwinding"
        return "Neutral"

    n = max(1, len(strikes))
    ce_sb = sum(1 for s in strikes if classify(s["ce_price_chg"], s["ce_chg"]) == "Short Build")
    pe_sb = sum(1 for s in strikes if classify(s["pe_price_chg"], s["pe_chg"]) == "Short Build")
    features["ce_short_build_pct"] = ce_sb / n
    features["pe_short_build_pct"] = pe_sb / n

    # ATM row
    atm_row = next((s for s in strikes if s["strike"] == atm), None)
    if atm_row:
        features["atm_ce_ltp"]   = atm_row["ce_ltp"]
        features["atm_pe_ltp"]   = atm_row["pe_ltp"]
        features["atm_ce_oi"]    = atm_row["ce_oi"]
        features["atm_pe_oi"]    = atm_row["pe_oi"]
        features["atm_ce_chg"]   = atm_row["ce_chg"]
        features["atm_pe_chg"]   = atm_row["pe_chg"]
        features["atm_ce_vol"]   = atm_row["ce_volume"]
        features["atm_pe_vol"]   = atm_row["pe_volume"]
        features["atm_iv_skew"]  = atm_row["pe_iv"] - atm_row["ce_iv"]

    return features
```

---

## 9. ML Target Variables

### Targets from `trade_setups`

| Target | Column | Type | Notes |
|---|---|---|---|
| Binary outcome | `hit_target` | 0/1 | Did this setup reach target? |
| Binary outcome | `hit_stop` | 0/1 | Did this setup hit stop? |
| Realized P&L | `pnl_pct` | float | Regression target |
| Outcome class | `outcome_note` | 4-class | `HIT TARGET / HIT STOP / TIME EXIT / MARKET CLOSE` |

### Targets from `oi_snapshots` (self-supervised)

Build forward-looking labels from the snapshot data itself:

```python
# Forward spot return at +5min, +15min, +30min, +60min
for n in [1, 3, 6, 12]:
    df[f"fwd_spot_ret_{n}"] = df["spot_price"].pct_change(n).shift(-n)

# Binary: did spot go up in next N snapshots?
for n in [1, 3, 6]:
    df[f"fwd_up_{n}"] = (df[f"fwd_spot_ret_{n}"] > 0).astype(int)
```

---

## 10. Data Quality Notes

1. **Exclude `pre_analysis=1` rows** — OI before 09:45 is noisy (overnight positions unwinding, first-hour positioning). Always filter these out.

2. **Expiry rollover discontinuities** — On expiry day (usually Thursday), OI resets. Group by `expiry` when computing cumulative OI metrics. Never compute `diff()` across an expiry boundary.

3. **Missing strikes** — If `wings=7` but a strike has no trades, it may still appear in `strikes_json` with zero OI. Check for `ce_oi=0 AND pe_oi=0` and treat as sparse.

4. **NSE block events** — Occasionally NSE blocks the scraper (Akamai). During block periods, no row is written. Check for gaps in `timestamp` sequence (expect max 5 min gap). Rows are never written with `null` data — if fetch fails, nothing is saved.

5. **ATM shift** — If `spot_price` moves beyond one `strike_step`, `atm` changes. This shifts the entire strike window, making strike-level comparisons across snapshots with different ATMs potentially apples-to-oranges. Filter by consistent `atm` when building per-strike features.

6. **Volume is cumulative intraday** — `ce_volume`, `pe_volume` accumulate from 09:15. Use `diff()` to get per-5-min traded volume. Volume from 09:15 snapshot is the opening volume flush (often high, noisy).

7. **`pnl_pct` for SELL direction** — Already sign-flipped in the DB. A SELL that moved from ₹85 to ₹78 is stored as `+8.2%` profit (not `-8.2%`). The formula: `−(price_at_eval − entry) / entry × 100` for SELL.

8. **`SUPERSEDED` rows** — Exclude from outcome analysis. These were open positions whose direction changed; they represent a mid-trade revision, not a true entry→exit cycle.

---

## 11. Sample Queries

### All snapshots for a specific day

```sql
SELECT * FROM oi_snapshots
WHERE symbol = 'NIFTY'
  AND timestamp LIKE '2026-03-11%'
  AND pre_analysis = 0
ORDER BY timestamp;
```

### Hit rate by timeframe and instrument

```sql
SELECT
    timeframe,
    instrument,
    direction,
    COUNT(*)                                          AS total,
    SUM(hit_target)                                   AS targets_hit,
    ROUND(100.0 * SUM(hit_target) / COUNT(*), 1)     AS hit_rate_pct,
    ROUND(AVG(pnl_pct), 2)                           AS avg_pnl_pct
FROM trade_setups
WHERE evaluated = 1
  AND outcome_note != 'SUPERSEDED'
  AND symbol = 'NIFTY'
GROUP BY timeframe, instrument, direction
ORDER BY timeframe, instrument, direction;
```

### Join analysis with its setups (labeled dataset)

```sql
SELECT
    a.created_at, a.symbol, a.bias, a.confidence,
    a.bull_score, a.bear_score, a.range_score,
    t.timeframe, t.instrument, t.direction,
    t.entry_price, t.target_pct, t.stop_pct,
    t.pnl_pct, t.hit_target, t.hit_stop, t.outcome_note
FROM ai_analyses a
JOIN trade_setups t ON t.analysis_id = a.id
WHERE a.symbol = 'NIFTY'
  AND t.evaluated = 1
  AND t.outcome_note != 'SUPERSEDED'
ORDER BY a.created_at;
```

### OI snapshot closest to a specific time

```sql
SELECT * FROM oi_snapshots
WHERE symbol = 'NIFTY'
  AND timestamp <= '2026-03-11 10:30:00'
ORDER BY timestamp DESC
LIMIT 1;
```

### Check for timestamp gaps (missing polls)

```sql
WITH ordered AS (
    SELECT timestamp,
           LAG(timestamp) OVER (PARTITION BY symbol ORDER BY timestamp) AS prev_ts
    FROM oi_snapshots
    WHERE symbol = 'NIFTY'
)
SELECT timestamp, prev_ts,
       ROUND((JULIANDAY(timestamp) - JULIANDAY(prev_ts)) * 1440, 1) AS gap_min
FROM ordered
WHERE (JULIANDAY(timestamp) - JULIANDAY(prev_ts)) * 1440 > 7
ORDER BY timestamp;
```

---

## 12. Database File Transfer Notes

When transferring `oi_data.db` to another machine for ML training:

1. **Checkpoint WAL first** — If the source app is running, the `-shm` and `-wal` files may contain uncommitted data. Either stop the app before copying, or run:
   ```python
   import sqlite3
   con = sqlite3.connect("oi_data.db")
   con.execute("PRAGMA wal_checkpoint(FULL)")
   con.close()
   ```
   After checkpoint, you can safely copy just `oi_data.db` (the `-shm` and `-wal` files will be stale/empty).

2. **No credentials in the DB** — The database contains only market data and AI analysis outputs. No API keys, tokens, or personal data.

3. **Python version compatibility** — SQLite3 is bundled with Python's stdlib. No extra install needed. Use `sqlite3.connect("oi_data.db")` directly.

4. **Recommended libraries for ML server:**
   ```
   pandas
   sqlite3      (stdlib)
   json         (stdlib)
   numpy
   scikit-learn
   ```
