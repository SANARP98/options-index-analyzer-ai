# Features & Usage Guide

A complete reference for every feature in Options Index Analyzer AI, with step-by-step instructions for using the dashboard.

---

## Table of Contents

1. [How to Use the Dashboard](#1-how-to-use-the-dashboard)
2. [Live OI Streaming](#2-live-oi-streaming)
3. [Snapshot KPI Cards](#3-snapshot-kpi-cards)
4. [OI Charts](#4-oi-charts)
5. [Strike Detail Table](#5-strike-detail-table)
6. [Algorithmic Analysis](#6-algorithmic-analysis)
7. [AI Analysis](#7-ai-analysis)
8. [Trade Gating System](#8-trade-gating-system)
9. [Trade Setup Tracking](#9-trade-setup-tracking)
10. [Historical Data & OI Summary](#10-historical-data--oi-summary)
11. [Max Pain](#11-max-pain)
12. [API Reference](#12-api-reference)

---

## 1. How to Use the Dashboard

### Step 1 — Start the server

```bash
uv run uvicorn app:app --reload --port 8000
```

Open `http://localhost:8000` in your browser.

### Step 2 — Select a symbol

At the top of the page, click **NIFTY** or **BANKNIFTY** to switch the active symbol. All charts, tables, and analysis panels switch to the selected symbol.

### Step 3 — Configure wings (strike range)

The **Wings** input (default: 7) controls how many strikes above and below the ATM are displayed. For example, wings=7 shows 7 CE strikes and 7 PE strikes around the current ATM, giving you 14+1 (ATM) = 15 strikes.

Change this and click **Refresh** to reload the stream with the new range.

### Step 4 — Wait for live data (or review history)

When you open the dashboard during market hours (9:15–15:30 IST, weekdays), the SSE stream immediately replays the full day's history so your charts are populated from the session start. New data arrives every 5 minutes automatically.

Outside market hours, the existing history is shown from the database with a **Market Closed** indicator.

### Step 5 — Read the KPI cards

The top row shows the most important aggregate metrics at a glance. See [Snapshot KPI Cards](#3-snapshot-kpi-cards) for what each card means.

### Step 6 — Read the charts

Three charts update on every tick:

- **OI Trend** — total CE and PE OI over time
- **Strike OI** — bar chart of CE vs PE OI per strike for the latest snapshot
- **OI Change** — cumulative CE and PE OI change since 9:15 AM, per strike

See [OI Charts](#4-oi-charts) for interpretation guidance.

### Step 7 — Read the strike table

The strike table below the charts shows every strike in your wing range with CE and PE data side by side. The ATM row is highlighted. See [Strike Detail Table](#5-strike-detail-table) for column definitions.

### Step 8 — Run algorithmic analysis

Click **Algo** in the Analysis panel. This runs instantly in the browser with zero AI cost — it uses the same deterministic scoring engine as the server. You get:

- Market bias (Bullish / Bearish / Neutral / Indecision) with strength
- Bull, Bear, and Range scores (0–100)
- Support and resistance zones
- Zone proximity alerts
- Scenario text (break up, break down, range hold)

### Step 9 — Run AI analysis

Click **Claude** or **GPT** to send the current snapshot to the AI for analysis. The AI receives the same algo features plus the raw enriched option chain. It returns:

- Bias, scores, confidence
- Trade setups with direction, target %, stop %
- Short-term signal, key risk, writer/buyer summary

See [AI Analysis](#7-ai-analysis) for details on what the AI receives and how to interpret results.

### Step 10 — Review trade setups

The Trade Setups panel below the analysis shows all active and historical setups with their outcomes. See [Trade Setup Tracking](#9-trade-setup-tracking).

---

## 2. Live OI Streaming

**How it works:**

- The server polls NSE's option chain API every **5 minutes** during market hours using `nse_tracker.py`
- Data is broadcast to all connected browser clients via **Server-Sent Events (SSE)** — no polling from the browser
- When you open the dashboard, the server immediately replays the full day's in-memory history (up to 200 snapshots), then live-appends new ticks
- Outside market hours (before 9:15 or after 15:30 IST), the poller stops and the client receives a `market_closed` event

**Pre-market warning:**

Before 9:45 AM IST, a yellow banner is shown: "Pre-market data may be noisy". Option chain data between 9:15–9:45 AM is usually incomplete or erratic; treat it as orientation only.

**Session cookies & Akamai bypass:**

NSE uses Akamai bot protection. `nse_tracker.py` handles this automatically by:
1. Fetching fresh session cookies on startup
2. Refreshing cookies proactively before they expire (~25 min)
3. Detecting blocks (401/403, empty body, HTML response) and retrying with a new session

No configuration is needed — this is fully automatic.

**Stream URL parameters:**

| Parameter | Default | Description |
|-----------|---------|-------------|
| `symbol` | `NIFTY` | `NIFTY` or `BANKNIFTY` |
| `wings` | `7` | Number of strikes each side of ATM |
| `strike` | — | Pin to a specific strike (optional) |

Example: `GET /stream?symbol=BANKNIFTY&wings=10`

---

## 3. Snapshot KPI Cards

Each snapshot from NSE is parsed into aggregate metrics shown as cards:

| Card | What it means |
|------|--------------|
| **Spot** | Current NSE index price |
| **ATM** | At-the-money strike (nearest to spot) |
| **Expiry** | Active options expiry date |
| **PCR** | Put-Call Ratio of total OI (filtered to active strikes). PCR > 1 = more put OI = bullish tilt |
| **Chg Diff** | `total_put_chg − total_call_chg`. Positive = put writers are dominant = bullish pressure. Negative = call writers dominant = bearish pressure |
| **Dir%** | % of strikes where put OI change > call OI change — a breadth measure of directional bias |
| **Put OI** | Total open interest across all put strikes |
| **Call OI** | Total open interest across all call strikes |
| **Put Chg** | Total cumulative put OI change since 9:15 AM |
| **Call Chg** | Total cumulative call OI change since 9:15 AM |
| **Sentiment** | NSE's own sentiment label from the option chain API |

---

## 4. OI Charts

### OI Trend (top-left)

Line chart showing **total CE OI** (red) and **total PE OI** (green) over the session. 

- Both lines rising = market expanding on both sides — expect range
- CE OI rising faster than PE OI = call writers building resistance — bearish tilt
- PE OI rising faster = put writers building support — bullish tilt
- Either line dropping = OI unwinding = conviction fading on that side

### Strike OI (top-center)

Grouped bar chart showing CE OI (red) and PE OI (green) per strike for the **latest snapshot**.

- Tallest bars show where the highest concentration of written premium sits
- ATM strike typically has the highest OI — look at the imbalance between CE and PE OI at ATM
- Strikes far from ATM with unusually high OI are strong writer-defined levels

### OI Change (top-right)

Bar chart showing cumulative CE OI change (red) and PE OI change (green) per strike since 9:15 AM.

- Large positive bars = OI being added (writers entering)
- Negative bars = OI being removed (writers exiting or buyers exercising)
- CE OI additions above ATM = call writers capping the market there = resistance
- PE OI additions below ATM = put writers defending that level = support

**All three charts support pinch-to-zoom and mouse-wheel zoom/pan** via Chart.js zoom plugin.

---

## 5. Strike Detail Table

The table shows one row per strike within the selected wings range. Columns:

**Call (CE) side — left columns:**

| Column | Description |
|--------|-------------|
| CE OI | Current open interest |
| CE Chg | Cumulative OI change since 9:15 AM |
| CE LTP | Last traded price |
| CE IV | Implied volatility % |
| CE Action | Derived from price + OI direction: Long Build / Short Build / Short Covering / Long Unwinding / Neutral |

**Center:**

| Column | Description |
|--------|-------------|
| Strike | Strike price. ATM row is highlighted in amber |

**Put (PE) side — right columns:**

| Column | Description |
|--------|-------------|
| PE OI | Current open interest |
| PE Chg | Cumulative OI change since 9:15 AM |
| PE LTP | Last traded price |
| PE IV | Implied volatility % |
| PE Action | Same classification as CE Action above |

**Action classification logic:**

| Price Change | OI Change | Action |
|-------------|-----------|--------|
| ↑ | ↑ | Long Build — buyers entering |
| ↓ | ↑ | Short Build — writers entering |
| ↑ | ↓ | Short Covering — writers exiting |
| ↓ | ↓ | Long Unwinding — buyers exiting |

**OI sparklines** (small inline charts) show OI history for each strike over the session — a quick visual of whether OI has been consistently building or erratic.

**Color coding:**

- Green values = bullish (PE OI building, CE unwinding, etc.)
- Red values = bearish
- Amber = ATM row

---

## 6. Algorithmic Analysis

Click **Algo** in the Analysis panel. Results appear instantly — no API call needed.

The algo engine (`algo.py`) computes deterministic features from the current option chain snapshot:

### Bias & Scores

Three scores are computed (0–100 each, always summing to 100):

**Bull Score** — weighted sum of:
- Put writer dominance (weighted OI: 35%)
- % of strikes where PE change > CE change (30%)
- Net interval flow favoring puts (25%)
- PE Short Build count across strikes (10%)

**Bear Score** — mirror of Bull Score using call-side signals.

**Range Score** — based on:
- Low directional imbalance in both spot and OI (35%)
- Balanced build between CE and PE (25%)
- Pin risk at ATM (20%)
- Low interval flow imbalance (20%)

**Bias** is determined by which score leads with a minimum margin:
- Bullish if Bull Score ≥ Bear + 8 and Bull ≥ Range
- Bearish if Bear Score ≥ Bull + 8 and Bear ≥ Range
- Indecision if Range ≥ 40 and |Bull − Bear| ≤ 12
- Neutral otherwise

**Bias Strength:**
- Strong — confidence gap ≥ 25 pts
- Moderate — gap ≥ 12 pts
- Weak — gap < 12 pts

### Support & Resistance Zones

Three support and three resistance levels are identified by ranking strikes on `PE_OI × PE_Chg` (for support) and `CE_OI × CE_Chg` (for resistance). These levels represent where writers are most actively defending.

### Other Algo Signals

| Signal | Description |
|--------|-------------|
| **ATM Classification** | Short Build on both sides = pin risk. One-sided short build describes which side is dominant at ATM |
| **Pin Score** | 1.0 if straddle writing at ATM, 0.5 if one side, 0.0 otherwise |
| **Flow Bias** | Direction of net interval OI flow (sum of all `*_oi_delta` values) — reflects last-5-min pressure |
| **Structural Bias** | Based on `chg_diff` (cumulative since open) — the session-level directional lean |
| **Fresh Money Zone** | Two strikes with highest absolute interval OI activity — where new positions are being placed right now |
| **Key Risk** | Detects put OI unwinding above ATM (support weakening) or confirms no such risk |
| **Expected Range** | `strongest_support – strongest_resistance` as a day range estimate |
| **Scenarios** | Three text blocks: break_up (trigger + target), break_down (trigger + target), range_hold (condition) |

### Zone Proximity Alert

If spot is within 0.3% of a support zone, a green "Near Support" banner appears. If near resistance, a red banner. If near both simultaneously, an amber "Pinched" alert appears.

---

## 7. AI Analysis

Click **Claude** or **GPT** in the Analysis panel. The server sends a structured prompt to the chosen provider and returns a validated JSON result.

### What the AI receives

1. **Raw option chain** — all strikes with OI, LTP, IV, volume, cumulative changes since open
2. **Interval deltas** — `ce_oi_delta` / `pe_oi_delta` / `ce_ltp_delta` / `pe_ltp_delta` vs the previous snapshot (~5 min ago). These are `null` for the first reading of the session
3. **Action classifications** — both cumulative (`ce_act_cum`) and interval (`ce_act_interval`) per strike: Long Build / Short Build / Short Covering / Long Unwinding
4. **Aggregate metrics** — spot, ATM, PCR, chg_diff, dir_pct, total OI, volume, sentiment, difference trend
5. **ATM IV** — implied volatility for ATM CE and PE
6. **Session history** — last 5 snapshots summarised (spot, chg_diff, PCR, dir_pct, sentiment)
7. **Algo baseline** — the deterministic bias, scores, zones, flow_bias, structural_bias, pin_score already computed so the AI has a calibration anchor
8. **Performance feedback** — (on `/api/analyse-with-history` and `/api/analyse-all`) 30-day rolling hit rate, R:R, win/loss breakdown per timeframe
9. **Previous AI outputs** — (on `/api/analyse-all`) last several AI analyses for the same symbol so the AI can track whether its prior bias held up

### Three analysis modes

| Button | Endpoint | What's included |
|--------|----------|----------------|
| **Claude** / **GPT** | `/api/analyse` | Chain + algo baseline |
| (auto on tick) | `/api/analyse-with-history` | + 30-day performance context |
| (auto on tick) | `/api/analyse-all` | + performance + previous AI outputs |

The UI's **Analyse** button fires `/api/analyse-all` which is the richest context.

### AI output fields

| Field | Type | Description |
|-------|------|-------------|
| `market_state` | enum | `TREND_UP / TREND_DOWN / RANGE / TRANSITION` |
| `action` | enum | `TAKE_TRADE / WAIT` |
| `bias` | enum | `Bullish / Bearish / Neutral / Indecision` |
| `bias_strength` | enum | `Strong / Moderate / Weak` |
| `bull_score` | 0–100 | AI's own bull conviction |
| `bear_score` | 0–100 | AI's own bear conviction |
| `range_score` | 0–100 | AI's range conviction |
| `confidence` | 0–100 | AI's overall confidence in the read |
| `support_zones` | list[int] | 3 support strike levels from the chain |
| `resistance_zones` | list[int] | 3 resistance strike levels from the chain |
| `atm_classification` | string | 1-line description of ATM behavior |
| `fresh_money_zone` | string | Where new money is entering right now |
| `writer_buyer_summary` | string | Dominant flow across the whole chain |
| `key_risk` | string | Biggest structural risk to the current setup |
| `short_term_signal` | string | 30–60 min outlook |
| `scenarios` | dict | `break_up`, `break_down`, `range_hold` text |
| `trade_setups` | dict | Up to 4 setups (see below) |
| `analysis_source` | string | `ai_validated` or error code |

### Validation

Every AI response goes through strict validation before being returned:

- Support/resistance zones are filtered to **actual strike levels** in the current chain — no hallucinated levels
- Bias and bias_strength must be valid enums — normalized if AI returns variants like "Bearish Bias"
- Scores are clamped to 0–100
- If validation fails, the response includes `analysis_source: ai_invalid_schema` and the raw AI text for debugging

### Models used

| Provider | Model |
|----------|-------|
| Anthropic | `claude-haiku-4-5-20251001` |
| OpenAI | `gpt-4o` |

Both use `temperature=0` for deterministic, repeatable results.

---

## 8. Trade Gating System

Before any trade setup is shown, it passes through a multi-layer gating system in `ai_analysis.py`. The goal is to prevent low-quality signals from reaching the user.

### Confluence Score

A composite score (0–100) combining:

```
base = (AI confidence × 0.50) + (algo confidence × 0.35) + (bias alignment × 0.15)
trend_bonus = up to +8 pts if AI bias score has trended in the same direction over last 3 snapshots
confluence = clamp((base + trend_bonus) × performance_multiplier, 0, 100)
```

**Performance multiplier** — scales confluence based on the last 30 days of trade outcomes:

| 30-day hit rate | Multiplier |
|-----------------|------------|
| ≥ 65% | 1.08 (boost) |
| 50–64% | 1.00 (neutral) |
| 35–49% | 0.92 (dampen) |
| < 35% | 0.85 (dampen) |

### Hard Veto Conditions (cannot be overridden)

| Condition | Threshold |
|-----------|-----------|
| AI confidence too low | < 38 |
| AI bias conflicts with algo bias | alignment = 0% |
| No directional edge | Neutral/Indecision bias outside RANGE regime |

### Soft Gate (may be overridden)

| Condition | Threshold |
|-----------|-----------|
| Confluence too low | < 58 |
| Range regime without strong confidence | action = RANGE and AI conf < 50 |
| No setup passed direction/RR filters | — |

If the only reason for WAIT is a soft condition and at least one setup passed the direction/RR filter, the gate is overridden with a `gating_note` warning: "Soft-gate override. Monitor closely."

### Per-Setup Filters

Each of the 4 potential setups (`atm_ce_15min`, `atm_pe_15min`, `atm_ce_1hr`, `atm_pe_1hr`) is individually filtered:

- **Direction alignment** — must match expected direction given bias (Bullish → BUY CE, SELL PE; Bearish → SELL CE, BUY PE; Range → SELL both)
- **R:R ≥ 1.35** — target_pct / stop_pct must be at least 1.35
- **Stop ≤ 18%** — maximum allowed stop loss

Setups that pass are ranked: 15-min timeframes first, then by descending R:R.

### What `action=WAIT` means

When the gate fires, `trade_setups` is returned as an empty object and the primary/secondary trade cards are hidden. The `confluence` object in the response explains exactly which conditions triggered the veto.

---

## 9. Trade Setup Tracking

Every AI analysis that passes gating automatically creates trade setup records in SQLite.

### Setup fields

| Field | Description |
|-------|-------------|
| `timeframe` | `15min` or `1hr` |
| `instrument` | `ce` or `pe` |
| `direction` | `BUY` or `SELL` |
| `strike` | ATM strike at time of analysis |
| `entry_price` | ATM option LTP at time of analysis |
| `target_price` | Computed from `entry × (1 ± target_pct/100)` |
| `stop_price` | Computed from `entry × (1 ∓ stop_pct/100)` |
| `target_pct` | % move to target |
| `stop_pct` | % move to stop |
| `spot_at_entry` | Nifty/BankNifty spot at time of entry |
| `rationale` | 1–2 sentences from AI citing OI data |
| `eval_at` | Scheduled evaluation time (entry + timeframe duration) |
| `outcome` | `null` (pending), `target_hit`, `stop_hit`, `expired` |
| `is_revision` | 1 if a later analysis changed direction/targets materially |

### Revision logic

If a new analysis arrives while a setup is still active:
- If direction or target/stop changed by > 2% → a revision row is created (`is_revision=1`) linking back to the original
- If no meaningful change → only the analysis record is saved; no duplicate setup is created

### Outcome evaluation

Every SSE tick triggers `_evaluate_pending_setups()` which:
1. Fetches all setups where `eval_at ≤ now` and `outcome IS NULL`
2. Reads current LTP for the relevant strike and instrument from the latest snapshot
3. Marks outcome as `target_hit`, `stop_hit`, or `expired`

**Live P&L** is computed in the browser for all active setups using the current LTP from the SSE stream.

### Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /trade-setups` | All setups for today (active + historical) |
| `GET /analysis-history` | All saved AI analyses |

---

## 10. Historical Data & OI Summary

### In-memory history

Up to 200 snapshots per symbol are held in memory (configurable in `config.py` via `MAX_HISTORY`). These are replayed immediately to any new SSE client, so charts are fully populated on first load.

### SQLite persistence

All snapshots are written to `oi_data.db`. The database survives restarts — on startup, today's snapshots are reloaded into the in-memory deque.

Stale data (older than 7 days by default) is pruned on startup via `db._prune_old_data()`.

### OI Summary endpoint

`GET /api/oi-summary?symbol=NIFTY` compares the **first snapshot** of the session against the **latest snapshot** and returns:

- **CE builders** — top 5 strikes with the largest call OI increase today
- **PE builders** — top 5 strikes with the largest put OI increase today
- **CE unwinders** — top 5 strikes with the largest call OI decrease today
- **PE unwinders** — top 5 strikes with the largest put OI decrease today

This gives a session-level view of where the most significant positioning changes happened.

---

## 11. Max Pain

`GET /api/max-pain?symbol=NIFTY`

Max pain is the strike price at which option writers (collectively) face the minimum total loss at expiry. It is often used as a gravity target for the index near expiry.

**Calculation:**

For each candidate closing price, the total writer loss is:

```
loss = Σ(max(0, candidate − strike) × CE_OI) + Σ(max(0, strike − candidate) × PE_OI)
```

The strike that minimises this sum is the max pain strike.

The response also includes the current spot and ATM for comparison.

---

## 12. API Reference

All endpoints accept and return JSON.

### Data endpoints

```
GET /api/data?symbol=NIFTY
```
Returns the full in-memory snapshot history array for the symbol.

```
GET /api/max-pain?symbol=NIFTY
```
Returns `{ max_pain, spot, atm, timestamp, symbol }`.

```
GET /api/oi-summary?symbol=NIFTY
```
Returns builders and unwinders since session open.

```
GET /api/last-analysis?symbol=NIFTY
```
Returns the last saved AI analysis (standard mode and all-mode) from SQLite.

### Analysis endpoints

All three accept the same body — the current snapshot JSON — and return a validated AI analysis object.

```
POST /api/analyse
POST /api/analyse-with-history
POST /api/analyse-all
```

Body fields:

| Field | Required | Description |
|-------|----------|-------------|
| `symbol` | yes | `NIFTY` or `BANKNIFTY` |
| `provider` | no | `anthropic` (default) or `openai` |
| `timestamp` | no | Current snapshot timestamp (used to find the previous snapshot for interval deltas) |
| `strikes` | yes | Array of strike objects from the SSE stream |
| `atm` | yes | ATM strike |
| `strike_step` | yes | Strike increment (e.g. 50 for NIFTY) |
| `spot_price` | yes | Current spot |
| `...` | — | All other aggregate fields from the snapshot |

### Streaming endpoint

```
GET /stream?symbol=NIFTY&wings=7&strike=<optional>
```

Returns an SSE stream. Each event is a JSON snapshot. Special events:

```json
{ "market_closed": true, "time": "15:30 IST" }
{ "error": "..." }
```

### Trade setup endpoints

```
GET /trade-setups
GET /analysis-history
```

### Dashboard

```
GET /
```

Returns the single-page HTML dashboard.
