import datetime as dt
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "payroll_id.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import payroll_id as p  # noqa: E402

STAFF = os.path.join(HERE, "fixtures", "employees.csv")
OPTS = {"umk": 0, "jkk_rate": 0.24, "jkm_rate": 0.30, "jp_cap": 10547400, "kes_cap": 12000000}


def by_name(result):
    return {e["name"]: e for e in result["employees"]}


class ThrTest(unittest.TestCase):
    def setUp(self):
        self.rows = p.read_rows(STAFF)

    def test_full_and_prorated_thr(self):
        r = p.calc_thr(self.rows, dt.date(2026, 12, 25))
        e = by_name(r)
        self.assertEqual(r["deadline"], "2026-12-18")
        self.assertEqual(e["Budi Santoso"]["thr"], 8500000)            # 12+ months: basic + fixed allowance
        self.assertEqual(e["Sari Wulandari"]["months"], 6)
        self.assertEqual(e["Sari Wulandari"]["thr"], 2750000)          # 6/12 of 5.5jt
        self.assertEqual(e["Dewi Lestari"]["thr"], 400000)              # 1/12 of 4.8jt
        self.assertEqual(e["Joko Susilo"]["thr"], 3900000)              # daily worker: average monthly wage
        self.assertEqual(r["total"], 39550000)

    def test_leavers_pkwtt_within_30_days_vs_ended_pkwt(self):
        e = by_name(p.calc_thr(self.rows, dt.date(2026, 12, 25)))
        self.assertEqual(e["Rina Marlina"]["thr"], 6500000)
        self.assertIn("within 30 days", e["Rina Marlina"]["note"])
        self.assertEqual(e["Hendra Gunawan"]["thr"], 0)
        self.assertIn("not entitled", e["Hendra Gunawan"]["note"])

    def test_less_than_one_month_and_late_fine(self):
        rows = p.read_rows(os.path.join(HERE, "fixtures", "staff_en.csv"))
        r = p.calc_thr(rows, dt.date(2027, 1, 5), paid_on=dt.date(2027, 1, 2))
        e = by_name(r)
        self.assertEqual(e["Putri Anggraini"]["thr"], 6000000)          # 2025-12-20 to 2027-01-05: 12 months
        self.assertEqual(e["Wahyu Hidayat"]["thr"], 0)                  # 26 days
        self.assertEqual(r["late_fine"], 300000)                         # 5% of 6jt, paid after 2026-12-29
        self.assertTrue(any("fine" in w for w in r["warnings"]))

    def test_completed_months_end_of_month(self):
        self.assertEqual(p.completed_months(dt.date(2026, 1, 31), dt.date(2026, 2, 28)), 1)
        self.assertEqual(p.completed_months(dt.date(2026, 1, 15), dt.date(2026, 2, 14)), 0)


class BpjsTest(unittest.TestCase):
    def test_caps_extra_family_and_umk_floor(self):
        r = p.calc_bpjs(p.read_rows(STAFF), dict(OPTS, umk=5400000))
        e = by_name(r)
        agus = e["Agus Prasetyo"]
        self.assertEqual((agus["kes_er"], agus["kes_ee"]), (480000, 240000))  # capped at 12jt, +1% extra family
        self.assertEqual((agus["jp_er"], agus["jp_ee"]), (210948, 105474))    # capped at Rp10.547.400
        self.assertEqual((agus["jht_er"], agus["jht_ee"]), (647500, 350000))  # no cap
        self.assertEqual(agus["jkk"] + agus["jkm"], 94500)
        self.assertEqual(e["Dewi Lestari"]["base"], 5400000)
        self.assertEqual(e["Joko Susilo"]["base"], 3900000)                    # floor only for monthly staff
        self.assertEqual(len(r["warnings"]), 1)

    def test_jkk_rate_and_no_jp(self):
        row = {"name": "A", "basic": "10jt", "jp": "no"}
        r = p.calc_bpjs([row], dict(OPTS, jkk_rate=1.27))
        c = r["employees"][0]
        self.assertEqual(c["jkk"], 127000)
        self.assertEqual(c["jp_er"] + c["jp_ee"], 0)


class Pph21Test(unittest.TestCase):
    def test_annual_tax_and_last_month(self):
        r = p.calc_pph21(p.read_rows(STAFF), 2026, OPTS)
        e = by_name(r)
        budi = e["Budi Santoso"]
        self.assertEqual(budi["gross"], 126130800)
        self.assertEqual(budi["biaya_jabatan"], 6000000)
        self.assertEqual(budi["pension"], 3060000)
        self.assertEqual(budi["pkp"], 54070000)
        self.assertEqual(budi["tax"], 2703500)
        self.assertEqual(budi["last_month"], 253500)
        agus = e["Agus Prasetyo"]
        self.assertEqual(agus["pkp"], 182928000)
        self.assertEqual(agus["tax"], 21439200)                           # 5% x 60jt + 15% x 122.928jt
        self.assertNotIn("Joko Susilo", e)                                # daily worker: warned, skipped
        self.assertTrue(any("daily TER" in w for w in r["warnings"]))

    def test_partial_year_caps_biaya_jabatan_per_month(self):
        e = by_name(p.calc_pph21(p.read_rows(STAFF), 2026, OPTS))
        self.assertEqual(e["Sari Wulandari"]["months"], 7)
        self.assertEqual(e["Dewi Lestari"]["months"], 2)
        self.assertLessEqual(e["Dewi Lestari"]["biaya_jabatan"], 1000000)

    def test_pasal17_layers_and_ptkp(self):
        self.assertEqual(p.pasal17(600000000)[0], 3000000 + 28500000 + 62500000 + 30000000)
        self.assertEqual(p.parse_ptkp("k/3"), ("K/3", 72000000))
        self.assertEqual(p.parse_ptkp("TK0"), ("TK/0", 54000000))
        with self.assertRaises(p.InputError):
            p.parse_ptkp("K/4")


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)

    def test_single_employee_flags_and_json(self):
        out = self.run_cli("pph21", "--name", "Budi", "--join", "2019-03-01", "--basic", "7,5jt", "--allowance", "1jt",
                           "--variable", "500rb", "--ptkp", "K/1", "--thr", "8,5jt", "--bonus", "5jt",
                           "--withheld", "2.450.000", "--year", "2026", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["employees"][0]["last_month"], 253500)

    def test_errors_exit_2(self):
        self.assertEqual(self.run_cli("thr", STAFF).returncode, 2)               # no --holiday
        bad = os.path.join(HERE, "fixtures", "staff_en.csv")
        self.assertEqual(self.run_cli("bpjs", "--basic", "lima juta").returncode, 2)
        self.assertEqual(self.run_cli("thr", bad, "--holiday", "25-12-2026x").returncode, 2)

    def test_markdown_thr(self):
        out = self.run_cli("thr", STAFF, "--holiday", "2026-12-25", "--holiday-name", "Natal 2026")
        self.assertIn("Pay by **2026-12-18**", out.stdout)
        self.assertIn("**Total THR: Rp39.550.000**", out.stdout)


if __name__ == "__main__":
    unittest.main()
