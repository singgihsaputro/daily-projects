import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import sd_interview as sd  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(ROOT, "scripts", "sd_interview.py")


def fixture(name):
    return os.path.join(FIX, name)


def read(name):
    with open(fixture(name), encoding="utf-8") as fh:
        return fh.read()


def run_cli(*args):
    p = subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout, p.stderr


class ArithmeticTests(unittest.TestCase):
    def check(self, line):
        return sd.check_math(line)

    def test_correct_chain_with_units(self):
        res = self.check("Write QPS = 100M / (30 × 86,400) = 38.6 writes/s")
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["verdict"], "ok")
        self.assertAlmostEqual(res[0]["computed"], 38.58, places=1)

    def test_suffix_slip_is_wrong_with_hint(self):
        res = self.check("2B / 86400 = 23 messages/s")
        self.assertEqual(res[0]["verdict"], "wrong")
        self.assertIn("1,000x", res[0]["hint"])

    def test_bytes_units(self):
        self.assertEqual(self.check("6B × 500 bytes = 3 TB")[0]["verdict"], "ok")
        bad = self.check("2B × 100 bytes = 200 TB")
        self.assertEqual(bad[0]["verdict"], "wrong")
        self.assertTrue(bad[0]["bytes"])

    def test_day_vs_second_slip(self):
        res = self.check("1B requests/day / 86,400 = 1B QPS")
        self.assertEqual(res[0]["verdict"], "wrong")
        self.assertIn("86,400x", res[0]["hint"])

    def test_percent_of_and_chained_steps(self):
        res = self.check("Cache: 20% of 333M = 66.6M entries × 500 bytes = 33 GB")
        self.assertEqual([r["verdict"] for r in res], ["ok", "ok"])

    def test_label_numbers_are_not_results(self):
        # "5 years" is part of the label, not a claimed result
        res = self.check("Storage for 5 years = 6B × 500 bytes = 3 TB")
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["verdict"], "ok")
        res = self.check("Total links in 5 years = 100M × 12 × 5 = 6B links")
        self.assertEqual([r["verdict"] for r in res], ["ok"])

    def test_result_first_form(self):
        res = self.check("6B links = 100M × 12 × 5")
        self.assertEqual(res[0]["verdict"], "ok")

    def test_loose_rounding_is_not_an_error(self):
        res = self.check("1B / 86400 = 10K QPS")
        self.assertEqual(res[0]["verdict"], "rounded")

    def test_units_with_slash_are_not_division(self):
        self.assertEqual(self.check("We expect 40 writes/s and 4K reads/s at peak"), [])

    def test_no_calculations(self):
        self.assertEqual(sd.check_math(read("no_numbers.md")), [])


class ScoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bank = sd.load_bank()

    def score(self, pid, name, level="senior"):
        return sd.score_writeup(sd.find_problem(self.bank, pid), read(name), level)

    def test_strong_writeup(self):
        res = self.score("url-shortener", "url_shortener_strong.md")
        self.assertGreaterEqual(res["score"], 90)
        self.assertEqual(res["band"], "strong")
        self.assertFalse(res["problems_found"])
        self.assertTrue(all(a["status"] == "ok" for a in res["anchors"]))
        self.assertEqual(res["unexplained_tech"], [])

    def test_weak_writeup(self):
        res = self.score("chat", "chat_weak.md")
        self.assertLess(res["score"], 50)
        self.assertTrue(res["problems_found"])
        wrong = [m for m in res["math"] if m["verdict"] == "wrong"]
        self.assertEqual([m["line"] for m in wrong], [8, 9, 12])
        status = {a["label"]: a["status"] for a in res["anchors"]}
        self.assertEqual(status["Messages per second"], "far")
        self.assertEqual(status["Storage per year"], "far")
        self.assertEqual(status["Concurrent connections"], "ok")
        self.assertIn("Kafka", res["unexplained_tech"])
        self.assertTrue(any("before any requirements" in n for n in res["notes"]))
        self.assertTrue(res["practice_plan"][0].startswith("Redo the 3 wrong"))

    def test_level_changes_expectations(self):
        senior = self.score("payment-ledger", "payment_ledger_mid.md", "senior")
        staff = self.score("payment-ledger", "payment_ledger_mid.md", "staff")
        self.assertTrue(all(a["status"] == "ok" for a in senior["anchors"]))
        self.assertTrue(any("staff level" in n for n in staff["notes"]))
        self.assertFalse(any("staff level" in n for n in senior["notes"]))
        bottleneck = next(d for d in staff["dimensions"] if d["key"] == "bottlenecks")
        self.assertEqual(bottleneck["points"], 0)

    def test_bank_anchor_values(self):
        # the expected figures follow from the clarification answers
        p = sd.find_problem(self.bank, "news-feed")
        vals = {a["label"]: a["value"] for a in p["anchors"]}
        self.assertAlmostEqual(vals["Fan-out writes per second"], 200e6 / 10 * 200 / 86400, delta=1)
        for prob in self.bank["problems"]:
            self.assertGreaterEqual(len(prob["concepts"]), 8, prob["id"])
            self.assertTrue(prob["anchors"], prob["id"])


class PlanTests(unittest.TestCase):
    def test_job_ad_steers_problem(self):
        bank = sd.load_bank()
        res = sd.plan_session(bank, "senior", read("jobad_fintech.txt"), 2, None)
        self.assertEqual(res["problems"][0]["id"], "payment-ledger")
        self.assertIn("payments", res["problems"][0]["why"])

    def test_interviewer_notes_hidden_by_default(self):
        bank = sd.load_bank()
        p = sd.find_problem(bank, "chat")
        self.assertNotIn("Interviewer notes", sd.md_show(p, False))
        self.assertIn("100,000 open connections", sd.md_show(p, True))


class CliTests(unittest.TestCase):
    def test_exit_codes(self):
        code, out, _ = run_cli("score", "url-shortener", fixture("url_shortener_strong.md"))
        self.assertEqual(code, 0)
        self.assertIn("Practice feedback, not a hiring decision", out)
        code, _, _ = run_cli("score", "chat", fixture("chat_weak.md"))
        self.assertEqual(code, 1)
        code, _, _ = run_cli("math", fixture("chat_weak.md"))
        self.assertEqual(code, 1)
        code, _, _ = run_cli("math", fixture("no_numbers.md"))
        self.assertEqual(code, 0)

    def test_json_output(self):
        code, out, _ = run_cli("score", "chat", fixture("chat_weak.md"), "--json")
        data = json.loads(out)
        self.assertEqual(data["problem"], "chat")
        self.assertIn("dimensions", data)

    def test_bad_input(self):
        code, _, err = run_cli("score", "no-such-problem", fixture("chat_weak.md"))
        self.assertEqual(code, 2)
        self.assertIn("unknown problem", err)
        with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fh:
            fh.write(b"\x00\x01\x02binary")
            path = fh.name
        try:
            code, out, err = run_cli("score", "chat", path)
            self.assertEqual(code, 2)
            self.assertIn("binary", err)
            self.assertNotIn("Traceback", err)
        finally:
            os.unlink(path)
        code, _, err = run_cli("math", os.path.join(FIX, "missing.md"))
        self.assertEqual(code, 2)

    def test_list_in_process(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = sd.main(["list"])
        self.assertEqual(code, 0)
        self.assertIn("payment-ledger", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
