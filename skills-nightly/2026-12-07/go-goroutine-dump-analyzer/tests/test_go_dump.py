import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import go_dump as gd  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fx(name):
    return os.path.join(FIX, name)


def analyze(name, before=None):
    gd.MODULE = None
    with open(fx(name), encoding="utf-8") as fh:
        now = gd.parse(fh.read())
    prev = None
    if before:
        with open(fx(before), encoding="utf-8") as fh:
            prev = gd.parse(fh.read())
    return gd.analyze(now, prev)


def kinds(res):
    return [f["kind"] for f in res["findings"]]


def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(io.StringIO()):
        code = gd.main(list(argv))
    return code, buf.getvalue()


class Leaks(unittest.TestCase):
    def test_channel_leak_in_debug2_dump(self):
        res = analyze("leak_debug2.txt")
        self.assertEqual(kinds(res), ["leak"])
        f = res["findings"][0]
        self.assertIn("340 blocked in chan send", f["title"])
        self.assertIn("notify/client.go:88", f["title"])
        self.assertIn("created by notify.(*Client).sendAsync", f["detail"])
        self.assertIn("make(chan T, 1)", f["fix"])
        self.assertEqual(res["groups"][0]["count"], 340)

    def test_debug1_hides_channel_state_but_still_finds_the_leak(self):
        res = analyze("leak_before_debug1.txt")
        self.assertEqual(res["source"], "pprof debug=1")
        self.assertEqual(res["total"], 140)
        self.assertEqual(kinds(res), ["leak"])
        self.assertEqual(res["groups"][0]["state"], gd.INFERRED)

    def test_growth_between_two_dumps_is_merged_into_the_leak(self):
        res = analyze("leak_debug2.txt", before="leak_before_debug1.txt")
        self.assertEqual(kinds(res), ["leak"])
        self.assertIn("grew from 120 to 340", res["findings"][0]["detail"])
        self.assertEqual(res["growth"][0]["before"], 120)


class Pools(unittest.TestCase):
    def test_database_pool_exhausted_by_open_rows(self):
        res = analyze("db_pool_sigquit.txt")
        self.assertEqual(res["source"], "SIGQUIT dump")
        self.assertEqual(kinds(res), ["db_pool"])
        f = res["findings"][0]
        self.assertIn("70 goroutines waiting", f["title"])  # connectionOpener is not a waiter
        self.assertIn("64 waiting in report.(*Repo).Daily (report/repo.go:52)", f["evidence"])
        self.assertIn("20 open result sets", f["detail"])
        self.assertIn("defer rows.Close()", f["fix"])
        self.assertNotIn(0, [g for e in res["groups"] for g in e["sample_ids"]])  # SIGQUIT g0 skipped

    def test_unclosed_response_bodies_in_debug1(self):
        res = analyze("http_body_debug1.txt")
        self.assertEqual(kinds(res), ["http_client"])
        self.assertIn("612 HTTP client connections held by unread response bodies", res["findings"][0]["title"])
        self.assertIn("io.Copy(io.Discard, resp.Body)", res["findings"][0]["fix"])

    def test_lock_contention_names_the_holder(self):
        res = analyze("mutex_contention.txt")
        self.assertEqual(kinds(res), ["lock"])
        f = res["findings"][0]
        self.assertEqual(f["severity"], "error")
        self.assertIn("150 goroutines waiting at stock.(*Cache).Get (stock/cache.go:41)", f["title"])
        self.assertEqual(len(f["evidence"]), 1)
        self.assertIn("goroutine 77: IO wait at stock.(*Cache).refresh (stock/cache.go:72)", f["evidence"][0])


class Crashes(unittest.TestCase):
    def test_nil_map_panic_points_at_app_code(self):
        res = analyze("panic_nil_map.txt")
        f = res["findings"][0]
        self.assertEqual((f["kind"], f["title"]), ("panic", "A map was written before it was created"))
        self.assertIn("importer.(*Batch).Add (importer/batch.go:34)", f["detail"])
        self.assertIn("make(map[K]V)", f["fix"])

    def test_recovered_http_panic_skips_runtime_frames(self):
        res = analyze("http_panic_nil.txt")
        f = res["findings"][0]
        self.assertEqual(f["title"], "Nil pointer dereference")
        self.assertIn("net/http recovered this panic", f["detail"])
        self.assertIn("customer.(*Customer).DisplayName (customer/model.go:58)", f["detail"])
        self.assertTrue(all("panic.go" not in e for e in f["evidence"]))

    def test_deadlock_explains_wait_before_reading(self):
        res = analyze("deadlock.txt")
        f = res["findings"][0]
        self.assertEqual(f["kind"], "deadlock")
        self.assertNotIn("!.", f["detail"])
        self.assertIn("wg.Wait() before anyone reads the results", f["detail"])
        self.assertEqual(len(f["evidence"]), 3)

    def test_stack_overflow_names_the_recursive_function(self):
        res = analyze("stack_overflow.txt")
        f = res["findings"][0]
        self.assertIn("catalog.(*Category).Path appears 40 times", f["detail"])
        self.assertEqual(len(f["evidence"]), 1)

    def test_race_reports_are_deduplicated(self):
        res = analyze("race.txt")
        self.assertEqual(kinds(res), ["data_race", "data_race"])
        first, second = res["findings"]
        self.assertIn("Data race on a map", first["detail"])
        self.assertIn("sync.Map", first["fix"])
        self.assertIn("sync/atomic", second["fix"])
        self.assertIn("stock.(*Syncer).Stats (stock/sync.go:71)", second["title"])


class Helpers(unittest.TestCase):
    def test_frame_parsing_and_classes(self):
        self.assertEqual(gd.strip_args("main.(*Worker).run(0xc000123456, {0x9b6f40, 0xc0002400e0})"),
                         "main.(*Worker).run")
        self.assertEqual(gd.package_of("github.com/lib/pq.(*conn).recv1Buf"), "github.com/lib/pq")
        gd.MODULE = None
        self.assertEqual(gd.frame_class("net/http.(*conn).serve", "/usr/local/go/src/net/http/server.go"), "std")
        self.assertEqual(gd.frame_class("panic", "/usr/local/go/src/runtime/panic.go"), "std")
        self.assertEqual(gd.frame_class("github.com/lib/pq.(*conn).recv1Buf",
                                        "/go/pkg/mod/github.com/lib/pq@v1.10.9/conn.go"), "dep")
        self.assertEqual(gd.frame_class("kasir/internal/cart.(*Cart).Add", "/src/internal/cart/cart.go"), "app")
        gd.MODULE = "github.com/tokomaju/kasir"
        self.assertEqual(gd.frame_class("github.com/other/lib.Do", "/build/x.go"), "dep")
        gd.MODULE = None


class Cli(unittest.TestCase):
    def test_healthy_dump_exits_zero(self):
        code, out = run(fx("healthy_debug2.txt"))
        self.assertEqual(code, 0)
        self.assertIn("No leak, deadlock, contention or crash found in 14 goroutines", out)
        self.assertIn("http.(*conn).serve (http/server.go:2074)", out)

    def test_json_and_exit_one(self):
        code, out = run(fx("mutex_contention.txt"), "--json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["findings"][0]["kind"], "lock")
        self.assertEqual(data["total"], 156)

    def test_not_a_go_dump_and_missing_file(self):
        code, out = run(fx("not_go.txt"))
        self.assertEqual(code, 2)
        self.assertIn("No goroutine traceback", out)
        self.assertEqual(run(fx("missing.txt"))[0], 2)
        self.assertEqual(run(fx("a.txt"), fx("b.txt"), fx("c.txt"))[0], 2)


if __name__ == "__main__":
    unittest.main()
