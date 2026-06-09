# Land.com MCP Server

An MCP (Model Context Protocol) server for fetching, storing, and analyzing land
listings from Land.com. It exposes tools for retrieving property data, running
comparable-sales ("comps") analysis, scoring listings for how underpriced they
are, and computing location context like geocoding and drive times.

## Features

- **Fetching** – Pull Land.com listings via the Apify scraping layer (`services/landcom_fetcher.py`).
- **Analysis** – Comps + underprice scoring (`services/property_analyzer.py`).
- **Location** – Geocoding and drive-time estimates (`services/location_service.py`).
- **Persistence** – SQLite storage via SQLAlchemy (`database/`).
- **MCP interface** – FastMCP server exposing the above as tools (`servers/mcp_server.py`).

## Project Structure

```
landcom_mcp/
├── servers/        # FastMCP server entry point
├── services/       # Fetching, analysis, and location logic
├── models/         # Pydantic models + MCP tool schemas
├── database/       # SQLAlchemy connection, tables, repositories
├── utils/          # Config, logging, helpers
├── tests/          # Pytest suite
├── logs/           # Runtime logs
└── data/           # SQLite database (landcom.db)
```

## Requirements

- Python 3.11+

## Setup

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# then edit .env and fill in your keys
```

## Configuration

Set these in your `.env` (see `.env.example`):

| Variable          | Description                                      |
|-------------------|--------------------------------------------------|
| `APIFY_API_KEY`   | API key for Apify scraping actors                |
| `LANDCOM_API_KEY` | Land.com API key (if a direct API is available)  |
| `PROXY_URL`       | Optional proxy for scraping requests             |
| `DATABASE_PATH`   | SQLite path (default `./data/landcom.db`)        |
| `LOG_LEVEL`       | `DEBUG`, `INFO`, `WARNING`, or `ERROR`           |

## Running the server

```bash
python -m servers.mcp_server
```

## Testing

```bash
pytest
```

## Notes

- `apify-client` is the official Apify Python SDK (the originally specified
  `apifiable` package does not exist on PyPI).
- All I/O is async (`async`/`await`).
