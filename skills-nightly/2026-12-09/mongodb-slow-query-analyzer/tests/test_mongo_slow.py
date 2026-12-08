import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "mongo_slow.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import mongo_slow  # noqa: E402


def run(*args):
    argv = [a if a.startswith("-") or os.path.isabs(a) else os.path.join(FIX, a) for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout


def report(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def find(res, kind, ns=None):
    return [f for f in res["findings"] if f["kind"] == kind and (ns is None or f["ns"].endswith(ns))]


class LogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.res = report("mongod_slow.log")

    def test_counts_only_slow_queries(self):
        self.assertEqual(self.code, 1)
        self.assertEqual(self.res["summary"]["slow_ops"], 183)
        self.assertEqual(self.res["summary"]["shapes"], 9)
        self.assertGreater(self.res["summary"]["log_lines"], 183)

    def test_collscan_gets_esr_index(self):
        f = find(self.res, "no_index", "orders")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["severity"], "error")
        self.assertEqual(f[0]["commands"],
                         ['db.getCollection("orders").createIndex({ customerId: 1, status: 1, createdAt: -1 })'])
        self.assertIn("sorts them in memory", f[0]["why"])
        # the in-memory sort is covered by the same index, so no separate finding
        self.assertEqual(find(self.res, "memory_sort"), [])

    def test_expiry_delete_gets_ttl_index(self):
        f = find(self.res, "ttl", "sessions")
        self.assertEqual(len(f), 1)
        self.assertIn("expireAfterSeconds: 0", f[0]["commands"][0])
        self.assertEqual(find(self.res, "no_index", "sessions"), [])
        self.assertTrue(self.res["verdict"].startswith("Deleting expired sessions documents"))

    def test_index_missing_equality_field(self):
        agg = [f for f in find(self.res, "weak_index", "orders")]
        self.assertEqual(len(agg), 1)
        self.assertIn("leaves out tokoId", agg[0]["title"])
        self.assertEqual(agg[0]["commands"], ['db.getCollection("orders").createIndex({ tokoId: 1, createdAt: 1 })'])
        prod = find(self.res, "weak_index", "products")
        self.assertEqual(len(prod), 1)
        self.assertIn("documents per document returned", prod[0]["title"])
        self.assertEqual(prod[0]["commands"],
                         ['db.getCollection("products").createIndex({ kategori: 1, harga: 1 })'])

    def test_other_problems(self):
        kinds = set(f["kind"] for f in self.res["findings"])
        for k in ("regex", "skip", "locks", "write_conflicts", "big_result", "spill", "timeout"):
            self.assertIn(k, kinds)
        # regex search on an indexed boolean must not get a pointless index suggestion
        self.assertEqual(find(self.res, "no_index", "products"), [])
        self.assertEqual(find(self.res, "weak_index", "customers"), [])

    def test_getmore_counts_with_its_find(self):
        g = [x for x in self.res["groups"] if x["shape"] == "tokoku.orders find {createdAt: {$gte: ?}}"]
        self.assertEqual(len(g), 1)
        self.assertEqual((g[0]["runs"], g[0]["getmores"]), (1, 6))

    def test_markdown_report(self):
        code, out = run("mongod_slow.log")
        self.assertEqual(code, 1)
        self.assertIn("## Slowest query shapes", out)
        self.assertIn("```js", out)
        self.assertIn("createIndex({ customerId: 1, status: 1, createdAt: -1 })", out)

    def test_gzip_log(self):
        tmp = tempfile.mkdtemp()
        try:
            gz = os.path.join(tmp, "mongod.log.gz")
            with open(os.path.join(FIX, "mongod_slow.log"), "rb") as src, gzip.open(gz, "wb") as dst:
                shutil.copyfileobj(src, dst)
            code, res = report(gz)
            self.assertEqual(code, 1)
            self.assertEqual(res["summary"]["slow_ops"], 183)
        finally:
            shutil.rmtree(tmp)


class ProfileAndIndexTests(unittest.TestCase):
    def test_profile_lookup_upsert_and_redundant_index(self):
        code, res = report("profile.json", "--indexes", "indexes.json")
        self.assertEqual(code, 1)
        self.assertEqual(res["summary"]["profile_docs"], 9)
        lk = find(res, "lookup")
        self.assertEqual(len(lk), 1)
        self.assertEqual(lk[0]["commands"], ['db.getCollection("orderItems").createIndex({ orderId: 1 })'])
        up = find(res, "no_index", "customers")
        self.assertTrue(any("upsert" in x for x in up[0]["fix"]))
        red = find(res, "redundant_index")
        self.assertEqual([r["title"] for r in red], ["Index status_1 on orders is a prefix of status_1_createdAt_1"])

    def test_existing_index_not_used(self):
        with open(os.path.join(FIX, "indexes.json")) as fh:
            idx = json.load(fh)
        idx["orders"].append({"v": 2, "key": {"customerId": 1, "status": 1, "createdAt": -1},
                              "name": "customerId_1_status_1_createdAt_-1"})
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "idx.json")
            with open(path, "w") as fh:
                json.dump(idx, fh)
            code, res = report("mongod_slow.log", "--indexes", path)
            self.assertEqual(len(find(res, "index_not_used", "orders")), 1)
            self.assertEqual(find(res, "no_index", "orders"), [])
        finally:
            shutil.rmtree(tmp)


class CleanAndBadInputTests(unittest.TestCase):
    def test_healthy_log_exits_zero(self):
        code, res = report("healthy.log")
        self.assertEqual(code, 0)
        self.assertEqual(res["findings"], [])
        self.assertTrue(res["verdict"].startswith("No index or query problem"))

    def test_log_without_slow_queries(self):
        code, out = run("quiet.log")
        self.assertEqual(code, 0)
        self.assertIn("No slow operations", out)

    def test_legacy_and_unknown_input(self):
        code, out = run("legacy_42.log")
        self.assertEqual(code, 2)
        self.assertIn("4.2 or older", out)
        code, out = run("bukan_mongo.txt")
        self.assertEqual(code, 2)
        self.assertIn("Nothing recognised", out)
        self.assertNotIn("Traceback", out)


class UnitTests(unittest.TestCase):
    def test_classify_and_esr_order(self):
        cls = mongo_slow.classify({"status": "PAID", "total": {"$gte": 1000}, "tokoId": {"$in": [1, 2]},
                                   "nama": {"$regex": "kopi", "$options": "i"}, "kurir": {"$ne": "JNE"},
                                   "kode": {"$regex": "^INV"}})
        self.assertEqual(cls["eq"], ["status", "tokoId"])
        self.assertEqual(cls["rng"], ["total", "kode"])
        self.assertEqual([x[0] for x in cls["bad_regex"]], ["nama"])
        self.assertEqual(cls["neg"], ["kurir"])
        keys = mongo_slow.suggest_index(cls, [("createdAt", -1)])
        self.assertEqual(mongo_slow.render_keys(keys),
                         "{ status: 1, tokoId: 1, createdAt: -1, total: 1, kode: 1, kurir: 1 }")

    def test_shape_hides_values(self):
        s = mongo_slow.render(mongo_slow.shape({"customerId": {"$oid": "65a1"}, "tag": {"$in": ["a", "b"]},
                                                "$or": [{"x": 1}, {"y": {"$gt": 2}}]}))
        self.assertEqual(s, "{customerId: ?, tag: {$in: [?]}, $or: [{x: ?}, {y: {$gt: ?}}]}")

    def test_plan_summary_parsing(self):
        self.assertEqual(mongo_slow.parse_plan_indexes("IXSCAN { a: 1, b.c: -1 }, IXSCAN { d: \"text\" }"),
                         [[("a", 1), ("b.c", -1)], [("d", "text")]])


if __name__ == "__main__":
    unittest.main()
