# ai_analysis.py — AI Analysis Module

## Purpose

Constructs the AI prompt from enriched option chain data, calls the selected AI provider (Anthropic Claude or OpenAI GPT-4o), validates and normalises the JSON response, applies a deterministic trade-gating layer, persists the result, and exposes the two POST endpoints.

## Prompt Structure Overview

The prompt sent to the AI contains:

1. **Field guide** — explains each field abbreviation (ce_oi, pe_chg, *_oi_delta, act_interval, etc.)
2. **Analysis principles** — rules for interpreting OI data (Short Build = writer, interval > cumulative, IV skew, etc.)
3. **DATA block** — JSON payload with:
   - Aggregate snapshot fields (symbol, timestamp, spot, atm, expiry, pcr, chg_diff, OI totals, volumes, IVs)
   - `strikes` — enriched strike rows from `_enrich_strikes_for_ai()`
   - `history` — last 5 snapshots summarised (timestamp tail, spot, chg_diff, pcr, dir_pct, sentiment)
   - `has_interval` — bool indicating whether interval deltas are available
   - `algo_baseline` — deterministic signals from `_compute_algo_features()`: bias, confidence, scores, zones, flow_bias, structural_bias, pin_score, expected_range
   - `performance_feedback` — structured dict from `_build_performance_payload()` (empty dict if called via `/api/analyse` directly)
4. **Response schema** — exact JSON shape with field descriptions and constraints
5. **Trade setup guidance** — directional rules mapped to bias, R:R guidance, IV calibration, performance-aware confidence adjustment

The AI is instructed to respond with only JSON, no markdown. Performance feedback is embedded in the DATA block (not appended separately after it).

## Validation Rules (`_validate_ai_result`)

| Rule | Detail |
|------|--------|
| Type check | Result must be a JSON object |
| Zone extraction | `support_zones` and `resistance_zones` parsed via `_flatten_zones()`, which handles int/float/str/dict formats |
| Zone filtering | Zones filtered to actual chain strike levels from `valid_levels` set |
| Zone padding | Padded to exactly 3 levels if fewer are present, using nearest chain levels below/above ATM |
| Empty zone rejection | Returns error if any zone entry is zero/falsy after padding |
| Bias enum | Must normalise to one of: `Bullish`, `Bearish`, `Neutral`, `Indecision` (substring matching applied) |
| Bias strength enum | Must normalise to: `Strong`, `Moderate`, `Weak` |
| Scenarios | Must be a dict with `break_up`, `break_down`, `range_hold` string keys |
| Score clamping | `bull_score`, `bear_score`, `range_score`, `confidence` clamped to [0, 100] |
| `market_state` | Normalised via `_normalize_market_state()` to one of: `TREND_UP`, `TREND_DOWN`, `RANGE`, `TRANSITION`; derived from scores if AI returns invalid value |
| `action` | Extracted as `TAKE_TRADE` or `WAIT`; defaults to `""` if invalid |
| Trade setups | Best-effort — missing or malformed setups are silently skipped, not a validation failure |
| direction field | Must be `BUY` or `SELL`; defaults to `BUY` if invalid |
| target_pct / stop_pct | Clamped: target [1, 50], stop [1, 25] |

`analysis_source` in the response indicates outcome:
- `ai_validated` — passed all checks
- `ai_invalid_no_json` — AI returned no JSON object
- `ai_invalid_unclosed_json` — brace depth never returned to 0
- `ai_invalid_parse_error` — `json.loads()` failed
- `ai_invalid_schema` — passed parsing but failed validation
- `api_error` — AI provider threw an exception

## Trade Gating (`_apply_trade_gating`)

After validation, a deterministic gating layer runs before the result is returned or persisted. This prevents low-conviction AI output from generating trades.

**Signature:** `_apply_trade_gating(validated, algo_features, perf_payload, prev_outputs=None)`
- `prev_outputs`: list of previous Claude analysis dicts (newest-first), injected by `/api/analyse-all` only. Used for the momentum trend bonus (Fix 2). Defaults to `None` → no bonus.

### Confluence Score

```
base_confluence = (ai_confidence × 0.50) + (algo_confidence × 0.35) + (bias_alignment × 0.15)
confluence      = (base_confluence + trend_bonus) × performance_multiplier
```

- `bias_alignment`: 100 if AI bias == algo bias, 55 if one is Neutral/Indecision, 0 if they conflict
- `performance_multiplier`: scales confluence based on historical target hit rate:
  - ≥65% hit rate → ×1.08
  - 50-65% → ×1.00
  - 35-50% → ×0.92
  - <35% → ×0.85
- `trend_bonus`: see Fix 2 below — up to +8 pts, 0 if `prev_outputs` is absent

### Fix 2: Momentum Trend Bonus (added 2026-03-12)

**Why it was added:** `algo_confidence` is a score-gap metric (typically 5–15 in noisy trending conditions). With a 35% weight it was tanking confluence below 58 even when AI and algo bias agreed and bear score was clearly rising across snapshots. This caused PE BUY trades to be silently gated out during genuine momentum moves.

**How it works** (`ai_analysis.py` lines 243–254):

```python
trend_bonus = 0.0
if prev_outputs and len(prev_outputs) >= 2:
    window = prev_outputs[:3]          # newest-first, up to 3 readings
    if bias == "Bearish":
        scores = [p.get("bear_score") for p in window]
        if all(scores[i] > scores[i+1] for i in range(len(scores)-1)):
            trend_bonus = min(8.0, (scores[0] - scores[-1]) * 0.3)
    elif bias == "Bullish":
        scores = [p.get("bull_score") for p in window]
        if all(scores[i] > scores[i+1] for i in range(len(scores)-1)):
            trend_bonus = min(8.0, (scores[0] - scores[-1]) * 0.3)
```

- Requires **monotonically increasing** directional score across all readings in the window (no partial credit)
- `delta × 0.3` scales the rise: a +20 pt bear score rise over 3 readings → +6.0 bonus
- Hard cap at **+8 pts** — only promotes borderline cases (confluence 50–57), never overrides weak setups
- Only fires for `bias == "Bearish"` (bear scores) or `bias == "Bullish"` (bull scores)
- Gracefully degrades: if `prev_outputs` is `None` or has < 2 entries, `trend_bonus = 0.0`
- **Only active on `/api/analyse-all`** — that route injects `_previous_outputs`; `/api/analyse` and `/api/analyse-with-history` leave `prev_outputs = None`

`trend_bonus` is exposed in the response under `confluence.trend_bonus`.

### Gate Conditions

Gates are classified as **hard vetoes** or **soft vetoes**. Hard vetoes always block all setups. Soft vetoes can be overridden by Fix 3 (see below) when setups pass the direction/RR filters.

**Hard vetoes** (`_HARD_VETO_REASONS` frozenset, `ai_analysis.py` line 217):
- AI confidence < 38 — AI is genuinely uncertain, no trade
- AI bias conflicts with deterministic algo bias — directional disagreement
- Bias is `Neutral` or `Indecision` and market state is not `RANGE` — no directional edge

**Soft vetoes** (can be overridden per Fix 3):
- Confluence score < 58
- No setup passes direction/R:R filters
- Market state is `RANGE` with AI confidence < 50

### Fix 3: Constrained Soft-Gate Override (added 2026-03-12)

**Why it was added:** The original `action = WAIT` block unconditionally cleared `trade_setups = {}`. A valid PE BUY that passed all direction + RR filters was silently killed because an unrelated condition (low confluence) fired. The all-or-nothing kill was architectural collateral damage, not intentional risk management.

**How it works** (`ai_analysis.py` lines 291–301):

```python
hard_vetoed = any(r in _HARD_VETO_REASONS for r in gating_reasons)
action = "TAKE_TRADE" if not gating_reasons else "WAIT"

soft_only = action == "WAIT" and not hard_vetoed and bool(filtered)
if soft_only:
    action = "TAKE_TRADE"
    gating_note = f"Soft-gate override ({'; '.join(gating_reasons)}). Monitor closely."
else:
    gating_note = ""
```

- `hard_vetoed` is computed **after** all `gating_reasons` are fully populated (including direction/RR and range checks)
- `soft_only = True` requires three conditions simultaneously:
  1. Action would be WAIT (some gate fired)
  2. No hard veto reason fired
  3. At least one setup survived the direction/RR/stop filters (`bool(filtered)`)
- When `soft_only`, action flips to `TAKE_TRADE` and `gating_note` explains the override
- When hard vetoes fired → `WAIT` is unchanged, `trade_setups = {}`, `gating_note = ""`

**Safety guarantee:** `ai_conf < 38`, bias conflict, and no-directional-edge always block everything regardless.

`gating_note` is exposed in the response (empty string when no override occurred).

### Setup Filters (applied per setup key)

| Filter | Rule |
|--------|------|
| Direction alignment | Must match `_preferred_setup_directions(bias, market_state)` |
| R:R ratio | `target_pct / stop_pct` must be ≥ 1.35 |
| Stop size | `stop_pct` must be ≤ 18 |

Preferred directions by bias:
- **Bullish** → BUY CE, SELL PE
- **Bearish** → SELL CE, BUY PE
- **RANGE** → SELL CE, SELL PE (short-vol)

Surviving setups are ranked: 15min before 1hr, then by R:R descending. The top two become `primary_trade` and `secondary_trade`.

## API: POST /api/analyse

**Request body** — the current option chain snapshot dict (same shape as SSE tick), plus:
- `provider` (string): `"anthropic"` (default) or `"openai"`
- `timestamp` (string): current snapshot timestamp used to select the prior snapshot for interval deltas
- `_performance_context` (dict, optional): injected by `/api/analyse-with-history`, popped before prompting

**Response** — validated + gated AI result dict:

```json
{
  "support_zones": [24800, 24850, 24900],
  "resistance_zones": [25000, 25050, 25100],
  "bias": "Bearish",
  "bias_strength": "Moderate",
  "bull_score": 28.5,
  "bear_score": 45.2,
  "range_score": 26.3,
  "confidence": 62.0,
  "market_state": "TREND_DOWN",
  "action": "TAKE_TRADE",
  "confluence_score": 59.3,
  "confluence": {
    "score": 59.3,
    "ai_confidence": 62.0,
    "algo_confidence": 55.0,
    "ai_bias": "Bearish",
    "algo_bias": "Bearish",
    "bias_alignment": 100.0,
    "performance_multiplier": 1.0,
    "trend_bonus": 4.2,
    "reasons": []
  },
  "gating_note": "",
  "atm_classification": "CE writers capping 24950 (Short Build on PE side)",
  "fresh_money_zone": "Highest activity at 24950 & 25000",
  "writer_buyer_summary": "Call writing 9/15 | Call buying 2/15 | Put writing 4/15 | Put buying 0/15",
  "key_risk": "Put OI unwinding above 25000 — support may weaken",
  "short_term_signal": "Bearish Bias (Calls building faster)",
  "scenarios": {
    "break_up": "Above 25100 with CE additions fading",
    "break_down": "Below 24800 with PE defence failing",
    "range_hold": "Hold 24800-25100 while both-side writing persists"
  },
  "algo_baseline": {
    "bias": "Bearish",
    "bias_strength": "Moderate",
    "confidence": 55.0,
    "bull_score": 30.0,
    "bear_score": 48.0,
    "range_score": 22.0,
    "flow_bias": "Bearish",
    "structural_bias": "Bearish",
    "expected_range": [24800, 25100],
    "pin_score": 12.0
  },
  "trade_setups": {
    "atm_ce_15min": {"direction": "SELL", "target_pct": 12.0, "stop_pct": 6.0, "rr": 2.0, "rationale": "...", "strike": 24950, "entry_price": 85.5},
    "atm_pe_15min": {"direction": "BUY",  "target_pct": 15.0, "stop_pct": 7.0, "rr": 2.14, "rationale": "...", "strike": 24950, "entry_price": 78.0}
  },
  "primary_trade": {"direction": "SELL", "target_pct": 12.0, ...},
  "secondary_trade": {"direction": "BUY", "target_pct": 15.0, ...},
  "analysis_source": "ai_validated"
}
```

If `action = "WAIT"`: `trade_setups` is `{}`, `primary_trade` and `secondary_trade` are `null`, and `confluence.reasons` lists why.

On error: `{"error": "...", "analysis_source": "api_error"|"ai_invalid_*"}`

After successful validation and gating, the result and surviving trade setups are persisted asynchronously:

```python
loop.run_in_executor(
    _executor,
    lambda: _save_analysis_and_setups(validated, body, enriched_strikes, provider, analysis_mode, algo_features),
)
```

`algo_features` is passed so that `flow_bias`, `structural_bias`, `pin_score`, and `algo_confidence` are stored as proper DB columns in `ai_analyses` rather than only inside `raw_json`. The gating fields `confluence_score`, `trend_bonus`, and `gating_note` are read from `validated` (already set by `_apply_trade_gating`).

## API: POST /api/analyse-with-history

Identical to `/api/analyse` but injects structured past performance context. Before calling `analyse()`:

1. Calls `_build_performance_payload(sym)` in the thread executor
2. Sets `body["_performance_context"]` to the returned dict
3. Delegates to `analyse(body)`

The payload is embedded in `performance_feedback` inside the DATA block sent to the AI, and also used by `_apply_trade_gating()` to compute the performance multiplier.
