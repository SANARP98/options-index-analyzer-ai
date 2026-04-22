from __future__ import annotations
import sqlite3, json, logging, time
from datetime import datetime, timedelta
from fastapi import APIRouter
from config import DB_FILE, IST
from db import _ensure_analysis_tables
from algo import _safe_int

router = APIRouter()

# ── In-memory caches ──────────────────────────────────────────────────────────
# Performance payload and previous outputs are computed from DB on every
# /api/analyse-with-history and /api/analyse-all call (2 DB queries + O(n²)
# aggregation). Cache them per symbol; invalidate when a new analysis is saved.
_CACHE_TTL = 300.0  # 5 minutes
_perf_cache:    dict[str, tuple[float, dict]] = {}   # symbol → (computed_at, payload)
_outputs_cache: dict[str, tuple[float, list]] = {}   # symbol → (computed_at, list)

# LTP cache shared between consecutive _evaluate_pending_setups calls.
# Rebuilt only when the latest snapshot ID changes (avoids re-parsing strikes_json every tick).
_ltp_snap_id:  dict[str, int]  = {}   # symbol → last snapshot rowid used
_ltp_cache_m:  dict[str, dict] = {}   # symbol → {(strike, inst): ltp}


def _setup_key(inst: str, tf: str) -> str:
    return f"atm_{inst.lower()}_{tf}"


def _calc_prices(ltp: float, direction: str, tgt_pct: float, stp_pct: float):
    """Compute target and stop prices from entry LTP."""
    if ltp <= 0:
        return 0.0, 0.0
    if direction == "BUY":
        return round(ltp * (1 + tgt_pct / 100), 2), round(ltp * (1 - stp_pct / 100), 2)
    return round(ltp * (1 - tgt_pct / 100), 2), round(ltp * (1 + stp_pct / 100), 2)


def _insert_setup_row(con, analysis_id: int, sym: str, now_str: str, now,
                      tf: str, dur_min: int, inst: str, ltp: float,
                      atm: int, spot, s: dict,
                      is_revision: int = 0, parent_id=None, revision_note: str = "") -> None:
    direction = s.get("direction", "BUY")
    tgt_pct   = float(s.get("target_pct", 15))
    stp_pct   = float(s.get("stop_pct", 8))
    tgt_price, stp_price = _calc_prices(ltp, direction, tgt_pct, stp_pct)
    eval_at   = (now + timedelta(minutes=dur_min)).strftime("%Y-%m-%d %H:%M:%S")
    con.execute("""
        INSERT INTO trade_setups
            (analysis_id, created_at, symbol, timeframe, instrument,
             direction, strike, entry_price, target_price, stop_price,
             target_pct, stop_pct, spot_at_entry, rationale, eval_at,
             is_revision, parent_id, revision_note)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        analysis_id, now_str, sym, tf, inst, direction, atm,
        round(ltp, 2), tgt_price, stp_price,
        tgt_pct, stp_pct, spot,
        s.get("rationale", ""), eval_at,
        is_revision, parent_id, revision_note,
    ))


def _save_analysis_and_setups(validated: dict, body: dict, enriched_strikes: list, provider: str,
                              mode: str = "standard", algo_features: dict | None = None) -> int:
    """Persist validated AI analysis and its 4 trade setups. Returns analysis_id.

    Logic:
    - No active setups for this ATM → create 4 fresh originals.
    - Active setups exist, direction/targets meaningfully changed → create revisions (is_revision=1).
    - No change → just save the analysis, skip setup creation.
    """
    now     = datetime.now(IST)
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    sym     = body.get("symbol", "").upper()
    af      = algo_features or {}

    atm     = _safe_int(body.get("atm"))
    atm_row = next((s for s in enriched_strikes if s.get("k") == atm), None)
    ce_ltp  = float(atm_row["ce_ltp"]) if atm_row and atm_row.get("ce_ltp") else 0.0
    pe_ltp  = float(atm_row["pe_ltp"]) if atm_row and atm_row.get("pe_ltp") else 0.0
    setups  = validated.get("trade_setups", {})

    # Gating fields from validated (populated by _apply_trade_gating)
    confluence_data = validated.get("confluence") or {}
    confluence_score = float(validated.get("confluence_score") or 0)
    trend_bonus      = float(confluence_data.get("trend_bonus") or 0)
    algo_confidence  = float(confluence_data.get("algo_confidence") or af.get("confidence") or 0)
    gating_note      = validated.get("gating_note") or ""

    with sqlite3.connect(DB_FILE) as con:
        _ensure_analysis_tables(con)

        # Save analysis record (includes new algo + gating columns)
        cur = con.execute("""
            INSERT INTO ai_analyses
                (created_at, symbol, provider, spot, atm, bias, bias_strength,
                 bull_score, bear_score, range_score, confidence,
                 support_zones, resistance_zones, atm_classification,
                 fresh_money_zone, writer_buyer_summary, key_risk,
                 short_term_signal, scenarios_json, raw_json, mode,
                 flow_bias, structural_bias, pin_score,
                 algo_confidence, confluence_score, trend_bonus, gating_note)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            now_str, sym, provider,
            body.get("spot_price"), atm,
            validated.get("bias"), validated.get("bias_strength"),
            validated.get("bull_score"), validated.get("bear_score"),
            validated.get("range_score"), validated.get("confidence"),
            json.dumps(validated.get("support_zones", [])),
            json.dumps(validated.get("resistance_zones", [])),
            validated.get("atm_classification", ""),
            validated.get("fresh_money_zone", ""),
            validated.get("writer_buyer_summary", ""),
            validated.get("key_risk", ""),
            validated.get("short_term_signal", ""),
            json.dumps(validated.get("scenarios", {})),
            json.dumps(validated, default=str),
            mode,
            af.get("flow_bias", ""),
            af.get("structural_bias", ""),
            float(af.get("pin_score") or 0),
            algo_confidence,
            confluence_score,
            trend_bonus,
            gating_note,
        ))
        analysis_id = cur.lastrowid

        # Fetch all active (unevaluated) setups for this ATM, newest first
        active = con.execute("""
            SELECT id, instrument, timeframe, direction, target_pct, stop_pct, is_revision, entry_price
            FROM trade_setups
            WHERE symbol = ? AND evaluated = 0 AND strike = ?
            ORDER BY created_at ASC
        """, (sym, atm)).fetchall()

        if not active:
            # No active setups — fresh originals
            spot = body.get("spot_price")
            for tf, dur_min in [("15min", 15), ("1hr", 60)]:
                for inst, ltp in [("CE", ce_ltp), ("PE", pe_ltp)]:
                    s = setups.get(_setup_key(inst, tf), {})
                    if s:
                        _insert_setup_row(con, analysis_id, sym, now_str, now,
                                          tf, dur_min, inst, ltp, atm, spot, s)
            # Invalidate caches — new analysis saved
            _perf_cache.pop(sym, None)
            _outputs_cache.pop(sym, None)
            return analysis_id

        # Build: most recent state + original id per (inst, tf)
        latest: dict = {}   # (inst, tf) → (direction, tgt_pct, stp_pct)
        orig_ids: dict = {} # (inst, tf) → original setup id
        active_rows_by_key: dict = {}  # (inst, tf) -> list[(setup_id, direction, entry)]
        for row in active:
            sid, inst, tf, direction, tgt, stp, is_rev, entry = row
            key = (inst, tf)
            latest[key] = (direction, float(tgt or 15), float(stp or 8))
            active_rows_by_key.setdefault(key, []).append((sid, direction, float(entry or 0)))
            if not is_rev:
                orig_ids[key] = sid

        # Detect changes (direction flip or >3% delta in target/stop)
        changes: dict = {}  # (inst, tf) → note string
        for tf in ("15min", "1hr"):
            for inst in ("CE", "PE"):
                key  = (inst, tf)
                s    = setups.get(_setup_key(inst, tf), {})
                prev = latest.get(key)
                if not s or not prev:
                    continue
                old_dir, old_tgt, old_stp = prev
                new_dir = s.get("direction", "BUY")
                new_tgt = float(s.get("target_pct", 15))
                new_stp = float(s.get("stop_pct", 8))
                notes = []
                if old_dir != new_dir:
                    notes.append(f"Direction {old_dir}→{new_dir}")
                if abs(new_tgt - old_tgt) > 3:
                    notes.append(f"Target {old_tgt:.0f}→{new_tgt:.0f}%")
                if abs(new_stp - old_stp) > 3:
                    notes.append(f"Stop {old_stp:.0f}→{new_stp:.0f}%")
                if notes:
                    changes[key] = ", ".join(notes)

        if not changes:
            # Invalidate caches — new analysis record saved even without new setups
            _perf_cache.pop(sym, None)
            _outputs_cache.pop(sym, None)
            return analysis_id

        # Create revision rows only for changed setups
        spot = body.get("spot_price")
        dur_map = {"15min": 15, "1hr": 60}
        for (inst, tf), note in changes.items():
            ltp       = ce_ltp if inst == "CE" else pe_ltp
            dur_min   = dur_map[tf]
            s         = setups.get(_setup_key(inst, tf), {})
            parent_id = orig_ids.get((inst, tf))
            if s:
                # Supersede previous active setup(s) for this key so only one stays live.
                for setup_id, old_dir, old_entry in active_rows_by_key.get((inst, tf), []):
                    pnl_pct = None
                    if old_entry > 0 and ltp > 0:
                        raw_pnl = (ltp - old_entry) / old_entry * 100
                        pnl_pct = round(raw_pnl if old_dir == "BUY" else -raw_pnl, 2)
                    con.execute("""
                        UPDATE trade_setups
                        SET evaluated=1, price_at_eval=?, spot_at_eval=?,
                            hit_target=0, hit_stop=0, pnl_pct=?,
                            outcome_note='SUPERSEDED'
                        WHERE id=?
                    """, (round(ltp, 2), spot, pnl_pct, setup_id))
                _insert_setup_row(con, analysis_id, sym, now_str, now,
                                  tf, dur_min, inst, ltp, atm, spot, s,
                                  is_revision=1, parent_id=parent_id, revision_note=note)

    # Invalidate caches — revision setups saved
    _perf_cache.pop(sym, None)
    _outputs_cache.pop(sym, None)
    return analysis_id


def _evaluate_pending_setups(symbol: str) -> None:
    """Check all active setups on every tick.

    A setup is closed ONLY when:
      - Target price is hit  → HIT TARGET
      - Stop price is hit    → HIT STOP
      - eval_at is reached   → TIME EXIT
      - Market closes 15:30  → MARKET CLOSE
    """
    now_ist       = datetime.now(IST)
    market_closed = now_ist.hour > 15 or (now_ist.hour == 15 and now_ist.minute >= 30)

    with sqlite3.connect(DB_FILE) as con:
        _ensure_analysis_tables(con)

        pending = con.execute("""
            SELECT id, instrument, direction, entry_price, target_price, stop_price, strike, eval_at
            FROM trade_setups WHERE symbol = ? AND evaluated = 0
        """, (symbol,)).fetchall()

        # Build LTP cache from latest snapshot — reuse module-level cache if snapshot unchanged.
        # Avoids re-parsing the full strikes_json blob on every 5-min evaluation tick.
        spot_now = 0.0
        snap = con.execute("""
            SELECT rowid, strikes_json, spot_price FROM oi_snapshots
            WHERE symbol = ? ORDER BY timestamp DESC LIMIT 1
        """, (symbol,)).fetchone()
        if snap:
            snap_rowid, strikes_raw, snap_spot = snap
            spot_now = float(snap_spot or 0)
            if _ltp_snap_id.get(symbol) != snap_rowid:
                # New snapshot — rebuild and cache
                new_cache: dict = {}
                try:
                    for s in json.loads(strikes_raw or "[]"):
                        k = s.get("strike")
                        if k:
                            new_cache[(k, "CE")] = float(s.get("ce_ltp") or 0)
                            new_cache[(k, "PE")] = float(s.get("pe_ltp") or 0)
                except Exception:
                    pass
                _ltp_snap_id[symbol] = snap_rowid
                _ltp_cache_m[symbol] = new_cache
        ltp_cache = _ltp_cache_m.get(symbol, {})

        for row in pending:
            setup_id, inst, direction, entry, target, stop, strike, eval_at = row
            try:
                price = ltp_cache.get((strike, inst), 0)
                eval_reached = False
                if eval_at:
                    try:
                        eval_reached = now_ist >= IST.localize(datetime.strptime(eval_at, "%Y-%m-%d %H:%M:%S"))
                    except Exception:
                        eval_reached = False

                if price <= 0 or entry <= 0:
                    # No live price — only close on market close.
                    if market_closed:
                        con.execute("""
                            UPDATE trade_setups SET evaluated=1, outcome_note='MARKET CLOSE' WHERE id=?
                        """, (setup_id,))
                    continue

                pnl_pct    = round((price - entry) / entry * 100, 2)
                if direction == "SELL":
                    pnl_pct = -pnl_pct

                hit_target = 1 if (direction == "BUY" and price >= target) or \
                                  (direction == "SELL" and price <= target) else 0
                hit_stop   = 1 if (direction == "BUY" and price <= stop) or \
                                  (direction == "SELL" and price >= stop) else 0

                if hit_target or hit_stop:
                    outcome = "HIT TARGET" if hit_target else "HIT STOP"
                    con.execute("""
                        UPDATE trade_setups
                        SET evaluated=1, price_at_eval=?, spot_at_eval=?,
                            hit_target=?, hit_stop=?, pnl_pct=?, outcome_note=?
                        WHERE id=?
                    """, (price, spot_now, hit_target, hit_stop, pnl_pct, outcome, setup_id))
                elif market_closed:
                    con.execute("""
                        UPDATE trade_setups
                        SET evaluated=1, price_at_eval=?, spot_at_eval=?,
                            hit_target=0, hit_stop=0, pnl_pct=?, outcome_note='MARKET CLOSE'
                        WHERE id=?
                    """, (price, spot_now, pnl_pct, setup_id))
                elif eval_reached:
                    con.execute("""
                        UPDATE trade_setups
                        SET evaluated=1, price_at_eval=?, spot_at_eval=?,
                            hit_target=0, hit_stop=0, pnl_pct=?, outcome_note='TIME EXIT'
                        WHERE id=?
                    """, (price, spot_now, pnl_pct, setup_id))
                # else: still running, market open, no hit → leave as RUNNING

            except Exception as e:
                logging.warning("Setup eval error for id=%s: %s", setup_id, e)

        # Late-hit tracking: check TIME EXIT setups from today that haven't yet hit target/stop
        if not market_closed:
            today_str = now_ist.strftime("%Y-%m-%d")
            post_exit = con.execute("""
                SELECT id, instrument, direction, entry_price, target_price, stop_price, strike
                FROM trade_setups
                WHERE symbol = ? AND evaluated = 1 AND outcome_note = 'TIME EXIT'
                  AND late_hit_target = 0 AND late_hit_stop = 0
                  AND DATE(created_at) = ?
            """, (symbol, today_str)).fetchall()

            now_str = now_ist.strftime("%Y-%m-%d %H:%M:%S")
            for row in post_exit:
                setup_id, inst, direction, entry, target, stop, strike = row
                try:
                    price = ltp_cache.get((strike, inst), 0)
                    if price <= 0:
                        continue
                    late_hit_target = 1 if (direction == "BUY" and price >= target) or \
                                          (direction == "SELL" and price <= target) else 0
                    late_hit_stop   = 1 if (direction == "BUY" and price <= stop) or \
                                          (direction == "SELL" and price >= stop) else 0
                    if late_hit_target or late_hit_stop:
                        con.execute("""
                            UPDATE trade_setups
                            SET late_hit_target=?, late_hit_stop=?, late_price=?, late_hit_at=?
                            WHERE id=?
                        """, (late_hit_target, late_hit_stop, round(price, 2), now_str, setup_id))
                except Exception as e:
                    logging.warning("Late-hit eval error for id=%s: %s", setup_id, e)


def _build_performance_payload(symbol: str, n_analyses: int = 30) -> dict:
    """Build structured performance payload for second-loop prompt context.

    Result is cached per symbol for _CACHE_TTL seconds. Cache is invalidated
    immediately whenever _save_analysis_and_setups writes new data for the symbol.
    """
    cached = _perf_cache.get(symbol)
    if cached and (time.monotonic() - cached[0]) < _CACHE_TTL:
        return cached[1]

    try:
        with sqlite3.connect(DB_FILE) as con:
            _ensure_analysis_tables(con)
            analyses = con.execute(
                """
                SELECT id, created_at, bias, confidence, bull_score, bear_score, range_score
                FROM ai_analyses
                WHERE symbol = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (symbol, n_analyses),
            ).fetchall()
            if not analyses:
                return {
                    "symbol": symbol,
                    "sample_size_analyses": 0,
                    "sample_size_setups": 0,
                    "overall": {},
                    "by_setup": {},
                    "confidence_buckets": {},
                    "recent_analyses": [],
                }

            aid_list = [str(int(a[0])) for a in analyses]
            rows = con.execute(
                f"""
                SELECT t.analysis_id, t.instrument, t.timeframe, t.direction,
                       t.pnl_pct, t.hit_target, t.hit_stop, t.evaluated, t.outcome_note
                FROM trade_setups t
                WHERE t.analysis_id IN ({",".join("?" * len(aid_list))})
                """,
                aid_list,
            ).fetchall()

            meta_by_id = {
                int(aid): {
                    "created_at": created_at,
                    "bias": bias or "Neutral",
                    "confidence": float(confidence or 0),
                    "bull_score": float(bull or 0),
                    "bear_score": float(bear or 0),
                    "range_score": float(rng or 0),
                }
                for aid, created_at, bias, confidence, bull, bear, rng in analyses
            }
    except Exception:
        return {
            "symbol": symbol,
            "sample_size_analyses": 0,
            "sample_size_setups": 0,
            "overall": {},
            "by_setup": {},
            "confidence_buckets": {},
            "recent_analyses": [],
        }

    def _empty_stats() -> dict:
        return {
            "total": 0,
            "evaluated": 0,
            "hit_target": 0,
            "hit_stop": 0,
            "time_exit": 0,
            "market_close": 0,
            "superseded": 0,
            "running": 0,
            "sum_pnl": 0.0,
        }

    def _observe(stats: dict, evaluated: int, hit_t: int, hit_s: int, pnl: float | None, note: str) -> None:
        stats["total"] += 1
        if not evaluated:
            stats["running"] += 1
            return
        stats["evaluated"] += 1
        if hit_t:
            stats["hit_target"] += 1
        elif hit_s:
            stats["hit_stop"] += 1
        else:
            if note == "TIME EXIT":
                stats["time_exit"] += 1
            elif note == "SUPERSEDED":
                stats["superseded"] += 1
            else:
                stats["market_close"] += 1
        if pnl is not None:
            stats["sum_pnl"] += float(pnl)

    overall = _empty_stats()
    by_setup: dict[str, dict] = {}
    conf_bins = {"lt_40": _empty_stats(), "40_70": _empty_stats(), "gt_70": _empty_stats()}
    recent_by_analysis: dict[int, dict] = {}

    for analysis_id, inst, tf, direction, pnl, hit_t, hit_s, evaluated, note in rows:
        key = f"{inst}_{tf}_{direction}"
        by_setup.setdefault(key, _empty_stats())
        _observe(overall, int(evaluated or 0), int(hit_t or 0), int(hit_s or 0), pnl, str(note or ""))
        _observe(by_setup[key], int(evaluated or 0), int(hit_t or 0), int(hit_s or 0), pnl, str(note or ""))

        conf = meta_by_id.get(int(analysis_id), {}).get("confidence", 0.0)
        bucket = "lt_40" if conf < 40 else "40_70" if conf <= 70 else "gt_70"
        _observe(conf_bins[bucket], int(evaluated or 0), int(hit_t or 0), int(hit_s or 0), pnl, str(note or ""))

        item = recent_by_analysis.setdefault(
            int(analysis_id),
            {
                "analysis_id": int(analysis_id),
                **meta_by_id.get(int(analysis_id), {}),
                "setups": [],
            },
        )
        status = "RUNNING"
        if evaluated:
            if hit_t:
                status = "HIT TARGET"
            elif hit_s:
                status = "HIT STOP"
            else:
                status = str(note or "MARKET CLOSE")
        item["setups"].append(
            {
                "key": f"{inst}_{tf}",
                "direction": direction,
                "status": status,
                "pnl_pct": round(float(pnl), 2) if pnl is not None else None,
            }
        )

    def _finalize(stats: dict) -> dict:
        evaluated = int(stats["evaluated"])
        return {
            "total": int(stats["total"]),
            "evaluated": evaluated,
            "running": int(stats["running"]),
            "hit_target": int(stats["hit_target"]),
            "hit_stop": int(stats["hit_stop"]),
            "time_exit": int(stats["time_exit"]),
            "market_close": int(stats["market_close"]),
            "superseded": int(stats["superseded"]),
            "target_hit_rate_pct": round((stats["hit_target"] / evaluated) * 100, 1) if evaluated else None,
            "stop_hit_rate_pct": round((stats["hit_stop"] / evaluated) * 100, 1) if evaluated else None,
            "avg_realized_pnl_pct": round(stats["sum_pnl"] / evaluated, 2) if evaluated else None,
        }

    payload = {
        "symbol": symbol,
        "sample_size_analyses": len(meta_by_id),
        "sample_size_setups": int(overall["total"]),
        "overall": _finalize(overall),
        "by_setup": {k: _finalize(v) for k, v in sorted(by_setup.items())},
        "confidence_buckets": {k: _finalize(v) for k, v in conf_bins.items()},
        "recent_analyses": sorted(
            recent_by_analysis.values(),
            key=lambda x: x.get("created_at") or "",
            reverse=True,
        )[:8],
    }
    _perf_cache[symbol] = (time.monotonic(), payload)
    return payload


def _build_previous_outputs(symbol: str, n: int = 10) -> list[dict]:
    """Fetch last N Claude analysis narrative outputs with timestamps.

    Result is cached per symbol for _CACHE_TTL seconds. Cache is invalidated
    immediately whenever _save_analysis_and_setups writes new data for the symbol.
    """
    cached = _outputs_cache.get(symbol)
    if cached and (time.monotonic() - cached[0]) < _CACHE_TTL:
        return cached[1]

    try:
        with sqlite3.connect(DB_FILE) as con:
            _ensure_analysis_tables(con)
            rows = con.execute(
                """
                SELECT created_at, bias, bias_strength, confidence,
                       bull_score, bear_score, range_score,
                       atm_classification, fresh_money_zone,
                       writer_buyer_summary, key_risk, short_term_signal,
                       scenarios_json, support_zones, resistance_zones
                FROM ai_analyses
                WHERE symbol = ? AND provider = 'anthropic'
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (symbol, n),
            ).fetchall()
            result = []
            for row in rows:
                (created_at, bias, bias_strength, conf, bull, bear, rng,
                 atm_cls, fresh_zone, writer_summary, key_risk, signal,
                 scenarios_json, support_json, resistance_json) = row
                entry = {
                    "timestamp": created_at,
                    "bias": bias or "Neutral",
                    "bias_strength": bias_strength or "",
                    "confidence": round(float(conf or 0), 1),
                    "bull_score": round(float(bull or 0), 1),
                    "bear_score": round(float(bear or 0), 1),
                    "range_score": round(float(rng or 0), 1),
                    "atm_classification": atm_cls or "",
                    "fresh_money_zone": fresh_zone or "",
                    "writer_buyer_summary": writer_summary or "",
                    "key_risk": key_risk or "",
                    "short_term_signal": signal or "",
                    "support_zones": json.loads(support_json or "[]"),
                    "resistance_zones": json.loads(resistance_json or "[]"),
                }
                try:
                    entry["scenarios"] = json.loads(scenarios_json or "{}")
                except Exception:
                    entry["scenarios"] = {}
                result.append(entry)
            _outputs_cache[symbol] = (time.monotonic(), result)
            return result
    except Exception:
        return []


def _build_performance_context(symbol: str, n: int = 5) -> str:
    """Backward-compatible compact summary string for legacy prompt usage."""
    payload = _build_performance_payload(symbol, n_analyses=max(8, n))
    overall = payload.get("overall") or {}
    if not overall:
        return ""
    return (
        f"{symbol}: setups={overall.get('total', 0)}, "
        f"evaluated={overall.get('evaluated', 0)}, "
        f"target_hit_rate={overall.get('target_hit_rate_pct')}, "
        f"avg_pnl={overall.get('avg_realized_pnl_pct')}"
    )


@router.get("/trade-setups")
async def get_trade_setups(symbol: str = "NIFTY", limit: int = 40):
    """Return recent trade setups with outcomes + live LTP for the given symbol."""
    try:
        with sqlite3.connect(DB_FILE) as con:
            con.row_factory = sqlite3.Row
            _ensure_analysis_tables(con)
            rows = con.execute("""
                SELECT t.*, a.bias, a.bull_score, a.bear_score, a.confidence
                FROM trade_setups t
                LEFT JOIN ai_analyses a ON a.id = t.analysis_id
                WHERE t.symbol = ?
                ORDER BY t.created_at DESC
                LIMIT ?
            """, (symbol.upper(), limit)).fetchall()

            # Build live LTP map from latest OI snapshot
            ltp_map: dict = {}
            snap = con.execute("""
                SELECT strikes_json FROM oi_snapshots
                WHERE symbol = ? ORDER BY timestamp DESC LIMIT 1
            """, (symbol.upper(),)).fetchone()
            if snap:
                try:
                    for s in json.loads(snap[0] or "[]"):
                        k = s.get("strike")
                        if k:
                            ltp_map[(k, "CE")] = float(s.get("ce_ltp") or 0)
                            ltp_map[(k, "PE")] = float(s.get("pe_ltp") or 0)
                except Exception:
                    pass

        result = []
        for row in rows:
            d = dict(row)
            strike = d.get("strike")
            inst   = d.get("instrument")
            entry  = d.get("entry_price") or 0
            target = d.get("target_price") or 0
            stop   = d.get("stop_price") or 0
            direction = d.get("direction", "BUY")

            curr = ltp_map.get((strike, inst), 0) if strike and inst else 0
            d["current_price"] = round(curr, 2) if curr else None

            if curr > 0 and entry > 0 and not d.get("evaluated"):
                raw_pnl = (curr - entry) / entry * 100
                d["current_pnl_pct"] = round(raw_pnl if direction == "BUY" else -raw_pnl, 1)
                # Distance remaining to target (positive = still has room to go)
                if target > 0:
                    if direction == "BUY":
                        d["pct_to_target"] = round((target - curr) / curr * 100, 1)
                    else:
                        d["pct_to_target"] = round((curr - target) / curr * 100, 1)
                else:
                    d["pct_to_target"] = None
            else:
                d["current_pnl_pct"] = None
                d["pct_to_target"] = None

            result.append(d)
        return result
    except Exception as e:
        return {"error": str(e)}


@router.get("/analysis-history")
async def get_analysis_history(symbol: str = "NIFTY", limit: int = 20):
    """Return recent AI analyses for the given symbol."""
    try:
        with sqlite3.connect(DB_FILE) as con:
            con.row_factory = sqlite3.Row
            _ensure_analysis_tables(con)
            rows = con.execute("""
                SELECT id, created_at, provider, spot, atm, bias, bias_strength,
                       bull_score, bear_score, range_score, confidence,
                       support_zones, resistance_zones, atm_classification,
                       short_term_signal, scenarios_json
                FROM ai_analyses
                WHERE symbol = ?
                ORDER BY created_at DESC
                LIMIT ?
            """, (symbol.upper(), limit)).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        return {"error": str(e)}
