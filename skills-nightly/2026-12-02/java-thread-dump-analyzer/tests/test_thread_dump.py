import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "thread_dump.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import thread_dump as td  # noqa: E402


def fixture(name):
    return os.path.join(HERE, "fixtures", name)


def run(*names, package=None):
    texts = []
    for n in names:
        with open(fixture(n), encoding="utf-8") as f:
            texts.append(f.read())
    return td.analyze(texts, package)


class ThreadDumpTest(unittest.TestCase):
    def test_connection_pool_exhausted_names_waiters_and_holders(self):
        r = run("pool_exhausted.txt")
        self.assertEqual(r["verdict"], "Database connection pool exhausted")
        f = r["findings"][0]
        self.assertEqual(len(f["threads"]), 5)
        self.assertEqual([h["name"] for h in f["holders"]], ["http-nio-8080-exec-6", "scheduling-1"])
        self.assertEqual(f["holders"][1]["app_frame"], "com.tokomaju.order.report.DailySalesReport.generate(DailySalesReport.java:44)")
        # The query threads are listed as holders, not as a second finding.
        self.assertEqual([x["kind"] for x in r["findings"]], ["pool"])

    def test_idle_threads_are_not_problems(self):
        r = run("idle.txt")
        self.assertEqual(r["verdict"], "no obvious problem")
        self.assertTrue(all(p["busy"] == 0 for p in r["pools"]))
        self.assertEqual(r["states"]["JVM internal"], 3)

    def test_deadlock_across_a_monitor_and_a_reentrant_lock(self):
        r = run("deadlock.txt")
        self.assertEqual(r["verdict"], "Deadlock between 2 threads")
        cycle = r["findings"][0]["cycle"]
        self.assertEqual({c["thread"] for c in cycle}, {"pool-2-thread-1", "pool-2-thread-2"})
        self.assertTrue(r["findings"][0]["jvm_reported"])
        by_thread = {c["thread"]: c for c in cycle}
        self.assertEqual(by_thread["pool-2-thread-2"]["lock_class"], "java.util.concurrent.locks.ReentrantLock$NonfairSync")

    def test_jvm_reported_deadlock_is_used_when_owners_are_missing(self):
        with open(fixture("deadlock.txt"), encoding="utf-8") as f:
            text = f.read().replace("\t- <0x000000071a2b5d88> (a java.util.concurrent.locks.ReentrantLock$NonfairSync)", "\t- None")
        r = td.analyze([text])
        self.assertEqual(r["verdict"], "Deadlock between 2 threads")

    def test_lock_contention_shows_what_the_holder_is_doing(self):
        r = run("lock_contention.txt")
        f = r["findings"][0]
        self.assertEqual(f["title"], "4 threads waiting for one lock")
        self.assertEqual(f["holder"]["name"], "http-nio-8080-exec-2")
        self.assertEqual(f["holder"]["doing"], "outgoing HTTP call")
        self.assertEqual(f["lock_class"], "com.tokomaju.order.pricing.PriceCache")

    def test_two_dumps_find_the_stuck_regex_and_its_cpu(self):
        r = run("two_dumps_regex.txt")
        self.assertEqual(r["dumps"], 2)
        self.assertEqual(r["verdict"], "Regular expression running for a long time")
        self.assertIn("1 thread is evaluating", r["findings"][0]["advice"])
        self.assertEqual(r["findings"][1]["title"], "1 thread in the same place in both dumps")
        self.assertAlmostEqual(r["cpu_between_dumps"][0]["cpu_ms_between"], 9909.45, delta=0.1)

    def test_package_option_picks_the_app_frame(self):
        r = run("lock_contention.txt", package="com.tokomaju.order.web")
        self.assertEqual(r["findings"][0]["threads"][0]["app_frame"], "com.tokomaju.order.web.CartController.total(CartController.java:47)")

    def test_cli_exit_codes(self):
        def code(*args):
            return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)
        p = code(fixture("pool_exhausted.txt"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("## Verdict: Database connection pool exhausted", p.stdout)
        self.assertEqual(code(fixture("idle.txt")).returncode, 0)
        p = code(fixture("not_a_dump.txt"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("No Java threads found", p.stdout)
        p = code(fixture("deadlock.txt"), "--json")
        self.assertIn('"verdict": "Deadlock between 2 threads"', p.stdout)


if __name__ == "__main__":
    unittest.main()
