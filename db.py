from __future__ import annotations
import sqlite3, json, logging
from collections import deque
from datetime import datetime, timedelta, date
from config import DB_FILE, MAX_HISTORY, IST

_DB_COLUMNS = [
    "timestamp", "symbol", "expiry", "spot_price",
    "strike_step", "wings", "atm", "rows_used",
    "total_put_oi", "total_call_oi", "difference",
    "total_put_chg", "total_call_chg", "chg_difference",
    "filtered_pcr", "direction_change_pct", "difference_trend", "sentiment",
    "total_put_price_chg", "total_call_price_chg", "pre_analysis",
    "total_call_volume", "total_put_volume", "atm_ce_iv", "atm_pe_iv",
    "strikes_json",
]

# New columns added after initial schema — applied via ALTER TABLE if upgrading
_NEW_COLUMNS: list[tuple[str, str]] = [
    ("strike_step",        "INTEGER"),
    ("wings",              "INTEGER"),
    ("rows_used",          "INTEGER"),
    ("total_call_volume",  "INTEGER"),
    ("total_put_volume",   "INTEGER"),
    ("atm_ce_iv",          "REAL"),
    ("atm_pe_iv",          "REAL"),
    ("strikes_json",       "TEXT"),
]


def init_db() -> None:
    with sqlite3.connect(DB_FILE) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS oi_snapshots (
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
                pre_analysis         INTEGER
            )
        """)
        # Migrate existing DB files that predate the new columns
        for col, typedef in _NEW_COLUMNS:
            try:
                con.execute(f"ALTER TABLE oi_snapshots ADD COLUMN {col} {typedef}")
            except sqlite3.OperationalError:
                pass  # column already exists

        # WAL mode: allows concurrent reads while writing
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")

        # Indexes for fast timestamp/symbol queries
        con.execute("CREATE INDEX IF NOT EXISTS idx_oi_symbol_ts ON oi_snapshots(symbol, timestamp)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_oi_ts ON oi_snapshots(timestamp)")

        # AI analyses + trade setups tracking
        con.execute("""
            CREATE TABLE IF NOT EXISTS ai_analyses (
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
                raw_json             TEXT,
                mode                 TEXT DEFAULT 'standard',
                flow_bias            TEXT,
                structural_bias      TEXT,
                pin_score            REAL,
                algo_confidence      REAL,
                confluence_score     REAL,
                trend_bonus          REAL,
                gating_note          TEXT
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_ai_sym ON ai_analyses(symbol, created_at)")

        con.execute("""
            CREATE TABLE IF NOT EXISTS trade_setups (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                analysis_id     INTEGER,
                created_at      TEXT,
                symbol          TEXT,
                timeframe       TEXT,
                instrument      TEXT,
                direction       TEXT,
                strike          INTEGER,
                entry_price     REAL,
                target_price    REAL,
                stop_price      REAL,
                target_pct      REAL,
                stop_pct        REAL,
                spot_at_entry   REAL,
                rationale       TEXT,
                eval_at         TEXT,
                evaluated       INTEGER DEFAULT 0,
                price_at_eval   REAL,
                spot_at_eval    REAL,
                hit_target      INTEGER,
                hit_stop        INTEGER,
                pnl_pct         REAL,
                outcome_note    TEXT,
                is_revision     INTEGER DEFAULT 0,
                parent_id       INTEGER,
                revision_note   TEXT,
                late_hit_target INTEGER DEFAULT 0,
                late_hit_stop   INTEGER DEFAULT 0,
                late_price      REAL,
                late_hit_at     TEXT
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_setup_eval ON trade_setups(evaluated, eval_at)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_setup_sym ON trade_setups(symbol, created_at)")


def save_to_db(res: dict) -> None:
    atm_iv = res.get("atm_iv", {})
    flat = {
        **res,
        "atm_ce_iv": atm_iv.get("ce_iv", 0),
        "atm_pe_iv": atm_iv.get("pe_iv", 0),
        "strikes_json": json.dumps(res.get("strikes", []), separators=(",", ":")),
    }
    values = [
        int(bool(flat.get(c))) if c == "pre_analysis" else flat.get(c)
        for c in _DB_COLUMNS
    ]
    placeholders = ", ".join("?" * len(_DB_COLUMNS))
    cols = ", ".join(_DB_COLUMNS)
    with sqlite3.connect(DB_FILE) as con:
        con.execute(f"INSERT INTO oi_snapshots ({cols}) VALUES ({placeholders})", values)


def _prune_old_data(days: int = 60) -> None:
    """Delete snapshots older than `days` days and VACUUM to reclaim disk space."""
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    with sqlite3.connect(DB_FILE) as con:
        deleted = con.execute(
            "DELETE FROM oi_snapshots WHERE timestamp < ?", (cutoff,)
        ).rowcount
        if deleted:
            con.execute("VACUUM")
    if deleted:
        logging.info("Pruned %d old OI snapshots (older than %s)", deleted, cutoff)


def _ensure_analysis_tables(con) -> None:
    """Idempotent table creation for ai_analyses and trade_setups."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS ai_analyses (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, symbol TEXT,
            provider TEXT, spot REAL, atm INTEGER, bias TEXT, bias_strength TEXT,
            bull_score REAL, bear_score REAL, range_score REAL, confidence REAL,
            support_zones TEXT, resistance_zones TEXT, atm_classification TEXT,
            fresh_money_zone TEXT, writer_buyer_summary TEXT, key_risk TEXT,
            short_term_signal TEXT, scenarios_json TEXT, raw_json TEXT,
            mode TEXT DEFAULT 'standard',
            flow_bias TEXT, structural_bias TEXT, pin_score REAL,
            algo_confidence REAL, confluence_score REAL, trend_bonus REAL,
            gating_note TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS trade_setups (
            id INTEGER PRIMARY KEY AUTOINCREMENT, analysis_id INTEGER,
            created_at TEXT, symbol TEXT, timeframe TEXT, instrument TEXT,
            direction TEXT, strike INTEGER, entry_price REAL, target_price REAL,
            stop_price REAL, target_pct REAL, stop_pct REAL, spot_at_entry REAL,
            rationale TEXT, eval_at TEXT, evaluated INTEGER DEFAULT 0,
            price_at_eval REAL, spot_at_eval REAL, hit_target INTEGER,
            hit_stop INTEGER, pnl_pct REAL, outcome_note TEXT,
            is_revision INTEGER DEFAULT 0, parent_id INTEGER, revision_note TEXT,
            late_hit_target INTEGER DEFAULT 0, late_hit_stop INTEGER DEFAULT 0,
            late_price REAL, late_hit_at TEXT
        )
    """)
    # Migration: add new columns to existing DBs
    for _col_sql in [
        "ALTER TABLE trade_setups ADD COLUMN is_revision INTEGER DEFAULT 0",
        "ALTER TABLE trade_setups ADD COLUMN parent_id INTEGER",
        "ALTER TABLE trade_setups ADD COLUMN revision_note TEXT",
        "ALTER TABLE ai_analyses ADD COLUMN mode TEXT DEFAULT 'standard'",
        "ALTER TABLE trade_setups ADD COLUMN late_hit_target INTEGER DEFAULT 0",
        "ALTER TABLE trade_setups ADD COLUMN late_hit_stop INTEGER DEFAULT 0",
        "ALTER TABLE trade_setups ADD COLUMN late_price REAL",
        "ALTER TABLE trade_setups ADD COLUMN late_hit_at TEXT",
        # Algo + gating fields (queryable without parsing raw_json)
        "ALTER TABLE ai_analyses ADD COLUMN flow_bias TEXT",
        "ALTER TABLE ai_analyses ADD COLUMN structural_bias TEXT",
        "ALTER TABLE ai_analyses ADD COLUMN pin_score REAL",
        "ALTER TABLE ai_analyses ADD COLUMN algo_confidence REAL",
        "ALTER TABLE ai_analyses ADD COLUMN confluence_score REAL",
        "ALTER TABLE ai_analyses ADD COLUMN trend_bonus REAL",
        "ALTER TABLE ai_analyses ADD COLUMN gating_note TEXT",
    ]:
        try:
            con.execute(_col_sql)
        except Exception:
            pass


def _load_today_history(history: dict) -> None:
    """Load recent market-hours snapshots into history on startup.

    Loads today's data first; if today is empty (e.g. pre-market or new day),
    falls back to the last MAX_HISTORY rows across any recent date so charts
    and the table populate immediately on restart.
    """
    today = date.today().isoformat()  # "YYYY-MM-DD"
    try:
        with sqlite3.connect(DB_FILE) as con:
            con.row_factory = sqlite3.Row
            # Try today first
            rows = con.execute(
                "SELECT * FROM oi_snapshots WHERE timestamp LIKE ?"
                " AND TIME(timestamp) >= '09:15:00' AND TIME(timestamp) <= '15:30:00'"
                " ORDER BY timestamp",
                (f"{today}%",),
            ).fetchall()
            # No today data yet — load most recent rows from any date
            if not rows:
                rows = con.execute(
                    "SELECT * FROM oi_snapshots"
                    " WHERE TIME(timestamp) >= '09:15:00' AND TIME(timestamp) <= '15:30:00'"
                    " ORDER BY timestamp DESC LIMIT ?",
                    (MAX_HISTORY,),
                ).fetchall()
                rows = list(reversed(rows))  # oldest-first for chart ordering
        for row in rows:
            d = dict(row)
            d.pop("id", None)
            # Reconstruct atm_iv from flat DB columns
            d["atm_iv"] = {
                "ce_iv": d.pop("atm_ce_iv", 0) or 0,
                "pe_iv": d.pop("atm_pe_iv", 0) or 0,
            }
            # Deserialize per-strike data from JSON column
            strikes_raw = d.pop("strikes_json", None)
            d["strikes"] = json.loads(strikes_raw) if strikes_raw else []
            sym = d.get("symbol", "NIFTY")
            if sym in history:
                history[sym].append(d)
    except Exception:
        pass  # DB might not exist yet or have old schema
