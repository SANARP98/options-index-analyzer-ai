from __future__ import annotations
import os, re, json, logging, asyncio
from typing import Any
from fastapi import APIRouter
from config import _executor
from algo import (
    _safe_int, _safe_float, _enrich_strikes_for_ai,
    _select_prev_snapshot, _compute_algo_features, _BIAS_ENUM, _STRENGTH_ENUM
)
from trade_setups import _save_analysis_and_setups, _build_performance_payload, _build_previous_outputs

router = APIRouter()
_SETUP_KEYS = ("atm_ce_15min", "atm_pe_15min", "atm_ce_1hr", "atm_pe_1hr")
_MARKET_STATES = {"TREND_UP", "TREND_DOWN", "RANGE", "TRANSITION"}


def _normalize_market_state(value: Any, bias: str, bull: float, bear: float, range_score: float) -> str:
    s = str(value or "").strip().upper()
    if s in _MARKET_STATES:
        return s
    if range_score >= max(bull, bear):
        return "RANGE"
    if bias == "Bullish":
        return "TREND_UP"
    if bias == "Bearish":
        return "TREND_DOWN"
    return "TRANSITION"


def _flatten_zones(zones: Any) -> list[int]:
    if not isinstance(zones, list):
        return []
    out: list[int] = []
    for z in zones:
        if isinstance(z, (int, float)):
            out.append(int(round(z)))
            continue
        if isinstance(z, str):
            out.append(_safe_int(z))
            continue
        if isinstance(z, dict):
            for key in ("strike", "level", "price", "k"):
                if key in z:
                    out.append(_safe_int(z.get(key)))
                    break
    return [z for z in out if z]


def _clamp_score(v: Any, fallback: float) -> float:
    if v is None:
        return fallback
    x = _safe_float(v, fallback)
    return round(max(0.0, min(100.0, x)), 1)


def _validate_ai_result(result: Any, valid_levels: set[int], atm: int) -> tuple[dict | None, str | None]:
    if not isinstance(result, dict):
        return None, "AI JSON is not an object"

    support_raw = result.get("support_zones", result.get("support"))
    resistance_raw = result.get("resistance_zones", result.get("resistance"))
    support = _flatten_zones(support_raw) if isinstance(support_raw, list) else []
    resistance = _flatten_zones(resistance_raw) if isinstance(resistance_raw, list) else []

    # Filter to actual chain levels, deduplicate
    support = sorted(list(dict.fromkeys(z for z in support if z in valid_levels)))
    resistance = sorted(list(dict.fromkeys(z for z in resistance if z in valid_levels)))

    # Pad to 3 using nearest chain levels rather than rejecting
    sorted_levels = sorted(valid_levels)
    below_atm = [lv for lv in sorted_levels if lv <= atm]
    above_atm = [lv for lv in sorted_levels if lv >= atm]

    while len(support) < 3:
        candidates = [lv for lv in reversed(below_atm) if lv not in support]
        support.insert(0, candidates[0] if candidates else (sorted_levels[0] if sorted_levels else 0))
    support = sorted(support[:3])

    while len(resistance) < 3:
        candidates = [lv for lv in above_atm if lv not in resistance]
        resistance.append(candidates[0] if candidates else (sorted_levels[-1] if sorted_levels else 0))
    resistance = sorted(resistance[:3])

    if not all(support) or not all(resistance):
        return None, "Insufficient chain data to build zones"

    bias = str(result.get("bias", "")).strip()
    bias_strength = str(result.get("bias_strength", "")).strip()
    # Normalize: "Bearish Bias" → "Bearish", "Strong Bearish" → "Bearish", etc.
    for b in _BIAS_ENUM:
        if b.lower() in bias.lower():
            bias = b
            break
    for s in _STRENGTH_ENUM:
        if s.lower() in bias_strength.lower():
            bias_strength = s
            break
    if bias not in _BIAS_ENUM:
        return None, f"Invalid bias enum: {bias or 'missing'}"
    if bias_strength not in _STRENGTH_ENUM:
        return None, f"Invalid bias_strength enum: {bias_strength or 'missing'}"

    scenarios = result.get("scenarios", {})
    if not isinstance(scenarios, dict):
        return None, "Invalid scenarios object"
    scenarios = {
        "break_up": str(scenarios.get("break_up", "")),
        "break_down": str(scenarios.get("break_down", "")),
        "range_hold": str(scenarios.get("range_hold", "")),
    }

    out = {
        "support_zones": support,
        "resistance_zones": resistance,
        "bias": bias,
        "bias_strength": bias_strength,
        "bull_score": _clamp_score(result.get("bull_score"), 0.0),
        "bear_score": _clamp_score(result.get("bear_score"), 0.0),
        "range_score": _clamp_score(result.get("range_score"), 0.0),
        "confidence": _clamp_score(result.get("confidence"), 0.0),
        "atm_classification": str(result.get("atm_classification", "")),
        "fresh_money_zone": str(result.get("fresh_money_zone", "")),
        "writer_buyer_summary": str(result.get("writer_buyer_summary", "")),
        "key_risk": str(result.get("key_risk", "")),
        "short_term_signal": str(result.get("short_term_signal", "")),
        "scenarios": scenarios,
        "analysis_source": "ai_validated",
    }
    out["market_state"] = _normalize_market_state(
        result.get("market_state"),
        bias,
        out["bull_score"],
        out["bear_score"],
        out["range_score"],
    )
    action = str(result.get("action", "")).strip().upper()
    out["action"] = action if action in {"TAKE_TRADE", "WAIT"} else ""

    # Extract and validate trade_setups (best-effort — don't fail analysis if missing)
    raw_setups = result.get("trade_setups", {})
    trade_setups = {}
    if isinstance(raw_setups, dict):
        for key in _SETUP_KEYS:
            s = raw_setups.get(key, {})
            if not isinstance(s, dict):
                continue
            direction = str(s.get("direction", "BUY")).strip().upper()
            if direction not in ("BUY", "SELL"):
                direction = "BUY"
            try:
                tgt = max(1.0, min(50.0, float(s.get("target_pct", 15))))
                stp = max(1.0, min(25.0, float(s.get("stop_pct", 8))))
            except (ValueError, TypeError):
                tgt, stp = 15.0, 8.0
            trade_setups[key] = {
                "direction": direction,
                "target_pct": round(tgt, 1),
                "stop_pct": round(stp, 1),
                "rationale": str(s.get("rationale", "")),
            }
    out["trade_setups"] = trade_setups

    return out, None


def _default_market_state(validated: dict) -> str:
    return _normalize_market_state(
        validated.get("market_state"),
        validated.get("bias", "Neutral"),
        _safe_float(validated.get("bull_score")),
        _safe_float(validated.get("bear_score")),
        _safe_float(validated.get("range_score")),
    )


def _preferred_setup_directions(bias: str, market_state: str) -> dict[str, str]:
    if bias == "Bearish":
        return {
            "atm_ce_15min": "SELL",
            "atm_pe_15min": "BUY",
            "atm_ce_1hr": "SELL",
            "atm_pe_1hr": "BUY",
        }
    if bias == "Bullish":
        return {
            "atm_ce_15min": "BUY",
            "atm_pe_15min": "SELL",
            "atm_ce_1hr": "BUY",
            "atm_pe_1hr": "SELL",
        }
    # Range regime prefers short-vol only when conviction is high.
    if market_state == "RANGE":
        return {
            "atm_ce_15min": "SELL",
            "atm_pe_15min": "SELL",
            "atm_ce_1hr": "SELL",
            "atm_pe_1hr": "SELL",
        }
    return {}


def _performance_multiplier(perf_payload: dict) -> float:
    overall = (perf_payload or {}).get("overall") or {}
    hit_rate = overall.get("target_hit_rate_pct")
    if hit_rate is None:
        return 1.0
    hr = _safe_float(hit_rate, 0.0)
    if hr >= 65:
        return 1.08
    if hr >= 50:
        return 1.0
    if hr >= 35:
        return 0.92
    return 0.85


_HARD_VETO_REASONS = frozenset({
    "AI confidence below 38",
    "AI bias conflicts with deterministic bias",
    "No directional edge outside range regime",
})


def _apply_trade_gating(validated: dict, algo_features: dict, perf_payload: dict,
                        prev_outputs: list[dict] | None = None) -> dict:
    bias = validated.get("bias", "Neutral")
    ai_conf = _safe_float(validated.get("confidence"))
    algo_conf = _safe_float(algo_features.get("confidence"))
    market_state = _default_market_state(validated)
    validated["market_state"] = market_state

    algo_bias = str(algo_features.get("bias", "Neutral"))
    if bias == algo_bias:
        bias_alignment = 100.0
    elif "Neutral" in {bias, algo_bias} or "Indecision" in {bias, algo_bias}:
        bias_alignment = 55.0
    else:
        bias_alignment = 0.0

    perf_mul = _performance_multiplier(perf_payload)
    base_confluence = (ai_conf * 0.5) + (algo_conf * 0.35) + (bias_alignment * 0.15)

    # Fix 2: momentum trend bonus — capped at +8 pts, only for directionally-aligned bias
    trend_bonus = 0.0
    if prev_outputs and len(prev_outputs) >= 2:
        window = prev_outputs[:3]  # newest-first order
        if bias == "Bearish":
            scores = [_safe_float(p.get("bear_score")) for p in window]
            if all(scores[i] > scores[i + 1] for i in range(len(scores) - 1)):
                trend_bonus = min(8.0, (scores[0] - scores[-1]) * 0.3)
        elif bias == "Bullish":
            scores = [_safe_float(p.get("bull_score")) for p in window]
            if all(scores[i] > scores[i + 1] for i in range(len(scores) - 1)):
                trend_bonus = min(8.0, (scores[0] - scores[-1]) * 0.3)

    confluence = round(max(0.0, min(100.0, (base_confluence + trend_bonus) * perf_mul)), 1)

    gating_reasons: list[str] = []
    if ai_conf < 38:
        gating_reasons.append("AI confidence below 38")
    if confluence < 58:
        gating_reasons.append("Confluence score below 58")
    if bias_alignment < 30:
        gating_reasons.append("AI bias conflicts with deterministic bias")
    if bias in {"Neutral", "Indecision"} and market_state != "RANGE":
        gating_reasons.append("No directional edge outside range regime")

    preferred = _preferred_setup_directions(bias, market_state)
    filtered: dict = {}
    for key, s in (validated.get("trade_setups") or {}).items():
        direction = str(s.get("direction", "BUY")).upper()
        tgt = _safe_float(s.get("target_pct"), 0.0)
        stp = max(0.1, _safe_float(s.get("stop_pct"), 0.0))
        rr = round(tgt / stp, 2) if stp > 0 else 0.0
        if preferred and direction != preferred.get(key):
            continue
        if rr < 1.35:
            continue
        if stp > 18:
            continue
        row = dict(s)
        row["rr"] = rr
        filtered[key] = row

    if not filtered:
        gating_reasons.append("No setup passed direction/RR filters")

    if market_state == "RANGE" and ai_conf < 50:
        gating_reasons.append("Range regime without strong confidence")

    hard_vetoed = any(r in _HARD_VETO_REASONS for r in gating_reasons)
    action = "TAKE_TRADE" if not gating_reasons else "WAIT"

    # Fix 3 (constrained): allow setups through when the ONLY blocker is confluence softness
    # Hard vetoes (low AI conf, bias conflict, no directional edge) are never overridden
    soft_only = action == "WAIT" and not hard_vetoed and bool(filtered)
    if soft_only:
        action = "TAKE_TRADE"
        gating_note = f"Soft-gate override ({'; '.join(gating_reasons)}). Monitor closely."
    else:
        gating_note = ""

    validated["action"] = action
    validated["gating_note"] = gating_note
    validated["confluence_score"] = confluence
    validated["confluence"] = {
        "score": confluence,
        "ai_confidence": round(ai_conf, 1),
        "algo_confidence": round(algo_conf, 1),
        "ai_bias": bias,
        "algo_bias": algo_bias,
        "bias_alignment": round(bias_alignment, 1),
        "performance_multiplier": round(perf_mul, 2),
        "trend_bonus": round(trend_bonus, 1),
        "reasons": gating_reasons,
    }

    if action == "WAIT":
        validated["trade_setups"] = {}
        validated["primary_trade"] = None
        validated["secondary_trade"] = None
        return validated

    ranked_keys = sorted(
        filtered.keys(),
        key=lambda k: (
            0 if k.endswith("15min") else 1,
            -_safe_float(filtered[k].get("rr"), 0.0),
        ),
    )
    validated["trade_setups"] = {k: filtered[k] for k in ranked_keys}
    validated["primary_trade"] = validated["trade_setups"].get(ranked_keys[0]) if ranked_keys else None
    validated["secondary_trade"] = validated["trade_setups"].get(ranked_keys[1]) if len(ranked_keys) > 1 else None
    return validated


def _build_analysis_prompt(
    body: dict,
    history: list[dict],
    enriched_strikes: list[dict],
    algo_features: dict,
    has_interval_data: bool,
    performance_context: dict | None = None,
    previous_outputs: list[dict] | None = None,
) -> str:
    hist_summary = []
    for h in history[-5:]:
        hist_summary.append({
            "t": (h.get("timestamp") or "")[-8:],
            "spot": h.get("spot_price"),
            "chg_diff": h.get("chg_difference"),
            "pcr": h.get("filtered_pcr"),
            "dir_pct": h.get("direction_change_pct"),
            "sentiment": h.get("sentiment"),
        })

    atm_iv = body.get("atm_iv") or {}
    data = json.dumps(
        {
            "symbol": body.get("symbol"),
            "timestamp": body.get("timestamp"),
            "spot": body.get("spot_price"),
            "atm": body.get("atm"),
            "expiry": body.get("expiry"),
            "pcr": body.get("filtered_pcr"),
            "chg_diff": body.get("chg_difference"),
            "dir_pct": body.get("direction_change_pct"),
            "total_put_oi": body.get("total_put_oi"),
            "total_call_oi": body.get("total_call_oi"),
            "total_put_chg": body.get("total_put_chg"),
            "total_call_chg": body.get("total_call_chg"),
            "total_put_price_chg": body.get("total_put_price_chg"),
            "total_call_price_chg": body.get("total_call_price_chg"),
            "total_put_vol": body.get("total_put_volume"),
            "total_call_vol": body.get("total_call_volume"),
            "atm_ce_iv": atm_iv.get("ce_iv"),
            "atm_pe_iv": atm_iv.get("pe_iv"),
            "diff_trend": body.get("difference_trend"),
            "sentiment": body.get("sentiment"),
            "has_interval": has_interval_data,
            "strikes": enriched_strikes,
            "history": hist_summary,
            "algo_baseline": {
                "bias": algo_features.get("bias"),
                "bias_strength": algo_features.get("bias_strength"),
                "confidence": algo_features.get("confidence"),
                "bull_score": algo_features.get("bull_score"),
                "bear_score": algo_features.get("bear_score"),
                "range_score": algo_features.get("range_score"),
                "flow_bias": algo_features.get("flow_bias"),
                "structural_bias": algo_features.get("structural_bias"),
                "pin_score": algo_features.get("pin_score"),
                "expected_range": algo_features.get("expected_range"),
                "support_zones": algo_features.get("support_zones"),
                "resistance_zones": algo_features.get("resistance_zones"),
            },
            "performance_feedback": performance_context or {},
            "previous_claude_outputs": previous_outputs or [],
        },
        separators=(",", ":"),
    )

    return f"""You are an expert NSE options market analyst. Analyze this option chain snapshot independently and derive your own conclusions from the raw data.

FIELD GUIDE:
- ce_*/pe_*: Call/Put side per strike
- *_oi: Open Interest (absolute)
- *_chg: OI change since market open (cumulative since 9:15 AM)
- *_oi_delta: OI change since PREVIOUS snapshot (~5 min interval) — null if first reading
- *_ltp: Last traded price
- *_price_chg: Price change since open (cumulative)
- *_ltp_delta: Price change since last snapshot — null if first reading
- *_vol: Volume traded today
- *_iv: Implied Volatility %
- ce_act_cum/pe_act_cum: Cumulative action since open
- ce_act_interval/pe_act_interval: Action since last snapshot (N/A if first reading)
- Action mapping: Long Build=price↑+OI↑, Short Build=price↓+OI↑, Short Covering=price↑+OI↓, Long Unwinding=price↓+OI↓
- dist_steps: Distance from ATM in strike steps
- chg_diff (aggregate): total_put_chg minus total_call_chg — positive = put writers dominant (bullish)
- dir_pct: % of strikes where put OI change exceeds call OI change

ANALYSIS PRINCIPLES:
- When has_interval=true, prioritize *_oi_delta and *_ltp_delta — they reveal CURRENT live positioning
- Heavy Short Build at a strike = writers defending that level aggressively
- CE Short Build clusters = resistance wall; PE Short Build clusters = support wall
- IV skew: atm_pe_iv > atm_ce_iv suggests hedging/fear bias; CE > PE suggests upside speculation
- Divergences matter: aggregate bullish but interval flow bearish = exhaustion/reversal risk
- Put OI unwinding ABOVE ATM = support weakening; call OI unwinding BELOW ATM = resistance giving
- Use history to gauge momentum: is chg_diff improving or deteriorating across snapshots?
- Volume confirms conviction — high vol + OI build = strong positioning, low vol = tentative
- You are given algo_baseline and performance_feedback in DATA; use them for calibration, but do not copy blindly.
- If previous_claude_outputs is present (non-empty), use it to understand how your past bias/zones/signals evolved over time and whether they held up. Look for drift, confirmation, or contradictions vs current data.

DATA: {data}
Respond ONLY with JSON (no markdown, no extra keys). For all text fields, write detailed 1-3 sentence answers citing specific strike levels and OI numbers from the data.

You may return action=WAIT when setup quality is poor. If action=WAIT, set trade_setups as empty object.

Schema:
{{
  "market_state":"TREND_UP/TREND_DOWN/RANGE/TRANSITION",
  "action":"TAKE_TRADE/WAIT",
  "support_zones":[3 strike numbers from the chain],
  "resistance_zones":[3 strike numbers from the chain],
  "bias":"Bullish/Bearish/Neutral/Indecision",
  "bias_strength":"Strong/Moderate/Weak",
  "bull_score":0-100,
  "bear_score":0-100,
  "range_score":0-100,
  "confidence":0-100,
  "atm_classification":"1 short line describing ATM strike behavior",
  "scenarios":{{"break_up":"level+trigger","break_down":"level+trigger","range_hold":"condition"}},
  "fresh_money_zone":"where new money is flowing right now",
  "writer_buyer_summary":"dominant positioning across the chain",
  "key_risk":"biggest structural risk to current setup",
  "short_term_signal":"next 30-60 min outlook based on current flow",
  "trade_setups":{{
    "atm_ce_15min":{{"direction":"BUY or SELL","target_pct":float_5_to_35,"stop_pct":float_3_to_15,"rationale":"1-2 sentences citing OI data"}},
    "atm_pe_15min":{{"direction":"BUY or SELL","target_pct":float_5_to_35,"stop_pct":float_3_to_15,"rationale":"1-2 sentences citing OI data"}},
    "atm_ce_1hr":{{"direction":"BUY or SELL","target_pct":float_10_to_50,"stop_pct":float_5_to_20,"rationale":"1-2 sentences citing OI data"}},
    "atm_pe_1hr":{{"direction":"BUY or SELL","target_pct":float_10_to_50,"stop_pct":float_5_to_20,"rationale":"1-2 sentences citing OI data"}}
  }}
}}

TRADE SETUP GUIDANCE:
- direction BUY = buy the option (long), SELL = write the option (short)
- Bearish bias → typically SELL CE (cap upside) and BUY PE (ride downside)
- Bullish bias → typically BUY CE and SELL PE
- Neutral/Indecision → consider SELL CE + SELL PE (collect premium from range)
- For pin risk (pin_score high): SELL both ATM CE and PE
- 15min setups: tighter targets (5-20%) and stops (3-12%)
- 1hr setups: wider targets (10-50%) and stops (5-20%)
- Use IV to calibrate — high IV means wider moves are possible
- If historical hit-rate in performance_feedback is weak, reduce confidence or choose WAIT"""


@router.post("/api/analyse")
async def analyse(body: dict):
    from stream import _history
    provider = body.get("provider", "anthropic")
    sym = body.get("symbol", "NIFTY").upper()
    hist_full = list(_history.get(sym, []))
    hist = hist_full[-5:]

    current_ts = body.get("timestamp")
    prev_snapshot = _select_prev_snapshot(hist_full, current_ts if isinstance(current_ts, str) else None)
    atm = _safe_int(body.get("atm"))
    strike_step = max(1, _safe_int(body.get("strike_step"), 50))
    enriched_strikes = _enrich_strikes_for_ai(
        current_strikes=body.get("strikes", []),
        prev_snapshot=prev_snapshot,
        atm=atm,
        strike_step=strike_step,
    )
    algo_features = _compute_algo_features(enriched_strikes, atm, body)
    has_interval_data = prev_snapshot is not None
    perf_payload = body.pop("_performance_context", {})
    if not isinstance(perf_payload, dict):
        perf_payload = {}
    prev_outputs = body.pop("_previous_outputs", None)
    analysis_mode = body.pop("_mode", "standard")
    prompt = _build_analysis_prompt(
        body=body,
        history=hist,
        enriched_strikes=enriched_strikes,
        algo_features=algo_features,
        has_interval_data=has_interval_data,
        performance_context=perf_payload,
        previous_outputs=prev_outputs,
    )

    try:
        if provider == "anthropic":
            api_key = os.getenv("ANTHROPIC_API_KEY", "")
            if not api_key:
                return {"error": "ANTHROPIC_API_KEY not set in .env"}
            import anthropic as _anthropic
            loop = asyncio.get_event_loop()
            client = _anthropic.Anthropic(api_key=api_key)
            msg = await loop.run_in_executor(
                _executor,
                lambda: client.messages.create(
                    model="claude-haiku-4-5-20251001",
                    max_tokens=2000,
                    temperature=0,
                    messages=[{"role": "user", "content": prompt}],
                ),
            )
            text = msg.content[0].text

        elif provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY", "")
            if not api_key:
                return {"error": "OPENAI_API_KEY not set in .env"}
            import openai as _openai
            loop = asyncio.get_event_loop()
            client = _openai.OpenAI(api_key=api_key)
            resp = await loop.run_in_executor(
                _executor,
                lambda: client.chat.completions.create(
                    model="gpt-4o",
                    max_tokens=2000,
                    temperature=0,
                    response_format={"type": "json_object"},
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are a senior NSE derivatives trader and option chain analyst with 15+ years experience. "
                                "You read raw OI data and derive precise, data-driven conclusions. "
                                "Respond only with a JSON object. "
                                "For every text field, write 1-3 detailed sentences citing specific "
                                "strike levels, OI numbers, and flow signals from the data. "
                                "Never give vague one-word answers. Always reference the actual numbers provided."
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                ),
            )
            choice = resp.choices[0]
            finish = choice.finish_reason
            text   = choice.message.content or ""
            logging.info("OpenAI finish_reason=%s content_len=%d", finish, len(text))
            if not text:
                refusal = getattr(choice.message, "refusal", None)
                return {
                    "error": f"OpenAI returned empty response (finish_reason={finish}, refusal={refusal})",
                    "analysis_source": "api_error",
                }

        else:
            return {"error": f"Unknown provider: {provider}"}

    except Exception as e:
        logging.error("AI API error (%s): %s", provider, e)
        return {"error": f"AI API error: {e}", "analysis_source": "api_error"}

    # Strip markdown code fences (```json ... ``` or ``` ... ```)
    text = re.sub(r"```(?:json)?\s*", "", text).strip()
    logging.info("AI raw response (first 500 chars): %r", text[:500])

    # Extract outermost JSON object using brace-counting (handles nested objects)
    start = text.find("{")
    if start == -1:
        return {"error": "AI did not return valid JSON", "analysis_source": "ai_invalid_no_json", "raw": text}
    depth = 0
    end = -1
    for i, ch in enumerate(text[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end == -1:
        return {"error": "AI did not return valid JSON", "analysis_source": "ai_invalid_unclosed_json", "raw": text}

    try:
        result = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return {"error": "Could not parse AI response", "analysis_source": "ai_invalid_parse_error", "raw": text}

    valid_levels = {s["k"] for s in enriched_strikes}
    validated, err = _validate_ai_result(result, valid_levels, atm)
    if err:
        return {"error": f"AI response validation failed: {err}", "analysis_source": "ai_invalid_schema", "raw": text}

    # Annotate trade_setups with strike + entry prices so the frontend card can display them
    atm_row = next((s for s in enriched_strikes if s.get("k") == atm), None)
    ce_ltp = round(float(atm_row.get("ce_ltp", 0) or 0), 2) if atm_row else 0.0
    pe_ltp = round(float(atm_row.get("pe_ltp", 0) or 0), 2) if atm_row else 0.0
    for tf in ("15min", "1hr"):
        for inst, ltp in (("ce", ce_ltp), ("pe", pe_ltp)):
            key = f"atm_{inst}_{tf}"
            if key in validated.get("trade_setups", {}):
                validated["trade_setups"][key]["strike"] = atm
                validated["trade_setups"][key]["entry_price"] = ltp

    validated["algo_baseline"] = {
        "bias": algo_features.get("bias"),
        "bias_strength": algo_features.get("bias_strength"),
        "confidence": algo_features.get("confidence"),
        "bull_score": algo_features.get("bull_score"),
        "bear_score": algo_features.get("bear_score"),
        "range_score": algo_features.get("range_score"),
        "flow_bias": algo_features.get("flow_bias"),
        "structural_bias": algo_features.get("structural_bias"),
        "expected_range": algo_features.get("expected_range"),
        "pin_score": algo_features.get("pin_score"),
    }
    validated = _apply_trade_gating(validated, algo_features, perf_payload, prev_outputs)

    # Persist analysis and trade setups asynchronously (don't block response)
    loop = asyncio.get_event_loop()
    loop.run_in_executor(
        _executor,
        lambda: _save_analysis_and_setups(validated, body, enriched_strikes, provider, analysis_mode, algo_features),
    )

    return validated


@router.post("/api/analyse-with-history")
async def analyse_with_history(body: dict):
    """Like /api/analyse but injects past performance context into the prompt."""
    sym = body.get("symbol", "NIFTY").upper()
    loop = asyncio.get_event_loop()
    perf_payload = await loop.run_in_executor(_executor, lambda: _build_performance_payload(sym))
    body["_performance_context"] = perf_payload
    return await analyse(body)


@router.post("/api/analyse-all")
async def analyse_all(body: dict):
    """Like /api/analyse-with-history but also injects all previous Claude narrative outputs."""
    sym = body.get("symbol", "NIFTY").upper()
    loop = asyncio.get_event_loop()
    perf_payload, prev_outputs = await asyncio.gather(
        loop.run_in_executor(_executor, lambda: _build_performance_payload(sym)),
        loop.run_in_executor(_executor, lambda: _build_previous_outputs(sym)),
    )
    body["_performance_context"] = perf_payload
    body["_previous_outputs"] = prev_outputs
    body["_mode"] = "all"
    return await analyse(body)


@router.get("/api/last-analysis")
async def last_analysis(symbol: str = "NIFTY"):
    """Return last standard and last all-mode Claude analysis for a symbol."""
    import sqlite3 as _sqlite3
    from config import DB_FILE
    from db import _ensure_analysis_tables

    def _fetch():
        result = {}
        with _sqlite3.connect(DB_FILE) as con:
            _ensure_analysis_tables(con)
            for mode, key in [("standard", "standard"), ("all", "all")]:
                row = con.execute(
                    """
                    SELECT raw_json, created_at FROM ai_analyses
                    WHERE symbol = ? AND provider = 'anthropic'
                      AND (mode = ? OR (mode IS NULL AND ? = 'standard'))
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (symbol.upper(), mode, mode),
                ).fetchone()
                if row:
                    try:
                        data = json.loads(row[0])
                        data["created_at"] = row[1]
                        result[key] = data
                    except Exception:
                        pass
        return result

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _fetch)
