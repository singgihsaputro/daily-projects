import contextlib
import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import nego_gaji as ng  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ng.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, _ = run(*(argv + ("--json",)))
    return code, json.loads(out)


OPTS = {"ptkp": 54000000, "ptkp_status": "TK/0", "umk": 0, "jp_cap": 10547400, "kes_cap": 12000000,
        "jkk_rate": 0.24, "jkm_rate": 0.30}


class Arithmetic(unittest.TestCase):
    def test_takehome_matches_hand_calculation(self):
        # 14 jt: BPJS 120.000 + 280.000 + 105.474; taxable premiums 555.600 a month;
        # neto 174.667.200 - 6.000.000 - 4.625.688; PKP 110.041.000; tax 10.506.150 a year
        r = ng.takehome_of(14000000, 54000000, OPTS)
        self.assertEqual(r["bpjs_employee"], 505474)
        self.assertEqual(r["pph21_month"], 875512)
        self.assertEqual(r["takehome_month"], 14000000 - 505474 - 875512)

    def test_money_formats(self):
        for text, want in (("15jt", 15000000), ("15,5 juta", 15500000), ("Rp15.000.000", 15000000),
                           ("850rb", 850000), ("13,5jt", 13500000)):
            self.assertEqual(ng.parse_money(text), want, text)
        self.assertEqual(ng.amounts("ekspektasi saya 18-20 juta gross"), [(18000000, 20000000)])
        self.assertEqual(ng.amounts("plus a sign-on of 10 million"), [])
        self.assertEqual(ng.amounts("200 juta per tahun"), [(16666666, 16666666)])

    def test_target_inverts_takehome(self):
        code, d = run_json("target", "--takehome", "15jt", "--ptkp", "K/1")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(d["takehome_at_that_gross"], 15000000)
        r = ng.takehome_of(d["gross_to_ask"] - 50000, 63000000, OPTS)
        self.assertLess(r["takehome_month"], 15000000)


class Compare(unittest.TestCase):
    def test_ranking_and_red_flags(self):
        code, d = run_json("compare", os.path.join(FIX, "offers.csv"), "--current", "13jt")
        self.assertEqual(code, 1)
        self.assertEqual(d["ranking"][0], "PT Sinar Lestari Logistik")
        flags = " ".join(f["text"] for f in d["red_flags"]["PT Sinar Lestari Logistik"])
        self.assertIn("75%", flags)            # gaji pokok below 75% of upah
        self.assertIn("PKWT", flags)           # probation on a fixed-term contract
        self.assertIn("tunjangan tidak tetap", flags)
        awan = d["red_flags"]["PT Awan Kopi Teknologi"]
        self.assertEqual([f["severity"] for f in awan], ["info"])

    def test_employer_paid_tax_is_not_deducted(self):
        _, d = run_json("compare", os.path.join(FIX, "offers.csv"))
        kancil = [o for o in d["offers"] if o["name"].startswith("Kancil")][0]
        self.assertEqual(kancil["pph21_month"], 0)
        self.assertEqual(kancil["takehome_month"], 15000000 - kancil["bpjs_employee"])
        self.assertEqual(kancil["thr_net"], 15000000)

    def test_clean_offers_exit_zero(self):
        code, out, _ = run("compare", os.path.join(FIX, "offers_clean.csv"))
        self.assertEqual(code, 0)
        self.assertIn("None found", out)
        self.assertIn("PT Teluk Biru Solusi", out.split("Best on")[1].splitlines()[0])

    def test_unrecognised_csv(self):
        code, out, err = run("compare", os.path.join(FIX, "offers_bad.csv"))
        self.assertEqual(code, 2)
        self.assertIn("no gaji_pokok column", err)
        self.assertNotIn("Traceback", err)


class Plan(unittest.TestCase):
    def test_ceiling_and_unknown_offer(self):
        code, d = run_json("plan", os.path.join(FIX, "offers.csv"), "--offer", "awan", "--target", "19jt")
        self.assertEqual(code, 0)
        self.assertEqual(d["offer_gross"], 17000000)
        self.assertEqual(d["hidden_ceiling"], 18750000)
        code, _, err = run("plan", os.path.join(FIX, "offers.csv"), "--offer", "nothing")
        self.assertEqual(code, 2)
        self.assertIn("no offer named", err)


class Score(unittest.TestCase):
    def test_strong_negotiation(self):
        code, d = run_json("score", os.path.join(FIX, "nego_strong.md"), "--target", "19jt", "--walk-away", "17jt")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(d["score"], 90)
        self.assertEqual(d["outcome"]["final"], 18000000)
        ok = {c["id"]: c["ok"] for c in d["checks"]}
        self.assertTrue(ok["current_salary"])

    def test_weak_negotiation(self):
        code, d = run_json("score", os.path.join(FIX, "nego_weak.md"), "--walk-away", "17jt")
        self.assertEqual(code, 1)
        self.assertLess(d["score"], 40)
        ok = {c["id"]: c["ok"] for c in d["checks"]}
        for cid in ("no_instant_accept", "clarify", "no_need", "no_terserah", "current_salary", "hedges"):
            self.assertFalse(ok[cid], cid)
        self.assertTrue(any("below the walk-away" in s for s in d["severe"]))

    def test_english_transcript_ignores_sign_on_and_flags_ultimatum(self):
        code, d = run_json("score", os.path.join(FIX, "nego_english.md"))
        self.assertEqual(code, 1)
        self.assertEqual(d["outcome"]["offer"], 22000000)
        self.assertEqual(d["outcome"]["final"], 24500000)
        self.assertTrue(any("Ultimatum" in s for s in d["severe"]))
        anchor = [c for c in d["checks"] if c["id"] == "anchor"][0]
        self.assertTrue(anchor["ok"])

    def test_not_a_transcript(self):
        code, _, err = run("score", os.path.join(FIX, "not_a_transcript.txt"))
        self.assertEqual(code, 2)
        self.assertIn("no negotiation found", err)


if __name__ == "__main__":
    unittest.main()
