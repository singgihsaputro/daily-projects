import argparse
import csv
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "loan_sim.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import loan_sim as ls  # noqa: E402


def kpr(**kw):
    base = dict(price=None, dp=None, loan=None, tenor="20y", rates="3.75:3y,11", provisi=None, admin=None, stress=None,
                income=None, prepay=None, prepay_mode="installment", payoff_at=None, penalty=None, csv=None, json=False)
    base.update(kw)
    return ls.kpr(argparse.Namespace(**base))


class LoanSimTest(unittest.TestCase):
    def test_parsing_indonesian_amounts_and_periods(self):
        for text, value in (("850jt", 850000000), ("1,2M", 1200000000), ("500rb", 500000), ("Rp850.000.000", 850000000),
                            ("850 juta", 850000000), ("1.5 miliar", 1500000000), ("1,250,000", 1250000)):
            self.assertEqual(ls.parse_money(text), value, text)
        self.assertEqual([ls.parse_months(x) for x in ("20y", "240m", "3th", "36bln", "2.5y")], [240, 240, 36, 36, 30])
        self.assertEqual(ls.parse_tiers("3.75:3y,11", 240), [(3.75, 36), (11.0, 204)])
        with self.assertRaises(ValueError):
            ls.parse_tiers("3.75:25y,11", 240)
        with self.assertRaises(ValueError):
            ls.parse_money("lima juta")

    def test_annuity_matches_the_formula(self):
        self.assertAlmostEqual(ls.payment(680000000, 3.75, 240), 4031640.5, delta=1)
        self.assertEqual(ls.payment(1200, 0, 12), 100)

    def test_fixed_then_floating_jump(self):
        r, rows = kpr(price="850jt", dp="20%", provisi="1%", admin="500rb", stress="2", income="25jt")
        self.assertEqual(r["loan"], 680000000)
        p = r["summary"]["periods"]
        self.assertEqual((p[0]["installment"], p[1]["from_month"], p[1]["installment"]), (4031641, 37, 6593371))
        self.assertEqual(r["jump"]["pct"], 63.5)
        self.assertEqual(r["summary"]["upfront_fees"], 7300000)
        self.assertEqual(r["affordability"]["ratio_pct"], 26.4)
        self.assertGreater(r["stress"]["installment"], p[1]["installment"])
        self.assertEqual(len(rows), 240)
        self.assertEqual(rows[-1]["balance"], 0)
        # Principal repaid equals the loan.
        self.assertEqual(sum(x["principal"] for x in rows), 680000000)

    def test_fees_raise_the_effective_cost(self):
        no_fee, _ = kpr(loan="500jt", rates="9")
        fee, _ = kpr(loan="500jt", rates="9", provisi="1%", admin="1jt")
        self.assertAlmostEqual(no_fee["summary"]["effective_yearly_cost_pct"], 9.0, delta=0.02)
        self.assertGreater(fee["summary"]["effective_yearly_cost_pct"], 9.1)

    def test_prepayment_and_payoff_with_penalty(self):
        r, rows = kpr(loan="500jt", tenor="15y", rates="4.5:2y,6.5:1y,10.5", prepay=["36:100jt"], penalty="3%")
        ev = [e for e in r["events"] if "prepay" in e][0]
        self.assertEqual((ev["month"], ev["prepay"], ev["penalty"]), (36, 100000000, 3000000))
        self.assertLess(ev["installment"], r["summary"]["periods"][1]["installment"])
        r2, rows2 = kpr(loan="500jt", tenor="15y", rates="4.5:2y,10.5", prepay=["36:100jt"], prepay_mode="tenor")
        self.assertLess(len(rows2), 180)  # same installment, finished sooner
        r3, rows3 = kpr(loan="500jt", tenor="15y", rates="10", payoff_at="5y", penalty="2%")
        self.assertEqual(len(rows3), 60)
        self.assertEqual(rows3[-1]["balance"], 0)
        self.assertGreater(rows3[-1]["penalty"], 0)

    def test_flat_rate_is_about_double_effective(self):
        r = ls.flat(argparse.Namespace(loan="30jt", rate="7%", tenor="3y", json=False))
        self.assertEqual((r["installment"], r["total_interest"]), (1008334, 6300000))
        self.assertAlmostEqual(r["effective_rate_pct"], 12.83, delta=0.05)

    def test_the_cheapest_offer_depends_on_how_long_you_keep_the_loan(self):
        def best(horizon):
            r = ls.compare(argparse.Namespace(offers=os.path.join(FIX, "offers.csv"), loan="680jt", tenor="20y",
                                              horizon=horizon, json=False))
            costs = [o["cost_over_period"] for o in r["offers"]]
            self.assertEqual(costs, sorted(costs))
            return r["offers"][0]
        self.assertEqual(best("3y")["name"], "Bank Contoh A")  # cheapest teaser rate, sold or refinanced early
        self.assertEqual(best("5y")["name"], "Bank Contoh B")  # A's floating years and 3% penalty catch up
        full = best(None)
        self.assertEqual(full["name"], "Bank Contoh C (syariah-style fixed)")  # over 20 years, the flat 7.25%
        a = ls.compare(argparse.Namespace(offers=os.path.join(FIX, "offers.csv"), loan="680jt", tenor="20y",
                                          horizon="3y", json=False))["offers"][0]
        self.assertEqual(a["after_fixed"], 6593371)  # shown even when paid off before the floating period

    def test_cli_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "s.csv")
            p = subprocess.run([sys.executable, SCRIPT, "kpr", "--price", "850jt", "--dp", "20%", "--tenor", "20y",
                                "--rates", "3.75:3y,11", "--csv", out], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("The installment goes from Rp4.031.641 to Rp6.593.371 in month 37", p.stdout)
            with open(out, newline="") as f:
                self.assertEqual(len(list(csv.DictReader(f))), 240)
        bad = subprocess.run([sys.executable, SCRIPT, "kpr", "--loan", "lima", "--tenor", "1y", "--rates", "9"],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("not an amount", bad.stderr)


if __name__ == "__main__":
    unittest.main()
