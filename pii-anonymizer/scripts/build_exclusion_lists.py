"""Build the bundled "not a person" phrase lists (run once, needs internet; the app itself never does).

Writes to src/pii_anonymizer/data/:
  schools.txt  US colleges (IPEDS, public domain) + world universities (Hipo list, MIT)
  brands.txt   company / brand names and aliases from Wikidata (CC0), popular entries only
  places.txt   countries, regions and cities of two or more words (pycountry ISO 3166 + GeoNames cities15000)
  places_single.txt  one-word places (countries, states/provinces, cities); only used with location context
               ("in Austin", "Charlotte, NC"), because many are also first names

Only phrases of two or more words are kept: a single word such as "Jordan" or "Chase" is far more often a
person than a brand, and single-word org/place hits are handled by the NER veto instead.

    pip install pycountry && python scripts/build_exclusion_lists.py
"""

from __future__ import annotations

import csv
import io
import json
import re
import ssl
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "src" / "pii_anonymizer" / "data"
UA = "pii-anonymizer-build/1.0 (one-off local list build)"
HIPO = "https://raw.githubusercontent.com/Hipo/university-domains-list/master/world_universities_and_domains.json"
IPEDS = "https://nces.ed.gov/ipeds/datacenter/data/HD2023.zip"
SPARQL = "https://query.wikidata.org/sparql"
GEONAMES = "https://download.geonames.org/export/dump/cities15000.zip"  # CC BY 4.0, https://www.geonames.org

# (Wikidata class, minimum sitelinks). Higher bar for the broad "business" classes.
WIKIDATA_CLASSES = [
    ("Q431289", 10),    # brand
    ("Q4830453", 30),   # business
    ("Q6881511", 30),   # enterprise
    ("Q891723", 20),    # public company
    ("Q1070990", 5),    # fashion house
]


def _ssl_context() -> ssl.SSLContext:
    try:  # python.org builds ship without system certificates; certifi is installed with spaCy
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def fetch(url: str, **headers) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **headers})
    with urllib.request.urlopen(req, timeout=120, context=_ssl_context()) as resp:
        return resp.read()


def words(phrase: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", phrase))


DANGLING = {"and", "of", "the", "for", "de", "la", "&"}


def usable(phrase: str) -> bool:
    ws = words(phrase)
    if ws and (ws[-1].casefold() in DANGLING or ws[0].casefold() in {"and", "of", "for"}):
        return False  # left over from stripping "Inc"/"Company": "Tiffany and"
    return 2 <= len(ws) <= 8 and len(phrase) <= 90 and not any(ch.isdigit() for ch in phrase) and phrase[:1].isupper()


def write(name: str, phrases: set[str]) -> None:
    out = DATA / name
    clean = sorted({" ".join(p.split()) for p in phrases if usable(p)}, key=str.casefold)
    out.write_text("\n".join(clean) + "\n", encoding="utf-8")
    print(f"{name}: {len(clean)} phrases")


def schools() -> set[str]:
    found: set[str] = set()
    for item in json.loads(fetch(HIPO)):
        found.add(item["name"])
    with zipfile.ZipFile(io.BytesIO(fetch(IPEDS))) as z:
        member = next(n for n in z.namelist() if n.lower().endswith(".csv") and "hd" in n.lower())
        text = z.read(member).decode("latin-1")
    for row in csv.DictReader(io.StringIO(text)):
        found.add(row["INSTNM"])
        for alias in re.split(r"\s*\|\s*", row.get("IALIAS") or ""):
            if alias:
                found.add(alias)
    # "East Carolina University" is also written "East Carolina" or "ECU": add the core without the type word.
    extra = set()
    for name in found:
        m = re.fullmatch(r"(?:The )?(.+?) (?:University|College|Institute|School|Academy)(?: of .+)?", name)
        if m and len(words(m.group(1))) >= 2:
            extra.add(m.group(1))
        m = re.fullmatch(r"(?:University|College|Institute) of (.+)", name)
        if m and len(words(m.group(1))) >= 2:
            extra.add(m.group(1))
    return found | extra


def wikidata(cls: str, min_links: int) -> set[str]:
    query = f"""
    SELECT ?l ?a WHERE {{
      ?i wdt:P31 wd:{cls} . ?i wikibase:sitelinks ?s . FILTER(?s >= {min_links})
      ?i rdfs:label ?l . FILTER(lang(?l) = "en")
      OPTIONAL {{ ?i skos:altLabel ?a . FILTER(lang(?a) = "en") }}
    }}"""
    url = SPARQL + "?" + urllib.parse.urlencode({"query": query})
    data = json.loads(fetch(url, Accept="application/sparql-results+json"))
    out: set[str] = set()
    for row in data["results"]["bindings"]:
        out.add(row["l"]["value"])
        if "a" in row:
            out.add(row["a"]["value"])
    return out


def brands() -> set[str]:
    out: set[str] = set()
    for cls, n in WIKIDATA_CLASSES:
        got: set[str] = set()
        for attempt in range(3):  # the public endpoint rate-limits; wait out a 429 and retry
            try:
                got = wikidata(cls, n)
                break
            except Exception as exc:  # a failure on one class should not lose the others
                print(f"  wikidata {cls}: {exc}", file=sys.stderr, flush=True)
                time.sleep(65 if "429" in str(exc) else 5)
        time.sleep(5)
        print(f"  wikidata {cls}: {len(got)} labels")
        out |= got
    legal = re.compile(r"[,.]?\s+(?:Inc|LLC|Ltd|Corp|Corporation|Co|Company|PLC|GmbH|S\.A|AG)\.?$", re.I)
    extra = {legal.sub("", n) for n in out}  # "Kate Spade & Company" -> "Kate Spade &"... filtered by usable()
    return {n for n in out | extra if not n.endswith("&")}


def places() -> set[str]:
    """Every place name (any word count); ``main`` splits them into multi-word and single-word lists."""
    import pycountry

    out: set[str] = set()
    for c in pycountry.countries:
        out.update(filter(None, (c.name, getattr(c, "official_name", None), getattr(c, "common_name", None))))
    for sub in pycountry.subdivisions:
        out.add(sub.name)
    with zipfile.ZipFile(io.BytesIO(fetch(GEONAMES))) as z:
        text = z.read("cities15000.txt").decode("utf-8")
    for row in csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE):
        out.add(row[1])  # name
        out.add(row[2])  # ascii name
    return out


def write_single(name: str, phrases: set[str]) -> None:
    ok = {
        " ".join(p.split()) for p in phrases
        if len(words(p)) == 1 and 3 <= len(p) <= 40 and p[:1].isupper() and not any(ch.isdigit() for ch in p)
    }
    (DATA / name).write_text("\n".join(sorted(ok, key=str.casefold)) + "\n", encoding="utf-8")
    print(f"{name}: {len(ok)} phrases")


def main() -> None:
    which = set(sys.argv[1:]) or {"schools", "brands", "places"}  # e.g. `build_exclusion_lists.py brands`
    DATA.mkdir(parents=True, exist_ok=True)
    if "schools" in which:
        write("schools.txt", schools())
    if "brands" in which:
        write("brands.txt", brands())
    if "places" in which:
        found = places()
        write("places.txt", found)
        write_single("places_single.txt", found)


if __name__ == "__main__":
    main()
