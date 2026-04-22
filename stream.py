from __future__ import annotations
import asyncio, json, logging
from collections import deque
from datetime import datetime
from typing import Optional
import pytz
from fastapi import APIRouter
from fastapi.responses import HTMLResponse, StreamingResponse
from config import STATIC_DIR, MAX_HISTORY, _executor, IST
from db import save_to_db, _load_today_history
from nse_tracker import NSETrendingOITracker
from trade_setups import _evaluate_pending_setups

_history: dict = {}
_tracker = NSETrendingOITracker()
_sse_queues: dict = {}

_history["NIFTY"]     = deque(maxlen=MAX_HISTORY)
_history["BANKNIFTY"] = deque(maxlen=MAX_HISTORY)
_load_today_history(_history)

router = APIRouter()


async def _poll_and_broadcast(sym: str, wings: int, strike: Optional[int]) -> None:
    """Background task: polls tracker every 5 min, pushes result to all subscriber queues.
    Exits automatically when the last subscriber disconnects."""
    from datetime import time as dtime
    key = (sym, wings, strike)
    loop = asyncio.get_event_loop()

    while _sse_queues.get(key):
        now_ist = datetime.now(pytz.timezone("Asia/Kolkata"))
        now_time = now_ist.time()

        if dtime(9, 15) <= now_time <= dtime(15, 30):
            # Market open — fetch, store, evaluate, broadcast
            try:
                res = await loop.run_in_executor(
                    _executor,
                    lambda: _tracker.analyze_symbol(sym, strike_override=strike, wings=wings),
                )
                _history[sym].append(res)
                save_to_db(res)
                loop.run_in_executor(_executor, lambda: _evaluate_pending_setups(sym))
                payload = json.dumps(res)
            except Exception as e:
                payload = json.dumps({"error": str(e)})

            for q in list(_sse_queues.get(key, [])):
                await q.put(payload)
            await asyncio.sleep(300)

        elif now_time > dtime(15, 30):
            # Market has closed for the day — finalise open setups, notify clients, stop task
            await loop.run_in_executor(_executor, lambda: _evaluate_pending_setups(sym))
            payload = json.dumps({"market_closed": True, "time": now_ist.strftime("%H:%M IST")})
            for q in list(_sse_queues.get(key, [])):
                await q.put(payload)
            break  # Task exits; client closes EventSource and reconnects at 9:15 AM

        else:
            # Pre-market (before 9:15) — notify clients, stop task; client reconnects at open
            payload = json.dumps({"market_closed": True, "time": now_ist.strftime("%H:%M IST")})
            for q in list(_sse_queues.get(key, [])):
                await q.put(payload)
            break  # Task exits; client will auto-reconnect at 9:15 IST


@router.get("/", response_class=HTMLResponse)
async def root():
    html = (STATIC_DIR / "index.html").read_text()
    return HTMLResponse(html)


@router.get("/api/data")
async def get_data(symbol: str = "NIFTY"):
    return list(_history.get(symbol.upper(), []))


@router.get("/api/max-pain")
async def get_max_pain(symbol: str = "NIFTY"):
    """Return the max-pain strike for the current session snapshot."""
    snaps = list(_history.get(symbol.upper(), []))
    if not snaps:
        return {"error": "No data"}
    latest = snaps[-1]
    strikes = latest.get("strikes", [])
    if not strikes:
        return {"error": "No strikes"}

    strike_prices = [s["strike"] for s in strikes]
    # For each candidate closing price, sum writer losses across all strikes
    min_pain = None
    max_pain_strike = None
    for candidate in strike_prices:
        pain = 0
        for s in strikes:
            sp = s["strike"]
            # Call writers lose when candidate > strike
            pain += max(0, candidate - sp) * (s.get("ce_oi") or 0)
            # Put writers lose when candidate < strike
            pain += max(0, sp - candidate) * (s.get("pe_oi") or 0)
        if min_pain is None or pain < min_pain:
            min_pain = pain
            max_pain_strike = candidate

    return {
        "symbol": symbol.upper(),
        "max_pain": max_pain_strike,
        "spot": latest.get("spot_price"),
        "atm": latest.get("atm"),
        "timestamp": latest.get("timestamp"),
    }


@router.get("/api/oi-summary")
async def get_oi_summary(symbol: str = "NIFTY"):
    """Compare first vs latest snapshot of the session: top builders and unwinders."""
    snaps = list(_history.get(symbol.upper(), []))
    if len(snaps) < 2:
        return {"error": "Not enough data — need at least 2 snapshots"}

    first  = snaps[0]
    latest = snaps[-1]

    first_idx  = {s["strike"]: s for s in (first.get("strikes")  or [])}
    latest_idx = {s["strike"]: s for s in (latest.get("strikes") or [])}

    ce_changes, pe_changes = [], []
    for sp, cur in latest_idx.items():
        prev = first_idx.get(sp)
        if not prev:
            continue
        ce_delta = (cur.get("ce_oi") or 0) - (prev.get("ce_oi") or 0)
        pe_delta = (cur.get("pe_oi") or 0) - (prev.get("pe_oi") or 0)
        ce_changes.append({"strike": sp, "delta": ce_delta, "current_oi": cur.get("ce_oi"), "ltp": cur.get("ce_ltp")})
        pe_changes.append({"strike": sp, "delta": pe_delta, "current_oi": cur.get("pe_oi"), "ltp": cur.get("pe_ltp")})

    ce_changes.sort(key=lambda x: x["delta"], reverse=True)
    pe_changes.sort(key=lambda x: x["delta"], reverse=True)

    return {
        "symbol": symbol.upper(),
        "from_ts": first.get("timestamp"),
        "to_ts":   latest.get("timestamp"),
        "snapshots_compared": len(snaps),
        "ce_builders":  ce_changes[:5],
        "pe_builders":  pe_changes[:5],
        "ce_unwinders": ce_changes[-5:][::-1],
        "pe_unwinders": pe_changes[-5:][::-1],
    }


@router.get("/stream")
async def stream(
    symbol: str = "NIFTY",
    strike: Optional[int] = None,
    wings: int = 7,
):
    sym = symbol.upper()
    key = (sym, wings, strike)

    # Register this client's queue
    q: asyncio.Queue = asyncio.Queue()
    if key not in _sse_queues:
        _sse_queues[key] = []
    _sse_queues[key].append(q)

    # Start shared background poll task if this is the first subscriber for this key
    if len(_sse_queues[key]) == 1:
        asyncio.create_task(_poll_and_broadcast(sym, wings, strike))

    async def event_gen():
        try:
            # Replay full day history so charts show the whole session on connect
            existing = list(_history.get(sym, []))
            for rec in existing:
                yield f"data: {json.dumps(rec, default=str)}\n\n"

            while True:
                payload = await q.get()
                yield f"data: {payload}\n\n"
        finally:
            # Deregister queue on client disconnect
            queues = _sse_queues.get(key, [])
            if q in queues:
                queues.remove(q)
            if not queues:
                _sse_queues.pop(key, None)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
