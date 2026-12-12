import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import sak_emkm  # noqa: E402

FX = os.path.join(HERE, "fixtures")


def fx(name):
    return os.path.join(FX, name)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = sak_emkm.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, err = run(*(list(argv) + ["--json"]))
    return code, json.loads(out)


def ids(res):
    return [f["id"] for f in res["findings"]]


def by_id(res, fid):
    return [f for f in res["findings"] if f["id"] == fid][0]


class ParsingTest(unittest.TestCase):
    def test_rupiah_amounts(self):
        cases = {"1.250.000": 1250000, "1,250,000": 1250000, "Rp 1.250.000,50": 1250001, "(500.000)": -500000,
                 "-Rp 705.000": -705000, "Rp1.000.000": 1000000, "IDR 2,000,000.00": 2000000, "12500000": 12500000}
        for text, want in cases.items():
            self.assertEqual(sak_emkm.parse_amount(text), want, text)
        self.assertIsNone(sak_emkm.parse_amount("-"))
        self.assertRaises(ValueError, sak_emkm.parse_amount, "dua juta")

    def test_dates(self):
        for text in ("2026-01-05", "05/01/2026", "5-1-2026", "5 Januari 2026", "05 Jan 2026"):
            self.assertEqual(sak_emkm.parse_date(text).isoformat(), "2026-01-05", text)
        self.assertEqual(sak_emkm.parse_date("31 Des 2025").isoformat(), "2025-12-31")
        self.assertIsNone(sak_emkm.parse_date("kemarin"))

    def test_account_classification(self):
        c = sak_emkm.classify
        self.assertEqual(c("", "Piutang Usaha"), "receivable")
        self.assertEqual(c("", "Utang Usaha"), "liab_short")
        self.assertEqual(c("", "Pinjaman KUR"), "liab_long")
        self.assertEqual(c("", "Akumulasi Penyusutan Peralatan"), "accum_dep")
        self.assertEqual(c("", "Beban Perlengkapan"), "expense")
        self.assertEqual(c("", "Perlengkapan"), "other_current")
        self.assertEqual(c("", "Pendapatan Lain-lain"), "other_income")
        self.assertEqual(c("", "Belanja Stok"), "purchases")
        self.assertEqual(c("", "Bensin motor"), "expense")
        self.assertEqual(c("71000", "Pendapatan Bunga"), "other_income")
        self.assertEqual(c("11200", ""), "cash")
        self.assertIsNone(c("", "Transfer"))


class CleanJournalTest(unittest.TestCase):
    def test_statements_and_exit_zero(self):
        code, res = run_json(fx("jurnal_bersih.csv"), "--entity", "Kedai Kopi Lereng Wangi")
        self.assertEqual(code, 0)
        self.assertEqual(ids(res), [])
        inc, pos = res["income_statement"], res["financial_position"]
        self.assertEqual(inc["net_revenue"], 30700000)
        self.assertEqual(inc["cogs"], 10000000)
        self.assertEqual(inc["operating_expenses_total"], 13380000)
        self.assertEqual(inc["net_profit"], 7332000)
        self.assertEqual(pos["total_assets"], 33332000)
        self.assertEqual(pos["total_liabilities_and_equity"], 33332000)
        self.assertTrue(res["balanced"])
        self.assertEqual(res["period"], {"start": "2026-01-01", "end": "2026-03-31", "months": 3})

    def test_markdown_has_the_three_parts(self):
        code, out, _ = run(fx("jurnal_bersih.csv"))
        self.assertEqual(code, 0)
        for part in ("## Laporan Laba Rugi", "## Laporan Posisi Keuangan", "## Catatan atas Laporan Keuangan",
                     "No bookkeeping problems found", "| 3-2000 Prive | (1.000.000) |", "SAK EMKM"):
            self.assertIn(part, out)


class ProblemJournalTest(unittest.TestCase):
    def setUp(self):
        self.code, self.res = run_json(fx("jurnal_masalah.csv"), fx("saldo_awal.csv"), "--closing-stock",
                                       "14.250.000")

    def test_findings_and_order(self):
        self.assertEqual(self.code, 1)
        self.assertEqual(ids(self.res), ["unbalanced_entries", "negative_cash", "funding_as_revenue",
                                         "personal_expense", "asset_expensed", "loan_instalment_expensed",
                                         "missing_depreciation", "hpp_periodic"])

    def test_unbalanced_entry_makes_balance_sheet_differ(self):
        f = by_id(self.res, "unbalanced_entries")
        self.assertIn("J-16", f["evidence"][0])
        self.assertFalse(self.res["balanced"])
        self.assertEqual(self.res["financial_position"]["difference"], 500000)

    def test_loan_booked_as_revenue(self):
        f = by_id(self.res, "funding_as_revenue")
        self.assertEqual(f["severity"], "error")
        self.assertIn("Rp 25.000.000", f["title"])
        self.assertEqual(f["adjusting_entries"][0][1]["account"], "Utang Bank")

    def test_personal_spending_moves_to_prive(self):
        f = by_id(self.res, "personal_expense")
        self.assertIn("Rp 2.400.000", f["title"])
        entry = f["adjusting_entries"][0]
        self.assertEqual((entry[0]["account"], entry[0]["debit"]), ("Prive", 2400000))

    def test_equipment_capitalised_with_depreciation(self):
        f = by_id(self.res, "asset_expensed")
        self.assertIn("etalase", f["evidence"][0])
        self.assertIn("depreciation Rp 225.000", f["evidence"][0])
        self.assertEqual(f["adjusting_entries"][0][0], {"account": "Peralatan Toko", "debit": 3600000, "credit": 0})

    def test_missing_depreciation_and_negative_bank(self):
        self.assertIn("Rp 500.000", by_id(self.res, "missing_depreciation")["title"])
        neg = by_id(self.res, "negative_cash")
        self.assertIn("Bank", neg["title"])
        self.assertIn("2026-01-05", neg["title"])

    def test_periodic_hpp_uses_stock_count(self):
        inc = self.res["income_statement"]
        self.assertEqual(inc["cogs_method"], "periodic")
        self.assertEqual(inc["cogs"], 22150000)
        self.assertEqual(inc["net_profit"], 26450000)
        lines = dict(self.res["financial_position"]["current_assets"])
        self.assertEqual(lines["Persediaan barang dagang"], 14250000)

    def test_without_stock_count_warns(self):
        code, res = run_json(fx("jurnal_masalah.csv"), fx("saldo_awal.csv"))
        self.assertIn("hpp_without_stock_count", ids(res))
        self.assertEqual(res["income_statement"]["cogs"], 24400000)

    def test_adjust_applies_proposed_entries(self):
        code, res = run_json(fx("jurnal_masalah.csv"), fx("saldo_awal.csv"), "--closing-stock", "14250000",
                             "--adjust")
        self.assertTrue(res["adjustments_applied"])
        self.assertEqual(res["income_statement"]["net_profit"], 6725000)
        pos = res["financial_position"]
        self.assertEqual(dict(pos["non_current_liabilities"])["Utang Bank"], 25000000)
        self.assertEqual(pos["difference"], 500000)


class CashBookTest(unittest.TestCase):
    def test_cash_book_findings(self):
        code, res = run_json(fx("buku_kas.csv"))
        self.assertEqual(code, 1)
        self.assertEqual(res["files"][0]["type"], "cash book")
        found = ids(res)
        for fid in ("unknown_accounts", "negative_cash", "saldo_mismatch", "personal_expense",
                    "missing_depreciation", "hpp_without_stock_count", "opening_from_saldo"):
            self.assertIn(fid, found)
        self.assertIn("Transfer", by_id(res, "unknown_accounts")["evidence"][0])
        self.assertIn("lowest -Rp 705.000 on 2026-02-08", by_id(res, "negative_cash")["title"])
        self.assertIn("buku_kas.csv:14", by_id(res, "saldo_mismatch")["title"])
        self.assertTrue(res["balanced"])
        self.assertEqual(res["income_statement"]["net_profit"], -605000)

    def test_map_resolves_unknown_category(self):
        code, res = run_json(fx("buku_kas.csv"), "--map", "Transfer=Modal Pemilik", "--closing-stock", "3150000")
        self.assertNotIn("unknown_accounts", ids(res))
        equity = dict(res["financial_position"]["equity"])
        self.assertEqual(equity["Modal Pemilik"], 6000000)
        self.assertEqual(res["income_statement"]["net_profit"], 2545000)
        self.assertTrue(res["balanced"])


class InputTest(unittest.TestCase):
    def test_not_a_journal_exit_2(self):
        code, out, err = run(fx("daftar_harga.csv"))
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("no header row found", err)

    def test_opening_file_alone_exit_2(self):
        code, out, err = run(fx("saldo_awal.csv"))
        self.assertEqual(code, 2)
        self.assertIn("No dated transactions", err)

    def test_bank_statement_columns_explained(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "mutasi.csv")
            with open(path, "w") as fh:
                fh.write("Tanggal,Keterangan,Debit,Kredit,Saldo\n01/03/2026,Setoran tunai,0,500000,500000\n")
            code, out, err = run(path)
            self.assertEqual(code, 2)
            self.assertIn("Masuk and Keluar", err)
        finally:
            shutil.rmtree(tmp)

    def test_journal_without_ref_and_saldo_opening(self):
        tmp = tempfile.mkdtemp()
        try:
            j = os.path.join(tmp, "jurnal.csv")
            o = os.path.join(tmp, "awal.csv")
            with open(j, "w") as fh:
                fh.write("Tanggal,Akun,Keterangan,Debit,Kredit\n"
                         "02/06/2026,Kas,Jualan,2.000.000,\n,Penjualan,Jualan,,2.000.000\n"
                         "03/06/2026,Beban Sewa,Sewa lapak,500.000,\n,Kas,Sewa lapak,,500.000\n")
            with open(o, "w") as fh:
                fh.write("Akun,Saldo\nKas,1.000.000\nModal Pemilik,1.000.000\n")
            code, res = run_json(j, o)
            self.assertEqual(code, 0, res["findings"])
            self.assertEqual(res["income_statement"]["net_profit"], 1500000)
            self.assertEqual(dict(res["financial_position"]["current_assets"])["Kas"], 2500000)
            self.assertTrue(res["balanced"])
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
