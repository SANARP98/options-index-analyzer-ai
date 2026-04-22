#!/usr/bin/env python3
from __future__ import annotations
import logging
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from config import STATIC_DIR
import db
import stream
import ai_analysis
import trade_setups

load_dotenv()
logging.basicConfig(level=logging.INFO)

db.init_db()
db._prune_old_data()

app = FastAPI()
app.include_router(stream.router)
app.include_router(ai_analysis.router)
app.include_router(trade_setups.router)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
