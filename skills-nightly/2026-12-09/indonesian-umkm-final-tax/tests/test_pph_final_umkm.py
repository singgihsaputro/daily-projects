import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import pph_final_umkm as umkm  # noqa: E402

FX = os.path.join(HERE, "fixtures")
OP = [os.path.join(FX, "omzet_bulanan_op.csv"), "--wp", "op", "--terdaftar", "2021", "--per", "2026-12-09"]
CV = [os.path.join(FX, "transaksi_cv.csv"), "--wp", "badan", "--jenis", "cv", "--terdaftar", "2023",
      "--setoran", os.path.join(FX, "setoran_cv.csv"), "--per", "2026-12-09"]


def run(*args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = umkm.main(list(args))
    return code, buf.getvalue()


def run_json(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def kinds(res):
    return [f["kind"] for f in res["temuan"]]


def month(res, m):
    return [x for x in res["bulan"] if x["bulan"] == m][0]


class OrangPribadiTests(unittest.TestCase):
    def test_first_500_juta_is_not_taxed(self):
        code, res = run_json(*OP)
        self.assertEqual(code, 1)
        self.assertEqual(month(res, 6)["pph"], 0)
        jul = month(res, 7)
        self.assertEqual(jul["kumulatif"], 588150000)
        self.assertEqual(jul["dpp"], 88150000)
        self.assertEqual(jul["pph"], 440750)
        self.assertEqual(month(res, 8)["dpp"], 98600000)
        self.assertEqual(res["total"]["pph"], 2394750)
        self.assertIn("lewat_500", kinds(res))

    def test_payments_late_short_and_not_yet_due(self):
        code, res = run_json(*OP)
        self.assertEqual(month(res, 9)["kurang"], 56000)
        self.assertEqual(month(res, 9)["status"], "kurang Rp56.000")
        self.assertEqual(month(res, 8)["status"], "terlambat")
        self.assertEqual(month(res, 8)["telat"][0]["bulan"], 1)
        self.assertEqual(month(res, 11)["status"], "belum jatuh tempo")
        self.assertEqual(res["total"]["kurang"], 56000)
        self.assertEqual(kinds(res)[0], "kurang_setor")

    def test_withholding_below_500_juta_is_excess(self):
        code, res = run_json(*OP)
        self.assertEqual(month(res, 3)["lebih_potong"], 250000)
        self.assertIn("lebih_potong", kinds(res))

    def test_time_limit_and_override(self):
        code, res = run_json(*(OP[:4] + ["2019"] + OP[5:]))
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res)[0], "tidak_berhak")
        self.assertEqual(res["total"]["pph"], 0)
        code, res = run_json(*(OP[:4] + ["2019"] + OP[5:] + ["--batas-tahun", "2029"]))
        self.assertNotIn("tidak_berhak", kinds(res))
        self.assertEqual(res["total"]["pph"], 2394750)

    def test_markdown_report(self):
        code, out = run(*OP)
        self.assertIn("**Kesimpulan:** Kurang setor Rp56.000 untuk 1 masa; 1 setoran terlambat", out)
        self.assertIn("| Juli | Rp102.800.000 | Rp588.150.000 | Rp88.150.000 | Rp440.750 |", out)
        self.assertIn("KAP 411128, KJS 420", out)


class BadanTests(unittest.TestCase):
    def test_cv_transactions_with_setoran(self):
        code, res = run_json(*(CV + ["--tarif-bunga", "0.61"]))
        self.assertEqual(code, 1)
        self.assertEqual(res["mode"], "transaksi")
        self.assertEqual(res["total"]["omzet"], 4989000000)
        self.assertEqual(month(res, 5)["dipotong"], 300000)
        self.assertEqual(month(res, 5)["harus_setor"], 2195000)
        self.assertEqual(month(res, 9)["kurang"], 2205000)
        self.assertEqual(month(res, 4)["telat"][0]["bunga"], 13755)
        k = kinds(res)
        for want in ("kurang_setor", "terlambat", "potong_bukan_final", "lewat_48", "tahun_terakhir", "dikecualikan"):
            self.assertIn(want, k)

    def test_wrong_rate_withholding_not_credited(self):
        code, res = run_json(*CV)
        mar = month(res, 3)
        self.assertEqual(mar["dipotong"], 0)
        self.assertEqual(mar["dipotong_lain"], 800000)
        self.assertEqual(mar["harus_setor"], mar["pph"])

    def test_rent_is_excluded_and_other_year_ignored(self):
        code, res = run_json(*CV)
        self.assertEqual(month(res, 6)["omzet"], 462000000)
        self.assertTrue(any("2025" in c for c in res["catatan"]))

    def test_pkp_month_named(self):
        code, out = run(*CV)
        self.assertIn("Omzet melewati Rp4,8 miliar pada November 2026", out)
        self.assertIn("akhir bulan berikutnya, yaitu Desember 2026", out)

    def test_pt_after_three_years(self):
        code, res = run_json(os.path.join(FX, "omzet_pt.csv"), "--wp", "badan", "--jenis", "pt",
                             "--terdaftar", "2022", "--per", "2026-12-09")
        self.assertEqual(code, 1)
        self.assertEqual(res["kelayakan"]["akhir"], 2024)
        self.assertIn("31E", res["temuan"][0]["fix"][0])

    def test_bumdes_counts_from_2022(self):
        e = umkm.eligibility("badan", "bumdes", 2019, 2025, None, None)
        self.assertEqual((e["mulai"], e["akhir"], e["berhak"]), (2022, 2025, True))
        e = umkm.eligibility("op", None, 2015, 2024, None, None)
        self.assertEqual((e["mulai"], e["akhir"]), (2018, 2024))
        e = umkm.eligibility("badan", "koperasi", 2024, 2026, None, 5000000000)
        self.assertFalse(e["berhak"])


class InputTests(unittest.TestCase):
    def test_not_omzet(self):
        code, out = run(os.path.join(FX, "bukan_omzet.csv"), "--wp", "op", "--terdaftar", "2020")
        self.assertEqual(code, 2)
        self.assertIn("Kolom omzet tidak dikenali", out)

    def test_badan_needs_jenis(self):
        code, out = run(os.path.join(FX, "omzet_pt.csv"), "--wp", "badan", "--terdaftar", "2022")
        self.assertEqual(code, 2)

    def test_month_without_year_needs_tahun(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "omzet.csv")
            with open(p, "w") as fh:
                fh.write("bulan,omzet\n1,120000000\n2,130000000\n")
            code, out = run(p, "--wp", "badan", "--jenis", "koperasi", "--terdaftar", "2024")
            self.assertEqual(code, 2)
            self.assertIn("--tahun", out)
            code, res = run_json(p, "--wp", "badan", "--jenis", "koperasi", "--terdaftar", "2024", "--tahun",
                                 "2026", "--per", "2026-03-01")
            self.assertEqual(code, 0)
            self.assertEqual(res["total"]["pph"], 1250000)

    def test_parsers(self):
        self.assertEqual(umkm.parse_amount("Rp12.500.000"), 12500000)
        self.assertEqual(umkm.parse_amount("12.500.000,75"), 12500000)
        self.assertEqual(umkm.parse_amount("12,500,000"), 12500000)
        self.assertEqual(umkm.parse_amount("(Rp 1.000)"), -1000)
        self.assertEqual(umkm.parse_month("Agustus 2026", None), (2026, 8))
        self.assertEqual(umkm.parse_month("03/2026", None), (2026, 3))
        self.assertEqual(umkm.parse_date("15/10/2026").isoformat(), "2026-10-15")
        self.assertEqual(umkm.jatuh_tempo(2026, 1).isoformat(), "2026-02-16")
        self.assertEqual(umkm.jatuh_tempo(2026, 12).isoformat(), "2027-01-15")
        import datetime
        due = datetime.date(2026, 2, 15)
        self.assertEqual(umkm.bulan_telat(due, datetime.date(2026, 2, 16)), 1)
        self.assertEqual(umkm.bulan_telat(due, datetime.date(2026, 3, 15)), 1)
        self.assertEqual(umkm.bulan_telat(due, datetime.date(2026, 3, 16)), 2)
        self.assertEqual(umkm.bulan_telat(due, datetime.date(2029, 1, 1)), 24)


if __name__ == "__main__":
    unittest.main()
