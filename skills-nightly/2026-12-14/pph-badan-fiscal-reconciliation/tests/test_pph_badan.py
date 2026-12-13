import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import pph_badan  # noqa: E402

FX = os.path.join(HERE, "fixtures")
SINAR = os.path.join(FX, "laba_rugi_sinar_kemuning_2025.csv")
CV = os.path.join(FX, "neraca_saldo_cv_berkah_tani_2024.csv")
RUGI = os.path.join(FX, "laba_rugi_cahaya_laut_2025.csv")
BERSIH = os.path.join(FX, "laba_rugi_gemilang_rasa_2025.csv")
RAGU = os.path.join(FX, "laba_rugi_karya_bangun_2025.csv")
SINAR_ARGS = ["--tahun", "2025", "--penyusutan-fiskal", "185.400.000", "--rugi", "2019=80.000.000",
              "--rugi", "2022=150.000.000", "--rugi", "2023=42.500.000", "--pph22", "18.500.000",
              "--pph23", "6.240.000", "--pph25", "96.000.000"]


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = pph_badan.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, err = run(*(list(argv) + ["--json"]))
    return code, json.loads(out)


def messages(res, severity=None):
    return [f["message"] for f in res["findings"] if severity is None or f["severity"] == severity]


def koreksi(res, kategori):
    return [c for c in res["koreksi"] if c["kategori"] == kategori]


class PtSinarKemuningTests(unittest.TestCase):
    """Income statement with section rows, a contra revenue row, totals and two year columns."""

    def setUp(self):
        self.code, self.res = run_json(SINAR, *SINAR_ARGS)

    def test_commercial_profit_and_corrections(self):
        r = self.res
        self.assertEqual(r["laba_rugi"]["pendapatan"], 9885900000)
        self.assertEqual(r["laba_rugi"]["laba_sebelum_pajak"], 1211649650)
        self.assertEqual(r["laba_rugi"]["beban_pajak_di_bawah_laba"], 250000000)
        self.assertEqual(r["koreksi_positif"], 257950000)
        self.assertEqual(r["koreksi_negatif"], 178600000)
        self.assertEqual(r["penghasilan_neto_fiskal"], 1290999650)
        self.assertEqual(koreksi(r, "ponsel")[0]["koreksi"], 6000000)
        self.assertEqual(koreksi(r, "penyusutan")[0]["koreksi"], 24600000)
        self.assertEqual(koreksi(r, "natura")[0]["koreksi"], 0)
        self.assertEqual(sum(c["koreksi"] for c in koreksi(r, "final")), -138600000)
        self.assertEqual(koreksi(r, "dividen")[0]["koreksi"], -40000000)
        self.assertEqual([a["kategori"] for a in r["akun"] if a["akun"].endswith("Tunjangan PPh 21 karyawan")],
                         ["normal"])

    def test_loss_carryforward_oldest_first_and_expired(self):
        r = self.res
        comp = {c["tahun"]: c for c in r["kompensasi"]}
        self.assertEqual(comp[2019]["dipakai"], 0)
        self.assertIn("hangus", comp[2019]["keterangan"])
        self.assertEqual((comp[2022]["dipakai"], comp[2023]["dipakai"]), (150000000, 42500000))
        self.assertEqual(r["kompensasi_dipakai"], 192500000)
        self.assertTrue(any("2019" in m and "5 tahun" in m for m in messages(r, "warning")))

    def test_pkp_rounding_31e_and_payable(self):
        r = self.res
        self.assertEqual(r["pkp"], 1098499000)
        self.assertEqual(r["peredaran_bruto"], 9707300000)
        fas = 1098499000 * 4800000000 // 9707300000
        self.assertEqual(r["pasal_31e"]["pkp_fasilitas"], fas)
        expected = fas * 11 // 100 + (1098499000 - fas) * 22 // 100
        self.assertEqual(r["pph_terutang"], expected)
        self.assertEqual(r["pph_terutang"], 181920161)
        self.assertEqual(r["kredit_total"], 120740000)
        self.assertEqual(r["pph_29"], 61180161)
        self.assertEqual(r["status"], "kurang bayar")
        self.assertEqual(r["pph_25_bulanan"], (181920161 - 24740000) // 12)
        self.assertEqual(r["batas_lapor"], "2026-04-30")
        self.assertEqual(self.code, 1)

    def test_totals_in_file_agree(self):
        self.assertFalse([m for m in messages(self.res) if "selisih" in m and "Baris" in m])

    def test_markdown_report(self):
        code, out, err = run(SINAR, *SINAR_ARGS)
        self.assertIn("**Hasil:** PPh Pasal 29 kurang bayar Rp 61.180.161", out)
        self.assertIn("| **Penghasilan Kena Pajak** (dibulatkan ke bawah ke ribuan) | **1.098.499.000** |", out)
        self.assertIn("Rp4.800.000.000 / 9.707.300.000 x 1.098.499.000", out)
        self.assertEqual(err, "")


class RuleTests(unittest.TestCase):
    def test_daftar_nominatif_and_pp93_limit_from_map(self):
        code, r = run_json(SINAR, "--tahun", "2025", "--penyusutan-fiskal", "185.400.000", "--daftar-nominatif",
                           "--map", os.path.join(FX, "peta_sinar_kemuning.csv"), "--neto-tahun-lalu", "300.000.000")
        self.assertEqual(koreksi(r, "entertainment")[0]["koreksi"], 0)
        self.assertEqual(koreksi(r, "promosi"), [])
        pp93 = koreksi(r, "sumbangan_pp93")[0]
        self.assertEqual((pp93["di_laba_rugi"], pp93["koreksi"]), (25000000, 10000000))
        self.assertEqual(r["koreksi_positif"], 132200000)
        self.assertEqual(r["penghasilan_neto_fiskal"], 1165249650)

    def test_natura_before_uu_hpp_and_31e_limit(self):
        code, r = run_json(SINAR, "--tahun", "2021", "--penyusutan-fiskal", "185.400.000",
                           "--peredaran-bruto", "60.000.000.000")
        self.assertEqual(koreksi(r, "natura")[0]["koreksi"], 36000000)
        self.assertEqual(r["pasal_31e"]["pkp_fasilitas"], 0)
        self.assertEqual(r["pkp"], 1326999000)
        self.assertEqual(r["pph_terutang"], 1326999000 * 22 // 100)

    def test_rates_by_year(self):
        self.assertEqual([pph_badan.tarif(y) for y in (2009, 2015, 2019, 2020, 2022, 2026)], [28, 25, 25, 22, 22, 22])
        code, r = run_json(BERSIH, "--tahun", "2019", "--penyusutan-fiskal", "95.000.000")
        fas = 454500000 * 4800000000 // 6240000000
        self.assertEqual(r["pph_terutang"], fas * 25 // 200 + (454500000 - fas) * 25 // 100)
        code, out, err = run(BERSIH, "--tahun", "2008")
        self.assertEqual(code, 2)

    def test_cv_trial_balance(self):
        code, r = run_json(CV, "--tahun", "2024", "--bentuk", "cv", "--penyusutan-fiskal", "47.500.000",
                           "--pph23", "3.600.000", "--pph25", "30.000.000", "--terdaftar", "2019")
        self.assertEqual(r["laba_rugi"]["laba_sebelum_pajak"], 284010000)
        self.assertEqual(koreksi(r, "gaji_sekutu")[0]["koreksi"], 120000000)
        self.assertEqual(koreksi(r, "ponsel")[0]["koreksi"], 4800000)
        self.assertEqual(koreksi(r, "pribadi")[0]["koreksi"], 18000000)
        self.assertEqual(r["penghasilan_neto_fiskal"], 439260000)
        self.assertEqual(r["peredaran_bruto"], 3118000000)
        self.assertEqual(r["pph_terutang"], 439260000 * 11 // 100)
        self.assertEqual(r["pph_29"], 14718600)
        self.assertEqual(r["pph_25_bulanan"], 3726550)
        self.assertEqual((r["pp55"]["mulai"], r["pp55"]["sampai"], r["pp55"]["dalam_masa"]), (2019, 2022, False))
        self.assertTrue(any("9 akun neraca" in m for m in messages(r, "info")))

    def test_director_salary_in_a_pt_is_not_corrected(self):
        code, r = run_json(CV, "--tahun", "2024", "--bentuk", "pt", "--penyusutan-fiskal", "47.500.000",
                           "--daftar-nominatif", "--terdaftar", "2023")
        self.assertEqual(koreksi(r, "gaji_sekutu")[0]["koreksi"], 0)
        self.assertEqual(koreksi(r, "entertainment")[0]["koreksi"], 0)
        self.assertTrue(any("kewajaran" in m for m in messages(r, "warning")))
        self.assertTrue(r["pp55"]["dalam_masa"])
        self.assertTrue(any("masih dalam masa PP 55" in m for m in messages(r, "warning")))

    def test_fiscal_loss_year(self):
        code, r = run_json(RUGI, "--tahun", "2025", "--penyusutan-fiskal", "120.000.000", "--pph23", "12.900.000",
                           "--rugi", "2024=50.000.000", "--rugi", "2020=10.000.000", "--rugi", "2025=5.000.000")
        self.assertEqual(r["penghasilan_neto_fiskal"], -305000000)
        self.assertEqual((r["pkp"], r["pph_terutang"], r["pph_25_bulanan"]), (0, 0, 0))
        self.assertEqual((r["status"], r["pph_29"]), ("lebih bayar", -12900000))
        carry = [(c["tahun"], c["sisa"], c["sampai_tahun"]) for c in r["rugi_dapat_dikompensasi"]]
        self.assertEqual(carry, [(2024, 50000000, 2029), (2025, 305000000, 2030)])
        self.assertTrue(any("2020" in m and "hangus" in m for m in messages(r, "warning")))
        self.assertTrue(any("--rugi 2025" in m for m in messages(r, "error")))
        self.assertTrue(r["verdict"].startswith("Rugi fiskal Rp 305.000.000"))


class InputTests(unittest.TestCase):
    def test_clean_statement_exits_0(self):
        code, out, err = run(BERSIH, "--tahun", "2025", "--penyusutan-fiskal", "95.000.000", "--pph23", "4.200.000",
                             "--pph25", "48.000.000")
        self.assertEqual(code, 0, out)
        self.assertIn("PPh Pasal 29 kurang bayar Rp 9.332.307", out)
        self.assertIn("| Koreksi fiskal negatif | 0 |", out)

    def test_doubtful_rows_and_wrong_total(self):
        code, r = run_json(RAGU, "--tahun", "2025")
        self.assertEqual(code, 1)
        warn = messages(r, "warning")
        for word in ("sewa alat berat", "Pendapatan bunga (", "Denda keterlambatan", "Bantuan sosial",
                     "piutang tak tertagih", "Bingkisan"):
            self.assertTrue(any(word in m for m in warn), word)
        self.assertEqual(koreksi(r, "pph")[0]["koreksi"], 24000000)
        self.assertEqual(r["laba_rugi"]["laba_sebelum_pajak"], 803500000)
        self.assertTrue(any("Rp 850.000.000" in m and "Rp 803.500.000" in m for m in warn))

    def test_unrecognised_inputs_exit_2(self):
        code, out, err = run(os.path.join(FX, "daftar_karyawan.csv"), "--tahun", "2025")
        self.assertEqual(code, 2)
        self.assertIn("not an income statement", err)
        code, out, err = run(BERSIH, "--tahun", "2025", "--pph23", "dua juta")
        self.assertEqual(code, 2)
        code, out, err = run(BERSIH, "--tahun", "2025", "--rugi", "2023")
        self.assertEqual(code, 2)
        code, out, err = run(BERSIH, "--tahun", "2025", "--map", BERSIH)
        self.assertEqual(code, 2)
        self.assertIn("not a mapping file", err)

    def test_parse_amount_formats(self):
        p = pph_badan.parse_amount
        self.assertEqual([p("1.250.000"), p("1,250,000"), p("Rp 1.250.000,50"), p("(500.000)"), p("-")],
                         [1250000, 1250000, 1250001, -500000, None])
        with self.assertRaises(ValueError):
            p("satu juta")


if __name__ == "__main__":
    unittest.main()
