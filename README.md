# real-estate-mcp

A comprehensive real-estate data MCP (Model Context Protocol) server that scrapes
listings and market data from four sources and exposes them as fifteen tools any
MCP client (Claude Desktop, an IDE plugin, a custom client) can call.

**Runs free out of the box.** Every source is scraped directly — no API keys are
required. An optional paid Apify backend is supported for Land.com, and CoStar
market data can optionally use login credentials, but neither is required.

## Project overview

Real Estate MCP scrapes:

- **Land.com** — residential land, acreage
- **Crexi.com** — commercial: industrial, office, retail
- **LoopNet.com** — commercial: industrial, office, retail
- **CoStar.com** — market statistics: vacancy, absorption, rent growth

On top of the raw listings it computes per-area price statistics, scores parcels
for how underpriced they are relative to comparable listings, flags parcels in a
city's commutable outskirts, and pulls commercial submarket statistics.

## MCP tools (15 total)

### Land.com tools (10)

| # | Tool | Description |
|---|------|-------------|
| 1 | `search_area` | Search Land.com for residential land |
| 2 | `get_area_stats` | Compute land price stats for an area |
| 3 | `find_underpriced` | Find underpriced land relative to comps |
| 4 | `filter_outskirts` | Filter properties within drive time of a city |
| 5 | `get_property_details` | Get full land property details |
| 6 | `run_area_scan` | Automated scan for a saved area |
| 7 | `save_property` | Save / like a property |
| 8 | `get_saved_properties` | Get all saved properties |
| 9 | `get_candidates` | Get recent finds (not saved) |
| 10 | `get_map_markers` | Get markers for map display |

### CRE tools (5)

| # | Tool | Description |
|---|------|-------------|
| 11 | `search_cre` | Search Crexi + LoopNet for commercial properties |
| 12 | `get_market_data` | Fetch CoStar market statistics |
| 13 | `get_cre_property_details` | Get full commercial property details |
| 14 | `search_all_real_estate` | Search ALL sources (land + commercial) |
| 15 | `get_cre_candidates` | Get stored commercial listings from past searches (no re-scrape) |

## Architecture

The system is organized in layers:

- **Land fetcher** (`services/landcom_fetcher.py`) — pulls Land.com listings via
  direct scraping (free, default) or Apify (optional, paid), with retries and
  rate limiting.
- **Commercial scrapers** (`services/crexi_scraper.py`,
  `services/loopnet_scraper.py`) — scrape Crexi and LoopNet for commercial
  listings into the shared `CommercialProperty` model.
- **Market data** (`services/costar_scraper.py`) — scrapes CoStar market reports
  into the `MarketStats` model; supports optional login.
- **Analyzer** (`services/property_analyzer.py`) — area statistics, underprice
  scoring, comparables, and outskirts detection (Land.com data).
- **Location** (`services/location_service.py`) — geocoding, distance, and
  drive-time estimation (free OpenStreetMap Nominatim + OSRM by default).
- **Database** (`database/`) — async SQLAlchemy over SQLite (stores Land.com
  listings, scans, saved properties, and commercial listings from Crexi/LoopNet).
- **Server** (`servers/mcp_server.py`) — FastMCP server ("real-estate-mcp")
  exposing the tools over stdio.

## Project structure

```
landcom_mcp/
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

## Setup

1. **Install dependencies:**

   ```bash
   pip install -r requirements.txt
   ```

2. **Configure environment (optional).** No API keys are needed — every source
   is scraped directly. Copy the example file only if you want to change defaults
   or add CoStar credentials:

   ```bash
   cp .env.example .env      # Windows: copy .env.example .env
   ```

   The only CRE-specific variables are optional CoStar credentials, used if
   CoStar requires login for fuller market-data access:

   - `COSTAR_USERNAME`
   - `COSTAR_PASSWORD`

   With nothing set, the server tries CoStar's public pages (which may be
   limited) and uses free scraping for all listing sources.

3. **Run the server:**

   ```bash
   python run_server.py
   ```

On macOS/Linux you can instead run `./scripts/start.sh`, which creates a
virtualenv, installs dependencies when they change, copies `.env` on first run,
and tees logs to `logs/start.log`.

### How the server runs

This is a **stdio** MCP server: it speaks JSON-RPC over stdin/stdout and is meant
to be launched by an MCP client, not accessed over a network port. Diagnostic
logs go to stderr and `logs/mcp.log`; stdout is reserved for the protocol. (There
is no `localhost` HTTP port — the client spawns the process and talks to it
directly.)

## Connect to Claude / ChatGPT

Add the server to your MCP client config:

```json
{
  "mcpServers": {
    "real-estate-mcp": {
      "command": "python",
      "args": ["-m", "landcom_mcp.servers.mcp_server"],
      "cwd": "/path/to/landcom_mcp"
    }
  }
}
```

Set `cwd` to the directory that contains the `landcom_mcp` package (so the
`-m landcom_mcp.servers.mcp_server` module path resolves). If you launch via the
entry-point script instead, use `"args": ["run_server.py"]` with `cwd` set to the
project root.

## Usage examples

Once connected, ask the client naturally — it picks the right tool:

- *"Search for industrial properties in Houston, 10K–50K sqft, under $2M"*
  → `search_cre` (property_type `industrial`)
- *"What's the vacancy rate and rent growth for Houston industrial?"*
  → `get_market_data`
- *"Find underpriced land in Dallas outskirts, 5–20 acres"*
  → `find_underpriced` + `filter_outskirts`
- *"Show me all properties (land + commercial) in Austin under $1M"*
  → `search_all_real_estate`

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

## Tool reference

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
| `search_all_real_estate` | `area`, `min_sf`, `max_sf`, `max_price`, `min_acres=None`, `max_acres=None` | Searches Land.com + Crexi + LoopNet. Commercial filtered by square footage; Land.com by acreage (separate bounds). Returns land + commercial listings. |
| `get_cre_candidates` | `area=None`, `source=None` | Returns commercial listings persisted by earlier `search_cre`/`search_all_real_estate` calls, without re-scraping. Optional area/source filters. |

### Underprice scoring

A property's discount is `(price_per_acre - area_avg) / area_avg` (negative means
below average). The score maps that discount to 0–100: a parcel 50% below the
area average scores 100, one at 10% above scores 0, linear in between.

### Outskirts detection

Uses drive time when a routing provider is reachable; otherwise falls back to a
straight-line radius derived from the drive-time budget.

## Requirements

- Python 3.11+

## Testing

```bash
pip install pytest pytest-asyncio pytest-cov
python -m pytest tests/
```

The test suite covers all fifteen tools, the services (land fetcher, the
Crexi / LoopNet / CoStar scrapers), the database layer (including commercial
persistence), and the utilities.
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
- **Commercial results are intentionally not deduplicated across sources.** A
  property listed on both Crexi and LoopNet appears once per source (stored as
  separate rows keyed by `source:property_id`), so you can compare the two
  sites' figures and catch a listing where one site has the wrong number.
- `get_property_details` and `get_cre_property_details` fetch live each call; the
  local schema stores Land.com summary rows, not extended detail or commercial
  listings.
- The free OSM/OSRM endpoints have usage limits; configure premium providers for
  heavy use.