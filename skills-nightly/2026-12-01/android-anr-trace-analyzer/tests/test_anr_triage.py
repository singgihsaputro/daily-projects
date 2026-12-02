import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import anr_triage  # noqa: E402


def load(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return anr_triage.analyze(f.read())


class AnrTriageTest(unittest.TestCase):
    def test_lock_held_by_a_thread_committing_prefs(self):
        r = load("lock_contention.txt")
        self.assertEqual(r["verdict"], "blocked on a lock")
        self.assertEqual(r["lock"]["holder"]["name"], "DefaultDispatcher-worker-3")
        self.assertEqual(r["lock"]["holder_doing"], "SharedPreferences commit")
        self.assertEqual(r["process"]["package"], "com.tokomaju.pos")
        self.assertEqual(r["process"]["pid"], "18342")
        self.assertEqual(r["process"]["time"], "2026-11-30 21:14:07.512")
        self.assertTrue(r["process"]["reason"].startswith("Input dispatching timed out"))
        self.assertEqual(r["app_frames"][0], "com.tokomaju.pos.data.CartRepository.items(CartRepository.kt:41)")

    def test_deadlock_cycle_names_both_threads(self):
        r = load("deadlock.txt")
        self.assertEqual(r["verdict"], "deadlock")
        self.assertEqual({d["thread"] for d in r["deadlock"]}, {"main", "sync-worker"})

    def test_prefs_commit_on_main(self):
        r = load("prefs_commit_on_main.txt")
        self.assertEqual(r["verdict"], "SharedPreferences commit")
        self.assertIn("Broadcast of Intent", r["process"]["reason"])

    def test_run_blocking_beats_the_park_on_top(self):
        r = load("run_blocking.txt")
        self.assertEqual(r["verdict"], "runBlocking")
        self.assertEqual(r["app_frames"][0], "com.example.shop.auth.TokenStore.currentToken(TokenStore.kt:18)")
        self.assertEqual(r["other_busy_threads"][0]["name"], "OkHttp Dispatcher")

    def test_idle_main_points_elsewhere(self):
        r = load("idle_main.txt")
        self.assertEqual(r["verdict"], "main thread idle")
        self.assertEqual(r["other_busy_threads"][0]["name"], "decoder")

    def test_not_a_trace(self):
        r = anr_triage.analyze("hello\nthis is not a trace\n")
        self.assertEqual(r["verdict"], "no threads found")
        self.assertTrue(r["warnings"])

    def test_cli_markdown_and_json(self):
        script = os.path.join(HERE, "..", "scripts", "anr_triage.py")
        fixture = os.path.join(HERE, "fixtures", "deadlock.txt")
        md = subprocess.run([sys.executable, script, fixture], capture_output=True, text=True, check=True).stdout
        self.assertIn("## Verdict: deadlock", md)
        js = subprocess.run([sys.executable, script, fixture, "--json"], capture_output=True, text=True, check=True).stdout
        self.assertIn('"verdict": "deadlock"', js)


if __name__ == "__main__":
    unittest.main()
