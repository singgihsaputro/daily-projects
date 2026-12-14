import contextlib
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import isak35_report as rep  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
MASJID = [os.path.join(FIX, "masjid", "kas-tunai.csv"), os.path.join(FIX, "masjid", "rekening-bsi.csv"),
          "--funds", os.path.join(FIX, "masjid", "dana.ini")]


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = rep.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, json.loads(out)


def finding(res, fid):
    hits = [f for f in res["findings"] if f["id"] == fid]
    return hits[0] if hits else None


def fund(res, name):
    return [f for f in res["funds"] if f["fund"] == name][0]


class TempDir(object):
    def __enter__(self):
        self.path = tempfile.mkdtemp()
        return self

    def write(self, name, text):
        p = os.path.join(self.path, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def __exit__(self, *a):
        shutil.rmtree(self.path)


class MasjidTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.res = run_json(MASJID + ["--weekly"])

    def test_findings(self):
        self.assertEqual(self.code, 1)
        neg = finding(self.res, "fund-negative")
        self.assertEqual(neg["severity"], "error")
        self.assertIn("Infak Umum", neg["title"])
        self.assertIn("4 Maret 2026", neg["detail"])
        self.assertIn("Listrik", finding(self.res, "purpose-mismatch")["detail"])
        self.assertIn("(15%)", finding(self.res, "amil-over")["detail"])
        self.assertIn("937.500", finding(self.res, "fitrah-left")["title"])
        self.assertEqual(finding(self.res, "fitrah-left")["severity"], "warning")
        self.assertEqual(finding(self.res, "duplicate")["rows"], ["kas-tunai.csv:9 = kas-tunai.csv:10"])
        # Transfers between the two books match, the zakat went to asnaf, and nothing went below zero in cash.
        for fid in ("transfer-unmatched", "zakat-non-asnaf", "cash-negative", "saldo-mismatch"):
            self.assertIsNone(finding(self.res, fid), fid)

    def test_statements_balance(self):
        st = self.res["statements"]
        pos, pk, pa = st["posisi_keuangan"], st["penghasilan_komprehensif"], st["perubahan_aset_neto"]
        self.assertEqual(pos["total_aset"], pos["total_aset_neto"])
        self.assertEqual(pos["total_aset"], 56176000)
        opening = pa["tanpa_pembatasan"]["saldo_awal"] + pa["dengan_pembatasan"]["saldo_awal"]
        self.assertEqual(opening + pk["total_penghasilan_komprehensif"], pa["total_aset_neto"])
        self.assertEqual(pa["tanpa_pembatasan"]["saldo_akhir"], pos["aset_neto_tanpa_pembatasan"])
        released = pk["tanpa_pembatasan"]["aset_neto_dibebaskan_dari_pembatasan"]
        self.assertEqual(released, -pk["dengan_pembatasan"]["aset_neto_dibebaskan_dari_pembatasan"])
        self.assertEqual(fund(self.res, "Zakat Fitrah")["close"], 937500)
        self.assertEqual(fund(self.res, "Infak Pembangunan")["restricted"], True)
        self.assertEqual(self.res["period"], {"from": "2026-02-01", "to": "2026-04-28"})

    def test_weekly_report(self):
        weeks = self.res["weekly"]
        self.assertEqual((weeks[0]["from"], weeks[0]["to"]), ("2026-02-01", "2026-02-05"))
        for a, b in zip(weeks, weeks[1:]):
            self.assertEqual(a["closing"], b["opening"])
            self.assertEqual(datetime.date.fromisoformat(b["from"]).weekday(), 4)  # weeks start on Friday
        self.assertEqual(weeks[-1]["closing"], self.res["statements"]["posisi_keuangan"]["total_aset"])

    def test_markdown_report(self):
        code, out, err = run(MASJID + ["--entity", "Masjid Jami' Nurul Huda"])
        for heading in ("# ISAK 35 report: Masjid Jami' Nurul Huda", "## Laporan kas per dana",
                        "## Laporan Posisi Keuangan per 28 April 2026", "## Laporan Penghasilan Komprehensif",
                        "## Laporan Perubahan Aset Neto", "## Findings", "## How the funds were classified"):
            self.assertIn(heading, out)
        self.assertIn("| **Jumlah aset** | **56.176.000** |", out)


class OptionsTest(unittest.TestCase):
    def test_amil_limit_option_and_single_book(self):
        code, res = run_json(MASJID + ["--amil-max", "15"])
        self.assertIsNone(finding(res, "amil-over"))
        # Without the bank book the deposits have no other side.
        code, res = run_json([MASJID[0], "--funds", MASJID[3]])
        unmatched = finding(res, "transfer-unmatched")
        self.assertEqual(len(unmatched["rows"]), 3)

    def test_period_options(self):
        code, res = run_json(MASJID + ["--from", "01/03/2026", "--to", "31/03/2026"])
        self.assertEqual(res["period"], {"from": "2026-03-01", "to": "2026-03-31"})
        umum = fund(res, "Infak Umum")
        self.assertNotEqual(umum["open"], 2300000)  # February rolled into the opening balance
        self.assertIsNotNone(finding(res, "after-period"))
        self.assertEqual(res["statements"]["posisi_keuangan"]["total_aset"],
                         sum(f["close"] for f in res["funds"]))

    def test_funds_file_alias(self):
        with TempDir() as t:
            csvp = t.write("kas.csv", "Tanggal,Keterangan,Dana,Kategori,Masuk,Keluar\n"
                                      "01/05/2026,Saldo awal,Kas Masjid,Saldo Awal,500.000,\n"
                                      "08/05/2026,Kotak Jumat,Infak,Infak Jumat,700.000,\n"
                                      "09/05/2026,Bayar sampah,Infak Umum,Kebersihan,,50.000\n")
            ini = t.write("dana.ini", "[Infak Umum]\npembatasan = tanpa\nalias = Kas Masjid, Infak\n")
            code, res = run_json([csvp, "--funds", ini])
        self.assertEqual([f["fund"] for f in res["funds"]], ["Infak Umum"])
        self.assertEqual(res["funds"][0]["close"], 1150000)
        self.assertEqual(code, 0)


class YayasanTest(unittest.TestCase):
    def test_wakaf_zakat_and_transfers(self):
        code, res = run_json([os.path.join(FIX, "yayasan", "buku-kas-yayasan.csv")])
        self.assertEqual(code, 1)
        self.assertEqual(res["period"], {"from": "2026-01-01", "to": "2026-06-30"})
        wakaf = finding(res, "wakaf-principal-spent")
        self.assertEqual(wakaf["severity"], "error")
        self.assertIn("Rp 1.687.500", wakaf["detail"])
        self.assertIn("Renovasi", finding(res, "zakat-non-asnaf")["detail"])
        moved = finding(res, "restricted-moved")
        self.assertIn("Beasiswa Yatim", moved["detail"])
        self.assertEqual(finding(res, "transfer-unmatched")["rows"], ["buku-kas-yayasan.csv:29"])
        self.assertEqual(fund(res, "Wakaf Uang")["kind"], "wakaf_pokok")
        accts = dict((a["account"], a["close"]) for a in res["accounts"])
        self.assertEqual(accts["Deposito BMT"], 23312500)


class CleanAndInputTest(unittest.TestCase):
    def test_clean_book(self):
        code, out, err = run([os.path.join(FIX, "clean", "kas-musala.csv"), "--weekly"])
        self.assertEqual(code, 0, out)
        self.assertIn("No problems found", out)
        self.assertIn("## Weekly report", out)

    def test_not_a_cash_book(self):
        code, out, err = run([os.path.join(FIX, "not-cashbook.csv")])
        self.assertEqual(code, 2)
        self.assertIn("not a cash book", err)
        self.assertEqual(out, "")

    def test_unreadable_rows(self):
        with TempDir() as t:
            p = t.write("kas.csv", "Tanggal,Keterangan,Dana,Masuk,Keluar\n"
                                   "01/05/2026,Saldo awal,Infak Umum,1.000.000,\n"
                                   "35/05/2026,Kotak Jumat,Infak Umum,500.000,\n"
                                   "08/05/2026,Kotak Jumat,Infak Umum,lima ratus ribu,\n"
                                   "09/05/2026,Koreksi,Infak Umum,100.000,40.000\n")
            code, res = run_json([p])
        self.assertEqual(finding(res, "bad-date")["rows"], ["kas.csv:3 (35/05/2026)"])
        self.assertEqual(finding(res, "bad-amount")["rows"], ["kas.csv:4"])
        self.assertEqual(finding(res, "in-and-out")["rows"], ["kas.csv:5"])
        self.assertEqual(res["funds"][0]["close"], 1060000)

    def test_saldo_column_mismatch_and_unsplit_opening(self):
        with open(MASJID[0]) as fh:
            lines = fh.read().splitlines()
        no_opening = [lines[0]] + lines[3:]
        # Line 12 is mistyped: its Saldo is 100.000 too high.
        cells = lines[11].rsplit(",", 1)
        n = int(cells[1].replace(".", "")) + 100000
        lines[11] = "%s,%s" % (cells[0], "{:,}".format(n).replace(",", "."))
        with TempDir() as t:
            p = t.write("kas-tunai.csv", "\n".join(lines) + "\n")
            code, res = run_json([p, "--funds", MASJID[3]])
            self.assertEqual(finding(res, "saldo-mismatch")["rows"], ["kas-tunai.csv:12"])
            q = t.write("kas-tunai.csv", "\n".join(no_opening) + "\n")
            code, res = run_json([q, "--funds", MASJID[3]])
        self.assertIsNotNone(finding(res, "opening-unsplit"))
        self.assertEqual(fund(res, "Saldo awal belum dibagi")["open"], 3500000)
        self.assertIsNone(finding(res, "saldo-mismatch"))

    def test_fund_classification_from_names(self):
        def kind(name):
            f = rep.Fund(rep.norm(name), name)
            rep.classify_fund(f, None)
            return f.kind, f.restricted

        self.assertEqual(kind("Zakat Fitrah"), ("zakat_fitrah", True))
        self.assertEqual(kind("Zakat Maal"), ("zakat", True))
        self.assertEqual(kind("Wakaf Tunai Produktif"), ("wakaf_pokok", True))
        self.assertEqual(kind("Wakaf Pembangunan"), ("wakaf", True))
        self.assertEqual(kind("Dana Qurban 1447 H"), ("qurban", True))
        self.assertEqual(kind("Infak Renovasi Kubah"), ("purpose", True))
        self.assertEqual(kind("Kas Umum"), ("general", False))
        self.assertEqual(kind("Fidyah"), ("fidyah", True))

    def test_qurban_leftover_and_fidyah(self):
        with TempDir() as t:
            p = t.write("kas.csv", "Tanggal,Keterangan,Dana,Kategori,Masuk,Keluar\n"
                                   "01/05/2026,Iuran qurban 7 orang,Qurban,Iuran Qurban,24.500.000,\n"
                                   "25/05/2026,Beli sapi limosin,Qurban,Hewan Qurban,,23.000.000\n"
                                   "27/05/2026,Upah jagal,Qurban,Jagal,,700.000\n"
                                   "01/06/2026,Fidyah 30 hari,Fidyah,Penerimaan Fidyah,450.000,\n"
                                   "02/06/2026,Konsumsi rapat panitia,Fidyah,Konsumsi,,150.000\n"
                                   "30/06/2026,Bagi hasil,Kas Umum,Bagi Hasil,1.000,\n")
            code, res = run_json([p])
        self.assertIn("800.000", finding(res, "qurban-left")["title"])
        self.assertEqual(finding(res, "fidyah-use")["rows"], ["kas.csv:6"])

    def test_no_fund_column(self):
        with TempDir() as t:
            p = t.write("kas.csv", "Tanggal;Uraian;Jumlah\n02/01/2026;Infak Jumat;850.000\n"
                                   "05/01/2026;Listrik;-250.000\n")
            code, res = run_json([p])
        self.assertEqual([f["fund"] for f in res["funds"]], ["Kas Umum"])
        self.assertEqual(finding(res, "no-fund-column")["severity"], "info")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
