import csv
import os
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "terbilang.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import terbilang as tb  # noqa: E402

CASES = {
    0: "nol", 1: "satu", 10: "sepuluh", 11: "sebelas", 12: "dua belas", 19: "sembilan belas", 20: "dua puluh",
    21: "dua puluh satu", 100: "seratus", 101: "seratus satu", 111: "seratus sebelas", 1000: "seribu",
    1001: "seribu satu", 1100: "seribu seratus", 10000: "sepuluh ribu", 11000: "sebelas ribu",
    101000: "seratus satu ribu", 1000000: "satu juta", 1001000: "satu juta seribu",
    1250000: "satu juta dua ratus lima puluh ribu", 21500000: "dua puluh satu juta lima ratus ribu",
    1000000000: "satu miliar", 2500000000000: "dua triliun lima ratus miliar",
}


class TerbilangTest(unittest.TestCase):
    def test_indonesian_words(self):
        for n, words in CASES.items():
            self.assertEqual(tb.words_id(n), words, n)

    def test_round_trip_for_many_numbers(self):
        for n in list(range(0, 2100)) + [10 ** k + d for k in range(3, 16) for d in (0, 1, 11, 999, 1000, 100000)]:
            self.assertEqual(tb.to_number(tb.to_words(n)), n)
            self.assertEqual(tb.to_number(tb.to_words(n, lang="en")), n)

    def test_styles_wrap_and_cents(self):
        self.assertEqual(tb.to_words(1250000, style="title", wrap="#"), "# Satu Juta Dua Ratus Lima Puluh Ribu Rupiah #")
        self.assertEqual(tb.to_words(Decimal("1500.50")), "seribu lima ratus rupiah lima puluh sen")
        self.assertEqual(tb.to_words(Decimal("12.5"), currency="", cents="digits"), "dua belas koma lima")
        self.assertEqual(tb.to_words(1250021, lang="en"), "one million two hundred fifty thousand twenty-one rupiah")
        self.assertEqual(tb.to_words(-5000), "minus lima ribu rupiah")

    def test_reading_words_tolerates_common_spellings(self):
        self.assertEqual(tb.to_number("dua milyar lima ratus juta rupiah"), 2500000000)
        self.assertEqual(tb.to_number("# Seratus Empatbelas Ribu Rupiah #"), 114000)
        self.assertEqual(tb.to_number("one million two hundred fifty thousand rupiah and fifty cents"), Decimal("1250000.50"))
        for bad in ("dua ribu juta", "ratus ribu", "seribu lima kucing", ""):
            with self.assertRaises(ValueError):
                tb.to_number(bad)

    def test_parse_amount_formats(self):
        for text, value in (("Rp1.250.000", 1250000), ("Rp 15.750.000,-", 15750000), ("1.250.000,50", Decimal("1250000.50")),
                            ("1.250", 1250), ("12,5", Decimal("12.5")), ("IDR 1,250,000.50", Decimal("1250000.50")),
                            ("(1.000)", -1000)):
            self.assertEqual(tb.parse_amount(text), value, text)
        self.assertEqual(tb.parse_amount("1.250", locale="en"), Decimal("1.25"))
        with self.assertRaises(ValueError):
            tb.parse_amount("seribu")

    def test_check_finds_the_wrong_kwitansi(self):
        r = tb.check_csv(os.path.join(HERE, "fixtures", "kwitansi.csv"), "total", "terbilang")
        self.assertEqual((r["rows"], r["ok"]), (6, 4))
        [m] = r["mismatches"]
        self.assertEqual((m["line"], m["figure"], m["words_mean"]), (4, "2115000", "2105000"))
        self.assertEqual(m["should_be"], "dua juta seratus lima belas ribu rupiah")
        [u] = r["unreadable"]
        self.assertEqual(u["line"], 7)  # "Rupia" typo
        self.assertIn("rupia", u["error"])

    def test_fill_keeps_the_file_and_adds_words(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out.csv")
            r = tb.fill_csv(os.path.join(HERE, "fixtures", "invoices_en.csv"), out, "amount", "in_words", locale="en",
                            lang="en", currency="rupiah", style="sentence", wrap=None, cents="sen")
            self.assertEqual(r["written"], 3)
            with open(out, newline="", encoding="utf-8") as f:
                rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["invoice", "amount", "in_words"])
        self.assertEqual(rows[1][2], "One million two hundred fifty thousand rupiah")
        self.assertEqual(rows[2][2], "Nine thousand nine hundred ninety-nine rupiah and fifty cents")
        self.assertEqual(rows[3][2], "Zero rupiah")

    def test_cli(self):
        def run(*args):
            return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)
        p = run("words", "Rp1.250.000", "--style", "title")
        self.assertEqual(p.stdout.strip(), "Satu Juta Dua Ratus Lima Puluh Ribu Rupiah")
        self.assertEqual(run("number", "seratus", "dua", "puluh", "lima", "ribu").stdout.strip(), "125000")
        p = run("check", os.path.join(HERE, "fixtures", "kwitansi.csv"), "--amount", "total")
        self.assertEqual(p.returncode, 1)
        self.assertIn("6 rows: 4 match, 1 don't, 1 unreadable.", p.stdout)
        self.assertEqual(run("words", "abc").returncode, 2)


if __name__ == "__main__":
    unittest.main()
