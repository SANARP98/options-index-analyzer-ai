# static/index.html — Frontend UI

## Overview

Single-page application served at `GET /`. Built with vanilla JS + Chart.js. Connects to the SSE stream for live data, calls AI analysis endpoints on demand, and renders all results in-page.

No build step — pure HTML/CSS/JS.

---

## Layout (top to bottom)

```
<header>          — symbol tabs, strike/wings controls, status badge
<pre-banner>      — "pre-analysis period" warning before 9:45 AM
<main>
  snapshot grid   — 17 metric cards (spot, ATM, OI totals, IV, PE/CE ratio…)
  sentiment-banner — ⚡ current sentiment string
  zoneAlert        — zone proximity alert (hidden unless near zone)
  primaryTradeCard — active AI trade (hidden until TAKE_TRADE)
  oiSpikeBar       — OI interval movers (hidden unless spikes detected)
  charts row 1     — PCR, OI Difference, ChgDiff (line charts, 60 pts)
  charts row 2     — Call ΔPrice, Put ΔPrice, Overlay (line charts)
  strike table     — per-strike OI/LTP/IV with CE/PE side-by-side, ATM highlighted
  market analysis  — 3 panels: Algorithmic / Claude / ChatGPT
  trade setup cards — 4 cards: atm_ce_15min, atm_pe_15min, atm_ce_1hr, atm_pe_1hr
  setup history    — filterable table of all past AI trade setups from /trade-setups
  last 5 readings  — rolling table of last 5 SSE snapshots
```

---

## Global JS State

| Variable | Type | Description |
|----------|------|-------------|
| `symbol` | string | Active symbol (`NIFTY` or `BANKNIFTY`) |
| `es` | EventSource | SSE connection |
| `recentRows` | array(5) | Last 5 snapshot dicts for the readings table |
| `latestStrikes` | array | Strikes from last SSE tick (enriched with `ce_action`/`pe_action`) |
| `latestAtm` | int | ATM strike from last SSE tick |
| `lastData` | dict | Full last SSE snapshot dict |
| `_historySnapshots` | array (max 200) | Every snapshot received since page load / last reconnect — feeds sparklines |
| `_primaryTrade` | dict\|null | Active primary trade `{direction, target_pct, stop_pct, strike, entry_price, timeframe}` |
| `_primaryInst` | string\|null | `'CE'` or `'PE'` for the active primary trade |
| `_primaryTf` | string\|null | `'15min'` or `'1hr'` for the active primary trade |
| `_primaryTradeTime` | Date\|null | When the primary trade was set (for age display) |
| `window._lastAlgoFeatures` | dict\|null | Cached result of last `computeAlgo()` call; used by zone proximity |

---

## SSE Lifecycle

### `connect()`
Opens `EventSource` to `/stream?symbol=&wings=[&strike=]`. On each message calls `applyData(JSON.parse(e.data))`.

### `applyData(d)`
Main update handler. Called on every SSE tick.

1. Rejects `d.error` or `d.market_closed` (sets status badge, returns early)
2. Updates all 17 snapshot cards
3. Pushes new point to Chart.js datasets (max 60 points)
4. Appends to `recentRows`, re-renders last-5 table
5. Captures `prevData = lastData` **before** overwriting `lastData = d`
6. Enriches `latestStrikes` with `ce_action`/`pe_action` via `classifyAction()`
7. Re-renders strike detail table
8. Calls `showAlgo()` (runs `computeAlgo()`, caches result to `window._lastAlgoFeatures`, renders algo panel)
9. Appends `d` to `_historySnapshots` (capped at 200) for sparklines
10. Feature hooks (all on every tick):
    - `checkZoneProximity(d.spot_price, window._lastAlgoFeatures)` → zone alert
    - `updateOiSpikes(latestStrikes, prevData)` → OI spike bar
    - `updateAtmRatio(latestStrikes, latestAtm)` → PE/CE ratio card
    - `renderPrimaryTrade()` → refreshes primary trade card live P&L
    - `fetchMaxPain()` → updates max pain card (async, non-blocking)

### `reconnect()`
Resets all chart data, clears tables, resets strike detail, clears primary trade card + zone alert + OI spike bar + `_lastAlgoFeatures`, then calls `connect()`.

### `switchSymbol(sym, btn)`
Updates `symbol`, calls `reconnect()`.

---

## Snapshot Cards

Rendered by `applyData()`. All use `id="v-*"` pattern.

| ID | Field | Color logic |
|----|-------|-------------|
| `v-spot` | `spot_price` | — |
| `v-atm` | `atm` | — |
| `v-exp` | `expiry` | — |
| `v-poi` | `total_put_oi` | green fixed |
| `v-coi` | `total_call_oi` | red fixed |
| `v-diff` | `difference` | `colorClass()` |
| `v-pcr` | `filtered_pcr` | yellow fixed |
| `v-pchg` | `total_put_chg` | `colorClass()` |
| `v-cchg` | `total_call_chg` | `colorClass()` |
| `v-cdiff` | `chg_difference` | `colorClass()` |
| `v-dir` | `direction_change_pct` | `colorClass()` |
| `v-trend` | `difference_trend` | yellow if "Continuously Weakening" |
| `v-ppchg` | `total_put_price_chg` | `colorClass()` |
| `v-cpchg` | `total_call_price_chg` | `colorClass()` |
| `v-ceiv` | `atm_iv.ce_iv` | yellow fixed |
| `v-peiv` | `atm_iv.pe_iv` | yellow fixed |
| `v-ratio` | `pe_ltp / ce_ltp` at ATM | red >1.15 · green <0.87 · yellow otherwise |
| `v-maxpain` | max-pain strike from `/api/max-pain` | green if spot < max pain (bullish pull) · red if spot > max pain (bearish pull) |

`colorClass(val)` → `'green'` if val > 0, `'red'` if val < 0, `''` if zero/null.

---

## Charts

Six Chart.js line charts, max 60 time points each (`MAX_PTS = 60`). Populated via `push(ts, pcr, diff, chgDiff, callPrice, putPrice)`.

| Canvas ID | Data |
|-----------|------|
| `chartPcr` | Filtered PCR |
| `chartDiff` | OI Difference (Put − Call) |
| `chartChg` | ChgDiff |
| `chartCallPrice` | Total Call ΔPrice ₹ |
| `chartPutPrice` | Total Put ΔPrice ₹ |
| `chartOverlay` | ChgDiff + Put ΔPrice overlay |

---

## Strike Detail Table

Rendered by `renderStrikeDetail()` using `latestStrikes` + `latestAtm`.

- ATM row highlighted with `.atm-row` class (amber background)
- CE side on left, PE side on right, Strike column in centre, OI Trend sparkline between strike and PE OI
- `classifyAction(price_chg, oi_chg)` → returns one of: `Short Build`, `Long Build`, `Short Cover`, `Long Unwind`
- Vol/IV columns hidden by default; toggled by "Vol/IV" checkbox (`toggleExtras()`)

### OI Trend Sparkline (Feature 7)

`sparkline(values, width, height)` — renders an inline SVG polyline from an array of `(ce_oi + pe_oi)` values across all received snapshots for that strike.

- Data source: `_historySnapshots` — a global array that accumulates every snapshot received (SSE replay + live ticks), capped at 200
- Color: green if last > first, red if last < first, grey if flat
- Resets to empty on `reconnect()` / symbol switch

---

## Market Analysis Panel

Three panels side-by-side (`panelAlgo`, `panelClaude`, `panelGPT`), each rendered by `renderAnalysis(data, panelId)`.

### Algorithmic (`panelAlgo`)
- Runs automatically on every SSE tick via `showAlgo()` → `computeAlgo()`
- `computeAlgo(strikes, atm, agg)` — pure client-side deterministic analysis:
  - Support zones: top 3 strikes ranked by `pe_oi × pe_chg` (both positive)
  - Resistance zones: top 3 strikes ranked by `ce_oi × ce_chg` (both positive)
  - Bull/Bear/Range scores from PCR, ChgDiff, Dir%, OI Difference thresholds
  - Bias derived from dominant score
  - `confidence` = dominant score value
- Result cached to `window._lastAlgoFeatures` for zone proximity alert

### Claude (`panelClaude`)
- **"Analyse ▶"** (`btnClaude`): calls `runAI('anthropic')` → `POST /api/analyse`
- **"Review & Analyse ↺"** (`btnClaudeHistory`): calls `runAIWithHistory()` → `POST /api/analyse-with-history`
- Both: on `action === 'TAKE_TRADE'` with `primary_trade` present → calls `setPrimaryTrade(data)` (triggers beep + browser notification + primary trade card)

### ChatGPT (`panelGPT`)
- **"Analyse ▶"** (`btnGPT`): calls `runAI('openai')` → `POST /api/analyse`
- Same TAKE_TRADE hook as Claude

`renderAnalysis(data, panelId)` renders: Bull/Bear/Range/Confidence score cards, ATM Classification, Fresh Money Zone, Writer vs Buyer summary, Key Risk, Short-term Signal, Scenarios, setup cards.

---

## Trade Setup Cards

Rendered by `renderTradeSetupCards(setups, atm, spot)` after any AI call that returns setups.

Four fixed slots: `atm_ce_15min`, `atm_pe_15min`, `atm_ce_1hr`, `atm_pe_1hr`. Each slot shows:
- Direction badge (`.setup-dir-buy` / `.setup-dir-sell`)
- Entry price, target %, stop %, R:R
- Rationale text

Empty slots show `.setup-card-empty` placeholder.

---

## Setup History Table

`fetchSetupHistory()` calls `GET /trade-setups?symbol=&limit=40`. Renders into `#setupHistoryBody`.

- Called on page load and after every AI analysis that creates new setups
- Refreshed every 60s via `setInterval` (independent of SSE ticks)
- **Not** called on every SSE tick — decoupled to avoid flooding the server when multiple tabs/connections are active
- Filter buttons: All / Buy Only / Sell Only (stored in `_setupFilter`, re-applied on each fetch)
- Color coding:
  - `HIT TARGET` → `.setup-hist-hit` (green background)
  - `HIT STOP` → `.setup-hist-miss` (red background)
  - Running (evaluated=0) → live P&L shown in `current_pnl_pct`
- Revision rows show `↺` icon with parent link
- **Late Hit column**: shown only for `TIME EXIT` rows. Displays `✓ TGT` (green) if target was hit after exit, `✗ SL` (red) if stop was hit after exit, or `watching` (grey) if neither yet. Timestamp shown below the status label.

---

## Live Feature Widgets

### Zone Proximity Alert (`#zoneAlert`)

**Function**: `checkZoneProximity(spot, algoData)`

- Runs on every SSE tick after `showAlgo()` caches algo result
- Threshold: 75pts for NIFTY (spot < 30000), 150pts for BANKNIFTY
- CSS classes:
  - `.zone-alert.support` — green border, spot near support
  - `.zone-alert.resistance` — red border, spot near resistance
  - `.zone-alert.both` — amber border, spot between both
- Hidden when no zones are within threshold or no algo data available

### Primary Trade Card (`#primaryTradeCard`)

**Functions**: `setPrimaryTrade(aiData)`, `clearPrimaryTrade()`, `renderPrimaryTrade()`

- Set when AI returns `action === 'TAKE_TRADE'` and `primary_trade` is present
- Identifies instrument and timeframe by matching `direction + target_pct + stop_pct` against `trade_setups` keys
- Shows: direction (▲ BUY / ▼ SELL), strike+inst+tf label, entry price, live LTP, target price (or %), stop price (or %), live P&L%, trade age
- Live P&L updated on every SSE tick via `renderPrimaryTrade()` in `applyData()`
- CSS classes: `.primary-trade-card.buy` (green border) / `.primary-trade-card.sell` (red border)
- Dismissed manually with ✕ button (`clearPrimaryTrade()`) or automatically on symbol switch

### OI Spike Bar (`#oiSpikeBar`)

**Function**: `updateOiSpikes(currentStrikes, prevData)`

- Computes interval OI delta = `current.ce_chg - prev.ce_chg` (and PE) per strike
- Shows strikes where `|delta| >= 8000`, sorted by abs(delta), top 4
- Color: CE build-up = red (bearish pressure), PE build-up = green (bullish support); unwinding inverts
- Hidden when no prev data or no spikes ≥ 8K threshold

### Max Pain Card (`#v-maxpain`) — Feature 6

**Function**: `fetchMaxPain()`

- Calls `GET /api/max-pain?symbol=`
- Displays the max-pain strike — the price where total option writer losses are minimised
- Color: green when spot < max pain (market below pin, bullish gravitational pull), red when spot > max pain
- Tooltip explains the concept inline
- Called once on page load and refreshed every 5 minutes via `setInterval(fetchMaxPain, 300000)`
- **Not** called on every SSE tick — decoupled to prevent request flooding from multiple active connections

### Session OI Build Summary (`#oiSummarySection`) — Feature 9

**Functions**: `fetchOiSummary()`

- Triggered by "Refresh ↺" button or can be called on demand
- Calls `GET /api/oi-summary?symbol=`
- Shows 4 cards in a responsive grid:
  - **CE Builders** — strikes where call OI grew most (resistance being built)
  - **PE Builders** — strikes where put OI grew most (support being built)
  - **CE Unwinders** — strikes where call OI fell most (resistance dissolving)
  - **PE Unwinders** — strikes where put OI fell most (support weakening)
- Each card row shows: strike, current OI, session delta (color-coded)
- Timestamp range and snapshot count shown in section header

### ATM PE/CE Ratio (`#v-ratio`)

**Function**: `updateAtmRatio(strikes, atm)`

- `ratio = atm_row.pe_ltp / atm_row.ce_ltp`
- Red (>1.15): put more expensive — bearish fear/hedging
- Green (<0.87): call more expensive — bullish fear/squeeze
- Yellow (0.87–1.15): balanced

---

## Sound + Browser Notifications

**Functions**: `beep()`, `notifyTrade(trade, inst)`

- `beep()`: creates a 880 Hz AudioContext oscillator, 0.5s fade-out
- `notifyTrade()`: fires `beep()` + `new Notification(...)` if permission granted
- Triggered by `setPrimaryTrade()` whenever a TAKE_TRADE result is received
- Permission requested on page load:
  ```js
  if (Notification.permission === 'default') Notification.requestPermission();
  ```
- Notification `tag: 'trade-alert'` collapses duplicates (only one alert visible at a time)

---

## Helper Functions

| Function | Description |
|----------|-------------|
| `fmt(n)` | Format large OI numbers (K/L notation) |
| `fmtP(n)` | Format price change with sign |
| `colorClass(val)` | Returns `'green'`/`'red'`/`''` CSS class |
| `classifyAction(price_chg, oi_chg)` | Returns `Short Build`/`Long Build`/`Short Cover`/`Long Unwind` |
| `push(ts, ...)` | Appends point to all chart datasets; trims to MAX_PTS=60 |
| `renderTable()` | Re-renders last-5 readings from `recentRows` |
| `renderStrikeDetail()` | Re-renders strike table from `latestStrikes` |
| `renderAnalysis(data, panelId)` | Renders AI/algo result into a panel div |
| `setStatus(ok, msg)` | Updates status badge in header |
| `buildUrl()` | Constructs SSE URL from symbol, wings, strike inputs |
| `toggleExtras()` | Shows/hides Vol/IV columns in strike table |
| `setSetupFilter(f)` | Sets `_setupFilter` and re-renders setup history |
| `sparkline(values, w, h)` | Returns inline SVG polyline from array of numbers; green/red/grey by trend |
| `fetchMaxPain()` | `GET /api/max-pain` → updates `#v-maxpain` card |
| `fetchOiSummary()` | `GET /api/oi-summary` → renders 4 session OI build/unwind cards |
