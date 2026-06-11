# real-estate-mcp

An MCP (Model Context Protocol) server for finding and analyzing real-estate
listings and market data across **Land.com, Crexi.com, LoopNet.com, and
CoStar.com**. It fetches land and commercial listings, stores land listings
locally, computes per-area price statistics, scores parcels for how underpriced
they are, flags parcels in a city's commutable outskirts, and pulls commercial
market statistics (vacancy, absorption, rent growth, sale comps). The server
exposes fourteen tools that any MCP client (Claude Desktop, an IDE plugin, a
custom client) can call.

**Runs free out of the box.** By default the server scrapes each site directly
with no API keys and no paid services. An optional paid Apify backend is
supported for Land.com, and CoStar market data can optionally use login
credentials, but neither is required.

## Supported sources

| Source | Coverage | Notes |
|--------|----------|-------|
| **Land.com** | Residential / recreational land listings | Free direct scraping (default) or optional paid Apify backend. |
| **Crexi.com** | Commercial: industrial, office | Free direct scraping; free signup lets a human view listings. |
| **LoopNet.com** | Commercial: industrial, office, retail, land | Free direct scraping; free signup lets a human view listings. |
| **CoStar.com** | Market statistics (vacancy, absorption, rent growth, sale comps, available space) | Tries public pages; optional `COSTAR_USERNAME` / `COSTAR_PASSWORD` for fuller access. |

## Overview

The system is organized in layers:

- **Land fetcher** (`services/landcom_fetcher.py`) – pulls Land.com listings via
  direct scraping (free, default) or Apify (optional, paid), with retries and
  rate limiting.
- **Commercial scrapers** (`services/crexi_scraper.py`,
  `services/loopnet_scraper.py`) – scrape Crexi and LoopNet for commercial
  listings into the shared `CommercialProperty` model, with retries and rate
  limiting.
- **Market data** (`services/costar_scraper.py`) – scrapes CoStar market reports
  into the `MarketStats` model; supports optional login.
- **Analyzer** (`services/property_analyzer.py`) – area statistics, underprice
  scoring, comparables, and outskirts detection (Land.com data).
- **Location** (`services/location_service.py`) – geocoding, distance, and
  drive-time estimation (free OpenStreetMap Nominatim + OSRM by default).
- **Database** (`database/`) – async SQLAlchemy over SQLite.
- **Server** (`servers/mcp_server.py`) – FastMCP server ("real-estate-mcp")
  exposing the tools.

## Project structure

```
MCP/
├── run_server.py        # entry point: python run_server.py
├── scripts/start.sh     # env setup + dependency install + run (macOS/Linux)
├── servers/             # FastMCP server ("real-estate-mcp")
├── services/            # land fetcher, Crexi/LoopNet/CoStar scrapers, analyzer, location
├── models/              # Pydantic models (land + commercial) + tool schemas
├── database/            # SQLAlchemy engine, models, repositories
├── utils/               # config, logging, helpers
├── tests/               # pytest suite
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
| `APIFY_API_KEY`           | _(empty)_            | **Optional, paid.** Enables the Apify scraping backend for Land.com. Leave blank to use free direct scraping. |
| `PROXY_URL`               | _(empty)_            | Optional proxy for the direct-scraping path.                  |
| `COSTAR_USERNAME`         | _(empty)_            | Optional CoStar login; enables fuller market-data access. Public pages tried when blank. |
| `COSTAR_PASSWORD`         | _(empty)_            | Optional CoStar login password (paired with `COSTAR_USERNAME`). |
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
    "real-estate-mcp": {
      "command": "python",
      "args": ["run_server.py"],
      "cwd": "C:/Users/lukeb/Code/MCP"
    }
  }
}
```

Once connected, the client lists the fourteen tools below. A typical land flow:
`search_area` to populate the database, then `find_underpriced` or
`filter_outskirts` to surface candidates, `save_property` to bookmark, and
`get_map_markers` to render them. For commercial: `search_cre` (or
`search_all_real_estate` to include land), `get_cre_property_details` for a
specific listing, and `get_market_data` for submarket statistics.

## Tools

### Land tools (Land.com)

| Tool | Inputs | Returns |
|------|--------|---------|
| `search_area` | `query: SearchQuery` | Searches Land.com for residential land properties; results are stored. |
| `get_area_stats` | `area`, `property_type="residential_land"` | Computes stats for Land.com land properties (avg/median/min/max/std-dev price per acre). |
| `find_underpriced` | `area`, `min_acres`, `max_acres`, `discount_threshold=0.20` | Scored properties below the area average, plus area stats. |
| `filter_outskirts` | `city`, `max_drive_time_min=30`, `min_acres=5` | Larger parcels within the drive-time radius of a city. |
| `get_property_details` | `property_id` | Full Land.com detail (description, history, school district, flood zone). |
| `run_area_scan` | `area`, `config: ScanConfig` | Scan summary (found / underpriced / outskirts counts); recorded. |
| `save_property` | `property_id`, `notes=""` | Success flag + total saved count. |
| `get_saved_properties` | _(none)_ | All saved properties with notes and full data. |
| `get_candidates` | `area=None` | Scored, unsaved candidate properties. |
| `get_map_markers` | `property_ids: List[str]` | Map markers with score and saved flag. |

### Commercial & market tools (Crexi, LoopNet, CoStar)

| Tool | Inputs | Returns |
|------|--------|---------|
| `search_cre` | `area`, `property_type`, `min_sf`, `max_sf`, `max_price` | Searches Crexi + LoopNet for commercial properties (industrial, office, retail); merged listings + sources. |
| `get_market_data` | `area`, `property_type` | Fetches market data from CoStar (vacancy, absorption, rent growth, asking rent, available space). |
| `get_cre_property_details` | `property_id`, `source` (`"crexi"`/`"loopnet"`) | Full commercial detail (taxes, zoning, docks, ceiling height, etc.). |
| `search_all_real_estate` | `area`, `min_sf`, `max_sf`, `max_price` | Searches Land.com + Crexi + LoopNet for all property types; land + commercial listings. |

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

The test suite covers all fourteen tools, the services (land fetcher, the
Crexi / LoopNet / CoStar scrapers), the database layer, and the utilities.
External I/O (scraping, Apify, HTTP, routing) is mocked, so the suite runs fully
offline.

## Notes and limitations

- **Direct scraping is best-effort.** The HTML selectors target each site's
  current markup (Land.com, Crexi, LoopNet, CoStar) and may need adjustment if a
  site changes. They have not been validated against the live sites. The
  commercial sites lean on client-side rendering, so a headless-browser fallback
  may be needed for some pages.
- **Check each site's Terms of Service** before scraping or publishing a tool
  that does — this includes Land.com, Crexi, LoopNet, and CoStar. CoStar in
  particular is a paid product; using credentials does not waive its terms. You
  are responsible for how you use it.
- The optional Apify backend requires your own paid Apify account and key.
- `get_property_details` and `get_cre_property_details` fetch live each call; the
  local schema stores Land.com summary rows, not extended detail or commercial
  listings.
- The free OSM/OSRM endpoints have usage limits; configure premium providers for
  heavy use.
