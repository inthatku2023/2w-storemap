# Thailand 2W Shop Map · แผนที่ร้านมอเตอร์ไซค์ทั่วประเทศ

Interactive map of motorcycle shops across Thailand, collected from Google Maps and grouped into
**Traditional / Retail (chain) / Parts store / Showroom**, in the Michelin market-landscape style
(same design as [ml-market-landscape](https://github.com/inthatku2023/ml-market-landscape)).

**Live map:** https://inthatku2023.github.io/2w-storemap/

> ⚠️ Until the first real scrape is committed, the map shows **synthetic demo shops** ("[DEMO] …", yellow DEMO tag).

## How it works

```
scraper/scrape_gmaps.py   →  data/raw/gmaps/gmaps_shops_<date>.csv   (run on your PC)
scripts/build.py          →  classify + place on map → index.html     (GitHub Pages)
```

### 1. Scrape Google Maps (on your own computer)

```bash
pip install -r requirements.txt
# no browser download needed: it uses the Microsoft Edge / Chrome installed on the PC
# (add --browser chrome to force Chrome)

# pilot: one province, browser visible
python scraper/scrape_gmaps.py --provinces นครนายก --show

# whole country: 928 districts × 4 keywords, 3 parallel workers (default); Ctrl+C and re-run to resume
python scraper/scrape_gmaps.py --workers 3
python scraper/scrape_gmaps.py --workers 3 --resume-latest   # continue the same file on another day
```

**Going faster**

| | How | Notes |
|---|---|---|
| More workers on one PC | `--workers 4` | Each worker is a separate browser context pulling districts from a shared queue. All use the same internet connection, so more than ~4 makes Google's "unusual traffic" block likely. |
| Split across PCs | PC 1 `--shard 1/3`, PC 2 `--shard 2/3`, PC 3 `--shard 3/3` | Each PC takes every 3rd district and writes `gmaps_shops_<date>_partKofN.csv`; copy all files into `data/raw/gmaps/` and `build.py` merges them. Different networks (office / home / 4G) = less blocking. |
| Fewer page visits | `--details none` | List cards only; fastest, but some shops will miss phone/category. |

If Google shows its "unusual traffic" page, all workers pause (`--cooldown`, default 10 min, longer on repeats) and retry;
with `--show` you can solve the CAPTCHA in the window.

For every อำเภอ/เขต it searches `ร้านซ่อมมอเตอร์ไซค์`, `อะไหล่มอเตอร์ไซค์`, `โชว์รูมรถจักรยานยนต์` and `ร้านยางมอเตอร์ไซค์`,
scrolls the full result list, and saves per shop:

| Field | Notes |
|---|---|
| `name` | name as shown on Google Maps |
| `gmaps_category` | Google's category, e.g. ร้านซ่อมรถจักรยานยนต์ |
| `rating`, `reviews` | stars and number of Google reviews |
| `phone`, `website`, `address` | from the list card, or the place page when the card has no phone/category |
| `lat`, `lon`, `gmaps_url`, `place_key` | coordinates and link from the Google place URL; `place_key` de-duplicates |
| `status` | open / closed_temporarily / closed_permanently (permanently closed shops are hidden) |

Options: `--details all` (open every place page, slowest and most complete), `--details none` (list cards only, fastest),
`--keywords …`, `--provinces …`, `--districts …`, `--debug` (saves screenshots/HTML if Google's page can't be read).
Districts that hit Google's ~120-result cap are re-searched per ตำบล automatically.

> Automated scraping of Google Maps is against Google's Terms of Service. Keep the default delays, use the data for
> internal market analysis, and consider the official Places API for production use.

**Safety checks while it runs**

- The browser window is opened **off-screen** (not headless): Google hides review counts from headless browsers.
  `--show` puts it on screen; `--headless` is available but not recommended.
- A search that comes back blank is **not** marked done (unless Google says "no results"), so it is retried. Six failures
  in a row (blocked, offline, PC asleep) pause all workers and save screenshots to `scraper/debug/`.
- If fewer than 30% of rated shops have a review count, it warns at once and saves example cards to `scraper/debug/`.
- On every start it re-opens districts that have no shops in the CSV yet, and it exits with code 2 until every district
  is done, so a retry loop runs until the whole country is finished. In **cmd**: `scraper\run_until_done.bat`
  (extra options are passed on, e.g. `scraper\run_until_done.bat --shard 1/2`). In **PowerShell**:

```powershell
while ($true) { .\.venv\Scripts\python.exe scraper/scrape_gmaps.py --workers 3 --resume-latest; if ($LASTEXITCODE -eq 0) { break }; Start-Sleep 60 }
```

**Opening hours (and review counts) for every shop on the map**

`--fetch-details` opens the Google Maps page of each shop in `data/processed/shops.csv` that has no opening hours
yet and reads the weekly hours, review count, phone and website. Run `scripts/build.py` first. It writes
`gmaps_shops_<date>_details.csv` (resumable, stops on its own when every shop is done); `build.py` merges it, and
the map shows the hours in each popup (e.g. `จ–ศ 08:00–18:00 · ส 08:00–12:00 · อา ปิด`) and in the Excel copy.
In cmd: `scraper\run_until_done.bat --fetch-details`. It also fills the review counts, so you don't need
`--refresh-reviews` as well.

**Filling in review counts for districts scraped before the review fix**

`--refresh-reviews` re-searches only districts whose shops mostly lack a review count (it works this out from the
CSVs, so finished districts drop out and you can stop and rerun). It writes its own `gmaps_shops_<date>_reviews.csv`;
`build.py` merges it field by field over the older file. In cmd: `scraper\run_until_done.bat --refresh-reviews`.

### 2. Build the map

```bash
python scripts/build.py
```

Then commit `data/raw/gmaps/*.csv`, `index.html` and `data/processed/` and push: GitHub Pages serves `index.html`.

## Categories

Rules in `scripts/classify.py`, tested in this order (each shop's rule is saved in `category_reason`):

| Category | Rule |
|---|---|
| **Showroom** | Google category is a new or used motorcycle dealer (or a Honda/Suzuki/… dealer whose name is not a car dealer), or the name says โชว์รูม / ตัวแทนจำหน่าย / dealer (with a brand). Brand detected: Honda, Yamaha, Suzuki, Kawasaki, GPX, Vespa, BMW, Ducati, Triumph, Harley, KTM, Royal Enfield, CFMoto, Benelli, EV brands… |
| **Parts store** | Google category is a parts/accessories store, or the name says อะไหล่ / ประดับยนต์ / parts and not ซ่อม / repair |
| **Retail (chain)** | the same shop name (branch suffix removed) in 3+ districts with a สาขา/branch word, or 6+ districts, or listed in `data/config/chains.csv` |
| **Traditional** | every other motorcycle shop: independent repair, tyre and service shops |
| *excluded* | not motorcycle-related (car garages and car-tyre shops, rentals, restaurants that matched the search…). A name that says มอเตอร์ไซค์ / มอไซค์ / จักรยานยนต์ always counts, even when Google files the shop under a car category: listed in `data/processed/excluded.csv`, not on the map |

`build.py` prints the auto-detected chains so you can check them. To fix a single shop, add its `place_key` and the
right category to `data/config/overrides.csv`.

## The map

- Filters: category (with counts), Google review count (10+/50+/200+), showroom brand, region, province, search, phone-only, approximate locations
- Base map (no API key, no sign-up): **Streets** (OpenFreeMap "Liberty", default) and **Light** (OpenFreeMap "Positron") are [OpenMapTiles](https://github.com/openmaptiles/openmaptiles) vector tiles served free by [OpenFreeMap](https://openfreemap.org) and drawn with MapLibre GL (map labels follow the page's Thai/English toggle); **Satellite** (Esri imagery); or **Plain** vector boundaries. A base map is offered only if it's reachable (and, for vector tiles, the browser has WebGL); inside a claude.ai Artifact, which blocks external tiles, the page falls back to Plain.
- Pins: colour = category, square = chain/showroom, hollow = approximate location; clusters show the category mix
- Shading by shop count at province / district / ตำบล (auto by zoom), **people per shop** (DOPA population), coverage gaps
- Panel: KPIs (shops, districts covered, % with phone, median reviews), shops by region, top areas, provinces with fewest shops for the population, gap list, shop list sorted by reviews/rating, **Copy list for Excel**
- Thai/English, light/dark, mobile layout

## Files

```
index.html                     built map, everything inlined (GitHub Pages)
dist/artifact.html + subdistricts.json   same page for claude.ai Artifacts
scraper/scrape_gmaps.py        Google Maps scraper (Playwright)
scripts/classify.py            category rules
scripts/build.py               scrape → classify → place → index.html
scripts/make_demo_data.py      synthetic demo set (used only when no scrape exists)
src/template.html              page source
data/raw/gmaps/                scrape output (source of truth)
data/config/                   chains.csv, overrides.csv
data/processed/shops.csv       one row per shop on the map (Excel)
data/processed/province_summary.csv   shops per category + people per shop by province
data/geo/                      boundaries: OpenGISData-Thailand (CC BY 4.0)
data/raw/demand/               DOPA population via thai-auto-data (CC BY 4.0)
```
