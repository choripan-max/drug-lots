#!/usr/bin/env python3
"""Scan all countries and write site/data/<CODE>.json plus site/data/index.json.

Usage: update.py [folder with the previous <CODE>.json files]
Lots not in the previous file are marked new. If a country fails, its old file is kept.
"""
import datetime as dt, hashlib, json, os, re, sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import partial
from pathlib import Path
import scanner
import translate

# code: (name, days to look back). Shorter where there are thousands of lots a year.
COUNTRIES = {"DEU": ("Germany", 365), "BGR": ("Bulgaria", 365), "HRV": ("Croatia", 365),
             "CZE": ("Czechia", 365), "DNK": ("Denmark", 365), "EST": ("Estonia", 365),
             "HUN": ("Hungary", 365), "ITA": ("Italy", 365), "LTU": ("Lithuania", 365),
             "POL": ("Poland", 180), "PRT": ("Portugal", 365), "ROU": ("Romania", 90),
             "SVK": ("Slovakia", 365), "SVN": ("Slovenia", 365), "ESP": ("Spain", 365)}
TAGS = [("AOK", r"\bAOK\b"), ("BARMER", r"\bBARMER\b"), ("DAK", r"\bDAK\b"), ("GWQ", r"\bGWQ\b"),
        ("HEK", r"\bHEK\b"), ("hkk", r"\bhkk\b"), ("IKK classic", r"\bIKK classic\b"),
        ("KKH", r"\bKKH\b"), ("TK", r"\bTK\b|Techniker"), ("Knappschaft", r"Knappschaft"),
        ("BKK", r"\bBKK\b"), ("SVLFG", r"\bSVLFG\b")]
# Medicines are CPV 33600000-33692999; 336930 onwards is reagents, clinical products etc.
MEDICINE = re.compile(r"336[0-8]|3369[0-2]")
CACHE = Path("cache")  # what earlier scans found; safe to delete
OUT = Path(os.environ.get("DATA_DIR", "site/data"))


def write(file, text):
    """Replace the file in one step, so that nobody ever reads half a file."""
    part = file.with_name(file.name + ".part")
    part.write_text(text, encoding="utf8")
    os.replace(part, file)


def insurers(row):
    """The lot title often names the insurers it is for; otherwise use the buyer."""
    for source in (row["drug"], row["insurer"]):
        found = [name for name, pattern in TAGS if re.search(pattern, source, re.I)]
        if found:
            return found
    return [row["insurer"][:60]]


def is_medicine(row):
    return bool(row["atc"] or MEDICINE.match(row["cpv"]))


def lot_name(row):
    """Titles like "Pakiet nr 6" say nothing: add the start of the description."""
    words = [w for w in re.findall(r"[^\W\d_]{4,}", row["drug"])
             if not re.match(r"(?i)pakiet|część|lotto|lote|partie|část|časť|dalis|udbudsnummer|sklop"
                             r"|grupa|позиция|обособена|номенклатур|lotul|pirkimo|zadanie|ravim$|osa$", w)]
    extra = re.sub(r"^.*?omfatter følgende lægemidler:\s*", "", row["description"])  # Danish boilerplate
    if words or not extra or extra == row["drug"]:
        return row["drug"][:200]
    return f'{row["drug"][:60]}: {extra[:140]}'


def danish_items(row):
    """Amgros lists every drug in a lot with strength, unit and estimated quantity."""
    items = []
    for part in row["description"].split("ATC Kode:")[1:]:
        pairs = (field.partition(":") for field in part.split("·"))
        fields = {name.strip(): value.strip() for name, _, value in pairs}
        quantity = re.match(r"\d+(?:[.,]\d+)*", fields.get("Mængde i enheder", ""))
        if "Generisk navn" in fields and quantity:
            items.append((fields["Generisk navn"], fields.get("Dispenseringsform", ""),
                          fields.get("Styrke", ""), fields.get("Pakning", ""),
                          fields.get("Enhedsværdi", ""), quantity[0].rstrip(".,")))
    return items


def quantity_text(item):
    _, _, strength, pack, unit, number = item
    label = ", ".join(x for x in (strength, pack) if x)
    if re.fullmatch(r"9{2,}", number):  # 99, 999, 9999: far too common to be real estimates
        return (f"{label}: " if label else "") + f"not known (notice says {number}, probably a placeholder)"
    number = f"{int(number):,}" if number.isdigit() else number
    return (f"{label}: " if label else "") + f"{number} units" + (f" (1 unit = {unit})" if unit else "")


def row_facts(r, code):
    """What the page needs from one lot; "show" only for lots without offers."""
    items = danish_items(r) if code == "DNK" else []
    name = ", ".join(dict.fromkeys(f"{i[0]}, {i[1]}".strip(", ") for i in items)) or lot_name(r)
    english, _, substance, form = translate.detail(name, code)
    facts = {"id": f'{r["procedure"] or r["notice"]}/{r["lot"]}', "published": r["published"],
             "status": r["status"], "substance": substance, "value": r["estimated_value_eur"] or 0,
             "title": r["drug"][:80]}
    if r["status"] == "no_offers":
        facts["show"] = {
            "id": facts["id"], "drug": name, "substance": substance, "form": form,
            "english": english or ("Contrast media" if r["atc"].startswith("V08") else ""),
            "quantity": [quantity_text(i) for i in items], "atc": r["atc"],
            "insurers": insurers(r) if code == "DEU" else [r["insurer"][:90]],
            "tender": r["tender"][:160], "open_house": code == "DEU" and r["open_house"] == "yes",
            "conflict": r["offers"] if r["check"] else 0, "published": r["published"],
            "months": int(r["months"] or 0), "url": r["url"]}
    return facts


def program_version():
    """Changes when the programs or word lists change: remembered lots are then read again."""
    here = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in ("scanner.py", "translate.py", "update.py", "names.txt", "words.txt"):
        digest.update((here / name).read_bytes())
    return digest.hexdigest()[:16]


def collect(code, days, today):
    """All lots of the period. Only new notices are downloaded if the rest is remembered in CACHE."""
    first, version = today - dt.timedelta(days=days), program_version()
    file = CACHE / f"{code}.json"
    known = json.loads(file.read_text(encoding="utf8")) if file.exists() else {}
    day = dt.date.fromisoformat
    # Everything is read again after a month or so, on a different day for each country.
    limit = 30 + list(COUNTRIES).index(code)
    if known.get("version") != version or not (0 <= (today - day(known["complete"])).days < limit
                                               and day(known["until"]) <= today):
        known = {}
    since = max(first, day(known["until"]) - dt.timedelta(days=4)) if known else first
    rows, failed = scanner.scan(since, today, code)
    lots = {r["id"]: r for r in known.get("rows", []) if r["published"] >= first.isoformat()}
    for r in rows:
        key = f'{r["procedure"] or r["notice"]}/{r["lot"]}'
        if r["status"] == "pending" and key in lots:
            continue
        lots.pop(key, None)
        if code == "DEU" or is_medicine(r):
            lots[key] = row_facts(r, code)
    failed = list(dict.fromkeys(known.get("failed", []) + failed))
    CACHE.mkdir(parents=True, exist_ok=True)
    write(file, json.dumps({"version": version, "until": today.isoformat(), "failed": failed,
                            "complete": known.get("complete", today.isoformat()), "rows": list(lots.values())},
                           ensure_ascii=False, separators=(",", ":")))
    return list(lots.values()), failed


def update(code, old_dir, today=None):
    name, days = COUNTRIES[code]
    old_file = old_dir / f"{code}.json" if old_dir else None
    old = json.loads(old_file.read_text(encoding="utf8")) if old_file and old_file.exists() else None
    seen = {l["id"]: l["first_seen"] for l in old["lots"]} if old else {}
    today = today or dt.date.today()
    try:
        rows, failed = collect(code, days, today)
        # The same value on three or more different lots of a tender is the tender's total.
        same = {}
        for r in rows:
            same.setdefault((r["id"].rpartition("/")[0], r["value"]), set()).add(r["title"])
        lots, drugs = [], {}
        for r in rows:
            if r["substance"] and r["status"] != "pending":  # how often is this drug tendered at all?
                drugs[r["substance"]] = drugs.get(r["substance"], 0) + 1
            if r["status"] == "no_offers":
                total = len(same[r["id"].rpartition("/")[0], r["value"]]) >= 3
                lots.append({**r["show"], "value": 0 if total else r["value"],
                             "first_seen": seen.get(r["id"], today.isoformat() if old else "")})
        if not lots or (old and len(lots) < len(old["lots"]) / 2):
            raise RuntimeError(f"only {len(lots)} lots found, was {len(old['lots']) if old else 0}")
    except Exception as e:  # one broken country must not stop the others
        if old:
            write(OUT / f"{code}.json", old_file.read_text(encoding="utf8"))
        return code, old, [], f"{type(e).__name__}: {e}"
    lots.sort(key=lambda l: (l["published"], l["drug"]), reverse=True)
    data = {"scanned": today.isoformat(), "days": days, "checked": len(rows),
            "unreadable": failed, "drugs": drugs, "lots": lots}
    write(OUT / f"{code}.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace('},{"id"', '},\n{"id"'))
    return code, data, [l for l in lots if l["first_seen"] == today.isoformat()], ""


def main():
    old_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if old_dir and old_dir.resolve() == OUT.resolve():
        sys.exit("The previous files must be in a different folder")
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        pool = ProcessPoolExecutor(4)
        pool.submit(int).result()
    except (OSError, ImportError, RuntimeError):  # some web hosts do not allow this
        pool = ThreadPoolExecutor(4)
    with pool:
        results = list(pool.map(partial(update, old_dir=old_dir), COUNTRIES))
    index = [{"code": c, "name": COUNTRIES[c][0], "lots": len(d["lots"])} for c, d, _, _ in results if d]
    write(OUT / "index.json", json.dumps(index, indent=0))
    for code, data, new, error in results:
        if error:
            print(f"FAILED {code}: {error}")
        else:
            print(f"{code}: {len(data['lots'])} of {data['checked']} medicine lots without offers, "
                  f"{len(new)} new, {len(data['unreadable'])} unreadable notices")
    fresh = [l for r in results for l in r[2]]
    print(f"Without English name: {sum(not l['english'] for l in fresh)} of {len(fresh)} new lots")
    checks = {(w, translate.near(w)) for l in fresh for w in re.findall(r"[^\W\d_]{4,}", l["drug"])}
    for word, name in sorted(c for c in checks if c[1]):
        print(f"CHECK SPELLING: {word} = {name}?")
    for l in next(r[2] for r in results if r[0] == "DEU"):
        print("NEW DEU:", l["drug"], "|", ", ".join(l["insurers"]), "|", l["url"])
    if any(r[3] for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
