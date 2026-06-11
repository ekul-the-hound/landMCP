# Land.com MCP Server

An MCP (Model Context Protocol) server for finding and analyzing land listings
from Land.com. It fetches listings, stores them locally, computes per-area
price statistics, scores parcels for how underpriced they are, and flags
parcels in a city's commutable outskirts. The server exposes ten tools that any
MCP client (Claude Desktop, an IDE plugin, a custom client) can call.

**Runs free out of the box.** By default the server scrapes Land.com directly
with no API keys and no paid services. An optional paid Apify backend is
supported for people who prefer it, but it is not required.

## Overview

The system is organized in layers:

- **Fetcher** (`services/landcom_fetcher.py`) – pulls listings via direct
  scraping (free, default) or Apify (optional, paid), with retries and rate
  limiting.
- **Analyzer** (`services/property_analyzer.py`) – area statistics, underprice
  scoring, comparables, and outskirts detection.
- **Location** (`services/location_service.py`) – geocoding, distance, and
  drive-time estimation (free OpenStreetMap Nominatim + OSRM by default).
- **Database** (`database/`) – async SQLAlchemy over SQLite.
- **Server** (`servers/mcp_server.py`) – FastMCP server exposing the tools.

## Project structure

```
MCP/
├── run_server.py        # entry point: python run_server.py
├── scripts/start.sh     # env setup + dependency install + run (macOS/Linux)
├── servers/             # FastMCP server
├── services/            # fetcher, analyzer, location
├── models/              # Pydantic models + tool schemas
├── database/            # SQLAlchemy engine, models, repositories
├── utils/               # config, logging, helpers
├── tests/               # pytest suite (98 tests)
├── logs/                # runtime logs (mcp.log)
└── data/                # SQLite database (landcom.db)
```

## Requirements

- Python 3.11+

## Setup

```bash
pip install -r requirements.txt
python run_server.py
```

That's it — no configuration or keys needed to start. Optionally copy the
example config if you want to change defaults:

```bash
cp .env.example .env      # Windows: copy .env.example .env
```

On macOS/Linux you can instead run `./scripts/start.sh`, which creates a
virtualenv, installs dependencies when they change, copies `.env` on first run,
and tees logs to `logs/start.log`.

## Environment variables

**All variables are optional.** With nothing set, the server runs for free using
direct scraping for listings and OpenStreetMap for geocoding/routing.

| Variable                  | Default              | Purpose                                                       |
|---------------------------|----------------------|---------------------------------------------------------------|
| `APIFY_API_KEY`           | _(empty)_            | **Optional, paid.** Enables the Apify scraping backend. Leave blank to use free direct scraping. |
| `PROXY_URL`               | _(empty)_            | Optional proxy for the direct-scraping path.                  |
| `DATABASE_PATH`           | `./data/landcom.db`  | SQLite database location.                                     |
| `LOG_LEVEL`               | `INFO`               | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`.              |
| `GEOCODE_API_KEY`         | _(empty)_            | Optional premium geocoder; free Nominatim used otherwise.     |
| `ROUTING_API_KEY`         | _(empty)_            | Optional premium routing; free OSRM used otherwise.           |
| `MAX_CONCURRENT_REQUESTS` | `10`                 | Concurrency cap for outbound requests.                        |
| `CACHE_TTL_HOURS`         | `1`                  | Area-statistics cache lifetime.                               |

## Running the server

The server speaks JSON-RPC over **stdio** and is meant to be launched by an MCP
client, not used interactively. Diagnostic logs go to stderr and `logs/mcp.log`;
stdout is reserved for the protocol.

```bash
python run_server.py
```

## Example MCP client usage

Point your MCP client at the launch command. For a Claude Desktop-style config:

```json
{
  "mcpServers": {
    "landcom-land-finder": {
      "command": "python",
      "args": ["run_server.py"],
      "cwd": "C:/Users/lukeb/Code/MCP"
    }
  }
}
```

Once connected, the client lists the ten tools below. A typical flow:
`search_area` to populate the database, then `find_underpriced` or
`filter_outskirts` to surface candidates, `save_property` to bookmark, and
`get_map_markers` to render them.

## Tools

| Tool | Inputs | Returns |
|------|--------|---------|
| `search_area` | `query: SearchQuery` | Matching properties + total count; results are stored. |
| `get_area_stats` | `area`, `property_type="residential_land"` | Avg/median/min/max/std-dev price per acre. |
| `find_underpriced` | `area`, `min_acres`, `max_acres`, `discount_threshold=0.20` | Scored properties below the area average, plus area stats. |
| `filter_outskirts` | `city`, `max_drive_time_min=30`, `min_acres=5` | Larger parcels within the drive-time radius of a city. |
| `get_property_details` | `property_id` | Full detail (description, history, school district, flood zone). |
| `run_area_scan` | `area`, `config: ScanConfig` | Scan summary (found / underpriced / outskirts counts); recorded. |
| `save_property` | `property_id`, `notes=""` | Success flag + total saved count. |
| `get_saved_properties` | _(none)_ | All saved properties with notes and full data. |
| `get_candidates` | `area=None` | Scored, unsaved candidate properties. |
| `get_map_markers` | `property_ids: List[str]` | Map markers with score and saved flag. |

### Underprice scoring

A property's discount is `(price_per_acre - area_avg) / area_avg` (negative
means below average). The score maps that discount to 0–100: a parcel 50% below
the area average scores 100, one at 10% above scores 0, linear in between.

### Outskirts detection

Uses drive time when a routing provider is reachable; otherwise falls back to a
straight-line radius derived from the drive-time budget.

## Testing

```bash
pip install pytest pytest-asyncio pytest-cov
python -m pytest tests/
```

98 tests cover all ten tools, the services, the database layer, and the
utilities. External I/O (scraping, Apify, HTTP, routing) is mocked, so the suite
runs fully offline.

## Notes and limitations

- **Direct scraping is best-effort.** The HTML selectors target Land.com's
  current markup and may need adjustment if the site changes. They have not been
  validated against the live site.
- **Check Land.com's Terms of Service** before scraping or publishing a tool
  that does. You are responsible for how you use it.
- The optional Apify backend requires your own paid Apify account and key.
- `get_property_details` fetches live each call; the local schema stores summary
  rows, not the extended detail fields.
- The free OSM/OSRM endpoints have usage limits; configure premium providers for
  heavy use.
