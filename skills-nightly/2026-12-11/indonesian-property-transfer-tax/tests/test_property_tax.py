import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "property_tax.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import property_tax  # noqa: E402


def run(*args):
    argv = [os.path.join(FIX, a) if os.path.exists(os.path.join(FIX, a)) else a for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout, p.stderr


def report(*args):
    code, out, err = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def tx(res, rid):
    return [t for t in res["transaksi"] if t["id"] == rid][0]


def codes(t):
    return [c["kode"] for c in t["catatan"]]


class SaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.res = report("transaksi.csv")

    def test_used_house_between_individuals(self):
        t = tx(self.res, "RMH-001")
        self.assertEqual(t["bphtb"]["jumlah"], 38500000)
        self.assertEqual(t["pph"]["jumlah"], 21250000)
        self.assertFalse(t["ppn"]["terutang"])
        self.assertEqual(t["total_pembeli"], 888500000)
        self.assertEqual(t["diterima_penjual"], 828750000)
        self.assertEqual(t["catatan"], [])

    def test_price_below_njop_and_underpaid_bphtb(self):
        t = tx(self.res, "RMH-002")
        self.assertEqual(t["bphtb"]["dasar"], 650000000)
        self.assertEqual(t["bphtb"]["npoptkp"], 0)
        self.assertEqual(t["bphtb"]["jumlah"], 32500000)
        self.assertEqual(t["pph"]["jumlah"], 12500000)
        self.assertIn("harga_di_bawah_njop", codes(t))
        self.assertIn("bphtb_berbeda", codes(t))
        self.assertNotIn("pph_berbeda", codes(t))

    def test_inheritance_and_gift(self):
        waris = tx(self.res, "RMH-003")
        self.assertEqual(waris["bphtb"]["npoptkp"], 300000000)
        self.assertEqual(waris["bphtb"]["jumlah"], 45000000)
        self.assertFalse(waris["pph"]["terutang"])
        self.assertIn("skb_waris", codes(waris))
        hibah = tx(self.res, "RMH-004")
        self.assertEqual(hibah["bphtb"]["jumlah"], 31000000)
        self.assertEqual(hibah["pph"]["dasar"], 700000000)
        self.assertEqual(hibah["pph"]["jumlah"], 17500000)

    def test_ppn_dtp_rules(self):
        a, b, c, d = (tx(self.res, i) for i in ("PRM-101", "PRM-102", "PRM-103", "PRM-104"))
        self.assertEqual((a["ppn"]["jumlah"], a["ppn"]["dtp"], a["ppn"]["dibayar_pembeli"]), (165000000, 165000000, 0))
        self.assertEqual((b["ppn"]["jumlah"], b["ppn"]["dtp"], b["ppn"]["dibayar_pembeli"]),
                         (330000000, 220000000, 110000000))
        self.assertEqual((c["ppn"]["dtp"], c["ppn"]["dibayar_pembeli"]), (0, 660000000))
        self.assertIn("ppn_dtp_tidak_berlaku", codes(c))
        self.assertEqual(d["ppn"]["dtp"], 0)
        self.assertEqual(d["catatan"][0]["severity"], "warning")
        self.assertIn("sudah memakai PPN DTP untuk PRM-101", d["catatan"][0]["teks"])
        self.assertEqual(self.res["total"]["ppn_dtp"], 385000000)

    def test_pph_rates(self):
        self.assertEqual(tx(self.res, "PRM-105")["pph"]["tarif"], "1")
        self.assertEqual(tx(self.res, "PRM-105")["ppn"]["jumlah"], 0)
        rumah = tx(self.res, "RMH-006")
        self.assertEqual(rumah["pph"]["jumlah"], 6250000)
        self.assertIn("tarif_1_bukan_developer", codes(rumah))
        gov = tx(self.res, "TNH-008")
        self.assertFalse(gov["bphtb"]["terutang"])
        self.assertEqual((gov["pph"]["tarif"], gov["pph"]["jumlah"]), ("0", 0))
        related = tx(self.res, "RMH-009")
        self.assertEqual(related["pph"]["dasar"], 900000000)
        self.assertEqual(related["bphtb"]["dasar"], 600000000)

    def test_paid_after_ajb_and_ppat_fee(self):
        t = tx(self.res, "RMH-007")
        self.assertEqual(t["catatan"][0]["kode"], "pph_setelah_ajb")
        self.assertEqual(t["catatan"][0]["severity"], "error")
        self.assertIn("honor_ppat", codes(t))
        self.assertNotIn("bphtb_setelah_ajb", codes(t))
        self.assertEqual(self.code, 1)
        self.assertEqual(self.res["jumlah_catatan"]["error"], 1)


class CliTests(unittest.TestCase):
    def test_clean_semicolon_csv_exit_0(self):
        code, out, _ = run("bersih.csv")
        self.assertEqual(code, 0)
        self.assertIn("Tidak ada yang perlu diperbaiki.", out)
        self.assertIn("| A-02 | waris | - | Rp45.000.000 | Rp0 | Rp0 | 2 info |", out)

    def test_single_transaction_options(self):
        code, res = report("--jenis", "jual beli", "--harga", "1,5 miliar", "--penjual", "developer",
                           "--pembeli", "Fajar Nugroho", "--tanggal-ajb", "15/01/2027", "--njop", "1100000000")
        t = res["transaksi"][0]
        self.assertEqual(t["harga"], 1500000000)
        self.assertEqual(t["ppn"]["dtp"], 0)
        self.assertIn("di luar masa insentif", t["catatan"][0]["teks"])
        code, res = report("--harga", "1500000000", "--penjual", "developer", "--pembeli", "X",
                           "--tanggal-ajb", "2027-01-15", "--ppn-dtp-sampai", "2027-12-31", "--njop", "1")
        self.assertEqual(res["transaksi"][0]["ppn"]["dtp"], 165000000)

    def test_regional_options_and_luxury(self):
        code, res = report("--harga", "850000000", "--njop", "600000000", "--npoptkp", "100 juta",
                           "--tarif-bphtb", "4")
        self.assertEqual(res["transaksi"][0]["bphtb"]["jumlah"], 30000000)
        code, res = report("--harga", "35 miliar", "--njop", "20 miliar", "--penjual", "developer")
        v = res["transaksi"][0]["ppn"]
        self.assertEqual((v["jumlah"], v["ppnbm"]), (4200000000, 7000000000))
        code, res = report("--harga", "100000000", "--tarif-bphtb", "7")
        self.assertEqual(code, 1)
        self.assertEqual(res["transaksi"][0]["catatan"][0]["kode"], "tarif_bphtb_terlalu_tinggi")

    def test_bad_input_exit_2(self):
        for args, msg in ((["harga_salah.csv"], "is not an amount"),
                          (["bukan_transaksi.csv"], "no 'harga' or 'nilai_pasar' column"),
                          ([], "Give a CSV file"),
                          (["--jenis", "sewa", "--harga", "5"], "is not one of"),
                          (["--jenis", "waris"], "needs nilai_pasar"),
                          (["--harga", "-5"], "is negative")):
            code, out, err = run(*args)
            self.assertEqual(code, 2, args)
            self.assertIn(msg, err)
            self.assertNotIn("Traceback", err)


class ParseTests(unittest.TestCase):
    def test_amounts(self):
        p = property_tax.parse_amount
        self.assertEqual(p("Rp 850.000.000", "x"), 850000000)
        self.assertEqual(p("850,000,000", "x"), 850000000)
        self.assertEqual(p("850 juta", "x"), 850000000)
        self.assertEqual(p("1,2 miliar", "x"), 1200000000)
        self.assertEqual(p("1.25 miliar", "x"), 1250000000)
        self.assertEqual(p("1.500.000,50", "x"), 1500001)
        self.assertIsNone(p("", "x"))
        with self.assertRaises(property_tax.InputError):
            p("1.5", "x")

    def test_formatting(self):
        self.assertEqual(property_tax.rp(38500000), "Rp38.500.000")
        self.assertEqual(property_tax.pct(property_tax.Decimal("2.5")), "2,5%")
        self.assertEqual(property_tax.pct(property_tax.Decimal(100)), "100%")


if __name__ == "__main__":
    unittest.main()
