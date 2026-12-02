import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "har_perf.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import har_perf  # noqa: E402


def fixture(name):
    return os.path.join(HERE, "fixtures", name)


def run(name):
    return har_perf.analyze(har_perf.load(fixture(name)))


class HarPerfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run("slow_shop.har")
        cls.titles = [f["title"] for f in cls.r["findings"]]

    def finding(self, start):
        return next(f for f in self.r["findings"] if f["title"].startswith(start))

    def test_summary_uses_the_real_page_not_the_redirects(self):
        s = self.r["summary"]
        self.assertEqual(s["page"], "www.tokomaju.co.id/")
        self.assertEqual((s["requests"], s["load_ms"], s["third_party_requests"]), (16, 9800, 3))

    def test_slow_ttfb_on_the_page_is_high(self):
        f = self.finding("Slow server response for the page: 1850 ms")
        self.assertEqual(f["severity"], "high")

    def test_failed_requests_come_first(self):
        self.assertEqual(self.titles[0], "2 failed requests")
        self.assertIn("api.tokomaju.co.id/v1/recommendations → 500", self.r["findings"][0]["items"])

    def test_compression_ignores_images_and_compressed_files(self):
        items = self.finding("3 text responses sent without compression")["items"]
        self.assertTrue(items[0].startswith("www.tokomaju.co.id/static/app.3f9c2a1b.js"))
        self.assertFalse(any("vendor.js" in i or ".jpg" in i for i in items))

    def test_caching_flags_only_first_party_static_files(self):
        items = self.finding("2 static files are not cached")["items"]
        self.assertEqual(items, ["www.tokomaju.co.id/static/app.3f9c2a1b.js: no caching headers",
                                 "www.tokomaju.co.id/static/vendor.js: max-age=600"])

    def test_redirect_chain_duplicates_queue_and_setup(self):
        self.assertIn("http://tokomaju.co.id/ → https://tokomaju.co.id/ (127 ms)", self.finding("2 redirects")["items"])
        self.assertEqual(self.finding("1 URL fetched more than once")["items"], ["api.tokomaju.co.id/v1/cart × 2"])
        self.assertIn("HTTP/1.1", self.finding("4 requests waited")["fix"])
        self.assertIn("cdn.contoh-analytics.net: 480 ms for DNS + connect + TLS",
                      self.finding("Slow connection setup to 3 hosts")["items"])

    def test_fast_page_has_no_findings(self):
        r = run("fast_page.har")
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["summary"]["page"], "www.kopi-senja.my.id/")

    def test_secrets_are_not_printed(self):
        p = subprocess.run([sys.executable, SCRIPT, fixture("slow_shop.har")], capture_output=True, text=True)
        self.assertNotIn("SECRET-COOKIE-VALUE", p.stdout)
        self.assertNotIn("abc123secret", p.stdout)
        self.assertIn("v1/products?category=…&token=…", p.stdout)

    def test_cli_exit_codes(self):
        bad = subprocess.run([sys.executable, SCRIPT, fixture("slow_shop.har")], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        good = subprocess.run([sys.executable, SCRIPT, fixture("fast_page.har"), "--json"], capture_output=True, text=True)
        self.assertEqual(good.returncode, 0)
        self.assertEqual(json.loads(good.stdout)["findings"], [])
        junk = subprocess.run([sys.executable, SCRIPT, fixture("not_har.json")], capture_output=True, text=True)
        self.assertEqual(junk.returncode, 2)
        self.assertIn("not a HAR file", junk.stderr)


if __name__ == "__main__":
    unittest.main()
