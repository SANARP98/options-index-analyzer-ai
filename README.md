# Options Index Analyzer AI

A real-time NSE option chain analyser for NIFTY and BANKNIFTY with algorithmic scoring and AI-driven trade analysis. No broker account needed — data is fetched directly from NSE.

## What it does

- **Live OI streaming** — polls NSE every 5 minutes during market hours (9:15–15:30 IST) and pushes updates via Server-Sent Events
- **Algorithmic analysis** — deterministic scoring: market bias, bias strength, support/resistance zones, PCR, max pain, OI delta
- **AI analysis** — sends the enriched option chain to Claude (Anthropic) or ChatGPT (OpenAI) for trade setup suggestions
- **Trade setup tracking** — entry/target/stop levels persist in SQLite; live P&L and outcome evaluation with 30-day performance gating
- **Historical data** — up to 200 in-memory snapshots + full SQLite persistence for backtesting
- **Dark dashboard** — single-page Chart.js UI with zoom/pan, strike detail table, and analysis panel

> **Full feature documentation and usage guide:** [docs/FEATURES.md](docs/FEATURES.md)

## Prerequisites

| Tool | Version |
|------|---------|
| Python | ≥ 3.9 |
| [uv](https://docs.astral.sh/uv/) | latest |

Install `uv`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## Quick Start

```bash
# 1. Clone
git clone https://github.com/SANARP98/options-index-analyzer-ai.git
cd options-index-analyzer-ai

# 2. Add your API key(s)
cp .env.example .env
# Edit .env — add ANTHROPIC_API_KEY and/or OPENAI_API_KEY

# 3. Run
uv run uvicorn app:app --reload --port 8000

# 4. Open
open http://localhost:8000
```

The SQLite database (`oi_data.db`) is created automatically on first run.

## Configuration

Only AI provider keys are required. NSE data is fetched without any credentials.

```dotenv
# .env
ANTHROPIC_API_KEY=sk-ant-...    # Claude (recommended)
OPENAI_API_KEY=sk-proj-...      # ChatGPT (fallback)
```

At least one key is required for AI analysis. The live OI stream and algorithmic scoring work without any keys.

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/` | Dashboard UI |
| `GET` | `/stream?symbol=NIFTY&wings=7` | SSE live option chain feed |
| `GET` | `/api/data?symbol=NIFTY` | Full snapshot history |
| `GET` | `/api/max-pain?symbol=NIFTY` | Max pain strike |
| `GET` | `/api/oi-summary?symbol=NIFTY` | OI builders/unwinders summary |
| `POST` | `/api/analyse` | AI analysis of current chain |
| `POST` | `/api/analyse-with-history` | AI analysis + session performance |
| `POST` | `/api/analyse-all` | AI + history + momentum bonuses |
| `GET` | `/api/last-analysis` | Last AI analysis result |
| `GET` | `/trade-setups` | Active and historical trade setups |
| `GET` | `/analysis-history` | Past AI analyses |

## Project Structure

```
options-index-analyzer-ai/
├── app.py              # FastAPI entry point — wires all routers
├── config.py           # Shared constants (DB path, IST timezone, thread pool)
├── stream.py           # SSE streaming + 5-min polling loop
├── nse_tracker.py      # NSE HTTP fetching, session cookies, option chain parsing
├── algo.py             # Deterministic scoring: bias, zones, PCR, max pain
├── ai_analysis.py      # AI prompt builder, Anthropic/OpenAI calls, validation
├── trade_setups.py     # Trade setup persistence, P&L evaluation, routes
├── db.py               # SQLite init, save, prune, history queries
├── nes_oi_main.py      # CLI standalone runner (no web UI)
├── static/
│   └── index.html      # Single-page dashboard (Chart.js, dark theme)
├── docs/               # Detailed module documentation
└── pyproject.toml      # uv project config + dependencies
```

## How It Works

```
NSE (no auth required)
      │
      ▼
nse_tracker.py  ──── fetch & parse option chain every 5 min
      │
      ▼
algo.py  ──────────── compute bias, zones, scores (deterministic)
      │
      ├──▶ db.py  ── persist snapshot to SQLite
      │
      ├──▶ trade_setups.py  ── evaluate open setups (hit/miss/pending)
      │
      └──▶ stream.py  ─── broadcast JSON via SSE to all clients
                               │
                               ▼
                         index.html  ── update charts, table, KPIs

On demand (user clicks "Analyse"):
      ai_analysis.py  ── build prompt → call Claude/GPT → validate → return
```

## AI Analysis Pipeline

Pre-computation is done before calling the AI so it focuses on interpretation, not arithmetic:

1. **Interval deltas** — CE/PE OI and LTP changes vs previous snapshot
2. **Algo features** — support/resistance zones, bull/bear/range scores, bias, flow bias, structural bias, pin score, scenarios
3. **Prompt construction** — AI is instructed to prefer algo zones unless real-time evidence contradicts
4. **Validation** — zones must be real chain levels, bias enums enforced, scores clamped 0–100
5. **Determinism** — `temperature=0` for repeatable analysis

## Notes

- The app only polls NSE during **market hours (9:15–15:30 IST, weekdays)**. Outside hours it returns cached data.
- A pre-market warning is shown before 9:45 AM — early data can be noisy.
- AI trade setups are subject to **30-day rolling performance gating** — the AI won't generate new setups if recent accuracy is below threshold.
- See [docs/FEATURES.md](docs/FEATURES.md) for the full feature reference and step-by-step usage guide.
- See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full module dependency graph and data flow.

## Running Without a Web Server (CLI mode)

```bash
uv run python nes_oi_main.py
```

Polls NSE and logs OI snapshots to CSV — no FastAPI or browser required.

## Running as a Background Service on macOS

To collect data from 9:15 AM even when the browser is closed, register the app as a macOS launch agent.

Create `~/Library/LaunchAgents/com.options-analyzer.nse-oi.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.options-analyzer.nse-oi</string>
    <key>ProgramArguments</key>
    <array>
        <string>/path/to/.local/bin/uv</string>
        <string>run</string>
        <string>uvicorn</string>
        <string>app:app</string>
        <string>--port</string>
        <string>8000</string>
    </array>
    <key>WorkingDirectory</key>
    <string>/path/to/options-index-analyzer-ai</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/nse-oi.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/nse-oi-error.log</string>
</dict>
</plist>
```

Then:

```bash
launchctl load ~/Library/LaunchAgents/com.options-analyzer.nse-oi.plist
```

The Mac must stay **awake** during market hours for data collection.

## Dependencies

- **fastapi** + **uvicorn** — web server and SSE
- **requests** — NSE HTTP fetching
- **anthropic** + **openai** — AI analysis
- **python-dotenv** — `.env` loading
- **pytz** — IST timezone handling
