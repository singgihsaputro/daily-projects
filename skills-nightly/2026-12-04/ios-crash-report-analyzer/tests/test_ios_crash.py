import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "ios_crash.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import ios_crash as ic  # noqa: E402


def run(name, app=None):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        r = ic.load(f.read())
    return r, ic.diagnose(r, app)


class IosCrashTest(unittest.TestCase):
    def test_force_unwrap_from_ips(self):
        r, d = run("force_unwrap.ips")
        self.assertEqual((r["format"], r["app"], r["version"], r["device"]), ("ips", "TokoMajuKasir", "2.3.0 (42)", "iPhone14,5"))
        self.assertEqual(d["kind"], "swift-force-unwrap")
        self.assertIn("CartViewModel.swift:88", d["message"])
        app = [f for f in d["frames"] if f["in_app"]]
        self.assertEqual(app[0]["symbol"], "CartViewModel.total.getter (CartViewModel.swift:88)")
        self.assertTrue(d["symbolicated"])

    def test_watchdog_shows_the_main_thread(self):
        _, d = run("watchdog.ips")
        self.assertEqual(d["kind"], "watchdog")
        self.assertIn("PriceSync.loadPricesSynchronously()", [f["symbol"].split(" (")[0] for f in d["frames"] if f["symbol"]])

    def test_watchdog_from_a_decimal_termination_code(self):
        with open(os.path.join(FIX, "watchdog.ips"), encoding="utf-8") as f:
            first, _, rest = f.read().partition("\n")
        body = json.loads(rest)
        body["termination"] = {"code": 2343432205, "namespace": "FRONTBOARD"}
        self.assertEqual(ic.diagnose(ic.load(first + "\n" + json.dumps(body)))["kind"], "watchdog")

    def test_dangling_pointer(self):
        r, d = run("dangling.ips")
        self.assertEqual(r["crashed_thread"], 1)
        self.assertEqual(d["kind"], "dangling")
        self.assertIn("Zombie Objects", " ".join(d["next"]))

    def test_jetsam_is_not_a_crash(self):
        r, d = run("jetsam.ips")
        self.assertEqual(d["kind"], "jetsam")
        self.assertEqual(r["app"], "TokoMajuKasir")

    def test_legacy_text_uncaught_exception(self):
        r, d = run("batch_update.crash")
        self.assertEqual((r["format"], r["exception_type"], r["signal"]), ("crash", "EXC_CRASH", "SIGABRT"))
        self.assertEqual(d["kind"], "objc-exception")
        self.assertIn("performBatchUpdates", d["explanation"])
        self.assertEqual([f["symbol"] for f in d["frames"] if f["in_app"]][0],
                         "OrderListViewController.remove(order:) + 220 (OrderListViewController.swift:131)")
        self.assertEqual(d["frames"][0]["symbol"], "__exceptionPreprocess + 164")  # symbolicated system frame

    def test_null_dereference_needs_symbolication(self):
        r, d = run("null_unsymbolicated.crash")
        self.assertEqual(r["crashed_thread"], 4)
        self.assertEqual(d["kind"], "null")
        self.assertFalse(d["symbolicated"])
        self.assertEqual(d["frames"][0]["offset"], 111560)
        self.assertIn("xcrun atos", " ".join(d["next"]))

    def test_swift_trap_messages(self):
        for msg, kind in (("Fatal error: Index out of range", "swift-index"),
                          ("Could not cast value of type 'NSNull' (0x1) to 'NSString' (0x2).", "swift-cast"),
                          ("Swift runtime failure: arithmetic overflow", "swift-arithmetic")):
            r = {"exception_type": "EXC_BREAKPOINT", "signal": "SIGTRAP", "messages": [msg], "objc_reason": None,
                 "termination": None, "codes": None, "subtype": None, "threads": {}, "crashed_thread": None,
                 "last_exception": [], "jetsam": None}
            self.assertEqual(ic.diagnose(r)["kind"], kind, msg)

    def test_cli(self):
        def code(*a):
            return subprocess.run([sys.executable, SCRIPT] + list(a), capture_output=True, text=True)
        p = code(os.path.join(FIX, "watchdog.ips"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("## Verdict: Watchdog kill (0x8badf00d)", p.stdout)
        p = code(os.path.join(FIX, "not_a_report.txt"))
        self.assertEqual(p.returncode, 2)
        self.assertIn('"kind": "objc-exception"', code(os.path.join(FIX, "batch_update.crash"), "--json").stdout)


if __name__ == "__main__":
    unittest.main()
