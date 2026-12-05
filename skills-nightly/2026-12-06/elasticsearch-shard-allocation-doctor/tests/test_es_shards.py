import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "es_shards.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import es_shards as es  # noqa: E402


def run(*names):
    return es.analyze(es.load([os.path.join(FIX, n) for n in names]))


def kinds(r):
    return [f["kind"] for f in r["findings"]]


class DiskTest(unittest.TestCase):
    def test_watermark_blocks_replicas(self):
        r = run("disk_watermark.txt")
        self.assertEqual(r["status"], "yellow")
        self.assertEqual(r["summary"]["unassigned_shards"], 18)
        self.assertEqual(len(r["unassigned"]), 18)
        self.assertEqual(kinds(r), ["disk_high", "disk_threshold"])
        self.assertEqual(r["verdict"], "2 nodes past the high watermark (90%)")
        ev = r["findings"][1]["evidence"]
        self.assertIn("es-data-1 has 8.4% free, es-data-2 has 7.5% free", ev)
        self.assertIn("requires 15% free", ev)
        self.assertIn("es-data-3 already holds a copy", ev)

    def test_absolute_watermarks_are_not_compared_to_percent(self):
        got = es.load([os.path.join(FIX, "disk_watermark.txt")])
        got["settings"]["cluster.routing.allocation.disk.watermark.low"] = "50gb"
        r = es.analyze(got)
        self.assertNotIn("disk_high", kinds(r))


class ReplicaTest(unittest.TestCase):
    def test_single_node_with_replicas_stays_yellow(self):
        r = run("single_node.txt")
        self.assertEqual(kinds(r), ["replicas_exceed_nodes"])
        f = r["findings"][0]
        self.assertIn("kopisenja-orders (1), kopisenja-customers (1)", f["evidence"])
        self.assertNotIn("kopisenja-menu", f["evidence"])
        self.assertIn("PUT kopisenja-orders,kopisenja-customers/_settings", f["fix"])
        self.assertIn("\"index.number_of_replicas\": 0", f["fix"])


class ExplainTest(unittest.TestCase):
    def test_red_primary_without_a_copy(self):
        r = run("red_no_valid_copy.txt")
        self.assertEqual(r["status"], "red")
        self.assertEqual(kinds(r), ["primary_no_copy", "primary_unassigned"])
        self.assertIn("allocate_stale_primary", r["findings"][0]["fix"])
        self.assertIn("\"shard\": 2", r["findings"][0]["fix"])
        self.assertIn("node_left", r["findings"][0]["evidence"])

    def test_max_retry_names_the_real_failure(self):
        r = run("max_retry.json")
        self.assertEqual(kinds(r), ["max_retry"])
        f = r["findings"][0]
        self.assertIn("CircuitBreakingException", f["evidence"])
        self.assertIn("recovery from es-data-2 to es-data-3", f["evidence"])
        self.assertIn("memory circuit breaker", f["evidence"])
        self.assertIn("retry_failed=true", f["fix"])

    def test_allocation_left_on_primaries(self):
        r = run("allocation_disabled.txt")
        self.assertEqual(kinds(r), ["allocation_disabled"])     # the decider finding is not repeated
        self.assertIn("\"cluster.routing.allocation.enable\": null", r["findings"][0]["fix"])
        self.assertEqual(r["explained"][0]["causes"], ["enable"])

    def test_filter_pinned_to_old_node_from_a_folder(self):
        r = run("filter_pinned")
        self.assertEqual(kinds(r), ["filter", "index_filter"])
        self.assertIn("es-data-old-4", r["findings"][0]["evidence"])
        self.assertIn("PUT invoices-2025/_settings {\"index.routing.allocation.require._name\": null}",
                      r["findings"][1]["fix"])

    def test_delayed_allocation_is_only_info(self):
        r = run("delayed.json")
        self.assertEqual([f["severity"] for f in r["findings"]], ["info"])
        self.assertIn("42 s left", r["findings"][0]["evidence"])

    def test_every_node_holds_a_copy(self):
        e = {"index": "kopisenja-orders", "shard": 0, "primary": False, "current_state": "unassigned",
             "can_allocate": "no", "unassigned_info": {"reason": "INDEX_CREATED"},
             "node_allocation_decisions": [{"node_name": "kopisenja-dev", "deciders": [
                 {"decider": "same_shard", "decision": "NO", "explanation": "a copy of this shard is already allocated"}]}]}
        r = es.analyze(es.load([], [json.dumps(e)]))
        self.assertEqual(kinds(r), ["too_few_nodes"])


class InputTest(unittest.TestCase):
    def test_cat_shards_without_header(self):
        text = ("orders-2026.11 0 p STARTED 40211 18.9mb 10.0.2.11 es-data-1\n"
                "orders-2026.11 0 r UNASSIGNED\n")
        r = es.analyze(es.load([], [text]))
        self.assertEqual(r["status"], "yellow")
        self.assertEqual(r["summary"]["unassigned_shards"], 1)
        self.assertEqual(kinds(r), ["need_explain"])
        self.assertIn("\"primary\": false", r["findings"][0]["fix"])

    def test_nested_cluster_settings_and_shard_limit(self):
        settings = {"persistent": {"cluster": {"max_shards_per_node": "100"}}, "transient": {}}
        health = {"status": "green", "number_of_nodes": 2, "number_of_data_nodes": 2, "active_shards": 196,
                  "unassigned_shards": 0}
        r = es.analyze(es.load([], ["GET _cluster/settings\n" + json.dumps(settings) +
                                    "\nGET _cluster/health\n" + json.dumps(health)]))
        self.assertEqual(kinds(r), ["shard_limit"])
        self.assertEqual(r["findings"][0]["severity"], "warning")


class CliTest(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def test_exit_codes(self):
        self.assertEqual(self.cli(os.path.join(FIX, "healthy.txt")).returncode, 0)
        p = self.cli(os.path.join(FIX, "disk_watermark.txt"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("**Verdict:** 2 nodes past the high watermark (90%).", p.stdout)
        self.assertIn("| logs-app-2026.12.05 | replica | 0, 1, 2, 3, 4, 5 | INDEX_CREATED |", p.stdout)
        self.assertEqual(self.cli(os.path.join(FIX, "not_es.log")).returncode, 2)
        self.assertEqual(self.cli(os.path.join(FIX, "missing.txt")).returncode, 2)

    def test_json_output(self):
        p = self.cli("--json", os.path.join(FIX, "max_retry.json"))
        data = json.loads(p.stdout)
        self.assertEqual(data["explained"][0]["can_allocate"], "no")
        self.assertEqual(data["findings"][0]["kind"], "max_retry")


if __name__ == "__main__":
    unittest.main()
