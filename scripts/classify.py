"""Rule-based shop categories for the 2W map.

Each shop gets exactly one category, tested in this order:

  1. showroom     new-bike dealer / brand showroom
                  (Google category is a motorcycle dealer, or the name says
                  โชว์รูม / ตัวแทนจำหน่าย / authorized dealer / a brand's showroom format)
  2. parts        spare parts / accessories store
                  (Google category is a parts or accessories store, or the name
                  says อะไหล่ / ประดับยนต์ / parts without also saying ซ่อม / repair)
  3. retail       chain / organised outlet: the same shop name appears in
                  CHAIN_MIN_DISTRICTS or more districts, or the name matches
                  data/config/chains.csv
  4. traditional  everything else that is motorcycle related: independent
                  repair, tyre and service shops

Results that are not about motorcycles (car garages, restaurants that matched
the search, …) are marked `excluded` and left off the map. Every row keeps a
`category_reason` so the rules can be checked and tuned. To force a category
for a specific shop, add its place_key to data/config/overrides.csv.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path

CATEGORIES = ["traditional", "retail", "parts", "showroom"]
CHAIN_MIN_DISTRICTS = 3

# Showroom brands (name or Google category). Order matters only for display.
BRANDS = [
    ("Honda", r"honda|ฮอนด้า|ฮอนดา|wing ?center|big ?wing|วิงเซ็นเตอร์|บิ๊กวิง"),
    ("Yamaha", r"yamaha|ยามาฮ่า|ยามาฮา|riders'? ?club|ไรเดอร์ส ?คลับ|yamaha ?square"),
    ("Suzuki", r"suzuki|ซูซูกิ"),
    ("Kawasaki", r"kawasaki|คาวาซากิ"),
    ("GPX", r"\bgpx\b|จีพีเอ็กซ์"),
    ("Vespa / Piaggio", r"vespa|เวสป้า|piaggio|พีอาจิโอ|aprilia|moto ?guzzi"),
    ("BMW Motorrad", r"bmw ?motorrad|บีเอ็มดับเบิลยู ?มอเตอร์ราด"),
    ("Ducati", r"ducati|ดูคาติ"),
    ("Triumph", r"triumph|ไทรอัมพ์"),
    ("Harley-Davidson", r"harley|ฮาร์เลย์"),
    ("KTM / Husqvarna", r"\bktm\b|husqvarna"),
    ("Royal Enfield", r"royal ?enfield|รอยัล ?เอนฟิลด์"),
    ("CFMoto", r"cf ?moto"),
    ("Benelli", r"benelli|เบเนลลี"),
    ("Keeway", r"keeway|คีเวย์"),
    ("Lambretta", r"lambretta|แลมเบรตต้า"),
    ("Stallions / Ryuka", r"stallions|สตาเลียน|ryuka|ริวก้า"),
    ("EV brands", r"yadea|ยาเดีย|aima|ไอม่า|\bniu\b|deco|เดโก้|etran|อีทราน|felo|h ?sem|em ?motor"),
]
BRAND_RE = [(b, re.compile(p, re.I)) for b, p in BRANDS]

TWO_WHEEL = re.compile(
    r"มอเตอร์ไซ|มอไซ|มอ'ไซ|จักรยานยนต์|จยย|motor ?cycle|motorbike|motor ?bike|scooter|สกู๊?ตเตอร์|"
    r"big ?bike|บิ๊กไบค์|ไบค์|bike|ช่างมอ|รถสองล้อ|2 ?ล้อ|สองล้อ|ยางนอก|ยางใน|ปะยาง|" +
    "|".join(p for _, p in BRANDS), re.I)
NOT_2W = re.compile(
    r"รถยนต์|ซ่อมรถยนต์|car (repair|dealer|wash)|auto ?care|อู่รถยนต์|แอร์รถยนต์|ร้านอาหาร|restaurant|"
    r"cafe|คาเฟ่|โรงแรม|hotel|ธนาคาร|bank|โรงเรียน|school|วัด|temple|bicycle shop|จักรยาน(?!ยนต์)", re.I)

# Google Maps categories (Thai and English UI)
# The shop's own name saying "motorcycle" beats a Google category of car repair / car tyres
# (Google often files small bike shops under the car categories). Plain "bike" is not enough: bicycles.
NAME_2W = re.compile(r"มอเตอร์ไซ|มอไซ|มอ'ไซ|จักรยานยนต์|motor ?cycle|motorbike|มอเตอร์ไบ|มอเตอร์ใบ|สกู๊?ตเตอร์|scooter|\bmoto\b|moto ?bike|"
                     r"big ?bike|บิ๊กไบค์|บิ๊คไบค์", re.I)
# Brands that sell only motorcycles in Thailand (Honda / Suzuki also sell cars, so they can't be used this way)
MOTO_BRAND = re.compile("|".join(p for b, p in BRANDS if b not in {"Honda", "Suzuki"}), re.I)
DEALER_CAT = re.compile(r"ตัวแทนจำหน่าย|ผู้จำหน่าย|ผู้ค้า|dealer", re.I)
CAT_USED = re.compile(r"รถจักรยานยนต์มือสอง|used motorcycle|ร้านจำหน่ายรถจักรยานยนต์|motorcycle shop$", re.I)
CAT_BRAND_DEALER = re.compile(r"ตัวแทนจำหน่ายรถ(ฮอนด้า|ยามาฮ่า|ซูซุกิ|ซูซูกิ|คาวาซากิ|บีเอ็มดับเบิลยู|เวสป้า)|"
                              r"(honda|yamaha|suzuki|kawasaki|bmw|vespa) dealer", re.I)
CAR_DEALER_NAME = re.compile(r"ออโตโมบิล|automobile|รถยนต์|คาร์ส|\bcars?\b|auto ?(mall|sales)", re.I)
RENTAL = re.compile(r"เช่า|rental", re.I)
CAT_SHOWROOM = re.compile(r"ตัวแทนจำหน่ายรถจักรยานยนต์|ตัวแทนจำหน่ายรถสกู๊?ตเตอร์|ผู้จำหน่ายรถจักรยานยนต์|"
                          r"motorcycle dealer|motor scooter dealer|scooter dealer|"
                          r"ตัวแทนจำหน่าย(ฮอนด้า|ยามาฮ่า|ซูซูกิ|คาวาซากิ)|(honda|yamaha|suzuki|kawasaki|ducati|bmw|triumph|harley-davidson) motorcycle dealer", re.I)
CAT_PARTS = re.compile(r"ร้านขายอะไหล่|อะไหล่รถจักรยานยนต์|ร้านอุปกรณ์รถจักรยานยนต์|อุปกรณ์เสริมรถ|"
                       r"motorcycle parts store|motorcycle accessories|motorcycle parts|auto parts store|"
                       r"ร้านอะไหล่", re.I)
CAT_REPAIR = re.compile(r"ซ่อม|repair|ร้านยาง|tire shop|tyre shop|อู่", re.I)

NAME_SHOWROOM = re.compile(r"โชว์รูม|โชว์รูม|show ?room|ตัวแทนจำหน่าย|authori[sz]ed dealer|official dealer|"
                           r"wing ?center|big ?wing|วิงเซ็นเตอร์|บิ๊กวิง|yamaha ?square|riders'? ?club|ไรเดอร์ส ?คลับ|"
                           r"\bdealer\b|ดีลเลอร์", re.I)
NAME_PARTS = re.compile(r"อะไหล่|ประดับยนต์|\bparts?\b|spare|อุปกรณ์แต่ง|ของแต่ง|accessor", re.I)
NAME_REPAIR = re.compile(r"ซ่อม|repair|service|ช่าง|อู่|ปะยาง|ร้านยาง|tire|tyre", re.I)

# Strip branch / location suffixes so "XYZ สาขาบางนา" and "XYZ (Rangsit)" match.
BRANCH_TAIL = re.compile(r"(?<=\S)\s*[(（\[].*$|(?<=\S)\s*(สาขา|branch|สนง\.|สำนักงาน).*$|\s+[-–|:]\s.*$", re.I)
LEAD_TAG = re.compile(r"^\s*[\[(（][^\])）]*[\])）]\s*")


def chain_stem(name: str) -> str:
    s = BRANCH_TAIL.sub("", LEAD_TAG.sub("", name or "")).lower()
    s = re.sub(r"[^\w฀-๿]+", " ", s)
    s = re.sub(r"\b(ร้าน|บริษัท|หจก|จำกัด|co|ltd|limited)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Words that say what a shop does, not who it is. A name made only of these
# (e.g. "ร้านซ่อมมอเตอร์ไซค์") repeats across the country without being a chain.
GENERIC = re.compile(r"ร้าน|ซ่อม|มอเตอร์ไซค์|มอเตอร์ไซด์|มอไซค์|รถจักรยานยนต์|จักรยานยนต์|อะไหล่|ยาง|ช่าง|อู่|"
                     r"บริการ|เซอร์วิส|service|motor ?cycle|motor|shop|repair|parts|tire|tyre|bike|ไบค์|"
                     r"ยนต์|การช่าง|ประดับยนต์|ปะ|เปลี่ยน|ถ่าย|น้ำมันเครื่อง|และ|\d+|\s", re.I)
# More words that describe a shop rather than name it (misspellings, "mobile", "showroom", "used", brands)
GENERIC2 = re.compile(r"มอเตอร์ไซต์|มอเตอร์ไซ|มอไซ|รับ|ไซต์|ไซด์|นอกสถานที่|โชว์รูม|มือสอง|ฮอนด้า|ยามาฮ่า|ซูซูกิ|คาวาซากิ|honda|yamaha|suzuki|kawasaki", re.I)
HAS_BRANCH = re.compile(r"สาขา|branch|\(.+\)", re.I)


def chain_candidate(stem: str) -> bool:
    core = GENERIC2.sub("", GENERIC.sub("", stem))
    return len(core) >= 3 and not stem.startswith("ช่าง")


def detect_brand(text: str) -> str:
    for b, rx in BRAND_RE:
        if rx.search(text):
            return b
    return ""


def load_list(path: Path, col: str) -> list[str]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig") as f:
        return [r[col].strip() for r in csv.DictReader(f) if not r[col].strip().startswith("#") and r[col].strip()]


def load_overrides(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig") as f:
        return {r["place_key"].strip(): r["category"].strip().lower() for r in csv.DictReader(f)
                if r.get("place_key", "").strip() and r.get("category", "").strip().lower() in CATEGORIES + ["excluded"]}


def exclusion_reason(row: dict, overrides: dict[str, str]) -> str:
    """Keep the existing motorcycle relevance rules without assigning shop types."""
    override = overrides.get(row["place_key"])
    if override:
        return "manual override" if override == "excluded" else ""
    name, gcat = row["name"] or "", row.get("gmaps_category", "") or ""
    if RENTAL.search(gcat) and not NAME_REPAIR.search(name):
        return f"rental: {gcat}"
    if CAT_BRAND_DEALER.search(gcat) and CAR_DEALER_NAME.search(name) and not NAME_2W.search(name):
        return f"car dealer: {gcat}"
    if (CAT_SHOWROOM.search(gcat) or CAT_BRAND_DEALER.search(gcat) or CAT_USED.search(gcat)
            or (DEALER_CAT.search(gcat) and MOTO_BRAND.search(name) and not CAR_DEALER_NAME.search(name))
            or NAME_2W.search(name) or MOTO_BRAND.search(name)):
        return ""
    if not TWO_WHEEL.search(f"{name} {gcat}") and not CAT_PARTS.search(gcat):
        return "not motorcycle-related"
    if NOT_2W.search(gcat) and not TWO_WHEEL.search(gcat):
        return f"Google category: {gcat}"
    return ""


def classify(rows: list[dict], config_dir: Path) -> dict:
    """Adds category, category_reason, showroom_brand, is_chain, chain_name to
    each row (in place) and returns a summary of detected chains."""
    known_chains = [chain_stem(c) for c in load_list(config_dir / "chains.csv", "name")]
    overrides = load_overrides(config_dir / "overrides.csv")

    # chain detection: same name stem in N+ distinct districts
    # (a name that says สาขา/branch somewhere, or one seen in 2x the threshold)
    districts, branchy = defaultdict(set), defaultdict(bool)
    for r in rows:
        stem = chain_stem(r["name"])
        if chain_candidate(stem):
            districts[stem].add((r.get("province", ""), r.get("district", "") or r.get("query_district", "")))
            branchy[stem] |= bool(HAS_BRANCH.search(r["name"] or ""))
    auto_chains = {s for s, d in districts.items()
                   if len(d) >= CHAIN_MIN_DISTRICTS and (branchy[s] or len(d) >= 2 * CHAIN_MIN_DISTRICTS)}

    for r in rows:
        name, gcat = r["name"] or "", r.get("gmaps_category", "") or ""
        both = f"{name} {gcat}"
        stem = chain_stem(name)
        known = next((k for k in known_chains if k and (stem == k or stem.startswith(k + " ") or k in stem)), None)
        r["is_chain"] = bool(known or stem in auto_chains)
        r["chain_name"] = (known or stem) if r["is_chain"] else ""
        r["showroom_brand"] = ""
        r["category"] = r["category_reason"] = ""
        if r["place_key"] in overrides:
            r["category"], r["category_reason"] = overrides[r["place_key"]], "manual override"
        elif RENTAL.search(gcat) and not NAME_REPAIR.search(name):
            r["category"], r["category_reason"] = "excluded", f"rental: {gcat}"
        elif CAT_BRAND_DEALER.search(gcat) and CAR_DEALER_NAME.search(name) and not NAME_2W.search(name):
            r["category"], r["category_reason"] = "excluded", f"car dealer: {gcat}"
        elif CAT_SHOWROOM.search(gcat) or CAT_BRAND_DEALER.search(gcat):
            r["category"], r["category_reason"] = "showroom", f"Google category: {gcat}"
        elif CAT_USED.search(gcat):
            r["category"], r["category_reason"] = "showroom", f"used / multi-brand dealer: {gcat}"
            r["_used"] = True
        elif DEALER_CAT.search(gcat) and MOTO_BRAND.search(name) and not CAR_DEALER_NAME.search(name):
            r["category"], r["category_reason"] = "showroom", f"motorcycle-only brand in name, Google category: {gcat}"
        elif NAME_2W.search(name) or MOTO_BRAND.search(name):
            pass  # motorcycle shop by name, whatever Google's category: fall through to the rules below
        elif not TWO_WHEEL.search(both) and not CAT_PARTS.search(gcat):
            r["category"], r["category_reason"] = "excluded", "not motorcycle-related"
        elif NOT_2W.search(gcat) and not TWO_WHEEL.search(gcat):
            r["category"], r["category_reason"] = "excluded", f"Google category: {gcat}"
        if r["category"]:
            pass  # decided above
        elif NAME_SHOWROOM.search(name) and detect_brand(both):
            r["category"], r["category_reason"] = "showroom", "name: dealer/showroom + brand"
        elif NAME_SHOWROOM.search(name) and not NAME_REPAIR.search(name):
            r["category"], r["category_reason"] = "showroom", "name: dealer/showroom"
        elif CAT_PARTS.search(gcat) and not CAT_REPAIR.search(gcat):
            r["category"], r["category_reason"] = "parts", f"Google category: {gcat}"
        elif NAME_PARTS.search(name) and not NAME_REPAIR.search(name):
            r["category"], r["category_reason"] = "parts", "name: parts/accessories"
        elif r["is_chain"]:
            r["category"] = "retail"
            r["category_reason"] = ("chain list: " + known) if known else f"chain: name in {len(districts[stem])} districts"
        else:
            r["category"], r["category_reason"] = "traditional", "independent shop"
        if r["category"] == "showroom":
            r["showroom_brand"] = detect_brand(both) or ("Used / multi-brand" if r.pop("_used", False) else "Other")

    chains = sorted(((s, len(d)) for s, d in districts.items() if s in auto_chains), key=lambda x: -x[1])
    return dict(chains=chains)
