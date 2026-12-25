"""Offline tests on synthetic notices shaped like TED search API results."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
import scanner
import translate
import update


def notice(results, buyer="AOK Beispiel", number="1-2026", date="2026-01-01+01:00", title="Rabattverträge"):
    """results: list of (lot, code, reason, offers)"""
    lots = list(dict.fromkeys(r[0] for r in results))
    return {
        "publication-number": number, "publication-date": date, "procedure-identifier": "proc-1",
        "buyer-name": {"deu": [buyer]}, "BT-21-Procedure": {"deu": title},
        "BT-137-Lot": lots, "BT-21-Lot": {"deu": [f"Drug {i}" for i in lots]},
        "BT-24-Lot": {"deu": ["ATC A10BA02" for _ in lots]},
        "BT-13713-LotResult": [r[0] for r in results], "BT-142-LotResult": [r[1] for r in results],
        "BT-144-LotResult": [r[2] for r in results if r[2]],
        "BT-759-LotResult": [str(r[3]) for r in results if r[3] is not None],
        "BT-760-LotResult": ["tenders" for r in results if r[3] is not None],
    }


def statuses(n):
    return {r["lot"]: r["status"] for r in scanner.parse_notice(n)}


class Tests(unittest.TestCase):
    def test_reasons_go_to_the_right_lots(self):
        n = notice([("L1", "selec-w", "", 2), ("L2", "clos-nw", "chan-need", 0),
                    ("L3", "open-nw", "", 1), ("L4", "clos-nw", "no-rece", 0)])
        self.assertEqual(statuses(n), {"L1": "awarded", "L2": "not_awarded", "L3": "pending", "L4": "no_offers"})

    def test_row_content(self):
        row = scanner.parse_notice(notice([("L1", "clos-nw", "no-rece", 0)]))[0]
        self.assertEqual((row["drug"], row["atc"], row["insurer"], row["published"], row["check"]),
                         ("Drug L1", "A10BA02", "AOK Beispiel", "2026-01-01", ""))

    def test_conflicting_notice_is_flagged(self):
        row = scanner.parse_notice(notice([("L1", "clos-nw", "no-rece", 6)]))[0]
        self.assertIn("6 offers", row["check"])

    def test_misaligned_lists_are_rejected(self):
        n = notice([("L1", "clos-nw", "no-rece", 0), ("L2", "clos-nw", "other", 1)])
        n["BT-144-LotResult"].pop()
        self.assertRaises(ValueError, scanner.parse_notice, n)

    def test_any_award_fills_the_lot(self):
        a, b = ("L1", "clos-nw", "no-rece", 0), ("L1", "selec-w", "", 1)
        self.assertEqual(statuses(notice([a, b])), {"L1": "awarded"})
        self.assertEqual(statuses(notice([b, a])), {"L1": "awarded"})

    def test_values_skip_placeholders(self):
        n = notice([(i, "clos-nw", "no-rece", 0) for i in ("L1", "L2", "L3")])
        n.update({"BT-27-Lot": ["1.00", "142672.61", "0.00"], "BT-27-Lot-Currency": ["EUR"],
                  "BT-36-Lot": [{"value": "24", "unit": "MONTH"}] * 3})
        got = [(r["estimated_value_eur"], r["months"]) for r in scanner.parse_notice(n)]
        self.assertEqual(got, [("", "24"), (142673, "24"), ("", "24")])
        n["BT-27-Lot"].pop()  # cannot be matched to lots any more
        self.assertEqual([r["estimated_value_eur"] for r in scanner.parse_notice(n)], ["", "", ""])

    def test_danish_quantities(self):
        text = ("omfatter følgende lægemidler: ATC Kode: L01EF02 · Generisk navn: Ribociclib · "
                "Dispenseringsform: Tabletter · Styrke: 200 mg · Pakning: 21 stk · Enhedsværdi: 0,45 g · "
                "Mængde i enheder: 36522 ··· ATC Kode: L01EF02 · Generisk navn: Ribociclib · "
                "Dispenseringsform: Tabletter · Styrke: 200 mg · Enhedsværdi: 0,45 g · "
                "Mængde i enheder: 83622. Hvert udbudsnummer: se 5.")
        got = [update.quantity_text(i) for i in update.danish_items({"description": text})]
        self.assertEqual(got, ["200 mg, 21 stk: 36,522 units (1 unit = 0,45 g)",
                               "200 mg: 83,622 units (1 unit = 0,45 g)"])

    def test_english_names(self):
        for title, country, english in [
                ("COMPR. FILM. FLUCONAZOLUM 50mg", "ROU", "Fluconazole, film-coated tablets"),
                ("флуконазол", "BGR", "Fluconazole"), ("flukonasool", "EST", "Fluconazole"),
                ("Hüdrokortisoon salv", "EST", "Hydrocortisone, ointment"),
                ("Aciclovir (AUS) - DAK-G, KKH", "DEU", "Aciclovir, eye ointment"),
                ("NATRII CHLORIDUM 0.9% sol.perf", "ROU", "Sodium chloride, infusion"),
                ("Pakiet nr 6", "POL", "Lot 6, contents not named")]:
            self.assertEqual(translate.translate(title, country)[0], english)

    def test_similar_drugs_are_not_mixed_up(self):
        for title, english in [("Prednisolon", "Prednisolone"), ("Prednison", "Prednisone"),
                               ("Cefotaxim", "Cefotaxime"), ("Betadine", "Povidone-iodine"),
                               ("Hydroxyzin", "Hydroxyzine"), ("Hydralazin", "Hydralazine")]:
            self.assertEqual(translate.translate(title)[0], english)
        self.assertEqual(translate.translate("Prednisalon"), ("", ""))  # unreviewed typo

    def test_same_drug_has_one_key(self):
        def key(title, country=""):
            return translate.detail(title, country)[2:]
        self.assertEqual(key("SALBUTAMOLUM 4MG"), ("Salbutamol", ""))  # "salb" is not a Salbe
        self.assertEqual(key("Fluconazolum 50 mg caps."), ("Fluconazole", "capsules"))
        self.assertEqual(key("флуконазол")[0], "Fluconazole")
        self.assertEqual(key("Amlodipin + Perindopril")[0], key("Perindopril/Amlodipin")[0])
        self.assertEqual(key("Pakiet nr 6")[0], "")
        self.assertEqual(key("Latanoprost + Unbekanntol")[0], "")  # incomplete: do not count

    def test_only_new_notices_are_fetched(self):
        day, asked = dt.date(2026, 3, 1), []
        def fake(results):
            def scan(since, until, code):
                asked.append(since)
                return results, []
            return scan
        def lots(status, date, number):
            return scanner.parse_notice(notice([("L1", status, "no-rece" if status == "clos-nw" else "", 0)],
                                               number=number, date=date))
        real = scanner.scan, update.CACHE
        with tempfile.TemporaryDirectory() as folder:
            try:
                update.CACHE = Path(folder)
                scanner.scan = fake(lots("clos-nw", "2026-02-20", "9-2026"))
                self.assertEqual(update.collect("DEU", 365, day)[0][0]["status"], "no_offers")
                scanner.scan = fake(lots("open-nw", "2026-03-05", "10-2026"))
                self.assertEqual(update.collect("DEU", 365, day + dt.timedelta(9))[0][0]["status"], "no_offers")
                scanner.scan = fake(lots("selec-w", "2026-03-12", "11-2026"))
                self.assertEqual(update.collect("DEU", 365, day + dt.timedelta(12))[0][0]["status"], "awarded")
                scanner.scan = fake([])
                update.collect("DEU", 365, day + dt.timedelta(40))  # time for a complete scan
            finally:
                scanner.scan, update.CACHE = real
        self.assertEqual([(day - a).days for a in asked], [365, 4, -5, 325])

    def test_danish_placeholder(self):
        self.assertIn("not known", update.quantity_text(("X", "", "1 mg", "", "1 g", "999")))
        self.assertIn("1,999 units", update.quantity_text(("X", "", "1 mg", "", "1 g", "1999")))

    def test_hospital_is_ignored(self):
        r = [("L1", "clos-nw", "no-rece", 0)]
        self.assertFalse(scanner.is_insurer_tender(notice(r, buyer="Klinikum X", title="Arzneimittel")))
        self.assertTrue(scanner.is_insurer_tender(notice(r, buyer="GWQ ServicePlus AG", title="Arzneimittel")))

    def test_later_notice_wins_but_pending_does_not(self):
        def merged(later):
            a = scanner.parse_notice(notice([("L1", "clos-nw", "no-rece", 0)], number="9-2026"))
            b = scanner.parse_notice(notice([("L1", later, "", 1)], number="10-2026", date="2026-02-01"))
            return [r["status"] for r in scanner.latest_per_lot(b + a)]
        self.assertEqual(merged("selec-w"), ["awarded"])
        self.assertEqual(merged("open-nw"), ["no_offers"])



class Currency(unittest.TestCase):
    def test_other_currencies_become_euros(self):
        old, scanner.rates = scanner.rates, lambda: {"RON": 5.0}
        try:
            n = {"BT-27-Lot": ["1000", "1"], "BT-27-Lot-Currency": ["RON", "RON"]}
            self.assertEqual([v for v, _ in scanner.lot_extras(n, ["a", "b"]).values()], [200, ""])
            n["BT-27-Lot-Currency"] = ["XXX", "XXX"]
            self.assertEqual([v for v, _ in scanner.lot_extras(n, ["a", "b"]).values()], ["", ""])
            n["BT-27-Lot-Currency"] = ["RON", "EUR"]
            self.assertEqual([v for v, _ in scanner.lot_extras(n, ["a", "b"]).values()], ["", ""])
        finally:
            scanner.rates = old


if __name__ == "__main__":
    unittest.main()
