import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "qris.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import qris  # noqa: E402


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read().strip()


STATIC = fixture("static.txt")


class QrisTest(unittest.TestCase):
    def test_crc_matches_the_standard_check_value(self):
        self.assertEqual(qris.crc16("123456789"), "29B1")  # CRC-16/CCITT-FALSE check value

    def test_decodes_a_valid_static_code(self):
        r = qris.decode(STATIC)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["warnings"], [])
        s = r["summary"]
        self.assertEqual((s["type"], s["merchant"], s["city"], s["nmid"]),
                         ("static", "TOKO MAJU JAYA", "JAKARTA SELATAN", "ID1026123456789"))
        t51 = next(f for f in r["fields"] if f["tag"] == "51")
        self.assertEqual(t51["fields"][0]["value"], "ID.CO.QRIS.WWW")

    def test_tampered_code_fails_the_crc(self):
        r = qris.decode(fixture("tampered.txt"))
        self.assertFalse(r["summary"]["crc_ok"])
        self.assertTrue(r["errors"][0].startswith("CRC is D520"))

    def test_static_to_dynamic_keeps_the_merchant_and_sets_the_amount(self):
        dyn = qris.to_dynamic(STATIC, 25000)
        r = qris.decode(dyn)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["summary"]["type"], "dynamic")
        self.assertEqual(r["summary"]["amount"], "25000")
        self.assertIn("5303360540525000", dyn)  # amount right after the currency
        # Everything except 01, 54 and the CRC is unchanged.
        before = [f for f in qris.parse_tlv(STATIC) if f[0] not in ("01", "63")]
        after = [f for f in qris.parse_tlv(dyn) if f[0] not in ("01", "54", "63")]
        self.assertEqual(before, after)

    def test_fees_and_round_trip_back_to_static(self):
        fixed = qris.decode(qris.to_dynamic(STATIC, 50000, fee=1000))
        self.assertEqual([f["value"] for f in fixed["fields"] if f["tag"] in ("55", "56")], ["02", "1000"])
        pct = qris.decode(qris.to_dynamic(STATIC, 50000, fee_percent="0.7"))
        self.assertEqual(pct["errors"], [])
        self.assertEqual(qris.to_static(qris.to_dynamic(STATIC, 50000, fee=1000)), STATIC)

    def test_bad_amounts_are_refused(self):
        for bad in ("0", "25.000", "-5", "12345678901234", "abc"):
            with self.assertRaises(ValueError):
                qris.to_dynamic(STATIC, bad)
        with self.assertRaises(ValueError):
            qris.to_dynamic(STATIC, 1000, fee=500, fee_percent="1")

    def test_rule_violations(self):
        long_name = qris.with_crc([f for f in qris.parse_tlv(STATIC) if f[0] != "63" and f[0] != "59"]
                                  + [("59", "TOKO MAJU JAYA SEJAHTERA ABADI")])
        self.assertTrue(any("tag 59" in e and "limit is 25" in e for e in qris.decode(long_name)["errors"]))
        no_fee = qris.with_crc([f for f in qris.parse_tlv(STATIC) if f[0] != "63"] + [("55", "02")])
        self.assertIn("tag 55 = 02 (fixed fee) needs tag 56", qris.decode(no_fee)["errors"])
        static_with_amount = qris.with_crc([f for f in qris.parse_tlv(STATIC) if f[0] != "63"] + [("54", "1000")])
        self.assertTrue(any("static code (01=11) with an amount" in w for w in qris.decode(static_with_amount)["warnings"]))
        not_qris = qris.with_crc([f for f in qris.parse_tlv(STATIC) if f[0] not in ("51", "63")])
        self.assertTrue(any("not a QRIS one" in w for w in qris.decode(not_qris)["warnings"]))

    def test_garbage_and_truncated_payloads(self):
        self.assertTrue(qris.decode("hello")["errors"])
        r = qris.decode(STATIC[:60])
        self.assertIn("only", r["errors"][0])

    def test_cli(self):
        p = subprocess.run([sys.executable, SCRIPT, "dynamic", os.path.join(HERE, "fixtures", "static.txt"),
                            "--amount", "25000"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("**Valid** · dynamic (Rp25.000)", p.stdout)
        p = subprocess.run([sys.executable, SCRIPT, "decode", os.path.join(HERE, "fixtures", "tampered.txt")],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        p = subprocess.run([sys.executable, SCRIPT, "decode", STATIC, "--json"], capture_output=True, text=True)
        self.assertIn('"valid": true', p.stdout)


if __name__ == "__main__":
    unittest.main()
