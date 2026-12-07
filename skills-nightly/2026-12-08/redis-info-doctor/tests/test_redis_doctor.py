import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "redis_doctor.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import redis_doctor  # noqa: E402


def run(*files, extra=()):
    paths = [f if os.path.isabs(f) else os.path.join(FIX, f) for f in files]
    p = subprocess.run([sys.executable, SCRIPT] + paths + list(extra), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True)
    return p.returncode, p.stdout


def report(*files):
    code, out = run(*files, extra=["--json"])
    return code, json.loads(out)


def kinds(res, severity=None):
    return [f["kind"] for f in res["findings"] if severity is None or f["severity"] == severity]


class InfoTests(unittest.TestCase):
    def test_healthy_cache_is_clean(self):
        code, res = report("healthy_cache_info.txt")
        self.assertEqual(code, 0)
        self.assertEqual(kinds(res, "error") + kinds(res, "warning"), [])
        self.assertIn("cache_full", kinds(res))
        self.assertIn("evictions", kinds(res))
        self.assertEqual(res["summary"]["policy"], "allkeys-lru")
        self.assertEqual(res["summary"]["hit_rate"], "91.8%")
        self.assertTrue(res["verdict"].startswith("Nothing to fix"))

    def test_noeviction_store_rejects_writes(self):
        code, res = report("sesi_noeviction_info.txt")
        self.assertEqual(code, 1)
        errors = kinds(res, "error")
        self.assertIn("noeviction_full", errors)
        self.assertIn("err_oom", errors)
        self.assertIn("cmd_keys", kinds(res, "warning"))
        self.assertIn("slow_commands", kinds(res, "warning"))
        keys = [f for f in res["findings"] if f["kind"] == "cmd_keys"][0]
        self.assertIn("412 ms each", keys["title"])
        self.assertEqual(res["commands"]["top"][0]["cmd"], "hgetall")

    def test_failing_snapshot(self):
        code, res = report("misconf_info.txt")
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res, "error"), ["bgsave_err", "err_misconf"])
        self.assertIn("slow_fork", kinds(res))
        stale = [f for f in res["findings"] if f["kind"] == "stale_snapshot"][0]
        self.assertIn("2d 23h", stale["title"])
        self.assertTrue(res["verdict"].startswith("The last RDB snapshot failed"))

    def test_replica_link_down(self):
        code, res = report("replica_down_info.txt")
        self.assertEqual(code, 1)
        self.assertEqual(res["summary"]["role"], "replica")
        down = [f for f in res["findings"] if f["kind"] == "master_link_down"][0]
        self.assertEqual(down["severity"], "error")
        self.assertIn("1h 30m", down["title"])
        self.assertIn("10.20.1.11:6379", down["detail"])
        self.assertIn("writable_replica", kinds(res))

    def test_fragmented_master_with_resyncs(self):
        code, res = report("frag_master_info.txt")
        self.assertEqual(code, 1)
        self.assertIn("rejected_connections", kinds(res, "error"))
        for k in ("fragmentation", "full_resyncs", "replica_state", "output_buffer"):
            self.assertIn(k, kinds(res, "warning"))
        self.assertIn("no_maxmemory", kinds(res, "info"))


class SlowlogTests(unittest.TestCase):
    def test_tty_slowlog_parsed(self):
        with open(os.path.join(FIX, "slowlog_tty.txt")) as fh:
            entries = redis_doctor.parse_slowlog(fh.read())
        self.assertEqual(len(entries), 12)
        self.assertEqual(entries[0]["args"], ["KEYS", "sesi:pelanggan:*"])
        self.assertEqual(entries[0]["usec"], 431207)
        self.assertEqual(entries[0]["name"], "api-pesanan")
        self.assertEqual(entries[5]["args"][0], "MGET")
        self.assertEqual(len(entries[5]["args"]), 13)
        self.assertEqual(entries[5]["client"], "10.20.3.44:51234")
        self.assertEqual(entries[9]["args"], ["FLUSHDB"])
        self.assertEqual(entries[11]["args"][-1], "WITHSCORES")

    def test_slowlog_advice_and_severity(self):
        code, res = report("slowlog_tty.txt")
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res, "error"), ["slow_flushdb", "slow_keys"])
        mget = [f for f in res["findings"] if f["kind"] == "slow_mget"][0]
        self.assertIn("321 keys in one call", mget["fix"])
        keys = [f for f in res["findings"] if f["kind"] == "slow_keys"][0]
        self.assertIn("2 times", keys["title"])
        self.assertIn("SCAN", keys["fix"])
        self.assertEqual(res["slowlog"]["commands"][0]["cmd"], "FLUSHDB")

    def test_json_slowlog(self):
        code, res = report("slowlog.json")
        self.assertEqual(code, 1)
        self.assertEqual(res["slowlog"]["entries"], 4)
        self.assertEqual(kinds(res, "error"), ["slow_del"])
        hg = [r for r in res["slowlog"]["commands"] if r["cmd"] == "HGETALL"][0]
        self.assertEqual(hg["count"], 2)
        self.assertEqual(hg["clients"], ["web-toko"])


class BigKeyAndClientTests(unittest.TestCase):
    def test_bigkeys_cross_checked_with_slowlog(self):
        code, res = report("bigkeys.txt", "slowlog_tty.txt")
        self.assertEqual(code, 1)
        self.assertFalse(res["bigkeys"]["memkeys"])
        self.assertEqual(res["bigkeys"]["sampled"], 912331)
        self.assertIn("bigkey_list", kinds(res, "error"))
        self.assertIn("bigkey_hash", kinds(res, "warning"))
        self.assertNotIn("bigkey_zset", kinds(res))
        self.assertNotIn("bigkey_stream", kinds(res))
        h = [f for f in res["findings"] if f["kind"] == "bigkey_hash"][0]
        self.assertTrue(any("HGETALL katalog:produk:semua, 2 times" in e for e in h["evidence"]))

    def test_memkeys(self):
        code, res = report("memkeys.txt")
        self.assertEqual(code, 1)
        self.assertTrue(res["bigkeys"]["memkeys"])
        self.assertEqual(kinds(res), ["bigkey_hash"])
        self.assertIn("58.4 MB", res["findings"][0]["title"])

    def test_clients(self):
        code, res = report("clients.txt")
        self.assertEqual(code, 1)
        self.assertEqual(res["clients"]["total"], 490)
        self.assertEqual(res["clients"]["idle_10m"], 420)
        self.assertEqual(res["clients"]["blocked"], 8)
        for k in ("client_flood", "client_omem", "client_monitor"):
            self.assertIn(k, kinds(res, "warning"))
        omem = [f for f in res["findings"] if f["kind"] == "client_omem"][0]
        self.assertIn("Pub/Sub", omem["detail"])

    def test_quoted_client_list(self):
        text = '"id=7 addr=10.1.1.5:4000 laddr=10.1.1.1:6379 fd=9 name=a age=5 idle=0 flags=N cmd=get\\n' \
               'id=8 addr=10.1.1.6:4001 laddr=10.1.1.1:6379 fd=10 name=b age=5 idle=0 flags=N cmd=set\\n"'
        clients = redis_doctor.parse_clients(text)
        self.assertEqual([c["name"] for c in clients], ["a", "b"])


class InputTests(unittest.TestCase):
    def test_one_file_with_several_outputs(self):
        parts = []
        for name in ("sesi_noeviction_info.txt", "slowlog_tty.txt", "bigkeys.txt"):
            with open(os.path.join(FIX, name)) as fh:
                parts.append(fh.read())
        d = tempfile.mkdtemp()
        path = os.path.join(d, "semua.txt")
        with open(path, "w") as fh:
            fh.write("\n".join(parts))
        code, res = report(path)
        self.assertEqual(res["inputs"][0]["found"], ["INFO", "SLOWLOG", "bigkeys"])
        self.assertIn("err_oom", kinds(res))
        self.assertIn("slow_keys", kinds(res))
        self.assertIn("bigkey_list", kinds(res))

    def test_markdown_report(self):
        code, out = run("sesi_noeviction_info.txt", "slowlog_tty.txt")
        self.assertEqual(code, 1)
        self.assertIn("# Redis report", out)
        self.assertIn("**Verdict:** Memory at 99% of maxmemory with noeviction", out)
        self.assertIn("| HGETALL | 8,123,123 | 1312.4 | 83.1% | 8912.1 |", out)
        self.assertIn("## Slow log (12 entries", out)

    def test_unrecognised_input(self):
        code, out = run("bukan_redis.txt")
        self.assertEqual(code, 2)
        self.assertIn("Nothing recognised in bukan_redis.txt", out)
        code, out = run(os.path.join(FIX, "tidak_ada.txt"))
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", out)


if __name__ == "__main__":
    unittest.main()
