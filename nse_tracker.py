#!/usr/bin/env python3
from __future__ import annotations

import csv
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from collections import deque

import requests


# -------------------------
# Config
# -------------------------
MARKET_START = (9, 15)
MARKET_END   = (15, 30)
ANALYSIS_START = (9, 45)  # methodology: data before this is noise — show but warn

SYMBOLS = ["NIFTY", "BANKNIFTY"]
CSV_FILE = "trending_oi_log.csv"

# Session max age before proactive refresh (Akamai bm_sz cookies expire ~30 min)
SESSION_MAX_AGE_MIN = 25

# "Active" polling interval when market is moving
ACTIVE_INTERVAL_MIN = 5

# Backoff ladder when market seems inactive
BACKOFF_LADDER_MIN = [15, 30, 60]  # then keep 60

# How long we need "no change" before switching out of active mode
NO_CHANGE_THRESHOLD_MIN = 15

# Symbol-specific spot thresholds — below this is noise
SPOT_CHANGE_THRESHOLDS = {"NIFTY": 10.0, "BANKNIFTY": 25.0}
# Minimum total OI activity (puts+calls) to consider the market awake
OI_ACTIVITY_MIN = 10_000  # contracts
# ChgDiff must shift by this fraction of its previous value to count as active
CHG_DIFF_CHANGE_RATIO = 0.15


@dataclass
class PollState:
    interval_min: int = ACTIVE_INTERVAL_MIN
    no_change_since: datetime | None = None
    backoff_index: int = 0  # 0->15, 1->30, 2->60, >=2 stay 60


class NSETrendingOITracker:
    def __init__(self):
        self.base_page = "https://www.nseindia.com/option-chain"
        self.url_contract = "https://www.nseindia.com/api/option-chain-contract-info?symbol={symbol}"
        self.url_v3 = "https://www.nseindia.com/api/option-chain-v3?type=Indices&symbol={symbol}&expiry={expiry}"
        self.headers = {
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            "accept-language": "en,gu;q=0.9,hi;q=0.8",
            "accept-encoding": "gzip, deflate",  # no br: requests can't decompress brotli without extra lib
        }
        self.prev_signature = {}  # symbol -> signature dict
        self.prev_metrics = {}    # symbol -> {difference, chg_difference, diff_history}
        self._session: requests.Session | None = None
        self._session_refreshed_at: datetime | None = None

    def _ensure_session(self) -> requests.Session:
        now = datetime.now()
        if (
            self._session is None
            or self._session_refreshed_at is None
            or (now - self._session_refreshed_at).total_seconds() > SESSION_MAX_AGE_MIN * 60
        ):
            self._session = requests.Session()
            self._session.get(self.base_page, headers=self.headers, timeout=10)
            self._session_refreshed_at = now
        return self._session

    def _refresh_session(self) -> requests.Session:
        self._session = None
        return self._ensure_session()

    def _is_blocked(self, resp: requests.Response) -> bool:
        if resp.status_code in (401, 403):
            return True
        if not resp.content:  # empty body → treat as block, refresh session and retry
            return True
        ct = resp.headers.get("content-type", "")
        return "text/html" in ct

    def fetch_option_chain(self, symbol: str) -> tuple[dict, str]:
        """Returns (chain_data, nearest_expiry). Retries once on session block."""
        api_headers = {**self.headers, "Referer": "https://www.nseindia.com/"}

        # Step 1: get expiry dates via contract-info
        session = self._ensure_session()
        contract_resp = session.get(
            self.url_contract.format(symbol=symbol),
            headers=api_headers, timeout=10,
        )
        if self._is_blocked(contract_resp):
            session = self._refresh_session()
            contract_resp = session.get(
                self.url_contract.format(symbol=symbol),
                headers=api_headers, timeout=10,
            )
        if self._is_blocked(contract_resp):
            raise ValueError(f"NSE blocked contract-info request for {symbol} (status {contract_resp.status_code})")

        contract_data = contract_resp.json()
        expiry_dates = contract_data.get("expiryDates") or contract_data.get("records", {}).get("expiryDates", [])
        if not expiry_dates:
            raise ValueError(f"Could not get expiry dates for {symbol}")
        nearest_expiry = expiry_dates[0]

        # Step 2: fetch option chain via v3 endpoint with the selected expiry
        resp = session.get(
            self.url_v3.format(symbol=symbol, expiry=nearest_expiry),
            headers=api_headers, timeout=10,
        )
        if self._is_blocked(resp):
            session = self._refresh_session()
            resp = session.get(
                self.url_v3.format(symbol=symbol, expiry=nearest_expiry),
                headers=api_headers, timeout=10,
            )
        if self._is_blocked(resp):
            raise ValueError(f"NSE blocked option-chain request for {symbol} (status {resp.status_code})")

        resp.raise_for_status()
        data = resp.json()
        if not data:
            raise ValueError("NSE returned empty response")
        if "records" not in data:
            raise ValueError(f"Unexpected NSE response structure: {list(data.keys())} | {str(data)[:200]}")
        return data, nearest_expiry

    @staticmethod
    def infer_strike_step(strikes: list[int | float]) -> int:
        unique_sorted = sorted(set(int(s) for s in strikes))
        diffs = [
            unique_sorted[i + 1] - unique_sorted[i]
            for i in range(len(unique_sorted) - 1)
            if unique_sorted[i + 1] - unique_sorted[i] > 0
        ]
        if not diffs:
            raise ValueError("Could not infer strike step.")
        return int(median(diffs))

    @staticmethod
    def nearest_strike(spot_price: float, strike_step: int) -> int:
        return int(round(spot_price / strike_step) * strike_step)

    @staticmethod
    def build_selected_strikes(atm: int, strike_step: int, wings: int = 7) -> list[int]:
        return [atm + i * strike_step for i in range(-wings, wings + 1)]

    @staticmethod
    def classify_sentiment(total_put_chg: int, total_call_chg: int, chg_difference: int) -> str:
        # Both sides building with neither clearly dominating → indecision, wait
        if total_put_chg > 0 and total_call_chg > 0:
            stronger = max(total_put_chg, total_call_chg)
            weaker   = min(total_put_chg, total_call_chg)
            if weaker / stronger >= 0.6:
                return "Indecision (Both building — wait for dominance)"

        if chg_difference > 0:
            if total_put_chg > 0 and total_call_chg <= 0:
                return "Bullish (Put writing + Call unwinding)"
            if total_put_chg > 0 and total_call_chg > 0:
                return "Bullish Bias (Puts building faster)"
            return "Bullish Lean"
        if chg_difference < 0:
            if total_call_chg > 0 and total_put_chg <= 0:
                return "Bearish (Call writing + Put unwinding)"
            if total_call_chg > 0 and total_put_chg > 0:
                return "Bearish Bias (Calls building faster)"
            return "Bearish Lean"
        return "Neutral / No clear dominance"

    def analyze_symbol(self, symbol: str, strike_override: int | None = None, wings: int = 7) -> dict:
        chain, expiry = self.fetch_option_chain(symbol)
        records = chain["records"]

        spot_price = float(records["underlyingValue"])

        rows = records["data"]  # v3 endpoint already returns only the requested expiry
        strikes_all = [row["strikePrice"] for row in rows]
        strike_step = self.infer_strike_step(strikes_all)
        atm = strike_override if strike_override else self.nearest_strike(spot_price, strike_step)
        selected_strikes = set(self.build_selected_strikes(atm, strike_step, wings=wings))

        total_call_oi = total_put_oi = 0
        total_call_chg = total_put_chg = 0
        total_call_price_chg = total_put_price_chg = 0.0
        total_call_volume = total_put_volume = 0
        used = 0
        strikes_data: list[dict] = []

        for row in rows:
            strike = int(row["strikePrice"])
            if strike not in selected_strikes:
                continue
            ce = row.get("CE", {})
            pe = row.get("PE", {})

            call_oi = int(ce.get("openInterest", 0) or 0)
            put_oi = int(pe.get("openInterest", 0) or 0)
            call_chg_oi = int(ce.get("changeinOpenInterest", 0) or 0)
            put_chg_oi = int(pe.get("changeinOpenInterest", 0) or 0)
            call_price_chg = float(ce.get("change", 0) or 0)
            put_price_chg  = float(pe.get("change", 0) or 0)
            call_ltp       = float(ce.get("lastPrice", 0) or 0)
            put_ltp        = float(pe.get("lastPrice", 0) or 0)
            call_volume    = int(ce.get("totalTradedVolume", 0) or 0)
            put_volume     = int(pe.get("totalTradedVolume", 0) or 0)
            call_iv        = float(ce.get("impliedVolatility", 0) or 0)
            put_iv         = float(pe.get("impliedVolatility", 0) or 0)

            strikes_data.append({
                "strike":       strike,
                "ce_ltp":       round(call_ltp, 2),
                "ce_oi":        call_oi,
                "ce_chg":       call_chg_oi,
                "ce_price_chg": round(call_price_chg, 2),
                "ce_volume":    call_volume,
                "ce_iv":        round(call_iv, 2),
                "pe_oi":        put_oi,
                "pe_chg":       put_chg_oi,
                "pe_price_chg": round(put_price_chg, 2),
                "pe_volume":    put_volume,
                "pe_iv":        round(put_iv, 2),
                "pe_ltp":       round(put_ltp, 2),
            })

            total_call_oi += call_oi
            total_put_oi += put_oi
            total_call_chg += call_chg_oi
            total_put_chg += put_chg_oi
            total_call_price_chg += call_price_chg
            total_put_price_chg  += put_price_chg
            total_call_volume += call_volume
            total_put_volume  += put_volume
            used += 1

        difference = total_put_oi - total_call_oi
        chg_difference = total_put_chg - total_call_chg
        filtered_pcr = round(total_put_oi / total_call_oi, 4) if total_call_oi else None

        denom = abs(total_put_chg) + abs(total_call_chg)
        direction_change_pct = round((chg_difference / denom) * 100, 2) if denom else 0.0

        sentiment = self.classify_sentiment(total_put_chg, total_call_chg, chg_difference)

        prev = self.prev_metrics.get(symbol)
        diff_history = prev["diff_history"] if prev else deque(maxlen=6)
        difference_trend = "N/A"
        if prev:
            if difference > prev["difference"]:
                difference_trend = "Strengthening"
            elif difference < prev["difference"]:
                difference_trend = "Weakening"
            else:
                difference_trend = "Flat"
        diff_history.append(difference)
        # Detect continuously shrinking difference (≥3 consecutive drops) — reversal warning
        if len(diff_history) >= 4:
            shrink_count = 0
            hist = list(diff_history)
            for i in range(len(hist) - 1, 0, -1):
                if hist[i] < hist[i - 1]:
                    shrink_count += 1
                else:
                    break
            if shrink_count >= 3:
                difference_trend = "⚠ Continuously Weakening"
        self.prev_metrics[symbol] = {"difference": difference, "chg_difference": chg_difference, "diff_history": diff_history}

        now_time = datetime.now()
        analysis_start = now_time.replace(hour=ANALYSIS_START[0], minute=ANALYSIS_START[1], second=0, microsecond=0)
        pre_analysis = now_time < analysis_start

        # This is what we'll use to decide "market active?"
        signature = {
            "expiry": expiry,
            "atm": atm,
            "spot_price": spot_price,
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "total_call_chg": total_call_chg,
            "total_put_chg": total_put_chg,
            "chg_difference": chg_difference,
        }

        sorted_strikes = sorted(strikes_data, key=lambda x: x["strike"])
        atm_strike_data = next((s for s in sorted_strikes if s["strike"] == atm), None)
        atm_iv = {
            "ce_iv": atm_strike_data["ce_iv"] if atm_strike_data else 0,
            "pe_iv": atm_strike_data["pe_iv"] if atm_strike_data else 0,
        }

        return {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "symbol": symbol,
            "expiry": expiry,
            "spot_price": spot_price,
            "strike_step": strike_step,
            "wings": wings,
            "atm": atm,
            "rows_used": used,
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "difference": difference,
            "total_call_chg": total_call_chg,
            "total_put_chg": total_put_chg,
            "chg_difference": chg_difference,
            "filtered_pcr": filtered_pcr,
            "direction_change_pct": direction_change_pct,
            "difference_trend": difference_trend,
            "sentiment": sentiment,
            "pre_analysis": pre_analysis,
            "total_call_price_chg": round(total_call_price_chg, 2),
            "total_put_price_chg":  round(total_put_price_chg, 2),
            "total_call_volume": total_call_volume,
            "total_put_volume":  total_put_volume,
            "atm_iv": atm_iv,
            "strikes": sorted_strikes,
            "signature": signature,
        }

    def has_meaningful_change(self, symbol: str, new_sig: dict) -> bool:
        """
        Decide if market is "active" using threshold-based checks.
        Exact equality was never False in live markets — OI changes by at least
        1 contract every 5 minutes, keeping backoff permanently disabled.
        """
        old = self.prev_signature.get(symbol)
        self.prev_signature[symbol] = new_sig  # always update for next comparison
        if old is None:
            return True  # first reading

        # Expiry rollover or ATM shift → always meaningful
        if new_sig.get("expiry") != old.get("expiry") or new_sig.get("atm") != old.get("atm"):
            return True

        # Spot moved beyond symbol-specific noise floor
        threshold = SPOT_CHANGE_THRESHOLDS.get(symbol, 10.0)
        if abs(new_sig["spot_price"] - old["spot_price"]) >= threshold:
            return True

        # Total OI activity too low → market is asleep (pre-open or post-close noise)
        total_activity = abs(new_sig["total_call_chg"]) + abs(new_sig["total_put_chg"])
        if total_activity < OI_ACTIVITY_MIN:
            return False

        # ChgDiff shifted materially (15% relative change)
        old_cd = abs(old.get("chg_difference", 0))
        new_cd = abs(new_sig.get("chg_difference", 0))
        if old_cd > 0 and abs(new_cd - old_cd) / old_cd >= CHG_DIFF_CHANGE_RATIO:
            return True

        return False
