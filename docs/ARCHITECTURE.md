# Architecture Overview

## Module Map

| Module | Role |
|--------|------|
| `config.py` | Shared constants: DB_FILE, STATIC_DIR, MAX_HISTORY, IST timezone, thread executor |
| `db.py` | All SQLite operations: init, save, prune, load history into memory |
| `nse_tracker.py` | NSETrendingOITracker class — HTTP fetching from NSE, option chain parsing, session management |
| `algo.py` | Pure computation only: strike enrichment, action classification, algo feature scoring |
| `trade_setups.py` | Trade setup persistence, evaluation lifecycle, and GET /trade-setups + GET /analysis-history routes |
| `ai_analysis.py` | AI prompt construction, API calls (Anthropic/OpenAI), validation, and POST /api/analyse routes |
| `stream.py` | In-memory history dict, SSE broadcast queues, polling loop, and GET / + GET /stream + GET /api/data routes |
| `app.py` | Thin entry point: wires all routers into FastAPI app, calls init_db and prune on startup |
| `nes_oi_main.py` | CLI runner for standalone polling: pretty-print, CSV append, adaptive poll state machine |

## Import Dependency Graph (no cycles)

```
config.py
    ↑
db.py  ←─────────────────────────────────┐
    ↑                                     │
nse_tracker.py (no project imports)       │
    ↑                                     │
algo.py (no project imports)              │
    ↑                                     │
trade_setups.py ← config, db, algo        │
    ↑                                     │
ai_analysis.py ← config, algo, trade_setups, stream._history (runtime import)
    ↑                                     │
stream.py ← config, db, nse_tracker, trade_setups
    ↑
app.py ← config, db, stream, ai_analysis, trade_setups
    ↑
nes_oi_main.py ← nse_tracker
```

Key: `ai_analysis.py` imports `_history` from `stream` inside the route handler (lazy import) to avoid any potential load-order issue. `stream.py` never imports from `ai_analysis.py`, so there is no cycle.

## Data Flow: Live Tick → DB → SSE → Frontend

1. **Poll**: `stream._poll_and_broadcast()` runs every 300 seconds (5 min) in an asyncio background task per active SSE key `(sym, wings, strike)`.
2. **Fetch**: Calls `_tracker.analyze_symbol()` in a thread pool executor via `NSETrendingOITracker.fetch_option_chain()` → parses NSE JSON → returns enriched result dict.
3. **Store in memory**: `_history[sym].append(res)` — bounded deque of 200 snapshots.
4. **Persist to DB**: `save_to_db(res)` writes to `oi_snapshots` table in SQLite.
5. **Evaluate setups**: `_evaluate_pending_setups(sym)` checks LTP vs target/stop for open trade setups.
6. **Broadcast**: JSON-serialized payload pushed to all subscriber `asyncio.Queue` objects for this key.
7. **SSE delivery**: `event_gen()` generator yields `data: <json>\n\n` to each connected browser client.
8. **Frontend**: JavaScript `EventSource` receives events, updates Chart.js charts and strike table.

## API Endpoint Map

| Method | Path | Module | Handler |
|--------|------|--------|---------|
| GET | `/` | stream.py | `root()` — serves index.html |
| GET | `/api/data` | stream.py | `get_data()` — returns history list |
| GET | `/api/max-pain` | stream.py | `get_max_pain()` — max-pain strike from latest snapshot |
| GET | `/api/oi-summary` | stream.py | `get_oi_summary()` — session OI builders/unwinders (first vs latest) |
| GET | `/stream` | stream.py | `stream()` — SSE event stream |
| POST | `/api/analyse` | ai_analysis.py | `analyse()` — AI analysis |
| POST | `/api/analyse-with-history` | ai_analysis.py | `analyse_with_history()` — AI + performance context |
| POST | `/api/analyse-all` | ai_analysis.py | `analyse_all()` — AI + performance context + previous Claude outputs (enables momentum trend bonus) |
| GET | `/trade-setups` | trade_setups.py | `get_trade_setups()` — setup list with live LTP |
| GET | `/analysis-history` | trade_setups.py | `get_analysis_history()` — past AI analyses |

## Frontend

The single-page UI lives in `static/index.html`. See [docs/ui.md](ui.md) for full documentation covering layout, JS state, SSE lifecycle, all widgets (zone alert, primary trade card, OI spike bar, ATM ratio), and helper functions.
