import json
import os
import subprocess
import sys
import unittest
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "lembur.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import lembur as L  # noqa: E402


def fx(name):
    return os.path.join(FIX, name)


def run(att, emp, extra=()):
    holidays = {}
    for p in extra:
        holidays.update(L.read_holidays(p))
    opts = {"block": 0, "break_default": 60, "umk": 0, "tolerance": 1000}
    return L.compute(
        L.read_csv(fx(att), L.ATT_COLUMNS, ("name", "date", "in", "out"), "absensi"),
        L.read_csv(fx(emp), L.EMP_COLUMNS, ("name",), "karyawan"),
        holidays, opts)


def by_name(result):
    return {e["name"]: e for e in result["employees"]}


def texts(result, severity):
    return [p["employee"] + ": " + p["text"] for p in result["problems"] if p["severity"] == severity]


class TierTest(unittest.TestCase):
    def test_workday_first_hour_is_one_and_a_half(self):
        parts, beyond = L.split_tiers(150, "workday")
        self.assertEqual(parts, [(60, Fraction(3, 2)), (90, Fraction(2))])
        self.assertEqual(beyond, 0)

    def test_rest_day_tables(self):
        # 5-day week: hours 1-8 x2, 9th x3, 10th-12th x4
        self.assertEqual(L.split_tiers(600, "rest5")[0], [(480, 2), (60, 3), (60, 4)])
        # 6-day week: hours 1-7 x2, 8th x3, 9th-11th x4; beyond the 11th is flagged
        parts, beyond = L.split_tiers(720, "rest6")
        self.assertEqual(parts, [(420, 2), (60, 3), (240, 4)])
        self.assertEqual(beyond, 60)
        # public holiday on the shortest workday: 1-5 x2, 6th x3, 7th-9th x4
        self.assertEqual(L.split_tiers(540, "rest6_short"), ([(300, 2), (60, 3), (180, 4)], 0))

    def test_money_formats(self):
        for text, want in (("Rp5.000.000", 5000000), ("6jt", 6000000), ("400rb", 400000),
                           ("4,5 jt", 4500000), ("6,000,000", 6000000), ("125.722", 125722), ("", 0)):
            self.assertEqual(L.parse_money(text), want, text)


class MainFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("absensi.csv", "karyawan.csv", [fx("libur-2027.txt")])
        cls.e = by_name(cls.r)

    def test_hourly_wage_is_one_173rd(self):
        self.assertEqual(self.e["Dewi Lestari"]["base"], 5500000)
        self.assertEqual(self.e["Dewi Lestari"]["hourly"], 31792)
        self.assertEqual(self.e["Yusuf Hidayat"]["hourly"], 34682)

    def test_seventy_five_percent_rule(self):
        agus = self.e["Agus Pratama"]
        self.assertEqual(agus["base"], 3375000)  # 75% of 4.5 million, not basic 3 million
        self.assertIn("75%", agus["basis"])

    def test_daily_worker_monthly_wage(self):
        self.assertEqual(self.e["Rina Marlina"]["base"], 150000 * 25)  # 6-day week

    def test_holiday_and_rest_day_amounts(self):
        days = {d["date"]: d for d in self.e["Dewi Lestari"]["days"]}
        self.assertEqual(days["2027-01-01"]["kind"], "holiday")
        self.assertEqual(days["2027-01-01"]["amount"], 254335)  # 4 h x 2 x 5.5M/173
        self.assertEqual(days["2027-01-09"]["kind"], "rest")
        self.assertEqual(days["2027-01-09"]["multiplied_hours"], 19)  # 8x2 + 1x3
        self.assertNotIn("2027-01-06", days)  # 8 hours on a 5-day week: no overtime

    def test_shortest_day_normal_hours(self):
        days = {d["date"]: d for d in self.e["Agus Pratama"]["days"]}
        self.assertEqual(days["2027-01-09"]["ot_min"], 120)  # Saturday: 7 h worked, 5 h normal
        self.assertEqual(days["2027-01-10"]["multiplied_hours"], 17)  # Sunday 8 h: 7x2 + 1x3

    def test_limits_and_underpayment_flagged(self):
        errs = "\n".join(texts(self.r, "error"))
        self.assertIn("Dewi Lestari: 2027-01-05: lembur 5 jam 30 menit di hari kerja", errs)
        self.assertIn("Rina Marlina: Minggu 2027-W02", errs)
        self.assertIn("kurang bayar Rp303.468", errs)
        self.assertIn("kurang bayar Rp445.374", errs)
        self.assertIn("Bambang Susilo", errs)
        self.assertEqual(self.e["Yusuf Hidayat"]["difference"], 0)

    def test_warnings(self):
        warns = "\n".join(texts(self.r, "warning"))
        self.assertIn("duplikat", warns)
        self.assertIn("2027-01-17: jam pulang kosong", warns)
        self.assertIn("2027-01-13: lembur 4 jam tercatat tanpa perintah", warns)

    def test_meal_reminder(self):
        self.assertIn("2027-01-05", self.e["Dewi Lestari"]["meal_days"])
        self.assertNotIn("2027-01-04", self.e["Dewi Lestari"]["meal_days"])


class EdgeTest(unittest.TestCase):
    def test_overnight_shift_and_holiday_on_short_day(self):
        r = run("malam-absensi.csv", "malam-karyawan.csv")
        days = {d["date"]: d for d in r["employees"][0]["days"]}
        self.assertEqual(days["2027-01-16"]["kind"], "holiday_short")
        self.assertEqual(days["2027-01-16"]["multiplied_hours"], 5 * 2 + 3 + 5 * 4)
        self.assertEqual(days["2027-01-18"]["ot_min"], 120)  # 22:00-08:00 minus 1 h break, 7 h normal
        self.assertTrue(any("tabel PP 35/2021 berhenti di jam ke-9" in t for t in texts(r, "error")))

    def test_rounding_block(self):
        self.assertEqual(L.round_down(105, 30), 90)
        self.assertEqual(L.round_down(105, 0), 105)


class CliTest(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)

    def test_clean_input_exits_zero(self):
        p = self.cli(fx("bersih-absensi.csv"), "--karyawan", fx("bersih-karyawan.csv"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("tidak ada masalah", p.stdout)
        self.assertIn("Rp125.722", p.stdout)

    def test_problems_exit_one_and_json(self):
        p = self.cli(fx("absensi.csv"), "--karyawan", fx("karyawan.csv"), "--libur", fx("libur-2027.txt"), "--json")
        self.assertEqual(p.returncode, 1)
        data = json.loads(p.stdout)
        self.assertEqual(data["total_due"], sum(e["due"] for e in data["employees"]))

    def test_wrong_file_exits_two_with_message(self):
        p = self.cli(fx("libur-2027.txt"), "--karyawan", fx("karyawan.csv"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("butuh kolom", p.stderr)
        self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()
