import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import excel_csv_damage as tool  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")


def fixture(name):
    return os.path.join(FIXTURES, name)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def write(self, text, name="in.csv", encoding="utf-8"):
        path = os.path.join(self.folder, name)
        with open(path, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
        return path

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tool.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def data(self, *args):
        code, out, err = self.cli("--json", *args)
        self.assertEqual(err, "")
        return code, json.loads(out)

    def found(self, *args):
        return {(f["column"], f["kind"]): f for f in self.data(*args)[1]["findings"]}

    def rows(self, path):
        with open(path, encoding="utf-8-sig", newline="") as handle:
            return list(csv.reader(handle))


class SingleFile(Base):
    def test_shop_orders(self):
        found = self.found(fixture("orders_damaged.csv"))
        self.assertEqual(set(found), {("Order ID", "scientific"), ("NIK", "precision"), ("Nama", "mojibake"),
                                      ("Ukuran", "dates"), ("No HP", "leading_zeros")})
        self.assertIn("10 rows now share 2 values", found[("Order ID", "scientific")]["what"])
        self.assertEqual(found[("No HP", "leading_zeros")]["rows"][0]["restored"], "081234567890")
        self.assertEqual([r["row"] for r in found[("Ukuran", "dates")]["rows"]], [4, 7, 11])

    def test_us_contacts(self):
        found = self.found(fixture("us_contacts.csv"))
        self.assertEqual(set(found), {("Zip", "leading_zeros"), ("Routing Number", "leading_zeros"),
                                      ("Employee ID", "leading_zeros")})
        self.assertEqual(found[("Routing Number", "leading_zeros")]["certainty"], "certain")
        self.assertEqual([r["restored"] for r in found[("Zip", "leading_zeros")]["rows"]],
                         ["02139", "07302", "00501"])

    def test_lookalikes_are_not_damage(self):
        for name in ("clean.csv", "products_original.csv", "products.xlsx"):
            code, data = self.data(fixture(name))
            self.assertEqual((name, code, data["findings"]), (name, 0, []))

    def test_guesses_are_never_written(self):
        out = os.path.join(self.folder, "fixed.csv")
        self.assertEqual(self.cli(fixture("products_damaged.csv"), "--fix", out)[0], 1)
        rows = self.rows(out)
        self.assertEqual(rows[1][2:5], ["071987000215", "6-May", "8.991E+12"])
        self.assertEqual(rows[4][:2], ["1.20E+06", "Crème syrup"])

    def test_barcode_needs_a_valid_check_digit(self):
        path = self.write("Barcode\n36000291452\n36000291453\n8991002101234\n")
        rows = self.found(path)[("Barcode", "leading_zeros")]["rows"]
        self.assertEqual([r["restored"] for r in rows], ["036000291452"])

    def test_isbn10(self):
        found = self.found(self.write("ISBN\n306406152\n9780306406157\n"))
        self.assertEqual(found[("ISBN", "leading_zeros")]["rows"][0]["restored"], "0306406152")

    def test_genes(self):
        found = self.found(self.write("Gene,Expression\nTP53,1.2\n1-Mar,2.2\n2-Sep,0.4\nBRCA1,5\n"))
        self.assertEqual([r["restored"] for r in found[("Gene", "dates")]["rows"]], ["MAR1 ?", "SEP2 ?"])

    def test_decimals_read_as_dates(self):
        found = self.found(self.write("Berat\n1.75\n01-Mei\n2.25\n"))
        self.assertEqual(found[("Berat", "dates")]["rows"][0]["restored"], "1.5 ?")

    def test_card_numbers_ending_in_zero_by_chance(self):
        rows = ["45%013d%d" % (i * 7919, i % 10) for i in range(40)]
        self.assertEqual(self.data(self.write("Card\n" + "\n".join(rows) + "\n"))[0], 0)

    def test_partly_damaged_long_numbers(self):
        rows = ["8900%015d" % (10 ** 14 + i * 7919 + 1) for i in range(20)] + \
               ["890%012d0000" % (i * 7919) for i in range(5)]
        found = self.found(self.write("ICCID\n" + "\n".join(rows) + "\n"))
        self.assertEqual(found[("ICCID", "precision")]["count"], 5)

    def test_pandas_decimals(self):
        path = self.write("id,phone\n1,6281234567890.0\n2,\n3,6285711112222.0\n")
        out = os.path.join(self.folder, "o.csv")
        self.cli(path, "--fix", out)
        self.assertEqual([r[1] for r in self.rows(out)], ["phone", "6281234567890", "", "6285711112222"])

    def test_complete_scientific_notation_is_reversible(self):
        found = self.found(self.write("order id\n8.991002101234e+12\n8.991002105677e+12\n"))
        self.assertEqual(found[("order id", "scientific_whole")]["rows"][0]["restored"], "8991002101234")

    def test_country_width_and_indonesian_postcodes(self):
        path = self.write("Store Code,Phone,Kode Pos\n7,7700900123,1234\n12,7700900456,40115\n")
        self.assertEqual(self.data(path)[0], 0)
        found = self.found(path, "--width", "Store Code=4", "--country", "UK")
        self.assertEqual(found[("Store Code", "leading_zeros")]["rows"][0]["restored"], "0007")
        self.assertEqual(found[("Phone", "leading_zeros")]["rows"][0]["restored"], "07700900123")
        self.assertEqual(len(found), 2)

    def test_errors_hashes_and_lost_characters(self):
        path = self.write("Name,Handle,Due\nAndr? Wijaya,#NAME?,########\n????,-promo,########\n")
        self.assertEqual({k for _, k in self.found(path)}, {"lost_characters", "formula_error", "hashes"})


class WithOriginal(Base):
    def test_restores_excel_damage_and_keeps_edits(self):
        for name in ("products_original.csv", "products.xlsx"):
            out = os.path.join(self.folder, name + ".fixed.csv")
            code, data = self.data(fixture("products_damaged.csv"), "--original", fixture(name), "--fix", out)
            result = data["comparison"]
            self.assertEqual((code, result["key"], result["matched"]), (1, "SKU", 5))
            self.assertEqual([(e["row"], e["column"]) for e in result["edits"]], [(4, "Stock"), (6, "Name")])
            self.assertEqual((result["added_rows"], result["missing_original_rows"]), ([7], [7]))
            source = {r[0]: r for r in self.rows(fixture("products_original.csv"))}
            fixed = self.rows(out)
            self.assertEqual(fixed[1], source["00533"])
            self.assertEqual(fixed[4], source["12E5"])
            self.assertEqual(fixed[3], source["00418"][:6] + ["27"])
            self.assertEqual(self.data(out, "--original", fixture(name))[0], 0)

    def test_collapsed_ids_use_the_other_columns(self):
        original = self.write("id,name\n8991002101234,Ayu\n8991002101299,Budi\n8991002101300,Cici\n"
                              "8991002101301,Cici\n", "orig.csv")
        damaged = self.write("id,name\n8.991E+12,Budi\n8.991E+12,Ayu\n8.991E+12,Cici\n", "bad.csv")
        _, data = self.data(damaged, "--original", original, "--key", "id")
        result = data["comparison"]
        self.assertEqual([(d["row"], d["original"]) for d in result["damage"]],
                         [(2, "8991002101299"), (3, "8991002101234")])
        self.assertEqual(result["ambiguous_rows"], [4])

    def test_collapsed_id_of_a_new_row_is_not_restored(self):
        original = self.write("id,name,city\n8991002101234,Ayu,Solo\n8991002101299,Budi,Tegal\n", "orig.csv")
        damaged = self.write("id,name,city\n8.991E+12,Ayu,Solo\n8.991E+12,Dodi,Kudus\n", "bad.csv")
        result = self.data(damaged, "--original", original, "--key", "id")[1]["comparison"]
        self.assertEqual([(d["row"], d["original"]) for d in result["damage"]], [(2, "8991002101234")])
        self.assertEqual(result["ambiguous_rows"], [3])

    def test_thousands_of_rows_sharing_one_damaged_id(self):
        ids = ["8991002%06d" % (i * 37) for i in range(6000)]
        original = self.write("id,name,qty\n" + "".join(
            "%s,P%d,%d\n" % (n, i, i % 9) for i, n in enumerate(ids)), "orig.csv")
        damaged = self.write("id,name,qty\n" + "".join(
            "8.991E+12,P%d,%d\n" % (i, i % 9) for i in reversed(range(6000))), "bad.csv")
        result = self.data(damaged, "--original", original, "--key", "id")[1]["comparison"]
        self.assertEqual([d["original"] for d in result["damage"]], ids[::-1])

    def test_damaged_original_is_not_trusted(self):
        original = self.write("Name,Order\nAyu,579012345678901000\nBudi,579012345678902000\n", "orig.csv")
        damaged = self.write("Name,Order\nAyu,5.79012E+17\nBudi,5.79012E+17\n", "bad.csv")
        out = os.path.join(self.folder, "o.csv")
        code, data = self.data(damaged, "--original", original, "--fix", out)
        self.assertEqual((code, data["comparison"]["original_damaged_in"]), (1, ["Order"]))
        self.assertEqual(self.rows(out)[1], ["Ayu", "5.79012E+17"])

    def test_damage_present_in_both_files_is_reported(self):
        both = "Name,Barcode\nCup,36000291452\nLid,12345678905\n"
        code, out, _ = self.cli(self.write(both, "a.csv"), "--original", self.write(both, "b.csv"))
        self.assertEqual(code, 1)
        self.assertIn("Barcode: leading zeros lost, 2 values", out)

    def test_cell_rules(self):
        for original, value, kind in (
                ("007", "7", "leading_zeros"), ("+62812", "62812", "lost_plus"),
                ("1234567890123456789", "1234567890123450000", "precision"),
                ("1234567890123456789", "1.23457E+18", "scientific"), ("MARCH1", "1-Mar", "dates"),
                ("10-12", "12-Okt", "dates"), ("2026-01-31", "1/31/2026", "date_format"),
                ("true", "TRUE", "case"), ("Zoë Łuk", "Zoë ?uk", "lost_characters"),
                ("3-4", "5-Apr", None), ("007", "8", None), ("1234567890123", "1.23999E+12", None)):
            self.assertEqual((original, value, tool.compare_cell(original, value)), (original, value, kind))


class CommandLine(Base):
    def test_bad_input(self):
        for args, message in (
                (["missing.csv"], "cannot read"), ([self.write("")], "is empty"),
                ([self.write("a,b\n", "h.csv")], "no data rows"),
                ([fixture("clean.csv"), "--width", "Foo=3"], "no column named"),
                ([fixture("products_damaged.csv"), "--fix", fixture("clean.csv")], "already exists"),
                ([fixture("clean.csv"), "--original", fixture("us_contacts.csv"), "--key", "zz"], "--key")):
            code, _, err = self.cli(*args)
            self.assertEqual(code, 2)
            self.assertIn(message, err)
            self.assertNotIn("Traceback", err)

    def test_report_and_mask(self):
        code, out, _ = self.cli(fixture("orders_damaged.csv"), "--mask", "--examples", "2")
        self.assertEqual(code, 1)
        self.assertIn("81*******90", out)
        self.assertNotIn("81234567890", out)
        self.assertIn("...and 8 more rows.", out)

    def test_ansi_and_utf16_files(self):
        self.assertEqual(self.data(self.write("Name;Qty\nRenée;1\n", encoding="cp1252"))[0], 0)
        self.assertEqual(self.data(self.write("Name\tQty\nRenée\t1\n", encoding="utf-16"))[1]["delimiter"], "\t")

    def test_row_limit(self):
        path = self.write("a\n" + "x\n" * 65535)
        code, data = self.data(path)
        self.assertEqual(code, 1)
        self.assertIn("65,536", data["notes"][0])


if __name__ == "__main__":
    unittest.main()
