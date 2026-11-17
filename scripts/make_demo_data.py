#!/usr/bin/env python3
"""Write a SYNTHETIC demo dataset in the scraper's CSV format.

The shops are made up ("[DEMO] …" names, no real phone numbers) and placed at
random inside real sub-districts, roughly in proportion to province
population. It exists only so the map can be built and reviewed before the
real Google Maps scrape is done. build.py uses it only when
data/raw/gmaps/ has no gmaps_shops_*.csv, and the page then shows a DEMO banner.

Usage: python3 scripts/make_demo_data.py
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

from shapely.geometry import Point, shape

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "raw" / "demo" / "demo_shops.csv"
N = 4000

FIELDS = ["place_key", "name", "gmaps_category", "rating", "reviews", "phone", "address", "lat", "lon",
          "website", "gmaps_url", "status", "keyword", "query_province", "query_district",
          "query_subdistrict", "detail_scraped", "scraped_at"]

KINDS = [  # weight, name template, Google category
    (58, "[DEMO] ร้านซ่อมมอเตอร์ไซค์ตัวอย่าง {n}", "ร้านซ่อมรถจักรยานยนต์"),
    (8, "[DEMO] ร้านยางมอเตอร์ไซค์ตัวอย่าง {n}", "ร้านซ่อมรถจักรยานยนต์"),
    (16, "[DEMO] ร้านอะไหล่ตัวอย่าง {n}", "ร้านขายอะไหล่รถจักรยานยนต์"),
    (8, "[DEMO] เครือข่ายตัวอย่าง {c} สาขา {n}", "ร้านซ่อมรถจักรยานยนต์"),
    (10, "[DEMO] {b} ตัวแทนจำหน่ายตัวอย่าง {n}", "ตัวแทนจำหน่ายรถจักรยานยนต์"),
]
SHOWROOM_BRANDS = [("Honda", 60), ("Yamaha", 25), ("Suzuki", 5), ("Kawasaki", 4), ("GPX", 4), ("Vespa", 2)]
CHAINS = ["A", "B", "C", "D"]


def main():
    rng = random.Random(2026)
    pop = {r["province_iso"][3:]: int(r["population"]) for r in csv.DictReader(open(ROOT / "data/raw/demand/population_province_dopa.csv", encoding="utf-8"))}
    subs = json.load(open(ROOT / "data/geo/subdistricts.geojson", encoding="utf-8"))["features"]
    by_prov = {}
    for f in subs:
        by_prov.setdefault(f["properties"]["pro_code"], []).append(f)
    codes = sorted(by_prov)
    weights = [pop.get(c, 0) ** 1.1 for c in codes]  # cities a bit denser than population alone
    kinds = [k for k in KINDS for _ in range(k[0])]
    brands = [b for b, w in SHOWROOM_BRANDS for _ in range(w)]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for i in range(1, N + 1):
            pc = rng.choices(codes, weights)[0]
            f = rng.choice(by_prov[pc])
            p, g = f["properties"], shape(f["geometry"])
            minx, miny, maxx, maxy = g.bounds
            for _ in range(200):
                x, y = rng.uniform(minx, maxx), rng.uniform(miny, maxy)
                if g.contains(Point(x, y)):
                    break
            _, tpl, cat = rng.choice(kinds)
            name = tpl.format(n=f"{i:04d}", b=rng.choice(brands), c=rng.choice(CHAINS))
            reviews = 0 if rng.random() < 0.18 else int(rng.lognormvariate(2.6, 1.3))
            if "ตัวแทนจำหน่าย" in name:
                reviews = int(reviews * 4 + 20)
            bkk = p["pro_th"] == "กรุงเทพมหานคร"
            w.writerow(dict(
                place_key=f"DEMO-{i:05d}", name=name, gmaps_category=cat,
                rating=round(min(5.0, max(2.5, rng.gauss(4.4, 0.45))), 1) if reviews else "",
                reviews=reviews or "", phone="" if rng.random() < 0.25 else "0X-XXXX-XXXX (demo)",
                address=f"{'แขวง' if bkk else 'ตำบล'}{p['tam_th']} {'เขต' if bkk else 'อำเภอ'}{p['amp_th']} {p['pro_th']}",
                lat=round(y, 6), lon=round(x, 6), website="", gmaps_url="", status="open",
                keyword="demo", query_province=p["pro_th"], query_district=p["amp_th"], query_subdistrict="",
                detail_scraped=0, scraped_at="2026-11-17T00:00:00"))
    print(f"Wrote {OUT.relative_to(ROOT)} ({N} synthetic shops)")


if __name__ == "__main__":
    main()
