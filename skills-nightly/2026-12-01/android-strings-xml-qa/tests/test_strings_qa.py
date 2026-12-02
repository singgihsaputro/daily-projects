import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "strings_qa.py")
RES = os.path.join(HERE, "fixtures", "res")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import strings_qa as qa  # noqa: E402


class StringsQaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = qa.analyze(RES)

    def find(self, locale, check, name=None):
        return [i for i in self.r["issues"]
                if i["locale"] == locale and i["check"] == check and (name is None or i["name"] == name)]

    def test_format_type_swap_is_an_error(self):
        [i] = self.find("values-in", "format", "cart_total")
        self.assertEqual(i["level"], "error")
        self.assertIn("[%1$d, %2$s]", i["message"])

    def test_reordered_and_non_positional_arguments_are_fine(self):
        self.assertEqual(self.find("values-fr", "format"), [])  # %2$d ... %1$s
        self.assertEqual(self.find("values-ru", "format", "greeting"), [])  # %s for %1$s

    def test_apostrophes(self):
        self.assertEqual([i["name"] for i in self.find("values-fr", "apostrophe")], ["cant_connect"])
        # \' and a fully quoted string are both fine
        self.assertEqual(self.find("base", "apostrophe"), [])

    def test_plural_quantities_per_language(self):
        [ru] = self.find("values-ru", "plurals", "items_in_cart")
        self.assertIn("few, many", ru["message"])
        self.assertEqual(self.find("values-in", "plurals", "items_in_cart"), [])  # Indonesian needs only "other"
        zero = [i for i in self.find("values-in", "plurals", "days_left") if i["level"] == "warning"]
        self.assertIn('"zero" is never used', zero[0]["message"])
        self.assertEqual(self.find("values-fr", "plurals", "items_in_cart"), [])  # "many" is optional in French

    def test_one_without_number_in_russian(self):
        [i] = self.find("values-ru", "plurals", "days_left[one]")
        self.assertEqual(i["level"], "warning")

    def test_keys_arrays_markup_and_not_translatable(self):
        self.assertEqual(self.find("values-in", "extra", "promo_banner")[0]["level"], "error")
        self.assertIn("2 items, the base has 3", self.find("values-in", "array", "payment_methods")[0]["message"])
        self.assertTrue(self.find("values-in", "markup", "welcome_back"))
        self.assertTrue(self.find("values-in", "not-translatable", "app_name"))
        self.assertEqual(self.find("values-in", "missing", "app_name"), [])

    def test_percent_and_formatted_false_are_not_arguments(self):
        self.assertEqual(self.find("values-in", "format", "discount"), [])
        self.assertEqual(self.find("values-in", "format", "raw_percent"), [])

    def test_region_overlay_and_non_language_folders(self):
        self.assertEqual(self.find("values-pt-rBR", "missing"), [])
        self.assertIsNone(self.r["coverage"]["values-pt-rBR"])
        self.assertEqual(self.r["coverage"]["values-pt"], 33.3)
        self.assertNotIn("values-night", self.r["locales"])

    def test_broken_xml_is_reported(self):
        [i] = self.find("values-de", "xml")
        self.assertIn("mismatched tag", i["message"])

    def test_cli_exit_codes(self):
        p = subprocess.run([sys.executable, SCRIPT, RES], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("| values-in | format | `cart_total` |", p.stdout)
        self.assertIn("| values-pt | missing | 8 names |", p.stdout)
        clean = os.path.join(HERE, "fixtures", "clean_res")
        p = subprocess.run([sys.executable, SCRIPT, clean, "--strict"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout)


if __name__ == "__main__":
    unittest.main()
