# Handoff: migrate 2W Shop Map to Michelin GitLab + Databricks

**Audience:** an AI coding agent (or engineer) picking up this project.
**Goal:** move the project from the personal GitHub repo `inthatku2023/2w-storemap` to internal Michelin GitLab, and store its data in Databricks instead of CSV files in git, without changing what the map shows.
**Snapshot date:** 2026-12-21 (repo at commit `e24662c` on `main`).

---

## 0. Read this first: rules for the agent

1. **Do not change the business logic while migrating.** The classification rules (`scripts/classify.py`), the merge rule, and the area placement are agreed with the business owner. The migration must reproduce today's outputs. Section 7 has the acceptance numbers.
2. **The scraper cannot move to Databricks.** Google Maps blocks headless browsers and datacenter IPs, and hides review counts from headless sessions. The scraper must keep running on a Windows PC with a visible (off-screen) Edge/Chrome window. Databricks only *receives* the CSV files it writes. Do not try to run Playwright on a cluster.
3. **Keep Thai text safe.** Every file is UTF-8 (CSV outputs are `utf-8-sig`, so Excel opens them). Never let a step fall back to cp1252/latin-1. Spark CSV reads need `encoding="UTF-8"`, `multiLine=true`, `escape='"'`, and the BOM stripped from the first column name.
4. **No secrets in the repo.** The Databricks host and token go in GitLab CI/CD variables (masked, protected) or a local `.databrickscfg`, never in code.
5. **Ask the human (section 9) before guessing** internal hostnames, catalog/schema names, or where the HTML is hosted.

---

## 1. What the project is

A nationwide map of motorcycle (2W) shops in Thailand for the Michelin Thailand team. Shops are scraped from Google Maps, sorted into four categories, placed into province/district/ตำบล boundaries, and shown on a single self-contained Leaflet HTML page (Michelin styling, Thai/English, filters, people-per-shop, coverage gaps).

| Category | Meaning (rule summary) |
|---|---|
| `traditional` | independent repair / tyre shop |
| `retail` | chain (same name stem in ≥3 districts with a branch word, or ≥6 districts, or listed in `data/config/chains.csv`) |
| `parts` | parts store (by Google category or name, and not a repair shop) |
| `showroom` | brand dealer (Honda, Yamaha, …) or used-bike dealer ("Used / multi-brand") |
| `excluded` | not 2W (car dealers, rentals, unrelated categories). Kept in `excluded.csv` for audit, not on the map |

The full rule order is in `scripts/classify.py:139` (`classify()`), and a manager-facing explanation exists as a Claude Doc. That doc is personal to the current owner and will not migrate; regenerate it from `classify.py` if needed.

---

## 2. Current architecture

```
 Windows PC (user)                         Git repo (GitHub today)
 ─────────────────                         ───────────────────────
 scraper/scrape_gmaps.py  ──writes──►  data/raw/gmaps/gmaps_shops_<date>[_suffix].csv
   Playwright + Edge/Chrome                │
   resumable (.progress.json)              ▼
   run_until_done.bat (retry loop)    scripts/build.py
                                         1. load_scrape(): merge all scrape files per place_key
                                         2. place(): GPS → ตำบล (shapely STRtree, data/geo/*.geojson)
                                         3. classify(): scripts/classify.py + data/config/*.csv
                                         4. population join (data/raw/demand/)
                                         5. write data/processed/*.csv
                                         6. inline payload into src/template.html
                                              ▼
                                    index.html (16 MB, GitHub Pages)
                                    dist/artifact.html + dist/subdistricts.json (claude.ai copy)
```

### Files

| Path | Role | Size | Migrate? |
|---|---|---|---|
| `scraper/scrape_gmaps.py` | Google Maps scraper (956 lines) | | yes, code |
| `scraper/run_until_done.bat` | retry loop; **must stay CRLF** (`.gitattributes`) | | yes |
| `scripts/build.py` | pipeline + HTML build (390 lines) | | yes, refactor (section 5) |
| `scripts/classify.py` | category rules (203 lines) | | yes, unchanged |
| `scripts/make_demo_data.py` | 4,000 synthetic `[DEMO]` shops; used when no scrape exists | | yes (CI smoke test) |
| `src/template.html` | map page source (Leaflet; 1,282 lines) | | yes |
| `vendor/*.css` | Leaflet / markercluster / MapLibre CSS, inlined at build | | yes |
| `data/raw/gmaps/gmaps_shops_2026-11-17.csv` | **source of truth**, 53,893 rows, 77 provinces | 41 MB | → Databricks bronze |
| `data/processed/shops.csv` | 34,470 shops on the map | 29 MB | → Databricks silver (generated) |
| `data/processed/excluded.csv` | 19,059 dropped rows + reason | 12 MB | → Databricks silver (generated) |
| `data/processed/province_summary.csv` | 77 rows | 6 KB | → Databricks gold (generated) |
| `data/config/chains.csv`, `overrides.csv` | hand-maintained rules input | tiny | → keep in git **or** Delta table (ask) |
| `data/geo/{provinces,districts,subdistricts}.geojson` | OpenGISData-Thailand, CC BY 4.0; 77 / 928 / 7,367 features | 17 MB | → keep in git or a Volume (static reference) |
| `data/raw/demand/population_province_dopa.csv` | DOPA population via thai-auto-data, CC BY 4.0 (keep `LICENSE-thai-auto-data`) | small | → reference table |
| `index.html`, `dist/` | build outputs | 16 MB each | stop committing; publish as a CI artifact (section 6) |

`.gitignore` already excludes `.venv/`, `scraper/debug/`, and the scraper's `*.progress.json` / `*.failures.json` state files. Never upload those.

---

## 3. Data contracts

### 3.1 Raw scrape CSV (writer: scraper; one file per run)

File name `gmaps_shops_<YYYY-MM-DD>[_partKofN|_reviews|_details].csv`. Columns, in order (`FIELDS` in `scrape_gmaps.py`):

```
place_key, name, gmaps_category, rating, reviews, phone, address, lat, lon, website,
gmaps_url, status, keyword, query_province, query_district, query_subdistrict,
detail_scraped, scraped_at, hours
```

- `place_key`: stable Google place ID (`ChIJ…`; all 53,893 rows today. The code falls back to the hex `0x…:0x…` feature id or the URL path if no place ID is found). This is the primary key everywhere.
- `status`: `""` or `closed_permanently` / `closed_temporarily`. Permanently closed shops are dropped at build.
- `hours`: normalised weekly hours, Monday first, e.g. `จ 08:00–18:00; อ 08:00–18:00; …; อา ปิด`. Empty for all rows today (section 8).
- `_reviews` files come from `--refresh-reviews`, `_details` files from `--fetch-details`. They only *add* values to existing shops.
- Older files may lack `hours`; `upgrade_header()` rewrites them to the current columns.

### 3.2 Merge rule (must be reproduced exactly)

From `scripts/build.py:146` (`load_scrape`):

- Files are processed **sorted by file name** (the date is in the name, so later runs come last).
- Rows without `place_key` or `name` are skipped.
- Per `place_key`, merge **field by field**: a later file's value replaces an earlier one, **but an empty value never erases an earlier value**. "Empty" means blank after trimming and after removing Google icon glyphs (Unicode private-use range `U+E000–U+F8FF`).
- `source_file` = the name of the last file that contributed the row.

Spark equivalent: `unionByName` all bronze rows with `_source_file`, turn blank strings into NULL, then per column `last(col, ignorenulls=True)` over a window `partitionBy(place_key).orderBy(_source_file)` with an unbounded frame. Sort by file name, not by ingestion time.

### 3.3 Processed shops (writer: build; `data/processed/shops.csv`)

```
category, category_reason, showroom_brand, is_chain, chain_name, name, gmaps_category,
rating, reviews, phone, website, address, region, province_th, province_en, district_th,
subdistrict_th, district_code, subdistrict_code, lat, lon, location_precision,
hours, hours_summary, open_days_per_week, gmaps_url, place_key, source_file
```

`excluded.csv`: `place_key, name, gmaps_category, address, query_province, query_district, category_reason, gmaps_url`.
`province_summary.csv`: `province_code, province_th, province_en, region, shops_traditional, shops_retail, shops_parts, shops_showroom, shops_total, population, people_per_shop`.

Placement (`place()`, `build.py:169`): shops with GPS go to the ตำบล polygon containing the point (GPS outside Thailand → dropped). Shops without GPS are scattered inside the searched ตำบล/อำเภอ/จังหวัด with a **seeded RNG keyed on `place_key`**, so positions are stable between builds. Keep the seed logic if you port this step.

---

## 4. Target architecture (proposal: confirm with the human)

```
 Windows PC                     Databricks (Unity Catalog)                       GitLab (internal)
 ──────────                     ───────────────────────────                     ─────────────────
 scraper  ──CSV──► upload ──►  Volume  /Volumes/<cat>/<sch>/raw_gmaps/          repo: code, config, geo,
 (unchanged)      (CLI or UI)     │                                              template, CI
                                  ▼  job task 1: ingest (append, keep file name)
                               bronze_gmaps_scrape          (all rows, all files)
                                  ▼  job task 2: build (pure-Python core from build.py/classify.py)
                               silver_shops, silver_shops_excluded
                               gold_province_summary
                                  ▼  job task 3: export map
                               index.html  ──►  hosting (GitLab Pages / Databricks App / Volume)
```

Suggested objects (names are placeholders, ask for the real catalog/schema):

| Object | Type | Key | Notes |
|---|---|---|---|
| `raw_gmaps` | Volume | | landing folder for scraper CSVs, never edited |
| `bronze_gmaps_scrape` | Delta, append-only | (`place_key`, `_source_file`) | raw columns as STRING + `_source_file`, `_ingested_at`. Idempotent: skip files already ingested |
| `silver_shops` | Delta, overwrite per build | `place_key` | schema 3.3, with proper types (rating DOUBLE, reviews INT, lat/lon DOUBLE) |
| `silver_shops_excluded` | Delta, overwrite | `place_key` | |
| `gold_province_summary` | Delta, overwrite | `province_code` | |
| `ref_population_province` | Delta | `province_iso` | from DOPA CSV |
| `ref_chains`, `ref_overrides` | Delta *or* stay in git | | ask: who edits them, analysts in Databricks or developers in git? |
| geo boundaries | GeoJSON files in git or a Volume | | 17 MB, static; shapely reads them on the driver |

**Compute:** about 54k rows, so the build runs comfortably in pandas on one node (single-user or job cluster, or serverless). Do not rewrite it in Spark SQL; chain detection needs the whole dataset at once, and shapely point-in-polygon on the driver is fast enough. Use Spark only to read/write Delta (`spark.table(...).toPandas()` / `spark.createDataFrame(df).write...`).

**Packaging:** use a Databricks Asset Bundle (`databricks.yml`) with one job of three tasks, deployed from GitLab CI with `databricks bundle deploy -t <target>`. Package `scripts/` as a small wheel or run them as Python file tasks.

---

## 5. Refactor needed in `scripts/build.py`

Today `build.py` mixes I/O and logic, using hard-coded repo paths (`ROOT`, `RAW`, `PROC`, `GEO`, `CONFIG`, `TEMPLATE`). Split it, keeping behaviour identical:

1. **`core` (pure functions, no file paths):** `clean`, `num`, `seeded_rng`, `Geo` (constructed from already-loaded GeoJSON dicts), `place`, `hours_summary`, `classify` (already pure apart from `config_dir`; give it the chains/overrides lists directly), the province summary, and the payload builder.
2. **I/O adapters:**
   - `local`: today's behaviour (CSV in → CSV + `index.html` out). Keep it working; it is the reference for testing and for offline use.
   - `databricks`: read bronze/ref tables, write silver/gold tables, and write `index.html` to a Volume path.
3. **`render_html(payload, template, vendor_css) -> str`:** the template inlining step, shared by both adapters.

Keep the CLI `python scripts/build.py` working locally with no Databricks dependency. Import `pyspark`/`databricks` only inside the adapter.

---

## 6. GitLab migration steps

1. **Repo move.**
   - Create the GitLab project and push the full history: `git remote add gitlab <url>` then `git push gitlab --all && git push gitlab --tags`.
   - Check the GitLab file size and repo size limits. Today's history contains 16–41 MB files (`index.html`, the CSVs, and the conflict-marker versions from merge commit `a4ff6fa`).
   - If the limits are a problem, make a fresh repo without the data/build-output history, or use `git filter-repo` to strip `data/raw/gmaps/*.csv`, `data/processed/*`, `index.html` and `dist/` once those live in Databricks. Ask before rewriting history.
2. **Stop committing generated data.** After Databricks holds the data, add `data/processed/`, `index.html` and `dist/` to `.gitignore`. Keep the raw scrape CSVs out of git too, since the Volume becomes the source of truth.
3. **`.gitlab-ci.yml`:**
   - `test`: `pip install -r requirements.txt`, `python scripts/make_demo_data.py && python scripts/build.py` (smoke test on demo data, no network). Add unit tests for `classify` and the merge rule (section 7).
   - `deploy`: `databricks bundle validate/deploy` on `main`, using CI variables `DATABRICKS_HOST` and `DATABRICKS_TOKEN` (or OAuth M2M service principal: preferred).
   - `pages` (if GitLab Pages is available internally): download `index.html` from the Volume (or build it in CI from the gold/silver tables) into `public/`.
4. **Remove GitHub-specific bits:** the README mentions GitHub Pages and claude.ai Artifacts; `dist/artifact.html` + `dist/subdistricts.json` exist only for claude.ai and can be dropped from the internal build (delete `OUT_ARTIFACT`/`OUT_SUB` writing, or keep behind a flag).
5. **`.bat` line endings:** keep `.gitattributes` (`*.bat text eol=crlf`). A previous merge on Windows converted it to LF and broke it.

### External URLs the page loads (likely blocked or disallowed on the Michelin network)

`src/template.html` fetches at runtime:

- `cdnjs.cloudflare.com`: Leaflet 1.9.4, leaflet.markercluster 1.5.3 (`template.html:521-522`)
- `cdn.jsdelivr.net`: maplibre-gl 5.24.0, @maplibre/maplibre-gl-leaflet 0.1.4 (lazy, `template.html:926-927`)
- `tiles.openfreemap.org`: street/light vector basemap (OpenMapTiles schema, no key)
- `server.arcgisonline.com`: Esri satellite imagery

The page already degrades: if a basemap can't load it isn't offered, and "Plain" (vector boundaries only) always works. **But Leaflet itself is required.** For internal hosting, vendor the JS files into `vendor/` and inline them at build like the CSS. Ask IT whether OpenFreeMap/Esri tiles are allowed or whether an internal tile server exists.

---

## 7. Acceptance checks (current numbers to reproduce)

Run the old local build and the new pipeline on the same input (`gmaps_shops_2026-11-17.csv` + current config) and compare:

| Check | Expected |
|---|---|
| raw rows read | 53,893 (53,892 unique `place_key` after merge) |
| shops on map (`silver_shops`) | **34,470** |
| by category | traditional 22,124 · showroom 7,137 · parts 4,706 · retail 503 |
| excluded | 19,059 |
| dropped closed / outside Thailand | 356 / 7 |
| provinces covered | 77 |
| shops with phone | 77.3% |
| shops with review count > 0 | 18.0% (known gap, section 8) |
| `location_precision` | all `exact` for this file |

Also check: `silver_shops` equals `shops.csv` row for row on `place_key, category, showroom_brand, is_chain, province_th, district_code, subdistrict_code` (sort both by `place_key` and diff). The new `index.html` opens with no console errors and shows the same KPI totals.

Unit tests worth adding (none exist yet):
- merge: a later empty value keeps the earlier value; a later non-empty value wins; ordering is by file name.
- classify: car dealer "ฮอนด้า ออโตโมบิล" → excluded; a Yamaha dealer with a car category → showroom; a used-bike dealer → showroom "Used / multi-brand"; generic names like "ร้านซ่อมมอเตอร์ไซค์" are never chains.
- `normalize_hours` / `hours_summary`: Thai table text, English 12h, split shifts, 24 ชม., closed days.

---

## 8. Known state and open items (carry these over)

- **Review counts:** only 18% of shops have them, because the first ~47 provinces were scraped before a headless-browser fix. Fix: run the scraper on the PC with `scraper\run_until_done.bat --fetch-details` (opens each shop page, about 34k pages, ~10–13 h), or `--refresh-reviews` (re-searches districts lacking counts). Upload the resulting `_details` / `_reviews` file to the Volume; the merge rule folds it in.
- **Opening hours:** code is done (`--fetch-details`, `normalize_hours`), but it has only been tested on mock pages, never against live Google. Expect selector fixes on first real run. `hours` is empty for all shops today.
- **Retail chain auto-detection is noisy** (name patterns like "ป เจริญยนต์" in many districts). The business should supply a known-chain list in `chains.csv`.
- **Open business decisions:** include car-tyre shops (2,538 currently classified 2W)? Split used-bike dealers (1,984 in Showroom) into their own category? Owner: Michelin Thailand 2W team.
- **Scraper operation:** `--workers 3` default; `--shard K/N` to split across PCs; exit code 0 = done, 2 = not finished (retry), 130 = Ctrl+C. Blocks trigger a cooldown that grows with repeats. Corporate PCs: use `.\.venv\Scripts\python.exe` directly (PowerShell execution policy blocks `activate`), and `--browser msedge` (Playwright's own browser download is blocked on the corporate network).

---

## 9. Questions to ask the human before starting

1. GitLab URL, group/namespace and project name. Is GitLab Pages available, and who may view it (internal only)?
2. Databricks workspace URL, Unity Catalog catalog + schema to use, and who owns them. Service principal for CI, or personal token for now?
3. Where should the map be hosted internally: GitLab Pages, a Databricks App, or a file on a Volume/SharePoint?
4. Who edits `chains.csv` / `overrides.csv` after migration: developers in git or analysts in a Databricks table?
5. Keep git history (with large files) or start a clean repo?
6. Are external tile servers (OpenFreeMap, Esri) and CDNs allowed on the internal network?
7. **Compliance:** storing scraped Google Maps data (business names, phones, addresses) in a corporate platform may be restricted by Google's Terms of Service and internal data policy (PDPA review for phone numbers). Confirm with the data owner / legal that this is approved before loading the data into shared Databricks tables. Note the data licences that must travel with the data: OpenGISData-Thailand boundaries and thai-auto-data DOPA population are CC BY 4.0 (attribution is shown on the map).

---

## 10. Quick reference: commands today

```bat
:: Windows PC, repo root, venv already created
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
scraper\run_until_done.bat                              :: full country, resumes, retries until done
scraper\run_until_done.bat --fetch-details              :: hours + review counts for shops already on the map
scraper\run_until_done.bat --provinces เชียงใหม่ ลำพูน   :: subset
.\.venv\Scripts\python.exe scripts\build.py            :: rebuild data/processed + index.html
```

Python ≥3.10 (uses `X | None` types). Dependencies: `pandas>=2.0`, `shapely>=2.0`, `openpyxl>=3.1`, `playwright>=1.40` (scraper only; the Databricks job does not need Playwright).
