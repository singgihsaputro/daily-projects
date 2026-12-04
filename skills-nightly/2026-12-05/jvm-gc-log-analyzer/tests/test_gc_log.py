import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "gc_log.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import gc_log as g  # noqa: E402


def run(name, **kw):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return g.analyze(f.read(), **kw)


def kinds(r):
    return [f["kind"] for f in r["findings"]]


class UnifiedTest(unittest.TestCase):
    def test_g1_humongous_evacuation_failure_and_full_gc(self):
        r = run("g1_humongous.log")
        self.assertEqual(r["collector"], "G1")
        self.assertEqual(r["format"], "unified (JDK 9+)")
        self.assertEqual(kinds(r), ["full_gc", "evac_failure", "humongous"])
        hum = r["findings"][2]
        self.assertIn("region size 2 MB", hum["evidence"])
        self.assertIn("120 humongous regions", hum["evidence"])
        self.assertIn("GC(61)", r["findings"][1]["evidence"])
        self.assertEqual(r["all"]["max_ms"], 3120.456)
        self.assertEqual(r["heap"]["max_mb"], 4096.0)

    def test_leak_detected_from_heap_after_gc(self):
        r = run("g1_leak.log")
        self.assertEqual(r["verdict"], "Live data keeps growing: memory leak or heap too small")
        self.assertEqual(r["heap"]["after_gc_low_mb"], [1000.0, 1945.0, 2890.0])
        self.assertIn("evac_failure", kinds(r))       # JDK 21 "(Evacuation Failure)" in the pause line

    def test_zgc_allocation_stalls_and_sub_ms_pauses(self):
        r = run("zgc_stalls.log")
        self.assertEqual(r["collector"], "ZGC")
        self.assertEqual(kinds(r), ["alloc_stall"])
        self.assertEqual(r["stalls"]["count"], 6)
        self.assertEqual(r["all"]["max_ms"], 0.021)
        self.assertEqual(r["heap"]["after_gc_low_mb"], [600.0, 650.0, 700.0])

    def test_healthy_log_has_no_findings(self):
        r = run("healthy_g1.log")
        self.assertEqual(r["verdict"], "GC looks healthy")
        self.assertEqual(r["findings"], [])
        self.assertGreater(r["throughput_pct"], 99.9)

    def test_pause_goal_flag(self):
        r = run("healthy_g1.log", pause_goal_ms=5)
        self.assertEqual(kinds(r), ["pause_goal"])


class Jdk8Test(unittest.TestCase):
    def test_parallel_causes_metaspace_system_gc_and_cpu_starvation(self):
        r = run("parallel_jdk8.log")
        self.assertEqual(r["collector"], "Parallel")
        self.assertEqual(r["format"], "JDK 8")
        self.assertEqual(kinds(r), ["full_gc", "cpu_starved", "metaspace", "system_gc"])
        self.assertIn("System.gc() ×2", r["findings"][0]["evidence"])
        full = [p for p in r["pauses"] if p["type"] == "Pause Full"][0]
        self.assertEqual(full["count"], 4)
        # whole-heap figures, not the Metaspace or PSYoungGen ones
        self.assertAlmostEqual(r["heap"]["max_mb"], 1005056 / 1024.0, places=1)

    def test_g1_jdk8_multiline_heap_remark_and_to_space_exhausted(self):
        r = run("g1_jdk8.log")
        self.assertEqual(r["collector"], "G1")
        names = {p["type"]: p["count"] for p in r["pauses"]}
        self.assertEqual(names, {"Pause Young": 12, "Pause Remark": 1, "Pause Cleanup": 1})
        remark = [p for p in r["pauses"] if p["type"] == "Pause Remark"][0]
        self.assertAlmostEqual(remark["max_ms"], 10.1234, places=3)    # the outer pause, not "Finalize Marking"
        self.assertEqual(kinds(r), ["evac_failure"])
        self.assertEqual(r["heap"]["after_gc_low_mb"][0], 700.0)

    def test_percentile(self):
        self.assertEqual(g.pctl([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 50), 5)
        self.assertEqual(g.pctl([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95), 10)
        self.assertEqual(g.pctl([], 99), 0.0)


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)

    def test_exit_codes(self):
        fx = lambda n: os.path.join(HERE, "fixtures", n)  # noqa: E731
        self.assertEqual(self.run_cli(fx("healthy_g1.log")).returncode, 0)
        self.assertEqual(self.run_cli(fx("g1_humongous.log")).returncode, 1)
        p = self.run_cli(fx("not_gc.log"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("No GC events found", p.stdout)

    def test_json_and_markdown(self):
        p = self.run_cli(os.path.join(HERE, "fixtures", "zgc_stalls.log"), "--json")
        self.assertEqual(json.loads(p.stdout)["collector"], "ZGC")
        p = self.run_cli(os.path.join(HERE, "fixtures", "parallel_jdk8.log"))
        self.assertIn("**Verdict:** 4 Full GCs, longest 1.23 s.", p.stdout)
        self.assertIn("| Pause Full | 4 |", p.stdout)


if __name__ == "__main__":
    unittest.main()
