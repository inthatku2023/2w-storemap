#!/usr/bin/env python3
"""Build the Thailand motorcycle-shop map.

Reads the Google Maps scrape (data/raw/gmaps/gmaps_shops_*.csv, all files
merged, newest wins per place), assigns every shop to its province / district /
sub-district by GPS, classifies it (traditional / retail / parts / showroom, see
scripts/classify.py) and writes:

  data/processed/shops.csv      one row per shop on the map (open in Excel)
  data/processed/excluded.csv   search results dropped as not motorcycle-related
  data/processed/province_summary.csv   shops per category + people per shop
  index.html                    self-contained interactive map (GitHub Pages)
  dist/artifact.html + dist/subdistricts.json   claude.ai Artifact version

With no scrape file yet it falls back to the synthetic demo set
(data/raw/demo/, made by scripts/make_demo_data.py) and the page says DEMO.

Usage:  python3 scripts/build.py
Needs:  pandas, shapely
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sys
from pathlib import Path

import pandas as pd
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from classify import BRANDS, CATEGORIES, classify  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
GEO = ROOT / "data" / "geo"
CONFIG = ROOT / "data" / "config"
PROC = ROOT / "data" / "processed"
TEMPLATE = ROOT / "src" / "template.html"
OUT_HTML = ROOT / "index.html"
OUT_ARTIFACT = ROOT / "dist" / "artifact.html"
OUT_SUB = ROOT / "dist" / "subdistricts.json"

BKK_VICINITY = {"กรุงเทพมหานคร", "นนทบุรี", "ปทุมธานี", "สมุทรปราการ", "สมุทรสาคร", "นครปฐม"}
REGIONS = [
    ("BKK", "Bangkok & Vicinity", "กรุงเทพฯ และปริมณฑล"),
    ("C", "Central", "ภาคกลาง"),
    ("N", "Northern", "ภาคเหนือ"),
    ("NE", "Northeastern", "ภาคตะวันออกเฉียงเหนือ"),
    ("E", "Eastern", "ภาคตะวันออก"),
    ("W", "Western", "ภาคตะวันตก"),
    ("S", "Southern", "ภาคใต้"),
]
ROYIN_TO_KEY = {"Central": "C", "North": "N", "Northeast": "NE", "East": "E", "West": "W", "South": "S"}
PRECISION = ["exact", "subdistrict", "district", "province"]
ICON = re.compile("[\ue000-\uf8ff]")
SHOWROOM_BRANDS = [b for b, _ in BRANDS] + ["Used / multi-brand", "Other"]


# --------------------------------------------------------------------------- utils
def clean(v) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    s = ICON.sub("", str(v)).strip()  # Google icon-font glyphs scraped from cards show as ▯
    return "" if s in {"-", "nan", "None"} else s


def num(v):
    s = clean(v).replace(",", "")
    try:
        return float(s) if s else None
    except ValueError:
        return None


def seeded_rng(*parts) -> random.Random:
    return random.Random(int(hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12], 16))


# --------------------------------------------------------------------------- geo
class Geo:
    def __init__(self):
        prov_fc = json.load(open(GEO / "provinces.geojson", encoding="utf-8"))
        dist_fc = json.load(open(GEO / "districts.geojson", encoding="utf-8"))
        sub_fc = json.load(open(GEO / "subdistricts.geojson", encoding="utf-8"))
        self.provinces = {}
        for f in prov_fc["features"]:
            p = f["properties"]
            region = "BKK" if p["pro_th"] in BKK_VICINITY else ROYIN_TO_KEY[p["reg_royin"]]
            self.provinces[p["pro_th"]] = dict(code=p["pro_code"], th=p["pro_th"], en=p["pro_en"], region=region, geom=shape(f["geometry"]))
        self.by_code = {p["code"]: p for p in self.provinces.values()}
        self.districts, self.dist_code, self.dist_feats = {}, {}, dist_fc["features"]
        for f in self.dist_feats:
            p = f["properties"]
            self.districts.setdefault(p["pro_th"], {})[p["amp_th"]] = shape(f["geometry"])
            self.dist_code[(p["pro_th"], p["amp_th"])] = p["amp_code"]
        self.tambons, self.tam = {}, {}
        for f in sub_fc["features"]:
            p = f["properties"]
            self.tam[p["tam_code"]] = dict(th=p["tam_th"], en=p["tam_en"], amp=p["amp_code"], amp_th=p["amp_th"],
                                           pro_th=p["pro_th"], geom=shape(f["geometry"]))
            self.tambons.setdefault((p["pro_th"], p["amp_th"]), {})[p["tam_th"]] = p["tam_code"]
        self._codes = list(self.tam)
        self._tree = STRtree([self.tam[c]["geom"] for c in self._codes])

    def locate(self, lon, lat):
        pt = Point(lon, lat)
        hit = self._tree.query(pt, predicate="intersects")
        if len(hit):
            return self._codes[hit[0]]
        i = self._tree.nearest(pt)
        if i is not None and self.tam[self._codes[i]]["geom"].distance(pt) < 0.01:
            return self._codes[i]
        return None


ADDR_TAM = re.compile(r"(?:ตำบล|ต\.|แขวง)\s*([^\s\d,]+)")


def point_in(geom, rng, near=None, radius=None):
    area = geom
    if near is not None and radius:
        inter = geom.intersection(Point(near).buffer(radius))
        if not inter.is_empty and inter.area > 0:
            area = inter
    minx, miny, maxx, maxy = area.bounds
    for _ in range(500):
        x, y = rng.uniform(minx, maxx), rng.uniform(miny, maxy)
        if area.contains(Point(x, y)):
            return y, x
    rp = area.representative_point()
    return rp.y, rp.x


def scatter(geom, rng, share=0.3):
    c = geom.representative_point()
    return point_in(geom, rng, (c.x, c.y), max(0.004, math.sqrt(geom.area) * share))


# --------------------------------------------------------------------------- load
def load_scrape():
    files = sorted(f for f in (RAW / "gmaps").glob("gmaps_shops_*.csv"))
    demo = False
    if not files:
        files = [RAW / "demo" / "demo_shops.csv"]
        demo = True
        if not files[0].exists():
            sys.exit("No scrape file in data/raw/gmaps/ and no demo file. Run scraper/scrape_gmaps.py "
                     "or scripts/make_demo_data.py first.")
    rows = {}
    for f in files:  # sorted by date in the file name, so later files overwrite earlier ones
        df = pd.read_csv(f, dtype=str, encoding="utf-8-sig").fillna("")
        for r in df.to_dict("records"):
            k = clean(r.get("place_key"))
            if k and clean(r.get("name")):
                r["source_file"] = f.name
                # field by field: a later file's value wins, but an empty value never erases an earlier one
                rows[k] = {**rows[k], **{c: v for c, v in r.items() if clean(v)}} if k in rows else r
        print(f"  {len(df):>6} rows ← {f.relative_to(ROOT)}")
    as_of = max((re.search(r"\d{4}-\d{2}-\d{2}", f.name) or [""])[0] for f in files) if not demo else ""
    return list(rows.values()), demo, as_of, [f.name for f in files]


def place(rows, geo: Geo):
    kept, dropped = [], dict(closed=0, outside=0)
    for r in rows:
        if clean(r.get("status")) == "closed_permanently":
            dropped["closed"] += 1
            continue
        lat, lon = num(r.get("lat")), num(r.get("lon"))
        r.update(lat=lat, lon=lon, tam_code="", tambon="", amp_code="", district="", province="")
        code = geo.locate(lon, lat) if lat is not None and lon is not None else None
        if code:
            t = geo.tam[code]
            r.update(precision="exact", tam_code=code, tambon=t["th"], amp_code=t["amp"], district=t["amp_th"], province=t["pro_th"])
        elif lat is not None:
            dropped["outside"] += 1  # GPS outside Thailand (search spill-over across the border)
            continue
        else:
            # No GPS: fall back to the searched area, refined by the ตำบล in the address
            prov, dist = clean(r.get("query_province")), clean(r.get("query_district"))
            if prov not in geo.provinces:
                dropped["outside"] += 1
                continue
            rng = seeded_rng(r["place_key"])
            known = geo.tambons.get((prov, dist), {})
            tam = next((known[t] for t in ADDR_TAM.findall(clean(r.get("address"))) + [clean(r.get("query_subdistrict"))] if t in known), None)
            if tam:
                t = geo.tam[tam]
                r["lat"], r["lon"] = scatter(t["geom"], rng, 0.35)
                r.update(precision="subdistrict", tam_code=tam, tambon=t["th"], amp_code=t["amp"], district=dist, province=prov)
            elif dist in geo.districts.get(prov, {}):
                r["lat"], r["lon"] = scatter(geo.districts[prov][dist], rng, 0.25)
                r.update(precision="district", amp_code=geo.dist_code[(prov, dist)], district=dist, province=prov)
            else:
                r["lat"], r["lon"] = scatter(geo.provinces[prov]["geom"], rng, 0.25)
                r.update(precision="province", province=prov)
        r["region"] = geo.provinces[r["province"]]["region"]
        kept.append(r)
    return kept, dropped


def load_population(geo: Geo):
    pop = pd.read_csv(RAW / "demand" / "population_province_dopa.csv", dtype=str)
    prov = {r["province_iso"][3:]: int(r["population"]) for _, r in pop.iterrows()}
    missing = {p["code"] for p in geo.provinces.values()} - set(prov)
    if missing:
        sys.exit(f"population file is missing provinces {sorted(missing)}")
    dist = {}
    for path in sorted((RAW / "demand").glob("district_population*.csv")):
        if "TEMPLATE" not in path.name.upper():
            for _, r in pd.read_csv(path, dtype={"amp_code": str}).iterrows():
                if pd.notna(r.get("population")):
                    dist[str(r["amp_code"]).zfill(4)] = int(r["population"])
    return dict(asOf=pop["as_of"].iloc[0], prov=prov, dist=dist)


# --------------------------------------------------------------------------- emit
def round_geom(gi, nd=3):
    def rc(c):
        return [round(c[0], nd), round(c[1], nd)] if isinstance(c[0], (float, int)) else [rc(x) for x in c]
    return dict(type=gi["type"], coordinates=rc(gi["coordinates"]))


def label_point(g):
    p = g.representative_point()
    return [round(p.y, 4), round(p.x, 4)]


def province_geojson(geo):
    return dict(type="FeatureCollection", features=[dict(type="Feature", properties=dict(th=p["th"], en=p["en"], r=p["region"], c=p["code"]),
                geometry=round_geom(p["geom"].simplify(0.006, preserve_topology=True).__geo_interface__)) for p in geo.provinces.values()])


def district_geojson(geo):
    feats = []
    for f in geo.dist_feats:
        p, full = f["properties"], shape(f["geometry"])
        feats.append(dict(type="Feature", properties=dict(th=p["amp_th"], en=p["amp_en"], c=p["pro_code"], a=p["amp_code"], lp=label_point(full)),
                          geometry=round_geom(full.simplify(0.004, preserve_topology=True).__geo_interface__)))
    return dict(type="FeatureCollection", features=feats)


def subdistrict_geojson(geo):
    return dict(type="FeatureCollection", features=[dict(type="Feature", properties=dict(t=c, th=t["th"], en=t["en"], a=t["amp"], lp=label_point(t["geom"])),
                geometry=round_geom(t["geom"].simplify(0.0012, preserve_topology=True).__geo_interface__, 4)) for c, t in geo.tam.items()])


def region_outlines(geo):
    feats = []
    for key, *_ in REGIONS:
        g = unary_union([p["geom"].buffer(0.002) for p in geo.provinces.values() if p["region"] == key]).buffer(-0.002).simplify(0.008, preserve_topology=True)
        feats.append(dict(type="Feature", properties=dict(r=key), geometry=round_geom(g.__geo_interface__)))
    return dict(type="FeatureCollection", features=feats)


WEEK = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]


def hours_summary(h: str) -> tuple[str, int]:
    """'จ 08:00–18:00; …; อา ปิด' → ('จ–ส 08:00–18:00 · อา ปิด', 6 open days). Consecutive days with the same
    hours are grouped."""
    days = {}
    for part in (h or "").split(";"):
        part = part.strip()
        for d in sorted(WEEK, key=len, reverse=True):
            if part.startswith(d + " "):
                days[d] = part[len(d) + 1:].strip()
                break
    if len(days) < 5:
        return "", 0
    groups = []
    for d in WEEK:
        v = days.get(d, "?")
        if groups and groups[-1][1] == v:
            groups[-1][0].append(d)
        else:
            groups.append(([d], v))
    text = " · ".join(f"{g[0]}{'–' + g[-1] if len(g) > 1 else ''} {v}" for g, v in groups)
    return text, sum(1 for v in days.values() if v != "ปิด")


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def main():
    print("Loading Google Maps scrape…")
    raw, demo, as_of, files = load_scrape()
    geo = Geo()
    rows, dropped = place(raw, geo)
    info = classify(rows, CONFIG)
    excluded = [r for r in rows if r["category"] == "excluded"]
    rows = [r for r in rows if r["category"] != "excluded"]
    pop = load_population(geo)
    reg_en = {k: en for k, en, _ in REGIONS}

    print(f"\n{len(raw)} places read → {len(rows)} on the map "
          f"({len(excluded)} not motorcycle-related, {dropped['closed']} permanently closed, {dropped['outside']} outside Thailand)")
    for c in CATEGORIES:
        print(f"  {c:<12} {sum(r['category'] == c for r in rows):>6}")
    if info["chains"]:
        print("\nAuto-detected chains (name stem → districts). Check these; edit data/config/chains.csv / overrides.csv:")
        for s, n in info["chains"][:25]:
            print(f"  {n:>4}  {s}")

    PROC.mkdir(parents=True, exist_ok=True)

    def out_row(r):
        p = geo.provinces[r["province"]]
        return {"category": r["category"], "category_reason": r["category_reason"], "showroom_brand": r["showroom_brand"],
                "is_chain": r["is_chain"], "chain_name": r["chain_name"], "name": r["name"],
                "gmaps_category": clean(r.get("gmaps_category")), "rating": num(r.get("rating")), "reviews": int(num(r.get("reviews")) or 0),
                "phone": clean(r.get("phone")), "website": clean(r.get("website")), "address": clean(r.get("address")),
                "region": reg_en[r["region"]], "province_th": p["th"], "province_en": p["en"], "district_th": r["district"],
                "subdistrict_th": r["tambon"], "district_code": r["amp_code"], "subdistrict_code": r["tam_code"],
                "lat": round(r["lat"], 6), "lon": round(r["lon"], 6), "location_precision": r["precision"],
                "hours": clean(r.get("hours")), "hours_summary": hours_summary(clean(r.get("hours")))[0],
                "open_days_per_week": hours_summary(clean(r.get("hours")))[1] or "",
                "gmaps_url": clean(r.get("gmaps_url")), "place_key": r["place_key"], "source_file": r["source_file"]}
    df = pd.DataFrame([out_row(r) for r in rows])
    df.to_csv(PROC / "shops.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([{k: clean(r.get(k)) for k in ("place_key", "name", "gmaps_category", "address", "query_province", "query_district", "category_reason", "gmaps_url")}
                  for r in excluded]).to_csv(PROC / "excluded.csv", index=False, encoding="utf-8-sig")

    summ = []
    piv = df.pivot_table(index="province_th", columns="category", values="place_key", aggfunc="count").fillna(0).astype(int) if len(df) else pd.DataFrame()
    for p in sorted(geo.provinces.values(), key=lambda p: p["code"]):
        n = {c: int(piv.loc[p["th"], c]) if p["th"] in piv.index and c in piv.columns else 0 for c in CATEGORIES}
        tot = sum(n.values())
        summ.append({"province_code": p["code"], "province_th": p["th"], "province_en": p["en"], "region": reg_en[p["region"]],
                     **{f"shops_{c}": n[c] for c in CATEGORIES}, "shops_total": tot, "population": pop["prov"][p["code"]],
                     "people_per_shop": round(pop["prov"][p["code"]] / tot) if tot else None})
    pd.DataFrame(summ).to_csv(PROC / "province_summary.csv", index=False, encoding="utf-8-sig")

    # ---- compact payload for the page
    prov_codes = {p["th"]: p["code"] for p in geo.provinces.values()}
    # Compact: Google category as an index into a list, and the place id instead of the long place URL
    # (the page rebuilds the link). This halves the page size.
    gcats = sorted({clean(r.get("gmaps_category")) for r in rows})
    gidx = {c: i for i, c in enumerate(gcats)}

    def link(r):
        k = r["place_key"]
        return k if k.startswith("ChIJ") else clean(r.get("gmaps_url"))
    shops = [[
        CATEGORIES.index(r["category"]), r["name"], gidx[clean(r.get("gmaps_category"))],
        num(r.get("rating")), int(num(r.get("reviews")) or 0), clean(r.get("phone")), clean(r.get("address")),
        prov_codes[r["province"]], r["district"], r["amp_code"], r["tam_code"], r["tambon"],
        round(r["lat"], 5), round(r["lon"], 5), PRECISION.index(r["precision"]), link(r),
        1 if r["is_chain"] else 0, r["chain_name"], SHOWROOM_BRANDS.index(r["showroom_brand"]) if r["showroom_brand"] else -1,
        clean(r.get("website")), hours_summary(clean(r.get("hours")))[0],
    ] for r in rows]
    quality = {}
    for r in rows:
        q = quality.setdefault(r["category"], dict(n=0, exact=0, approx=0, phone=0, rated=0))
        q["n"] += 1
        q["exact" if r["precision"] == "exact" else "approx"] += 1
        q["phone"] += bool(clean(r.get("phone")))
        q["rated"] += bool(num(r.get("reviews")))
    payload = dict(
        demo=demo, asOf=as_of, files=files, cats=CATEGORIES, brands=SHOWROOM_BRANDS, gcats=gcats,
        regions=[dict(k=k, en=en, th=th) for k, en, th in REGIONS],
        provinces=province_geojson(geo), regionOutlines=region_outlines(geo), districts=district_geojson(geo),
        shops=shops, quality=quality, dropped=dict(dropped, excluded=len(excluded), read=len(raw)), pop=pop,
    )
    sub = dumps(subdistrict_geojson(geo))
    html = TEMPLATE.read_text(encoding="utf-8")
    for tag, path in [("/*__LEAFLET_CSS__*/", ROOT / "vendor" / "leaflet-1.9.4.css"), ("/*__CLUSTER_CSS__*/", ROOT / "vendor" / "markercluster-1.5.3.css"),
                      ("/*__MAPLIBRE_CSS__*/", ROOT / "vendor" / "maplibre-gl-5.24.0.css")]:
        html = html.replace(tag, path.read_text(encoding="utf-8"))
    html = html.replace("/*__DATA__*/null", dumps(payload).replace("</", "<\\/"))
    OUT_ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    OUT_ARTIFACT.write_text(html, encoding="utf-8")
    OUT_SUB.write_text(sub, encoding="utf-8")
    OUT_HTML.write_text('<!doctype html>\n<html lang="th">\n<head>\n<meta charset="utf-8">\n'
                        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
                        '<style>body{margin:0}[hidden]{display:none!important}</style>\n</head>\n<body>\n'
                        + html.replace("/*__SUB__*/null", sub.replace("</", "<\\/")) + "\n</body>\n</html>\n", encoding="utf-8")
    print(f"\nWrote data/processed/shops.csv ({len(df)} rows), index.html ({OUT_HTML.stat().st_size / 1e6:.2f} MB), "
          f"dist/artifact.html ({OUT_ARTIFACT.stat().st_size / 1e6:.2f} MB)" + ("   [DEMO DATA]" if demo else ""))


if __name__ == "__main__":
    main()
