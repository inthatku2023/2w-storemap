# Thailand 2W Shop Map

Interactive map of motorcycle shops in Thailand using previously collected Google Maps data.
The map is intended to illustrate the importance of a shop's online presence; it does not
reproduce Google Maps search results or ranking.

## Find nearby shops

1. Choose a radius and select **Place pin on map**, then click the map.
2. The map and shop list show only matching shops within that radius. Change the radius or
   place another pin to update the results; **Clear pin** removes the radius filter.
3. Rated shops are ordered by `0.5 × (rating / 5) + 0.5 × (1 − distance / radius)`,
   descending. Shops without a valid rating come last, ordered by distance. Distance is
   straight-line distance, not driving distance or travel time. Ratings are snapshots and
   review counts do not affect the score. This is not Google's ranking algorithm.

Only shops with exact GPS coordinates are included in radius searches: approximate pins are
artificially placed within an administrative area and cannot establish actual distance.
The other filters still apply. Population-based metrics and coverage gaps are hidden while
a radius is active because administrative populations do not describe the selected circle.

Shop types are no longer assigned or displayed. The original Google category remains available
as source information. Existing relevance rules still exclude unrelated search results, and
permanently closed shops and locations outside Thailand remain excluded.

## Build from existing data

The existing files in `data/raw/gmaps/` are merged by place key; non-empty fields from newer
files take precedence. No new scraping is required.

```powershell
pip install -r requirements.txt
$env:PYTHONUTF8 = "1"
python scripts\build.py
```

The build produces `index.html`, `dist/artifact.html`, `dist/subdistricts.json`, and CSVs in
`data/processed/`. `index.html` embeds the map data and can be served as a static page.
Leaflet, base maps and fonts use external services, so network access may be required.
Opening hours from existing input, when available, are shown in shop popups and the Excel copy.

## Sources and limitations

- Shop names, locations, ratings and reviews were previously scraped from Google Maps; they
  reflect the collection date, not live data. Confirm applicable Google terms and permissions
  before further use, redistribution or deployment.
- Province population: Department of Provincial Administration, via thai-auto-data (CC BY 4.0).
- Administrative boundaries: OpenGISData-Thailand (CC BY 4.0).
- Some original search results have approximate positions. The map identifies them as
  approximate outside radius searches. Data may be incomplete or out of date.
- The legacy scraper remains in the repository for reference and is not run by the build.

## Files

- `src/template.html`: map interface and client-side filtering/ranking.
- `scripts/build.py`: merges the existing input and builds the static map.
- `scripts/classify.py`: legacy rules, including the relevance filter used by the build.
- `data/raw/gmaps/`: previously collected input data.
- `data/processed/shops.csv`: shop data for Excel; no assigned shop type.
- `data/processed/province_summary.csv`: totals and people per shop by province.
