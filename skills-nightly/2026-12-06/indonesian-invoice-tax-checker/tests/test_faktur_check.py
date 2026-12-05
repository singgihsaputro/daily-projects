import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import faktur_check as fc  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fc.analyze_text(fh.read())


def invoice(res, no):
    return next(i for i in res["invoices"] if i["invoice"] == no)


def kinds(inv):
    return [x["kind"] for x in inv["issues"]]


def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(io.StringIO()):
        code = fc.main(list(argv))
    return code, buf.getvalue()


HEADER = "no_faktur,tanggal,jenis,harga_jual,mewah,ppn,pph,total,dibayar,pemungut_ppn,kualifikasi\n"


class PurchaseRecap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = load("pembelian_2025.csv")

    def test_verdict_and_grouping(self):
        self.assertEqual(self.res["verdict"], "10 of 12 invoices have errors")
        ak = invoice(self.res, "AK/2025/06/0130")
        self.assertEqual(ak["dpp"], 5350000)  # the line with a blank number belongs to it
        self.assertEqual(invoice(self.res, "SP/2025/01/0012")["dpp"], 10000000)

    def test_twelve_percent_of_full_price_in_2025(self):
        sp = invoice(self.res, "SP/2025/01/0012")
        self.assertEqual(sp["ppn_expected"], 1100000)
        self.assertEqual(sp["dpp_nilai_lain"], 9166667)
        wrong = next(x for x in sp["issues"] if x["kind"] == "ppn_wrong")
        self.assertIn("11/12", wrong["fix"])
        self.assertIn("paid_as_billed", kinds(sp))
        self.assertNotIn("paid_wrong", kinds(sp))

    def test_withholding_on_amount_including_ppn(self):
        bc = invoice(self.res, "BC/2025/02/0031")
        self.assertEqual(bc["pph_expected"], 100000)
        wrong = next(x for x in bc["issues"] if x["kind"] == "pph_wrong")
        self.assertIn("including PPN", wrong["fix"])

    def test_building_rent_is_final_ten_percent(self):
        gp = invoice(self.res, "GP/2025/03/0004")
        self.assertEqual(gp["pph_expected"], 2400000)
        self.assertIn("PP 34/2017", next(x["fix"] for x in gp["issues"] if x["kind"] == "pph_wrong"))

    def test_construction_small_contractor(self):
        bk = invoice(self.res, "BK/2025/04/0019")
        self.assertEqual(bk["pph_expected"], 875000)
        self.assertEqual(bk["withholding"][0]["rate"], "1,75%")
        self.assertIn("PP 9/2022", next(x["fix"] for x in bk["issues"] if x["kind"] == "pph_wrong"))

    def test_no_npwp_doubles_pph23(self):
        sj = invoice(self.res, "SJ/2025/04/0007")
        self.assertEqual(sj["pph_expected"], 120000)
        self.assertEqual(sj["ppn_expected"], 0)  # not a PKP
        self.assertIn("no_npwp", kinds(sj))
        self.assertIn("100% higher", next(x["fix"] for x in sj["issues"] if x["kind"] == "pph_wrong"))

    def test_non_pkp_charging_ppn(self):
        ma = invoice(self.res, "MA/2025/05/0102")
        self.assertEqual(kinds(ma), ["ppn_not_pkp"])

    def test_ppn_added_on_top_of_inclusive_price(self):
        tk = invoice(self.res, "TK/2025/05/0215")
        self.assertEqual((tk["dpp"], tk["ppn_expected"]), (5000000, 550000))
        self.assertEqual(kinds(tk), ["ppn_wrong"])
        self.assertIn("already includes", tk["issues"][0]["fix"])

    def test_luxury_goods_full_price_from_february_2025(self):
        os_ = invoice(self.res, "OS/2025/03/0044")
        self.assertEqual(os_["ppn_expected"], 36000000)
        self.assertIn("1 February 2025", os_["issues"][0]["fix"])

    def test_pp55_vendor(self):
        sk = invoice(self.res, "SK/2025/06/0009")
        self.assertEqual(sk["pph_expected"], 40000)
        self.assertIn("PP 55", next(x["fix"] for x in sk["issues"] if x["kind"] == "pph_wrong"))

    def test_line_math_and_old_npwp(self):
        ak = invoice(self.res, "AK/2025/06/0130")
        self.assertEqual(sorted(kinds(ak)), ["line_math", "npwp_15"])
        self.assertIn("Row 12", ak["issues"][0]["message"])

    def test_correct_invoices_pass(self):
        for no in ("PS/2024/11/0088", "MS/2025/07/0056"):
            self.assertEqual(invoice(self.res, no)["issues"], [], no)
        self.assertEqual(invoice(self.res, "PS/2024/11/0088")["ppn_expected"], 437800)


class Rules(unittest.TestCase):
    def one(self, row):
        return fc.analyze_text(HEADER + row + "\n")["invoices"][0]

    def test_rate_by_date(self):
        self.assertEqual(self.one("A,2022-03-15,barang,1.000.000")["ppn_expected"], 100000)
        self.assertEqual(self.one("B,2022-04-01,barang,1.000.000")["ppn_expected"], 110000)
        self.assertEqual(self.one("C,2024-12-31,barang,1.000.000")["ppn_expected"], 110000)
        self.assertEqual(self.one("D,2025-01-20,barang,1.000.000,ya")["ppn_expected"], 110000)
        self.assertEqual(self.one("E,2025-02-01,barang,1.000.000,ya")["ppn_expected"], 120000)

    def test_ten_percent_after_april_2022(self):
        inv = self.one("F,2023-06-01,barang,2.000.000,,200.000,,2.200.000")
        self.assertIn("31 March 2022", inv["issues"][0]["fix"])

    def test_vat_collector_pays_ppn_itself(self):
        inv = self.one("G,2025-09-01,jasa,10.000.000,,1.100.000,200.000,11.100.000,9.800.000,ya")
        self.assertEqual(inv["pay_expected"], 9800000)
        self.assertEqual(kinds(inv), ["collector"])

    def test_short_payment(self):
        inv = self.one("H,2025-09-01,jasa,10.000.000,,1.100.000,200.000,11.100.000,10.800.000")
        self.assertEqual(kinds(inv), ["paid_wrong"])
        self.assertIn("underpaid by Rp100.000", inv["issues"][0]["message"])

    def test_construction_needs_qualification(self):
        inv = self.one("I,2025-09-01,konstruksi,40.000.000,,4.400.000,,44.400.000")
        self.assertEqual(kinds(inv), ["no_qualification"])
        inv = self.one("J,2025-09-01,konstruksi,40.000.000,,4.400.000,1.060.000,44.400.000,,,menengah")
        self.assertEqual(inv["issues"], [])

    def test_pph_on_goods(self):
        inv = self.one("K,2025-09-01,barang,10.000.000,,1.100.000,200.000,11.100.000")
        self.assertEqual(kinds(inv), ["pph_on_goods"])

    def test_parse_amount(self):
        for text, value in (("Rp 1.250.000", 1250000), ("1,250,000", 1250000), ("1.250.000,50", 1250000.5),
                            ("12,5 jt", 12500000), ("750rb", 750000), ("(5.000)", -5000), ("1,5", 1.5)):
            self.assertEqual(float(fc.parse_amount(text)), value, text)
        self.assertIsNone(fc.parse_amount(""))
        with self.assertRaises(ValueError):
            fc.parse_amount("seribu")


class Cli(unittest.TestCase):
    def test_clean_semicolon_recap_exits_zero(self):
        code, out = run(os.path.join(FIX, "rekap_beres.csv"))
        self.assertEqual(code, 0)
        self.assertIn("All 3 invoices check out", out)

    def test_errors_exit_one_and_json(self):
        code, out = run(os.path.join(FIX, "pembelian_2025.csv"), "--json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["totals"]["with_errors"], 10)

    def test_not_an_invoice_and_missing_file(self):
        code, out = run(os.path.join(FIX, "stok_gudang.csv"))
        self.assertEqual(code, 2)
        self.assertIn("No invoice columns", out)
        self.assertEqual(run(os.path.join(FIX, "missing.csv"))[0], 2)


if __name__ == "__main__":
    unittest.main()
