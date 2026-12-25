#!/usr/bin/env python3
"""Find drug lots in German health insurance tenders that received no offers.

Source: TED (Tenders Electronic Daily) contract award notices, read through the official search API.
Standard library only. See README.md.
"""
import argparse, csv, datetime as dt, functools, json, re, sys, time
import urllib.error, urllib.request

API = "https://api.ted.europa.eu/v3/notices/search"
NOTICE_URL = "https://ted.europa.eu/de/notice/-/detail/{}"

FIELDS = ["publication-number", "publication-date", "buyer-name", "procedure-identifier",
          "BT-21-Procedure", "BT-24-Procedure", "BT-137-Lot", "BT-21-Lot", "BT-24-Lot",
          "BT-13713-LotResult", "BT-142-LotResult", "BT-144-LotResult",
          "BT-759-LotResult", "BT-760-LotResult",
          "BT-27-Lot", "BT-27-Lot-Currency", "BT-36-Lot", "BT-262-Lot"]

INSURER = re.compile(
    r"\bAOK\b|krankenkasse|\bBKK\b|\bIKK\b|\bDAK\b|barmer|\bKKH\b|\bHKK\b|\bHEK\b|knappschaft"
    r"|ersatzkasse|spectrum\s?k|\bGWQ\b|\bSVLFG\b|landwirtschaftliche.*kasse|gesundheitskasse"
    r"|\bARGE\b.*(rabatt|kassen)|\bBITMARCK\b", re.I)
REBATE = re.compile(r"130\s?a\b.{0,40}(SGB|Sozialgesetzbuch)|rabattvertr|rabattvereinbarung", re.I | re.S)
OPEN_HOUSE = re.compile(r"open[\s-]?house|zulassungsverfahren|beitrittsoption|beitrittsverfahren", re.I)
ATC = re.compile(r"\b[ABCDGHJLMNPRSV]\d{2}[A-Z]{2}\d{2}\b")

REASONS = {
    "no-rece": "No offers received",
    "all-rej": "All offers withdrawn or inadmissible",
    "chan-need": "Buyer's needs changed",
    "ins-fund": "Insufficient funds",
    "no-signed": "Winner refused to sign",
    "one-admis": "Only one admissible offer",
    "rev-body": "Decision of a review body",
    "rev-buyer": "Buyer decision after a review request",
    "tch-pr-error": "Technical or procedural error",
    "other": "Other",
}
COLUMNS = ["status", "drug", "atc", "lot", "insurer", "tender", "open_house", "reason",
           "offers", "check", "estimated_value_eur", "months", "published", "notice", "procedure", "description", "url"]


def classify(code, reason, offers):
    """no_offers only on explicit evidence; everything else keeps its own status."""
    if code == "selec-w":
        return "awarded"
    if code == "open-nw":
        return "pending"
    if reason == "no-rece" or (offers == 0 and not reason):
        return "no_offers"
    if code == "clos-nw":
        return "not_awarded"
    return "unknown"


def pick(value):
    """TED returns text per language; prefer German."""
    if isinstance(value, dict):
        value = value.get("deu") or next(iter(value.values()), "")
    return value or ""


def as_list(value):
    value = pick(value)
    return value if isinstance(value, list) else [value] if value else []


RATES = "https://ec.europa.eu/budg/inforeuro/api/public/monthly-rates?lang=EN&year={}&month={}"
FALLBACK = {"CZK": 24.435, "DKK": 7.4737, "HUF": 369.73, "PLN": 4.4678, "RON": 5.3437, "BGN": 1.95583, "EUR": 1}  # December 2026


@functools.lru_cache(None)
def rates():
    """Currency units per euro: the European Commission's official rate for this month."""
    today = dt.date.today()
    try:
        found = {r["isoA3Code"]: float(r["value"]) for r in json.loads(request(RATES.format(today.year, today.month), tries=3))}
        return {**FALLBACK, **{k: v for k, v in found.items() if v > 0}}
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"Exchange rates not available, using saved ones: {e}", file=sys.stderr)
        return FALLBACK


def lot_extras(notice, lot_ids):
    """Estimated value (EUR) and contract months per lot, where really stated.

    Insurers often enter 0, 1 or -1 because the field is technically required.
    """
    values, months = as_list(notice.get("BT-27-Lot")), as_list(notice.get("BT-36-Lot"))
    currency = set(as_list(notice.get("BT-27-Lot-Currency")))
    rate = 1 if currency == {"EUR"} else rates().get(currency.pop()) if len(currency) == 1 else None
    if not rate or len(values) != len(lot_ids):
        rate, values = 1, [0] * len(lot_ids)
    if len(months) != len(lot_ids):
        months = [{}] * len(lot_ids)
    return {i: (round(float(v) / rate) if float(v) > 1 else "",
                m.get("value", "") if m.get("unit") == "MONTH" else "")
            for i, v, m in zip(lot_ids, values, months)}


def is_insurer_tender(notice):
    texts = [t for f in ("BT-21-Procedure", "BT-24-Procedure", "BT-21-Lot", "BT-24-Lot")
             for t in as_list(notice.get(f))]
    return bool(INSURER.search("; ".join(as_list(notice.get("buyer-name"))))
                or REBATE.search(" ".join(texts)))


def parse_notice(notice):
    """One row per lot. Raises ValueError if the per-lot lists do not line up."""
    get = lambda field: as_list(notice.get(field))
    number = notice["publication-number"]
    lot_ids, names, descriptions = get("BT-137-Lot"), get("BT-21-Lot"), get("BT-24-Lot")
    result_lots, codes, reasons = (get("BT-13713-LotResult"), get("BT-142-LotResult"),
                                   get("BT-144-LotResult"))
    if len(names) != len(lot_ids) or len(result_lots) != len(codes):
        raise ValueError("lot lists have different lengths")
    if not codes:
        raise ValueError("no lot results")
    # TED lists a reason only for lots without a winner, in the same order.
    if len(reasons) != codes.count("clos-nw"):
        raise ValueError("number of reasons differs from number of lots without a winner")
    if len(descriptions) != len(lot_ids):
        descriptions = [""] * len(lot_ids)
    lots = {i: (" ".join(n.split()), " ".join(d.split()))
            for i, n, d in zip(lot_ids, names, descriptions)}

    cpv = get("BT-262-Lot")
    cpv = dict(zip(lot_ids, cpv)) if len(cpv) == len(lot_ids) else {}
    extras = lot_extras(notice, lot_ids)

    # Offer counts are usable only if every result has exactly one.
    kinds, numbers = get("BT-760-LotResult"), get("BT-759-LotResult")
    offers = [int(float(v)) for k, v in zip(kinds, numbers) if k == "tenders"]
    if len(kinds) != len(numbers) or len(offers) != len(codes):
        offers = [None] * len(codes)

    title = " ".join(str(pick(notice.get("BT-21-Procedure"))).split())
    procedure_text = f'{title} {pick(notice.get("BT-24-Procedure"))}'
    buyer = "; ".join(dict.fromkeys(get("buyer-name")))
    reason_iter = iter(reasons)
    rows = {}
    for lot_id, code, count in zip(result_lots, codes, offers):
        reason = next(reason_iter) if code == "clos-nw" else ""
        status = classify(code, reason, count)
        # A lot can have several results: one award means the lot was filled.
        if lot_id in rows and (rows[lot_id]["status"] == "awarded" or status != "awarded"):
            continue
        name, description = lots.get(lot_id, ("", ""))
        rows[lot_id] = {
            "status": status, "drug": name or title,
            "atc": ", ".join(dict.fromkeys(ATC.findall(f"{name} {description}"))),
            "lot": lot_id, "insurer": buyer, "tender": title,
            "open_house": "yes" if OPEN_HOUSE.search(f"{procedure_text} {name} {description}") else "no",
            "reason": REASONS.get(reason, reason), "offers": "" if count is None else count,
            "check": f"CONFLICT: buyer also reported {count} offers"
                     if status == "no_offers" and count else "",
            "estimated_value_eur": extras.get(lot_id, ("", ""))[0],
            "months": extras.get(lot_id, ("", ""))[1],
            "cpv": cpv.get(lot_id, ""),
            "published": notice.get("publication-date", "")[:10], "notice": number,
            "procedure": pick(notice.get("procedure-identifier")),
            "description": description[:4000], "url": NOTICE_URL.format(number),
        }
    return list(rows.values())


def latest_per_lot(rows):
    """Later notices replace earlier results for the same lot.

    A later "pending" does not undo a decision: buyers mark lots that way in
    partial award notices that are about other lots.
    """
    latest = {}
    for row in sorted(rows, key=lambda r: (r["published"], r["notice"].zfill(16))):
        key = (row["procedure"] or row["notice"], row["lot"])
        if row["status"] == "pending" and key in latest:
            continue
        latest[key] = row
    return list(latest.values())


def request(url, body=None, tries=7):
    headers = {"User-Agent": "rabatt-scanner/1.0", "Accept": "*/*"}
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                detail = e.read(500).decode("utf8", "replace")
                raise RuntimeError(f"HTTP {e.code} from {url}: {detail}") from e
            if e.code == 429:  # too many requests, often shared with other sites on the server
                asked = e.headers.get("Retry-After", "")
                time.sleep(min(60, int(asked) if asked.isdigit() else 5 * (attempt + 1)))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == tries - 1 or "Tunnel connection failed" in str(e):
                raise RuntimeError(f"Cannot reach {url}: {e}") from e
        time.sleep(2 ** attempt)


def search(query, limit=100):
    notices, token = {}, None
    while True:
        body = {"query": query, "fields": FIELDS, "limit": limit, "scope": "ALL",
                "paginationMode": "ITERATION"}
        if token:
            body["iterationNextToken"] = token
        page = json.loads(request(API, body))
        if page.get("timedOut"):
            raise RuntimeError("TED search timed out; try a shorter date range")
        for notice in page["notices"]:
            notices[notice["publication-number"]] = notice
        token = page.get("iterationNextToken")
        if not page["notices"] or not token:
            break
    if len(notices) != page["totalNoticeCount"]:
        raise RuntimeError(f"TED reported {page['totalNoticeCount']} notices but sent {len(notices)}")
    return list(notices.values())


def build_query(since, until, country="DEU"):
    return (f"buyer-country={country} AND classification-cpv=33600000 AND notice-type=can-standard "
            f"AND publication-date>={since:%Y%m%d} AND publication-date<={until:%Y%m%d}")


def scan(since, until, country="DEU"):
    """Germany: health insurers only. Elsewhere: every public buyer, mostly hospitals."""
    notices = search(build_query(since, until, country))
    insurers = [n for n in notices if country != "DEU" or is_insurer_tender(n)]
    print(f"{country}: {len(notices)} award notices, {len(insurers)} used",
          file=sys.stderr)
    rows, failed = [], []
    for notice in insurers:
        try:
            rows += parse_notice(notice)
        except ValueError as e:
            failed.append(f"{NOTICE_URL.format(notice['publication-number'])} ({e})")
    return latest_per_lot(rows), failed


def write_csv(rows, path):
    # Semicolon and BOM so German Excel opens it correctly.
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, COLUMNS, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    today = dt.date.today()
    p.add_argument("--since", type=dt.date.fromisoformat, default=today - dt.timedelta(days=365))
    p.add_argument("--until", type=dt.date.fromisoformat, default=today)
    p.add_argument("--all-unawarded", action="store_true",
                   help="also list lots that got no award for another reason")
    p.add_argument("--exclude-open-house", action="store_true")
    p.add_argument("--out", default="no_offers.csv")
    a = p.parse_args()
    try:
        rows, failed = scan(a.since, a.until)
    except RuntimeError as e:
        sys.exit(f"Error: {e}")
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    wanted = {"no_offers", "not_awarded", "unknown"} if a.all_unawarded else {"no_offers"}
    hits = [r for r in rows if r["status"] in wanted
            and not (a.exclude_open_house and r["open_house"] == "yes")]
    hits.sort(key=lambda r: (r["published"], r["insurer"], r["drug"]), reverse=True)
    write_csv(hits, a.out)
    print(f"Lots checked: {len(rows)} {counts}\nWritten: {len(hits)} to {a.out}")
    if failed:
        sys.exit(f"INCOMPLETE: check these {len(failed)} notices by hand:\n  " + "\n  ".join(failed))


if __name__ == "__main__":
    main()
