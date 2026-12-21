#!/usr/bin/env python3
"""Scrape motorcycle shops in Thailand from Google Maps (run on your own PC).

For every district (อำเภอ / เขต, 928 in total) and every keyword it opens a
Google Maps search, scrolls the result list to the end and records each place:

    name, Google category, rating, review count, phone, address, lat/lon,
    website, Google Maps link, open/closed status

Results are appended to data/raw/gmaps/gmaps_shops_<date>.csv as it goes, and
finished searches are remembered in a .progress file, so you can stop (Ctrl+C)
and re-run the same command to resume.

Setup (once):
    pip install -r requirements.txt
No browser download is needed: the scraper drives the Microsoft Edge or Google
Chrome already installed on the PC (--browser auto tries Edge, then Chrome,
then Playwright's own Chromium if `python -m playwright install chromium` worked).

Try it on one province first:
    python scraper/scrape_gmaps.py --provinces "นครนายก" --show

Whole country (leave it running; Ctrl+C and re-run the same command to resume):
    python scraper/scrape_gmaps.py --workers 3

Faster: split the districts over several PCs / networks (each writes its own
file, build.py merges them):
    PC 1:  python scraper/scrape_gmaps.py --workers 3 --shard 1/3
    PC 2:  python scraper/scrape_gmaps.py --workers 3 --shard 2/3
    PC 3:  python scraper/scrape_gmaps.py --workers 3 --shard 3/3

Then build the map:
    python scripts/build.py

Notes
- Google caps each search at ~120 results. When a district hits the cap the
  scraper re-runs that keyword per sub-district (ตำบล/แขวง) to get the rest.
- `--details missing` (default) opens a place page only when the list card has
  no phone number or no category. `--details all` opens every place (slow, most complete);
  `--details none` uses list cards only (fastest).
- Be polite: keep the default delays. Scraping Google Maps is against Google's
  Terms of Service; the official alternative is the Places API. Use the data
  for internal market analysis only.
- If Google changes its page layout and nothing is captured, run with
  `--show --debug` and send the files in scraper/debug/ to whoever maintains
  this script.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import json
import random
import re
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEO = ROOT / "data" / "geo"
OUT_DIR = ROOT / "data" / "raw" / "gmaps"
DEBUG_DIR = ROOT / "scraper" / "debug"

# Searches per district. Each one returns up to ~120 places; duplicates across
# keywords are merged by Google's place id.
KEYWORDS = [
    "ร้านซ่อมมอเตอร์ไซค์",
    "อะไหล่มอเตอร์ไซค์",
    "โชว์รูมรถจักรยานยนต์",
    "ร้านยางมอเตอร์ไซค์",
]

FIELDS = ["place_key", "name", "gmaps_category", "rating", "reviews", "phone", "address",
          "lat", "lon", "website", "gmaps_url", "status", "keyword", "query_province",
          "query_district", "query_subdistrict", "detail_scraped", "scraped_at", "hours"]

CAP = 110          # a search returning at least this many places is treated as capped
END_MARKERS = ["You've reached the end of the list", "คุณได้ดูถึงจุดสิ้นสุดของรายการแล้ว",
               "ถึงจุดสิ้นสุดของรายการแล้ว"]


def rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------- areas
def load_areas(provinces: list[str] | None, districts: list[str] | None):
    dist_fc = json.load(open(GEO / "districts.geojson", encoding="utf-8"))
    sub_fc = json.load(open(GEO / "subdistricts.geojson", encoding="utf-8"))
    subs: dict[str, list[str]] = {}
    for f in sub_fc["features"]:
        p = f["properties"]
        subs.setdefault(p["amp_code"], []).append(p["tam_th"])
    areas = []
    for f in dist_fc["features"]:
        p = f["properties"]
        if provinces and p["pro_th"] not in provinces and p["pro_en"] not in provinces:
            continue
        if districts and p["amp_th"] not in districts and p["amp_en"] not in districts:
            continue
        areas.append(dict(code=p["amp_code"], pro=p["pro_th"], amp=p["amp_th"],
                          subs=sorted(subs.get(p["amp_code"], []))))
    areas.sort(key=lambda a: a["code"])
    return areas


def query_text(kw: str, a: dict, tam: str | None = None) -> str:
    bkk = a["pro"] == "กรุงเทพมหานคร"
    amp = ("เขต" if bkk else "อำเภอ") + a["amp"]
    prov = a["pro"] if bkk else "จังหวัด" + a["pro"]
    if tam:
        return f"{kw} {'แขวง' if bkk else 'ตำบล'}{tam} {amp} {prov}"
    return f"{kw} {amp} {prov}"


# --------------------------------------------------------------------------- parsing
COORD = re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)")
AT_COORD = re.compile(r"@(-?\d+\.\d+),(-?\d+\.\d+)")
FID = re.compile(r"!1s(0x[0-9a-f]+:0x[0-9a-f]+)")
PID = re.compile(r"!19s(ChIJ[\w-]+)")
PHONE = re.compile(r"(?<!\d)(0\d{1,2}[\s-]?\d{3}[\s-]?\d{3,4}|\+66\s?\d{1,2}[\s-]?\d{3}[\s-]?\d{3,4})(?!\d)")


def place_key(url: str) -> str:
    m = PID.search(url) or FID.search(url)
    if m:
        return m.group(1)
    path = urllib.parse.urlparse(url).path
    return path.split("/data=")[0][-120:]


def coords(url: str):
    m = COORD.search(url) or AT_COORD.search(url)
    return (float(m.group(1)), float(m.group(2))) if m else (None, None)


def to_int(s) -> int | None:
    if s is None:
        return None
    s = str(s).replace(",", "").replace(" ", "").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(K|k|พัน|หมื่น)?", s)
    if not m:
        return None
    v = float(m.group(1))
    mult = {"K": 1000, "k": 1000, "พัน": 1000, "หมื่น": 10000}.get(m.group(2) or "", 1)
    return int(round(v * mult))


# Everything that reads the page lives in these two JS functions. They lean on
# stable hooks (role="feed", place links, aria-labels, data-item-id) rather
# than Google's generated class names.
JS_CARDS = r"""
() => {
  const feed = document.querySelector('div[role="feed"]');
  if (!feed) return [];
  const out = [];
  for (const a of feed.querySelectorAll('a[href*="/maps/place/"]')) {
    let card = a.parentElement;
    for (let i = 0; i < 3 && card && card.innerText.trim().length < 20; i++) card = card.parentElement;
    const text = card ? card.innerText : '';
    const star = card && card.querySelector('[role="img"][aria-label]');
    const labels = card ? [...card.querySelectorAll('[aria-label]')].map(e => e.getAttribute('aria-label')).filter(l => l && l !== a.getAttribute('aria-label')).join(' | ') : '';
    out.push({ href: a.href, name: a.getAttribute('aria-label') || '', text, star: star ? star.getAttribute('aria-label') : '', labels,
               html: card ? card.outerHTML.slice(0, 6000) : '' });
  }
  return out;
}
"""

JS_DETAIL = r"""
() => {
  const q = s => document.querySelector(s);
  const main = q('div[role="main"][aria-label]') || document;
  const h1 = main.querySelector('h1') || q('h1');
  const attr = (el, a) => el ? (el.getAttribute(a) || '') : '';
  const phoneBtn = main.querySelector('[data-item-id^="phone:tel:"]');
  const addrBtn = main.querySelector('[data-item-id="address"]');
  const web = main.querySelector('a[data-item-id="authority"]');
  const cat = main.querySelector('button[jsaction*="category"]');
  const star = main.querySelector('[role="img"][aria-label*="ดาว"], [role="img"][aria-label*="star"]');
  let reviews = '';
  for (const el of main.querySelectorAll('[aria-label]')) {
    const l = el.getAttribute('aria-label');
    if (/รีวิว|review/i.test(l) && /\d/.test(l)) { reviews = l; break; }
  }
  // Weekly opening hours: the hours table (one row per day), else an aria-label listing the days.
  const DAY = /^(วัน)?(อาทิตย์|จันทร์|อังคาร|พุธ|พฤหัสบดี|พฤหัส|ศุกร์|เสาร์)|^(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)/i;
  let hours = [];
  for (const tr of main.querySelectorAll('table tr')) {
    const cellText = c => { const lis = c.querySelectorAll('li'); return (lis.length ? [...lis].map(l => l.innerText).join(', ') : (c.innerText || c.getAttribute('aria-label') || '')).replace(/\s+/g, ' ').trim(); };
    const cells = [...tr.querySelectorAll('td, th')].map(cellText).filter(Boolean);
    if (cells.length >= 2 && DAY.test(cells[0])) hours.push(cells[0] + ': ' + cells.slice(1).join(', '));
  }
  if (!hours.length) {
    for (const el of main.querySelectorAll('[aria-label]')) {
      const l = el.getAttribute('aria-label') || '';
      const n = (l.match(/อาทิตย์|จันทร์|อังคาร|พุธ|พฤหัส|ศุกร์|เสาร์|Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday/gi) || []).length;
      if (n >= 5) { hours = l.split(/[;；]/).map(x => x.trim()).filter(x => DAY.test(x)); break; }
    }
  }
  return {
    hours: hours.join(' | '),
    name: h1 ? h1.innerText.trim() : '',
    phone: phoneBtn ? attr(phoneBtn, 'data-item-id').replace('phone:tel:', '') : '',
    address: addrBtn ? (attr(addrBtn, 'aria-label').replace(/^(ที่อยู่|Address)\s*:\s*/, '')) : '',
    website: web ? web.href : '',
    category: cat ? cat.innerText.trim() : '',
    star: star ? attr(star, 'aria-label') : '',
    reviews,
    text: (main.innerText || '').slice(0, 3000),
  };
}
"""

RATING = re.compile(r"(\d[.,]\d)")
ICON = re.compile("[\ue000-\uf8ff]")  # Google's icon-font glyphs (accessibility, delivery…) in card text
HOURS = re.compile(r"^(เปิด|ปิด|Open|Closed|Closes|Opens|เปิดตลอด|24 ชั่วโมง|ปิดถาวร|ปิดชั่วคราว|Permanently|Temporarily)", re.I)
CARD_RATING = re.compile(r"(\d[.,]\d)\s*\(([\d,.]+\s*(?:K|k|พัน)?)\)")
REV_WORD = re.compile(r"(?<![\d.,])([1-9][\d,.]*\s*(?:K|k|พัน)?)\s*(?:รายการ)?\s*(?:รีวิว|บทวิจารณ์|reviews?)", re.I)
REV_PAREN = re.compile(r"\(\s*([1-9][\d,.]*\s*(?:K|k|พัน)?)\s*(?:รีวิว|reviews?)?\s*\)", re.I)


def parse_status(text: str) -> str:
    if re.search(r"ปิดถาวร|Permanently closed", text):
        return "closed_permanently"
    if re.search(r"ปิดชั่วคราว|Temporarily closed", text):
        return "closed_temporarily"
    return "open"


def parse_card(c: dict) -> dict:
    text = ICON.sub("", c.get("text", ""))
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    rating = reviews = None
    m = CARD_RATING.search(text)
    if m:
        rating, reviews = float(m.group(1).replace(",", ".")), to_int(m.group(2))
    elif c.get("star"):
        r = RATING.search(c["star"])
        rating = float(r.group(1).replace(",", ".")) if r else None
        nums = re.findall(r"[\d,]+", c["star"].split(r.group(1), 1)[-1]) if r else []
        reviews = to_int(nums[0]) if nums else None
    if rating is None:  # rating shown only as a bare "4.6" line
        bare = next((l for l in lines[1:4] if re.fullmatch(r"\d[.,]\d", l)), None)
        rating = float(bare.replace(",", ".")) if bare else None
    if reviews is None and rating is not None:
        # Google words/labels the count in several ways: "(22)", "22 รีวิว", "22 reviews", or only in an aria-label.
        # Skip the first line (the shop name can contain "(2021)").
        body = "\n".join(lines[1:]) + " | " + c.get("labels", "")
        mm = REV_WORD.search(body) or REV_PAREN.search(body)
        reviews = to_int(mm.group(1)) if mm else None
    # One line reads "Category · Address". Strip rating, phone and opening-hours
    # fragments first, so this also works when the card text is a single line.
    category = address = ""
    for l in lines[1:]:
        l = PHONE.sub("", CARD_RATING.sub("", l))
        parts = [p.strip(" ·⋅") for p in re.split(r"[·⋅]", l)]
        parts = [p for p in parts if p and not HOURS.search(p) and p != c.get("name")]
        if len(parts) >= 1 and ("·" in l or "⋅" in l):
            category = parts[0]
            address = parts[1] if len(parts) > 1 else ""
            break
    pm = PHONE.search(text)
    lat, lon = coords(c["href"])
    return dict(name=c.get("name") or (lines[0] if lines else ""), gmaps_category=category, rating=rating,
                reviews=reviews, phone=pm.group(1) if pm else "", address=address, lat=lat, lon=lon,
                website="", gmaps_url=c["href"].split("?")[0], status=parse_status(text))


DAY_NAMES = [  # Monday first; Thai + English, long and short
    ("จ", r"จันทร์|monday|mon\b"), ("อ", r"อังคาร|tuesday|tue\b"), ("พ", r"พุธ|wednesday|wed\b"),
    ("พฤ", r"พฤหัส(?:บดี)?|thursday|thu\b"), ("ศ", r"ศุกร์|friday|fri\b"), ("ส", r"เสาร์|saturday|sat\b"),
    ("อา", r"อาทิตย์|sunday|sun\b")]
DAY_RX = [(short, re.compile(r"^(?:วัน)?\s*(?:" + rx + r")\s*[:,]?\s*", re.I)) for short, rx in DAY_NAMES]
AMPM = re.compile(r"(\d{1,2})(?:[:.](\d{2}))?\s*([AaPp])\.?\s*[Mm]\.?")


def _clock(t: str) -> str:
    t = AMPM.sub(lambda m: f"{(int(m.group(1)) % 12) + (12 if m.group(3).lower() == 'p' else 0):02d}:{m.group(2) or '00'}", t)
    t = re.sub(r"(?<!\d)(\d)[:.](\d{2})", r"0\1:\2", t).replace(".", ":") if re.search(r"\d[.:]\d{2}", t) else t
    t = re.sub(r"\s*(?:ถึง|to|–|—|-)\s*", "–", t)
    t = re.sub(r"(\d{2}:\d{2})\s+(?=\d{1,2}:\d{2}–)", r"\1, ", t)  # two shifts without a separator
    if re.search(r"24\s*(?:ชั่วโมง|ชม|hours?)", t, re.I):
        return "24 ชม."
    if re.search(r"ปิด|closed", t, re.I) and not re.search(r"\d", t):
        return "ปิด"
    return re.sub(r"\s*,\s*", ", ", t).strip(" ,")


def normalize_hours(raw: str) -> str:
    """'วันจันทร์: 08:00–18:00 | … | วันอาทิตย์: ปิด' (or English, 12-hour) → 'จ 08:00–18:00; …; อา ปิด', Monday first."""
    days = {}
    for part in re.split(r"\s*\|\s*|;\s*", raw or ""):
        for short, rx in DAY_RX:
            m = rx.match(part.strip())
            if m:
                days[short] = _clock(part.strip()[m.end():])
                break
    if len(days) < 5:  # not a weekly table
        return ""
    return "; ".join(f"{short} {days[short]}" for short, _ in DAY_NAMES if short in days and days[short])


def merge_detail(row: dict, d: dict, url: str):
    d = {k: ICON.sub("", v).strip() if isinstance(v, str) else v for k, v in d.items()}
    if d.get("name"):
        row["name"] = d["name"]
    if d.get("category"):
        row["gmaps_category"] = d["category"]
    if d.get("phone"):
        row["phone"] = d["phone"]
    if d.get("address"):
        row["address"] = d["address"]
    if d.get("website"):
        row["website"] = d["website"]
    if d.get("hours"):
        row["hours"] = normalize_hours(d["hours"])
    if d.get("star"):
        r = RATING.search(d["star"])
        if r:
            row["rating"] = float(r.group(1).replace(",", "."))
    if d.get("reviews"):
        n = to_int(re.sub(r"\d[.,]\d\s*(ดาว|stars?)", "", d["reviews"]))
        if n is not None:
            row["reviews"] = n
    row["status"] = parse_status(d.get("text", "")) if d.get("text") else row["status"]
    if row.get("lat") is None:
        row["lat"], row["lon"] = coords(url)
    row["detail_scraped"] = 1


def upgrade_header(path: Path) -> None:
    """A file written by an older version lacks newer columns (e.g. hours). Appending rows with the new
    column list would shift every value, so rewrite the file once with the current header."""
    if not path.exists():
        return
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        if rd.fieldnames == FIELDS:
            return
        rows = list(rd)
    tmp = path.with_suffix(".upgrade.tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows({k: r.get(k, "") or "" for k in FIELDS} for r in rows)
    tmp.replace(path)
    print(f"Upgraded {path.name} to the current column list ({len(rows)} rows kept).")


# --------------------------------------------------------------------------- browser
class Blocked(Exception):
    """Google showed its 'unusual traffic' / CAPTCHA page."""


class Empty(Exception):
    """The search came back with nothing and Google did not say 'no results': treat as a failure,
    not as a finished search (a blocked or broken page looks exactly like this)."""


NO_RESULTS = re.compile(r"can't find|couldn't find|No results found|ไม่พบ|ไม่มีผลการค้นหา|ไม่สามารถค้นหา", re.I)
STREAK = 6          # this many failed searches in a row (any worker) = Google blocking or network down
ACCEPT_EMPTY = 3    # an isolated empty search is accepted as truly empty after this many runs


async def says_no_results(page) -> bool:
    try:
        txt = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''")
    except Exception:
        return False
    return bool(NO_RESULTS.search(txt or ""))


BLOCK_TEXT = re.compile(r"unusual traffic|การเข้าชมที่ผิดปกติ|ระบบของเราตรวจพบการเข้าชม|not a robot|ไม่ใช่โปรแกรมอัตโนมัติ", re.I)


async def check_blocked(page):
    if "/sorry/" in page.url:
        raise Blocked()
    try:
        txt = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 2000) : ''")
    except Exception:
        return
    if BLOCK_TEXT.search(txt or ""):
        raise Blocked()


class Scraper:
    def __init__(self, args):
        self.a = args
        today = dt.date.today().isoformat()
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        # --shard k/N writes its own file (…_part2of3.csv); build.py merges every gmaps_shops_*.csv
        # --refresh-reviews writes its own file too (…_reviews.csv), so --resume-latest never picks the old file
        # --fetch-details writes …_details.csv
        suffix = ((f"_part{args.shard[0]}of{args.shard[1]}" if args.shard else "")
                  + ("_reviews" if args.refresh_reviews else "") + ("_details" if args.fetch_details else ""))
        existing = sorted(f for f in OUT_DIR.glob(f"gmaps_shops_*{suffix}.csv")
                          if (args.shard or "_part" not in f.name) and (args.refresh_reviews or "_reviews" not in f.name)
                          and (args.fetch_details or "_details" not in f.name))
        self.out = Path(args.out) if args.out else (existing[-1] if args.resume_latest and existing
                                                    else OUT_DIR / f"gmaps_shops_{today}{suffix}.csv")
        self.progress_path = self.out.with_suffix(".progress.json")
        self.done: set[str] = set()
        if self.progress_path.exists():
            with open(self.progress_path, encoding="utf-8") as f:
                self.done = set(json.load(f))
        # searches that came back empty: {key: runs}. Survives restarts so a truly empty area is eventually accepted.
        self.fail_path = self.out.with_suffix(".failures.json")
        self.fails: dict[str, int] = {}
        if self.fail_path.exists():
            with open(self.fail_path, encoding="utf-8") as f:
                self.fails = json.load(f)
        self.seen: set[str] = set()
        self.has_rows: set[tuple[str, str]] = set()   # (province, district) with at least one row
        upgrade_header(self.out)
        if self.out.exists():
            with open(self.out, encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    self.seen.add(r["place_key"])
                    self.has_rows.add((r.get("query_province", ""), r.get("query_district", "")))
        new = not self.out.exists()
        self.fh = open(self.out, "a", newline="", encoding="utf-8-sig")
        self.w = csv.DictWriter(self.fh, fieldnames=FIELDS)
        if new:
            self.w.writeheader()
        self.n_new = 0
        self.block_until = 0.0
        self.n_blocks = 0
        self.n_rated = 0      # cards with a star rating this run …
        self.n_rev = 0        # … and how many of those also have a review count
        self.rev_warned = False
        self.streak = 0       # consecutive failed searches across all workers
        self.n_failed = 0     # searches left for the next run
        self.n_dumps = 0

    def save_progress(self, key: str):
        self.done.add(key)
        tmp = self.progress_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:  # explicit UTF-8: Windows defaults to cp1252
            json.dump(sorted(self.done), f, ensure_ascii=False)
        tmp.replace(self.progress_path)

    def save_fails(self):
        tmp = self.fail_path.with_suffix(".ftmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.fails, f, ensure_ascii=False)
        tmp.replace(self.fail_path)

    def low_review_areas(self, areas):
        """Districts where most rated shops have no review count in ANY scrape file (scraped before the
        review fix). Re-checked on every start, so finished districts drop out and a rerun continues."""
        rated, with_rev = {}, {}
        for f in sorted(OUT_DIR.glob("gmaps_shops_*.csv")):
            with open(f, encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    if not r.get("rating"):
                        continue
                    k = (r.get("query_province", ""), r.get("query_district", ""))
                    rated.setdefault(k, set()).add(r["place_key"])
                    if r.get("reviews"):
                        with_rev.setdefault(k, set()).add(r["place_key"])
        low = [a for a in areas if (k := (a["pro"], a["amp"])) in rated
               and len(with_rev.get(k, set())) / len(rated[k]) < 0.5]
        provs = sorted({a["pro"] for a in low})
        print(f"--refresh-reviews: {len(low)} districts in {len(provs)} provinces still lack review counts.")
        return low

    def reopen_empty_districts(self, areas, kws) -> None:
        """Searches marked done for a district that has no rows at all are almost certainly false 'done's
        (e.g. a night where Google returned blank pages). Clear them so this run repeats them."""
        drop = set()
        for a in areas:
            if (a["pro"], a["amp"]) in self.has_rows:
                continue
            for k in self.done:
                if k.startswith(a["code"] + "|") and self.fails.get(k, 0) < ACCEPT_EMPTY:
                    drop.add(k)
        if drop:
            self.done -= drop
            with open(self.progress_path, "w", encoding="utf-8") as f:
                json.dump(sorted(self.done), f, ensure_ascii=False)
            n = len({k.split("|")[0] for k in drop})
            print(f"Re-opening {len(drop)} searches in {n} districts that have no shops in the CSV yet.")

    async def wait_unblocked(self):
        loop = asyncio.get_running_loop()
        while loop.time() < self.block_until:
            await asyncio.sleep(min(30, self.block_until - loop.time()))

    def on_blocked(self, who: str, why: str = "Google is showing its 'unusual traffic' page."):
        loop = asyncio.get_running_loop()
        if loop.time() >= self.block_until:  # first worker to notice sets the cooldown for everyone
            self.n_blocks += 1
            mins = self.a.cooldown * min(self.n_blocks, 4)
            self.block_until = loop.time() + mins * 60
            print(f"\n  !! {who}{why} All workers pause {mins:.0f} min. "
                  f"(With --show you can see the browser. If this keeps happening, use fewer --workers.)\n")

    async def pause(self, lo=None, hi=None):
        await asyncio.sleep(random.uniform(lo or self.a.delay_min, hi or self.a.delay_max))

    async def consent(self, page):
        # EU-style consent screen (rare from Thailand, common on some VPNs)
        for label in ["Accept all", "ยอมรับทั้งหมด", "Reject all", "ปฏิเสธทั้งหมด"]:
            btn = page.get_by_role("button", name=label)
            try:
                if await btn.count():
                    await btn.first.click(timeout=3000)
                    await page.wait_for_timeout(1500)
                    return
            except Exception:
                pass

    async def search(self, page, q: str) -> tuple[list[dict], bool]:
        url = f"https://www.google.com/maps/search/{urllib.parse.quote(q)}?hl={self.a.hl}"
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await check_blocked(page)
        await self.consent(page)
        try:
            await page.wait_for_selector('div[role="feed"], h1', timeout=20000)
        except Exception:
            await check_blocked(page)
            if await says_no_results(page):
                return [], False
            await self.dump(page, "no_feed", force=True)
            raise Empty()
        if not await page.query_selector('div[role="feed"]'):
            # Google jumped straight to a single place.
            if "/maps/place/" in page.url:
                d = await page.evaluate(JS_DETAIL)
                row = dict(name=d["name"], gmaps_category="", rating=None, reviews=None, phone="", address="",
                           lat=None, lon=None, website="", gmaps_url=page.url.split("?")[0], status="open")
                merge_detail(row, d, page.url)
                return [row], False
            if await says_no_results(page):
                return [], False
            await self.dump(page, "no_feed", force=True)
            raise Empty()
        # Scroll the result list until Google says it's the end, or it stops growing.
        stale, last = 0, 0
        for _ in range(60):
            await page.evaluate("() => { const f = document.querySelector('div[role=\"feed\"]'); if (f) f.scrollBy(0, 4000); }")
            await page.wait_for_timeout(int(random.uniform(900, 1600)))
            n = await page.evaluate("() => document.querySelectorAll('div[role=\"feed\"] a[href*=\"/maps/place/\"]').length")
            body = await page.evaluate("() => document.querySelector('div[role=\"feed\"]').innerText.slice(-400)")
            if any(m in body for m in END_MARKERS):
                break
            stale = stale + 1 if n == last else 0
            last = n
            if stale >= 4 or n >= self.a.max_per_query:
                break
        cards = await page.evaluate(JS_CARDS)
        rows, keys = [], set()
        bad = []
        for c in cards:
            r = parse_card(c)
            if r["rating"] is not None:
                self.n_rated += 1
                self.n_rev += r["reviews"] is not None
                if r["reviews"] is None and len(bad) < 5:
                    bad.append(c)
            k = place_key(c["href"])
            if k in keys:
                continue
            keys.add(k)
            r["place_key"] = k
            r["_href"] = c["href"]
            rows.append(r)
        self.check_reviews(bad)
        if not rows:
            await check_blocked(page)
            if await says_no_results(page):
                return [], False
            await self.dump(page, "empty_feed", force=True)
            raise Empty()
        return rows, len(rows) >= CAP

    async def detail(self, page, row: dict):
        try:
            await page.goto(row["_href"] + ("&" if "?" in row["_href"] else "?") + f"hl={self.a.hl}",
                            wait_until="domcontentloaded", timeout=45000)
            await check_blocked(page)
            await page.wait_for_selector("h1", timeout=15000)
            await page.wait_for_timeout(800)
            d = await page.evaluate(JS_DETAIL)
            merge_detail(row, d, page.url)
        except Blocked:
            raise
        except Exception as e:  # keep the card data
            print(f"      ! detail failed for {row['name'][:40]}: {type(e).__name__}")

    async def dump(self, page, tag: str, force=False):
        """Screenshot + HTML of a page that couldn't be read. Always kept for the first few failures of a run."""
        if not (self.a.debug or (force and self.n_dumps < 15)):
            return
        self.n_dumps += 1
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%H%M%S")
        try:
            await page.screenshot(path=str(DEBUG_DIR / f"{stamp}_{tag}.png"))
            (DEBUG_DIR / f"{stamp}_{tag}.html").write_text(await page.content(), encoding="utf-8")
        except Exception:
            pass

    def write(self, rows, kw, area, tam):
        now = dt.datetime.now().isoformat(timespec="seconds")
        for r in rows:
            if r["place_key"] in self.seen:
                continue
            self.seen.add(r["place_key"])
            r = {k: r.get(k, "") for k in FIELDS} | dict(
                keyword=kw, query_province=area["pro"], query_district=area["amp"],
                query_subdistrict=tam or "", scraped_at=now, detail_scraped=r.get("detail_scraped", 0))
            self.w.writerow({k: ("" if v is None else v) for k, v in r.items()})
            self.n_new += 1
        self.fh.flush()

    def check_reviews(self, bad: list):
        """Review counts silently missing is how last night's run went wrong: say so loudly, early."""
        if self.rev_warned or self.n_rated < 100 or self.n_rev / self.n_rated >= 0.3:
            return
        self.rev_warned = True
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        sample = DEBUG_DIR / "cards_without_review_count.html"
        sample.write_text("\n<hr>\n".join(f"<pre>{c.get('labels', '')}</pre>{c.get('html', '')}" for c in bad), encoding="utf-8")
        print(f"\n  !! Only {self.n_rev}/{self.n_rated} rated shops have a review count. Google may be showing a different page "
              f"layout. Example cards saved to {rel(sample)}. Stop (Ctrl+C) and send that file, or run with --show.\n")

    def failed(self, who: str, key: str, q: str, why: str):
        self.n_failed += 1
        self.streak += 1
        print(f"    {who}! {q}: {why} (will retry on the next run)")
        if self.streak >= STREAK:
            self.on_blocked(who, f"{self.streak} searches in a row failed or came back blank: Google may be blocking, "
                                 f"or the network / PC went to sleep. Screenshots: scraper/debug/.")

    async def run_query(self, page, dpage, kw, area, tam=None, who=""):
        """Returns (capped, new_places); new_places is None when the search was skipped or failed."""
        key = f"{area['code']}|{kw}|{tam or ''}"
        if key in self.done:
            return False, None
        q = query_text(kw, area, tam)
        for attempt in range(4):
            await self.wait_unblocked()
            try:
                rows, capped = await self.search(page, q)
                fresh = [r for r in rows if r["place_key"] not in self.seen]
                want = {"all": fresh, "missing": [r for r in fresh if not r["phone"] or not r["gmaps_category"]], "none": []}[self.a.details]
                for r in want:
                    await self.wait_unblocked()
                    await self.detail(dpage, r)
                    await self.pause(0.6, 1.6)
                break
            except Blocked:
                self.on_blocked(who)
            except Empty:
                # A lone blank result while other searches work is probably a genuinely empty area:
                # accept it after ACCEPT_EMPTY runs. Blank results in a streak are never accepted.
                self.fails[key] = self.fails.get(key, 0) + 1
                self.save_fails()
                if self.streak == 0 and self.fails[key] >= ACCEPT_EMPTY:
                    rows, capped, fresh = [], False, []
                    print(f"    {who}{q}: blank {self.fails[key]} times, accepted as no shops")
                    break
                self.failed(who, key, q, "blank result page")
                await self.pause(3, 6)
                return False, None
            except Exception as e:
                self.failed(who, key, q, f"{type(e).__name__}: {str(e).splitlines()[0][:100] if str(e) else ''}")
                await self.pause(5, 10)
                return False, None
        else:
            self.failed(who, key, q, "still blocked")
            return False, None
        self.streak = 0
        self.write(rows, kw, area, tam)
        self.save_progress(key)
        print(f"    {who}{q}: {len(rows)} places, {len(fresh)} new{' (capped)' if capped else ''}  [total new {self.n_new}]")
        await self.pause()
        return capped, len(fresh)

    async def worker(self, n: int, browser, queue: asyncio.Queue, kws, total: int):
        who = f"[w{n}] " if self.a.workers > 1 else ""
        ctx = await browser.new_context(locale="th-TH", timezone_id="Asia/Bangkok",
                                        viewport={"width": 1280, "height": 900})
        page, dpage = await ctx.new_page(), await ctx.new_page()
        await asyncio.sleep(n * 4)  # stagger the start
        try:
            while True:
                try:
                    i, area = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                print(f"{who}[{i}/{total}] {area['pro']} / {area['amp']}")
                for kw in kws:
                    capped, _ = await self.run_query(page, dpage, kw, area, who=who)
                    if capped and self.a.split_capped:
                        # Google widens a capped search beyond the district, so most ตำบล searches only repeat
                        # known shops. Stop once `split_patience` in a row add ≤1 new shop each.
                        dry = 0
                        for tam in area["subs"]:
                            _, new = await self.run_query(page, dpage, kw, area, tam, who=who)
                            if new is None:
                                continue
                            dry = dry + 1 if new <= 1 else 0
                            if self.a.split_patience and dry >= self.a.split_patience:
                                print(f"    {who}{kw} {area['amp']}: last {dry} ตำบล searches found ≤1 new shop each, moving on")
                                break
        finally:
            await ctx.close()

    # ------------------------------------------------------------------ --fetch-details
    def detail_targets(self) -> list[dict]:
        """Shops on the map (data/processed/shops.csv from the last build) that have no opening hours yet
        and are not in this run's file already."""
        src = ROOT / "data" / "processed" / "shops.csv"
        if not src.exists():
            sys.exit("data/processed/shops.csv not found: run scripts/build.py first.")
        with open(src, encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f) if r.get("place_key")]
        if self.a.provinces:
            rows = [r for r in rows if r.get("province_th") in self.a.provinces or r.get("province_en") in self.a.provinces]
        rows = [r for r in rows if not r.get("hours") and r["place_key"] not in self.seen]
        if self.a.shard:
            k, n = self.a.shard
            rows = rows[k - 1::n]
        return rows

    async def fetch_place(self, page, t: dict) -> dict:
        key, name = t["place_key"], t.get("name", "")
        url = t.get("gmaps_url") or ""
        if not url.startswith("http"):
            url = f"https://www.google.com/maps/search/?api=1&query={urllib.parse.quote(name)}&query_place_id={urllib.parse.quote(key)}"
        await page.goto(url + ("&" if "?" in url else "?") + f"hl={self.a.hl}", wait_until="domcontentloaded", timeout=45000)
        await check_blocked(page)
        await page.wait_for_selector("h1", timeout=15000)
        await page.wait_for_timeout(900)
        d = await page.evaluate(JS_DETAIL)
        if not d.get("hours"):  # hours table collapsed: open it and read again
            for sel in ['[data-item-id="oh"]', '[jsaction*="openhours"]', '[aria-label*="เวลาทำการ"]', '[aria-label*="hours" i]']:
                try:
                    el = await page.query_selector(sel)
                    if el:
                        await el.click(timeout=2000)
                        await page.wait_for_timeout(700)
                        d = await page.evaluate(JS_DETAIL)
                        if d.get("hours"):
                            break
                except Exception:
                    pass
        row = dict(place_key=key, name=name, gmaps_category="", rating=None, reviews=None, phone="", address="",
                   lat=None, lon=None, website="", gmaps_url="", status="open", hours="")
        merge_detail(row, d, page.url)
        row["lat"] = row["lon"] = None  # keep the coordinates from the search (the page URL may hold the viewport)
        return row

    async def details_worker(self, n: int, browser, queue: asyncio.Queue, total: int):
        who = f"[w{n}] " if self.a.workers > 1 else ""
        ctx = await browser.new_context(locale="th-TH", timezone_id="Asia/Bangkok", viewport={"width": 1280, "height": 900})
        page = await ctx.new_page()
        await asyncio.sleep(n * 3)
        try:
            while True:
                try:
                    i, t = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                key = t["place_key"]
                for attempt in range(4):
                    await self.wait_unblocked()
                    try:
                        row = await self.fetch_place(page, t)
                        break
                    except Blocked:
                        self.on_blocked(who)
                    except Exception as e:
                        row = None
                        self.fails[key] = self.fails.get(key, 0) + 1
                        self.save_fails()
                        if self.fails[key] >= ACCEPT_EMPTY and self.streak == 0 and self.n_ok:
                            # an isolated page that never loads (deleted place): stop retrying it. It still counts
                            # toward the failure streak, so a run of failures (blocking) is never accepted wholesale.
                            row = dict(place_key=key, name=t.get("name", ""), detail_scraped="failed")
                            self.streak += 1
                            break
                        self.failed(who, key, t.get("name", "")[:40], f"{type(e).__name__}")
                        await self.pause(3, 6)
                        break
                else:
                    self.failed(who, key, t.get("name", "")[:40], "still blocked")
                    row = None
                if row is None:
                    continue
                if row.get("detail_scraped") != "failed":
                    self.streak = 0
                    self.n_ok += 1
                self.n_hours += bool(row.get("hours"))
                self.write([row], "", dict(pro=t.get("province_th", ""), amp=t.get("district_th", "")), None)
                if self.n_new % 25 == 0:
                    print(f"    {who}{len(self.seen):,}/{total:,} shops done · opening hours found for "
                          f"{self.n_hours / max(self.n_new, 1):.0%} this run")
                await self.pause(0.8, 2.0)
        finally:
            await ctx.close()

    async def run_details(self):
        from playwright.async_api import async_playwright
        targets = self.detail_targets()
        total = len(targets) + len(self.seen)
        print(f"--fetch-details: {len(targets):,} shops to open ({len(self.seen):,} already in {rel(self.out)}), "
              f"{self.a.workers} worker(s)\n")
        queue: asyncio.Queue = asyncio.Queue()
        for i, t in enumerate(targets, 1):
            queue.put_nowait((i, t))
        self.n_hours = self.n_ok = 0
        async with async_playwright() as p:
            mode = "show" if self.a.show else "headless" if self.a.headless else "offscreen"
            browser = await launch_browser(p, self.a.browser, mode)
            try:
                await asyncio.gather(*(self.details_worker(w + 1, browser, queue, total) for w in range(self.a.workers)))
            finally:
                await browser.close()
                self.fh.close()
        left = len(self.detail_targets())
        print(f"\n{self.n_new:,} shops opened this run (opening hours for {self.n_hours:,}); {len(self.seen):,} in {rel(self.out)}")
        if left:
            print(f"NOT FINISHED: {left:,} shops still to open. Run the same command again with --resume-latest.")
            return 2
        print("Finished: every shop on the map has been opened.")
        return 0

    async def run(self):
        from playwright.async_api import async_playwright
        if self.a.fetch_details:
            return await self.run_details()

        areas = load_areas(self.a.provinces, self.a.districts)
        if self.a.refresh_reviews:
            areas = self.low_review_areas(areas)
        if self.a.shard:
            k, n = self.a.shard
            areas = areas[k - 1::n]
        kws = self.a.keywords or KEYWORDS
        self.reopen_empty_districts(areas, kws)
        print(f"{len(areas)} districts × {len(kws)} keywords, {self.a.workers} worker(s) → {rel(self.out)}"
              + (f"  (shard {self.a.shard[0]} of {self.a.shard[1]})" if self.a.shard else ""))
        print(f"(already done: {len(self.done)} searches, {len(self.seen)} places)\n")
        queue: asyncio.Queue = asyncio.Queue()
        for i, a in enumerate(areas, 1):
            queue.put_nowait((i, a))
        async with async_playwright() as p:
            mode = "show" if self.a.show else "headless" if self.a.headless else "offscreen"
            browser = await launch_browser(p, self.a.browser, mode)
            try:
                await asyncio.gather(*(self.worker(w + 1, browser, queue, kws, len(areas)) for w in range(self.a.workers)))
            finally:
                await browser.close()
                self.fh.close()
        todo = sum(1 for a in areas for kw in kws if f"{a['code']}|{kw}|" not in self.done)
        print(f"\n{self.n_new} new places this run; {len(self.seen)} in {rel(self.out)}")
        if todo or self.n_failed:
            print(f"NOT FINISHED: {todo} district searches still to do ({self.n_failed} failed this run). "
                  f"Run the same command again with --resume-latest to continue.")
            return 2
        print("Finished: every district has been searched.")
        return 0


# A visible browser window parked off-screen: Google serves headless browsers a page without review counts.
WINDOW_ARGS = {"offscreen": ["--window-position=-2600,-2600", "--window-size=1280,900"], "show": [], "headless": []}
NO_THROTTLE = ["--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"]


async def launch_browser(p, choice: str, mode: str):
    """Use an installed browser (Edge/Chrome) so no Playwright download is needed.
    Corporate networks often block that download."""
    headless = mode == "headless"
    order = {"auto": ["msedge", "chrome", "chromium"]}.get(choice, [choice])
    errors = []
    for ch in order:
        try:
            b = await p.chromium.launch(headless=headless, channel=None if ch == "chromium" else ch,
                                        args=WINDOW_ARGS[mode] + NO_THROTTLE)
            print(f"Browser: {ch}")
            return b
        except Exception as e:
            errors.append(f"  {ch}: {str(e).splitlines()[0][:160]}")
    sys.exit("Could not start a browser:\n" + "\n".join(errors) +
             "\nInstall Microsoft Edge or Google Chrome, or run: python -m playwright install chromium")


def parse_shard(v: str):
    m = re.fullmatch(r"(\d+)/(\d+)", v.strip())
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        raise argparse.ArgumentTypeError("use K/N, e.g. 1/3")
    return int(m.group(1)), int(m.group(2))


def main():
    for stream in (sys.stdout, sys.stderr):  # Thai text on Windows consoles / redirected output
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provinces", nargs="*", help="Thai or English province names (default: all 77)")
    ap.add_argument("--districts", nargs="*", help="limit to these อำเภอ/เขต names")
    ap.add_argument("--keywords", nargs="*", help=f"search keywords (default: {', '.join(KEYWORDS)})")
    ap.add_argument("--details", choices=["none", "missing", "all"], default="missing",
                    help="open place pages: none / only when the card lacks phone or category (default) / all")
    ap.add_argument("--no-split", dest="split_capped", action="store_false",
                    help="don't re-search capped districts per sub-district")
    ap.add_argument("--split-patience", type=int, default=4,
                    help="stop the per-ตำบล split after this many searches in a row add ≤1 new shop (0 = search every ตำบล)")
    ap.add_argument("--max-per-query", type=int, default=200)
    ap.add_argument("--delay-min", type=float, default=2.0)
    ap.add_argument("--delay-max", type=float, default=5.0)
    ap.add_argument("--hl", default="th", help="Google interface language (th or en)")
    ap.add_argument("--out", help="output CSV (default: data/raw/gmaps/gmaps_shops_<today>.csv)")
    ap.add_argument("--fetch-details", action="store_true",
                    help="open the Google Maps page of every shop on the map that has no opening hours yet "
                         "(needs data/processed/shops.csv from build.py); also fills review counts and phones. "
                         "Writes gmaps_shops_<date>_details.csv")
    ap.add_argument("--refresh-reviews", action="store_true",
                    help="only re-search districts whose shops mostly lack review counts (scraped before the fix); "
                         "writes gmaps_shops_<date>_reviews.csv, which build.py merges over the older file")
    ap.add_argument("--resume-latest", action="store_true",
                    help="append to the newest gmaps_shops_*.csv instead of starting today's file")
    ap.add_argument("--workers", type=int, default=3,
                    help="parallel browser workers in this process (default 3; more = faster but more likely to be blocked)")
    ap.add_argument("--shard", type=parse_shard, metavar="K/N",
                    help="run only part K of N of the districts, e.g. 1/3 on PC 1, 2/3 on PC 2 … (each writes its own file)")
    ap.add_argument("--cooldown", type=float, default=10, help="minutes to pause when Google blocks (default 10, grows on repeats)")
    ap.add_argument("--show", action="store_true", help="show the browser window on screen")
    ap.add_argument("--headless", action="store_true",
                    help="no browser window at all (not recommended: Google then hides review counts)")
    ap.add_argument("--browser", choices=["auto", "msedge", "chrome", "chromium"], default="auto",
                    help="installed browser to drive (default: Edge, then Chrome, then Playwright's Chromium)")
    ap.add_argument("--debug", action="store_true", help="save screenshots/HTML when a page can't be read")
    args = ap.parse_args()
    try:
        code = asyncio.run(Scraper(args).run())
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again (add --resume-latest on another day) to continue.")
        sys.exit(130)
    sys.exit(code)  # 2 = not finished, so a retry loop (see README) runs it again


if __name__ == "__main__":
    main()
