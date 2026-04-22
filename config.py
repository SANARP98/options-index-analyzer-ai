from __future__ import annotations
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import pytz

DB_FILE    = Path(__file__).parent / "oi_data.db"
STATIC_DIR = Path(__file__).parent / "static"
MAX_HISTORY = 200
IST = pytz.timezone("Asia/Kolkata")
_executor  = ThreadPoolExecutor(max_workers=4)
