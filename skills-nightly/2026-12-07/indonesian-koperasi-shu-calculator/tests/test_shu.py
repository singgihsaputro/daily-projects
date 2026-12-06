import csv
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import shu  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fx(name):
    return os.path.join(FIX, name)


def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(io.StringIO()):
        code = shu.main(list(argv))
    return code, buf.getvalue()


def result(ini, members):
    code, out = run(fx(ini), fx(members), "--json")
    return code, json.loads(out)


def kinds(res):
    return [f["kind"] for f in res["findings"]]


class Distribution(unittest.TestCase):
    def test_small_koperasi_matches_hand_calculation(self):
        code, res = result("kecil.ini", "kecil.csv")
        self.assertEqual(code, 0)
        got = [(m["no"], m["jasa_modal"], m["jasa_usaha"], m["total_shu"]) for m in res["members"]]
        self.assertEqual(got, [("A-001", 400000, 1200000, 1600000), ("A-002", 800000, 300000, 1100000),
                               ("A-003", 400000, 900000, 1300000), ("A-004", 200000, 0, 200000),
                               ("A-005", 200000, 600000, 800000)])
        self.assertEqual(res["indeks"]["jasa_modal_per_1000"], 400)
        self.assertEqual(res["indeks"]["jasa_usaha_per_1000"], 300)
        self.assertEqual(res["totals"]["dibagikan"], 5000000)
        self.assertEqual(kinds(res), ["baris_total"])           # Jumlah row skipped and it matches

    def test_rounding_down_leaves_a_remainder(self):
        tmp = tempfile.mkdtemp()
        try:
            ini = os.path.join(tmp, "k.ini")
            with open(ini, "w") as fh:
                fh.write("[shu]\nshu_bersih = 10.000.000\n[alokasi]\ncadangan = 90\njasa_modal = 10\n"
                         "[pembagian]\ntransaksi = pembelian\npembulatan = 1000\n")
            mem = os.path.join(tmp, "a.csv")
            with open(mem, "w") as fh:
                fh.write("no,nama,pokok,wajib,pembelian\n1,Ani,100000,0,0\n2,Budi,100000,0,0\n3,Citra,100000,0,0\n")
            code, out = run(ini, mem, "--json")
            res = json.loads(out)
            self.assertEqual([m["jasa_modal"] for m in res["members"]], [333000, 333000, 333000])
            self.assertEqual(res["totals"]["sisa_jasa_modal"], 1000)
            self.assertEqual(res["alokasi"][1]["jumlah"], 1000000)
        finally:
            shutil.rmtree(tmp)

    def test_prorata_by_month_and_excluded_members(self):
        code, res = result("konsumen.ini", "anggota_konsumen.csv")
        self.assertEqual(code, 0)
        self.assertEqual(kinds(res), ["tidak_ikut"])            # neraca matches, joiners prorated
        by_no = {m["no"]: m for m in res["members"]}
        self.assertEqual(by_no["K-0006"]["dasar_modal"], 210000)  # Rp280.000 x 9/12, joined April
        self.assertIn("prorata 9/12 bulan", by_no["K-0006"]["keterangan"])
        self.assertFalse(by_no["K-0013"]["ikut"])                # keluar
        self.assertEqual(by_no["K-0013"]["total_shu"], 0)
        self.assertTrue(by_no["K-0023"]["ikut"])                 # meninggal: paid to heirs
        self.assertTrue(all(m["total_shu"] % 100 == 0 for m in res["members"]))
        t = res["totals"]
        pool = {a["pos"]: a["jumlah"] for a in res["alokasi"]}
        self.assertEqual(t["jasa_modal"] + t["sisa_jasa_modal"], pool["jasa_modal"])
        self.assertEqual(sum(pool.values()), 87466500)           # SHU = pendapatan - biaya - pajak

    def test_ksp_split_of_jasa_anggota_and_warnings(self):
        code, res = result("ksp.ini", "anggota_ksp.csv")
        self.assertEqual(code, 0)
        pos = [(a["pos"], a["persen"]) for a in res["alokasi"]]
        self.assertEqual(pos[1:3], [("jasa_modal", 16), ("jasa_usaha", 24)])   # where jasa_anggota was
        self.assertEqual(sorted(kinds(res)), ["konsentrasi_jasa_usaha", "neraca_simpanan", "sukarela_dominan",
                                              "tengah_tahun"])
        self.assertEqual(len(res["members"]), 30)                # title rows above the header skipped


class Errors(unittest.TestCase):
    def test_allocation_must_total_100(self):
        code, res = result("alokasi_salah.ini", "kecil.csv")
        self.assertEqual(code, 1)
        self.assertEqual(res["findings"][0]["title"], "Persentase alokasi berjumlah 97,5%, bukan 100%")
        self.assertIsNone(res["totals"])

    def test_loss_year_distributes_nothing(self):
        code, res = result("rugi.ini", "kecil.csv")
        self.assertEqual(code, 1)
        self.assertEqual(res["findings"][0]["kind"], "rugi")
        self.assertIn("-Rp19.750.000", res["verdict"])
        self.assertEqual(res["members"], [])

    def test_stated_shu_differs_from_calculation(self):
        code, res = result("shu_selisih.ini", "kecil.csv")
        self.assertEqual(code, 1)
        self.assertIn("selisih Rp1.000.000", res["findings"][0]["detail"])

    def test_bad_member_rows(self):
        code, res = result("kecil.ini", "anggota_rusak.csv")
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res)[:2], ["duplikat", "angka_salah"])
        self.assertIn("baris 5 kolom wajib: '5OO.000'", res["findings"][1]["detail"])
        self.assertIn("masuk_setelah", kinds(res))
        self.assertIn("baris_jumlah", kinds(res))
        self.assertIn("status_asing", kinds(res))


class Cli(unittest.TestCase):
    def test_csv_export_for_excel(self):
        tmp = tempfile.mkdtemp()
        try:
            out = os.path.join(tmp, "hasil.csv")
            code, text = run(fx("kecil.ini"), fx("kecil.csv"), "--csv", out)
            self.assertEqual(code, 0)
            self.assertIn("ditulis ke", text)
            with open(out, encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh, delimiter=";"))
            self.assertEqual(rows[0][:2], ["no_anggota", "nama"])
            self.assertEqual(rows[1][-2], "1600000")
        finally:
            shutil.rmtree(tmp)

    def test_markdown_report(self):
        code, out = run(fx("kecil.ini"), fx("kecil.csv"))
        self.assertIn("indeks Rp400,00 per Rp1.000 simpanan", out)
        self.assertIn("| A-001 | Sri Wahyuni | Rp1.000.000 | Rp4.000.000 | Rp400.000 | Rp1.200.000 | Rp1.600.000 |",
                      out)

    def test_unreadable_inputs_exit_two(self):
        self.assertEqual(run(fx("kecil.ini"), fx("bukan_anggota.csv"))[0], 2)
        self.assertEqual(run(fx("kecil.ini"), fx("tidak_ada.csv"))[0], 2)
        code, out = run(fx("kecil.csv"), fx("kecil.csv"))
        self.assertEqual(code, 2)
        self.assertIn("bukan file konfigurasi INI", out)

    def test_amount_formats(self):
        self.assertEqual(shu.parse_amount("Rp 1.250.000"), 1250000)
        self.assertEqual(shu.parse_amount("1.250.000,50"), Fraction(2500001, 2))
        self.assertEqual(shu.parse_amount("1,250,000.50"), Fraction(2500001, 2))
        self.assertEqual(shu.parse_amount("(5.000)"), -5000)
        self.assertEqual(shu.parse_amount("2,5"), Fraction(5, 2))
        self.assertEqual(shu.parse_amount(""), 0)
        with self.assertRaises(ValueError):
            shu.parse_amount("5OO.000")
        self.assertEqual(shu.rp(-1234567), "-Rp1.234.567")


if __name__ == "__main__":
    unittest.main()
