from __future__ import annotations
from typing import Any, Optional


_BIAS_ENUM = {"Bullish", "Bearish", "Neutral", "Indecision"}
_STRENGTH_ENUM = {"Strong", "Moderate", "Weak"}


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        if v is None:
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _classify_action(price_chg: float, oi_chg: int) -> str:
    if price_chg > 0 and oi_chg > 0:
        return "Long Build"
    if price_chg < 0 and oi_chg > 0:
        return "Short Build"
    if price_chg > 0 and oi_chg < 0:
        return "Short Covering"
    if price_chg < 0 and oi_chg < 0:
        return "Long Unwinding"
    return "Neutral"


def _build_strike_index(strikes: list[dict]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for s in strikes or []:
        k = _safe_int(s.get("strike"), 0)
        if k:
            out[k] = s
    return out


def _select_prev_snapshot(history: list[dict], current_timestamp: str | None) -> dict | None:
    if not history:
        return None
    if current_timestamp:
        for h in reversed(history):
            if (h.get("timestamp") or "") != current_timestamp:
                return h
    if len(history) >= 2:
        return history[-2]
    return None


def _enrich_strikes_for_ai(
    current_strikes: list[dict],
    prev_snapshot: dict | None,
    atm: int,
    strike_step: int,
) -> list[dict]:
    prev_idx = _build_strike_index((prev_snapshot or {}).get("strikes", []))
    enriched: list[dict] = []

    for s in current_strikes or []:
        k = _safe_int(s.get("strike"), 0)
        if not k:
            continue

        ce_oi = _safe_int(s.get("ce_oi"))
        pe_oi = _safe_int(s.get("pe_oi"))
        ce_chg = _safe_int(s.get("ce_chg"))
        pe_chg = _safe_int(s.get("pe_chg"))
        ce_ltp = round(_safe_float(s.get("ce_ltp")), 2)
        pe_ltp = round(_safe_float(s.get("pe_ltp")), 2)
        ce_price_chg = round(_safe_float(s.get("ce_price_chg")), 2)
        pe_price_chg = round(_safe_float(s.get("pe_price_chg")), 2)

        prev = prev_idx.get(k)
        ce_oi_delta = pe_oi_delta = None
        ce_ltp_delta = pe_ltp_delta = None

        if prev:
            ce_oi_delta = ce_oi - _safe_int(prev.get("ce_oi"))
            pe_oi_delta = pe_oi - _safe_int(prev.get("pe_oi"))
            ce_ltp_delta = round(ce_ltp - _safe_float(prev.get("ce_ltp")), 2)
            pe_ltp_delta = round(pe_ltp - _safe_float(prev.get("pe_ltp")), 2)

        ce_act_interval = _classify_action(ce_ltp_delta, ce_oi_delta) if prev else "N/A"
        pe_act_interval = _classify_action(pe_ltp_delta, pe_oi_delta) if prev else "N/A"

        enriched.append({
            "k": k,
            "dist_steps": round(abs(k - atm) / max(1, strike_step), 2),
            "ce_oi": ce_oi,
            "ce_chg": ce_chg,
            "ce_price_chg": ce_price_chg,
            "ce_ltp": ce_ltp,
            "ce_vol": _safe_int(s.get("ce_volume")),
            "ce_iv": round(_safe_float(s.get("ce_iv")), 2),
            "ce_oi_delta": ce_oi_delta,
            "ce_ltp_delta": ce_ltp_delta,
            "ce_act_cum": _classify_action(ce_price_chg, ce_chg),
            "ce_act_interval": ce_act_interval,
            "pe_oi": pe_oi,
            "pe_chg": pe_chg,
            "pe_price_chg": pe_price_chg,
            "pe_ltp": pe_ltp,
            "pe_vol": _safe_int(s.get("pe_volume")),
            "pe_iv": round(_safe_float(s.get("pe_iv")), 2),
            "pe_oi_delta": pe_oi_delta,
            "pe_ltp_delta": pe_ltp_delta,
            "pe_act_cum": _classify_action(pe_price_chg, pe_chg),
            "pe_act_interval": pe_act_interval,
        })

    return sorted(enriched, key=lambda x: x["k"])


def _effective_action(strike_row: dict, side: str) -> str:
    interval = strike_row.get(f"{side}_act_interval")
    if interval and interval != "N/A":
        return interval
    return strike_row.get(f"{side}_act_cum", "Neutral")


def _compute_algo_features(strikes: list[dict], atm: int, agg: dict) -> dict:
    if not strikes:
        return {
            "support_zones": [],
            "resistance_zones": [],
            "expected_range": "Insufficient data",
            "weighted_dominance": 0,
            "bias": "Neutral",
            "bias_strength": "Weak",
            "atm_classification": "No strike data",
            "pin_score": 0,
            "fresh_money_zone": "Insufficient data",
            "writer_buyer_summary": "Insufficient data",
            "key_risk": "Insufficient data",
            "short_term_signal": agg.get("sentiment", "—"),
            "bull_score": 33.3,
            "bear_score": 33.3,
            "range_score": 33.4,
            "confidence": 0.0,
            "flow_bias": "Neutral",
            "structural_bias": "Neutral",
            "scenarios": {"break_up": "—", "break_down": "—", "range_hold": "—"},
        }

    spot = _safe_float(agg.get("spot_price"), float(atm))
    strike_step = max(1, _safe_int(agg.get("strike_step"), 50))
    levels = sorted({s["k"] for s in strikes})
    if not atm:
        atm = min(levels, key=lambda lv: abs(lv - spot))

    support_candidates = [
        (s["k"], s["pe_oi"] * s["pe_chg"])
        for s in strikes
        if s["pe_oi"] > 0 and s["pe_chg"] > 0 and s["k"] <= spot
    ]
    support_candidates.sort(key=lambda x: x[1], reverse=True)
    support_zones = sorted([k for k, _ in support_candidates[:3]])
    if len(support_zones) < 3:
        for k in sorted([s["k"] for s in strikes if s["k"] <= spot], reverse=True):
            if k not in support_zones:
                support_zones.append(k)
            if len(support_zones) == 3:
                break
        support_zones = sorted(support_zones)

    resist_candidates = [
        (s["k"], s["ce_oi"] * s["ce_chg"])
        for s in strikes
        if s["ce_oi"] > 0 and s["ce_chg"] > 0 and s["k"] >= spot
    ]
    resist_candidates.sort(key=lambda x: x[1], reverse=True)
    resistance_zones = sorted([k for k, _ in resist_candidates[:3]])
    if len(resistance_zones) < 3:
        for k in sorted([s["k"] for s in strikes if s["k"] >= spot]):
            if k not in resistance_zones:
                resistance_zones.append(k)
            if len(resistance_zones) == 3:
                break
        resistance_zones = sorted(resistance_zones)

    if len(support_zones) < 3:
        for k in levels:
            if k not in support_zones:
                support_zones.append(k)
            if len(support_zones) == 3:
                break
        support_zones = sorted(support_zones)

    if len(resistance_zones) < 3:
        for k in levels:
            if k not in resistance_zones:
                resistance_zones.append(k)
            if len(resistance_zones) == 3:
                break
        resistance_zones = sorted(resistance_zones)

    def _ensure_three(zones: list[int]) -> list[int]:
        out = [z for z in zones if z]
        if not out and levels:
            out = [levels[0]]
        while len(out) < 3:
            out.append(out[-1])
        return sorted(out[:3])

    support_zones = _ensure_three(support_zones)
    resistance_zones = _ensure_three(resistance_zones)

    expected_support = support_candidates[0][0] if support_candidates else (support_zones[0] if support_zones else None)
    expected_resistance = resist_candidates[0][0] if resist_candidates else (resistance_zones[-1] if resistance_zones else None)
    expected_range = (
        f"{expected_support}\u2013{expected_resistance}"
        if expected_support is not None and expected_resistance is not None
        else "Insufficient data"
    )

    weighted_put = 0.0
    weighted_call = 0.0
    for s in strikes:
        dist = abs(s["k"] - atm) / strike_step
        weight = max(0.3, 1.0 - dist * 0.1)
        weighted_put += weight * s["pe_chg"]
        weighted_call += weight * s["ce_chg"]
    weighted_dominance = int(round(weighted_put - weighted_call))

    atm_row = next((s for s in strikes if s["k"] == atm), None)
    if atm_row is None:
        atm_row = min(strikes, key=lambda s: abs(s["k"] - atm))
    ce_atm = _effective_action(atm_row, "ce")
    pe_atm = _effective_action(atm_row, "pe")
    pin_score = 0.0
    if ce_atm == "Short Build" and pe_atm == "Short Build":
        atm_classification = f"Straddle writers active at {atm} \u2014 pin risk HIGH"
        pin_score = 1.0
    elif ce_atm == "Short Build":
        atm_classification = f"CE writers capping {atm} ({pe_atm} on PE side)"
        pin_score = 0.5
    elif pe_atm == "Short Build":
        atm_classification = f"PE writers defending {atm} ({ce_atm} on CE side)"
        pin_score = 0.5
    else:
        atm_classification = f"ATM {atm}: CE={ce_atm}, PE={pe_atm}"

    cw = sum(1 for s in strikes if _effective_action(s, "ce") == "Short Build")
    cb = sum(1 for s in strikes if _effective_action(s, "ce") == "Long Build")
    pw = sum(1 for s in strikes if _effective_action(s, "pe") == "Short Build")
    pb = sum(1 for s in strikes if _effective_action(s, "pe") == "Long Build")
    n = max(1, len(strikes))

    above_atm = sorted([s for s in strikes if s["k"] > atm], key=lambda x: x["k"])
    put_unwind = next((s["k"] for s in above_atm if s["pe_chg"] < 0), None)

    flow_call = sum(s["ce_oi_delta"] for s in strikes if s.get("ce_oi_delta") is not None)
    flow_put = sum(s["pe_oi_delta"] for s in strikes if s.get("pe_oi_delta") is not None)
    flow_diff = flow_put - flow_call
    flow_bias = "Bullish" if flow_diff > 0 else "Bearish" if flow_diff < 0 else "Neutral"

    chg_diff = _safe_int(agg.get("chg_difference"))
    structural_bias = "Bullish" if chg_diff > 0 else "Bearish" if chg_diff < 0 else "Neutral"

    tp = _safe_int(agg.get("total_put_chg"))
    tc = _safe_int(agg.get("total_call_chg"))
    build_balance = (min(tp, tc) / max(tp, tc)) if tp > 0 and tc > 0 else 0.0

    flow_den = abs(flow_put) + abs(flow_call)
    flow_pct = (flow_diff / flow_den) if flow_den else 0.0
    dom_den = abs(weighted_put) + abs(weighted_call)
    dom_pct = (weighted_dominance / dom_den) if dom_den else 0.0
    chg_pct = _safe_float(agg.get("direction_change_pct")) / 100.0

    bull_raw = (
        max(0.0, dom_pct) * 35
        + max(0.0, chg_pct) * 30
        + max(0.0, flow_pct) * 25
        + (pw / n) * 10
    )
    bear_raw = (
        max(0.0, -dom_pct) * 35
        + max(0.0, -chg_pct) * 30
        + max(0.0, -flow_pct) * 25
        + (cw / n) * 10
    )
    range_raw = (
        (1 - min(1.0, abs(chg_pct))) * 20
        + (1 - min(1.0, abs(dom_pct))) * 15
        + build_balance * 25
        + pin_score * 20
        + (1 - min(1.0, abs(flow_pct))) * 20
    )
    raw_sum = bull_raw + bear_raw + range_raw
    if raw_sum <= 0:
        bull_score = bear_score = 33.3
        range_score = 33.4
    else:
        scale = 100.0 / raw_sum
        bull_score = round(bull_raw * scale, 1)
        bear_score = round(bear_raw * scale, 1)
        range_score = round(range_raw * scale, 1)

    if range_score >= 40 and abs(bull_score - bear_score) <= 12:
        bias = "Indecision"
    elif bull_score >= bear_score + 8 and bull_score >= range_score:
        bias = "Bullish"
    elif bear_score >= bull_score + 8 and bear_score >= range_score:
        bias = "Bearish"
    elif range_score >= max(bull_score, bear_score):
        bias = "Indecision"
    else:
        bias = "Neutral"

    sorted_scores = sorted([bull_score, bear_score, range_score], reverse=True)
    confidence = round(max(0.0, sorted_scores[0] - sorted_scores[1]), 1)
    if confidence >= 25:
        bias_strength = "Strong"
    elif confidence >= 12:
        bias_strength = "Moderate"
    else:
        bias_strength = "Weak"

    def _activity_score(s: dict) -> int:
        if s.get("ce_oi_delta") is not None and s.get("pe_oi_delta") is not None:
            return abs(_safe_int(s["ce_oi_delta"])) + abs(_safe_int(s["pe_oi_delta"]))
        return abs(s["ce_chg"]) + abs(s["pe_chg"])

    by_activity = sorted(strikes, key=_activity_score, reverse=True)
    fresh_zone = sorted([s["k"] for s in by_activity[:2]])
    fresh_txt = " & ".join(str(k) for k in fresh_zone) if fresh_zone else "N/A"

    scenarios = {
        "break_up": f"Above {max(resistance_zones)} with CE additions fading" if resistance_zones else "Need resistance confirmation",
        "break_down": f"Below {min(support_zones)} with PE defence failing" if support_zones else "Need support confirmation",
        "range_hold": (
            f"Hold {min(support_zones)}-{max(resistance_zones)} while both-side writing persists"
            if support_zones and resistance_zones
            else "Need balanced writing at ATM"
        ),
    }

    return {
        "support_zones": support_zones[:3],
        "resistance_zones": resistance_zones[:3],
        "expected_range": expected_range,
        "weighted_dominance": weighted_dominance,
        "atm_classification": atm_classification,
        "pin_score": pin_score,
        "bias": bias,
        "bias_strength": bias_strength,
        "fresh_money_zone": f"Highest activity at {fresh_txt}",
        "writer_buyer_summary": (
            f"Call writing {cw}/{n} | Call buying {cb}/{n} | "
            f"Put writing {pw}/{n} | Put buying {pb}/{n}"
        ),
        "key_risk": (
            f"Put OI unwinding above {put_unwind} \u2014 support may weaken"
            if put_unwind is not None
            else "No put OI unwind detected above ATM"
        ),
        "short_term_signal": agg.get("sentiment", "\u2014"),
        "bull_score": bull_score,
        "bear_score": bear_score,
        "range_score": range_score,
        "confidence": confidence,
        "flow_bias": flow_bias,
        "structural_bias": structural_bias,
        "scenarios": scenarios,
    }
