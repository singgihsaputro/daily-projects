import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "penyusutan.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import penyusutan  # noqa: E402


def run(path, *extra):
    p = subprocess.run([sys.executable, SCRIPT, path if os.path.isabs(path) else os.path.join(FIX, path)] +
                       list(extra), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    return p.returncode, p.stdout


def report(path, tahun="2025", *extra):
    code, out = run(path, "--tahun", tahun, "--json", *extra)
    return code, json.loads(out)


def asset(res, kode):
    return [a for a in res["harta"] if a["kode"] == kode][0]


class ScheduleTests(unittest.TestCase):
    def test_example_from_the_law(self):
        # Penjelasan Pasal 11 ayat (2): mesin Rp150.000.000, Januari, 4 tahun, saldo menurun 50%.
        rows = penyusutan.schedule(150000000, (2009, 1), 4, Fraction(1, 2), "SM", 2012)
        self.assertEqual([r["penyusutan"] for r in rows], [75000000, 37500000, 18750000, 18750000])
        self.assertEqual(rows[-1]["akhir"], 0)

    def test_straight_line_mid_year_runs_into_fifth_year(self):
        rows = penyusutan.schedule(24000000, (2023, 7), 4, Fraction(1, 4), "GL", 2030)
        self.assertEqual([(r["tahun"], r["penyusutan"]) for r in rows],
                         [(2023, 3000000), (2024, 6000000), (2025, 6000000), (2026, 6000000), (2027, 3000000)])

    def test_declining_balance_remainder_at_end_of_life(self):
        rows = penyusutan.schedule(400000000, (2022, 7), 8, Fraction(1, 4), "SM", 2035)
        self.assertEqual(rows[0]["penyusutan"], 50000000)
        self.assertEqual(rows[-1]["tahun"], 2030)
        self.assertEqual(sum(r["penyusutan"] for r in rows), 400000000)
        self.assertEqual(rows[-1]["penyusutan"], rows[-1]["awal"])

    def test_rupiah_and_dates(self):
        self.assertEqual(penyusutan.parse_rupiah("Rp 1.150.000.000,00"), 1150000000)
        self.assertEqual(penyusutan.parse_rupiah("1,150,000"), 1150000)
        self.assertEqual(penyusutan.parse_rupiah("(35.000.000)"), -35000000)
        with self.assertRaises(ValueError):
            penyusutan.parse_rupiah("12.500,50")
        self.assertEqual(penyusutan.parse_month("Agustus 2023"), (2023, 8))
        self.assertEqual(penyusutan.parse_month("15/03/2024"), (2024, 3))
        self.assertEqual(penyusutan.parse_month("2021-03-10"), (2021, 3))
        with self.assertRaises(ValueError):
            penyusutan.parse_month("32/2024")


class RegisterTests(unittest.TestCase):
    def test_full_register(self):
        code, res = report("aset_rimbun_kencana.csv")
        self.assertEqual(code, 0)
        t = res["total"]
        self.assertEqual(t["penyusutan"], 249356772)
        self.assertEqual(t["amortisasi"], 24000000)
        self.assertEqual(t["laba"], 5000000)
        self.assertEqual(t["koreksi"], 3609895)
        self.assertEqual(asset(res, "KND-03")["susut"], 6072917)
        self.assertEqual(asset(res, "PRL-01")["susut"], 6398438)
        self.assertEqual(asset(res, "BGN-01")["awal"], 970000000)
        self.assertTrue(asset(res, "KMP-02")["habis"])
        self.assertEqual(asset(res, "BGN-03")["susut"], 0)
        self.assertEqual(asset(res, "TNH-01")["susut"], 0)

    def test_disposal(self):
        code, res = report("aset_rimbun_kencana.csv")
        a = asset(res, "KND-02")
        self.assertEqual(a["bulan"], 8)
        self.assertEqual(a["susut"], 20000000)
        self.assertEqual(a["sisa_saat_jual"], 145000000)
        self.assertEqual(a["laba_rugi"], 5000000)
        self.assertEqual(a["akhir"], 0)
        code, res = report("aset_rimbun_kencana.csv", "2026")
        self.assertNotIn("KND-02", [x["kode"] for x in res["harta"]])
        self.assertEqual(asset(res, "BGN-03")["susut"], 10500000)

    def test_errors_are_reported(self):
        code, res = report("aset_salah.csv")
        self.assertEqual(code, 1)
        kinds = [f["kind"] for f in res["temuan"]]
        for k in ("bangunan_sm", "kelompok", "harga", "jual_sebelum_beli", "kode_ganda", "tanggal",
                  "tanah_disusutkan", "harga_jual_kosong", "kelompok_hint", "belum_diperoleh"):
            self.assertIn(k, kinds)
        ruko = asset(res, "A-01")
        self.assertEqual(ruko["metode"], "GL")
        self.assertEqual(ruko["susut"], 47500000)
        self.assertEqual(asset(res, "A-08")["laba_rugi"], -10937500)
        self.assertEqual(asset(res, "A-06")["koreksi"], 20000000)

    def test_indonesian_csv_with_semicolons(self):
        code, res = report("aset_konveksi.csv")
        self.assertEqual(code, 0)
        self.assertEqual(asset(res, "K-02")["awal"], 150182292)
        self.assertEqual(asset(res, "K-02")["koreksi"], 13687500)
        self.assertEqual(asset(res, "K-01")["metode"], "SM")
        self.assertEqual(asset(res, "K-03")["akhir"], 0)
        self.assertEqual(res["total"]["koreksi"], 13787500)
        self.assertEqual(len(res["harta"]), 4)

    def test_jumlah_row_checked(self):
        with open(os.path.join(FIX, "aset_konveksi.csv"), encoding="utf-8") as fh:
            text = fh.read().replace("Rp 108.287.500", "Rp 108.287.000")
        d = tempfile.mkdtemp()
        p = os.path.join(d, "aset.csv")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        code, res = report(p)
        self.assertEqual(code, 1)
        self.assertEqual([f["kind"] for f in res["temuan"]], ["baris_jumlah"])

    def test_markdown_schedule_and_csv(self):
        d = tempfile.mkdtemp()
        out_csv = os.path.join(d, "lampiran.csv")
        code, out = run("aset_rimbun_kencana.csv", "--tahun", "2025", "--jadwal", "KND-01", "--csv", out_csv)
        self.assertEqual(code, 0)
        self.assertIn("# Penyusutan dan amortisasi fiskal tahun pajak 2025", out)
        self.assertIn("| KND-01 | Mobil box 4 roda | 07/2022 | 400.000.000 | SM | 196.875.000 | 49.218.750 |", out)
        self.assertIn("## Jadwal KND-01 - Mobil box 4 roda", out)
        self.assertIn("tarif 25%", out)
        self.assertIn("| KND-02 | Mobil operasional MPV | 09/2025 | 150.000.000 | 145.000.000 | 5.000.000 |", out)
        with open(out_csv, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh, delimiter=";"))
        self.assertEqual(rows[0][0], "Kelompok")
        self.assertEqual(len(rows), 14)

    def test_unrecognised_file(self):
        code, out = run("bukan_aset.csv", "--tahun", "2025")
        self.assertEqual(code, 2)
        self.assertIn("bukan daftar aset yang dikenali", out)
        code, out = run("tidak_ada.csv", "--tahun", "2025")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
