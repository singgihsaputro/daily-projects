import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "oom_analyzer.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import oom_analyzer  # noqa: E402


def run(*args):
    argv = [a if a.startswith("-") or os.path.isabs(a) else os.path.join(FIX, a) for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout


def report(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def kinds(res):
    return [f["kind"] for f in res["findings"]]


def find(res, kind):
    return [f for f in res["findings"] if f["kind"] == kind]


class OomTests(unittest.TestCase):
    def test_k8s_container_limit_and_restart_loop(self):
        code, res = report("k8s_java_limit.log")
        self.assertEqual(code, 1)
        self.assertEqual(res["kills"], 3)
        f = find(res, "memcg_limit")[0]
        self.assertEqual(f["count"], 3)
        self.assertIn("k8s pod 5b2f8c1e-9d4a-4e7b-a3c6-0f1e2d3c4b5a (burstable)", f["title"])
        self.assertIn("container 8e4f2a1b9c7d", f["title"])
        self.assertIn("1.0 GiB", f["title"])
        self.assertTrue(any("MaxRAMPercentage" in x for x in f["fix"]))
        rep = find(res, "repeat")[0]
        self.assertIn("every 18 min", rep["title"])
        self.assertEqual(res["events"][0]["stats_kb"]["anon"], 1038336)

    def test_global_oom_php_pool_and_database_victim(self):
        code, res = report("vps_phpfpm_dmesg.log")
        self.assertEqual(code, 1)
        g = find(res, "global_oom")[0]
        self.assertIn("4.0 GiB RAM", g["title"])
        self.assertIn("php-fpm8.2 x39", g["title"])
        self.assertIn("There is no swap.", g["detail"])
        pool = find(res, "process_pool")[0]
        self.assertIn("pm.max_children", pool["fix"][0])
        self.assertIn("62 MiB", pool["fix"][0])
        self.assertEqual(find(res, "important_victim")[0]["count"], 2)
        self.assertEqual(res["events"][0]["when"], "2026-12-07 20:41:33")

    def test_old_kernel_docker_cgroup_v1(self):
        _, res = report("docker_node_v1.log")
        self.assertEqual(res["kills"], 1)
        e = res["events"][0]
        self.assertEqual(e["kind"], "memcg")
        self.assertEqual(e["memcg_limit"], 524288)
        self.assertEqual(e["victim"]["name"], "node")
        self.assertTrue(e["reaped"])
        f = find(res, "memcg_limit")[0]
        self.assertIn("docker container 3d9a0f1c7b2e", f["title"])
        self.assertTrue(any("max-old-space-size" in x for x in f["fix"]))

    def test_memory_outside_processes(self):
        _, res = report("syslog_slab_tmpfs.log")
        k = kinds(res)
        for want in ("global_oom", "slab", "shmem", "hugepages", "important_victim", "alloc_failure",
                     "victim_choice"):
            self.assertIn(want, k)
        g = find(res, "global_oom")[0]
        self.assertIn("outside processes", g["detail"])
        self.assertIn("postgresql.service", g["detail"])
        self.assertIn("Swap (2.0 GiB) was full", g["detail"])
        vc = find(res, "victim_choice")[0]
        self.assertIn("-900", vc["detail"])

    def test_systemd_service_with_continuation_lines(self):
        _, res = report("journal_service_limit.log")
        f = find(res, "memcg_limit")[0]
        self.assertIn("systemd service laporan-harian.service", f["title"])
        self.assertIn("shmem/tmpfs 50 MiB", f["detail"])
        self.assertTrue(any("MemoryMax=" in x for x in f["fix"]))

    def test_userspace_killers(self):
        code, res = report("desktop_oomd_earlyoom.log")
        self.assertEqual(code, 1)
        srcs = sorted(e["source"] for e in res["events"])
        self.assertEqual(srcs, ["earlyoom", "systemd-oomd"])
        self.assertEqual(len(find(res, "userspace_killer")), 2)
        early = [e for e in res["events"] if e["source"] == "earlyoom"][0]
        self.assertEqual(early["victim"]["anon"], 2140 * 1024)

    def test_kubectl_describe(self):
        code, res = report("kubectl_describe_pod.txt")
        self.assertEqual(code, 1)
        self.assertEqual(len(res["k8s_containers"]), 1)
        f = find(res, "k8s_oomkilled")[0]
        self.assertIn("14 restarts", f["detail"])
        self.assertIn("-Xmx 1.0 GiB", f["detail"])
        self.assertTrue(any("717 MiB" in x for x in f["fix"]))
        self.assertTrue(any("Burstable" in x for x in f["fix"]))

    def test_quiet_and_unrecognised(self):
        code, res = report("quiet_dmesg.log")
        self.assertEqual(code, 0)
        self.assertEqual(res["kills"], 0)
        self.assertIn("No OOM kills found", res["verdict"])
        code, out = run("not_a_log.txt")
        self.assertEqual(code, 2)
        self.assertIn("No kernel log lines", out)

    def test_gzip_binary_and_markdown(self):
        d = tempfile.mkdtemp()
        try:
            gz = os.path.join(d, "kern.log.2.gz")
            with open(os.path.join(FIX, "vps_phpfpm_dmesg.log"), "rb") as src, gzip.open(gz, "wb") as dst:
                dst.write(src.read())
            code, out = run(gz)
            self.assertEqual(code, 1)
            self.assertIn("| Program | Processes | RSS | Swap |", out)
            self.assertIn("| Swap | none |", out)
            j = os.path.join(d, "system.journal")
            with open(j, "wb") as fh:
                fh.write(b"LPKSHHRH\x00\x00\x01\x02")
            code, out = run(j)
            self.assertEqual(code, 2)
            self.assertIn("journalctl -k", out)
            self.assertNotIn("Traceback", out)
        finally:
            shutil.rmtree(d)

    def test_cgroup_unit_and_quantities(self):
        u = oom_analyzer.cgroup_unit("/kubepods/besteffort/pod0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d/"
                                     "f00dfeedf00dfeedf00dfeedf00dfeedf00dfeedf00dfeedf00dfeedf00dfeed")
        self.assertEqual((u["type"], u["qos"], u["container"]), ("k8s", "besteffort", "f00dfeedf00d"))
        u = oom_analyzer.cgroup_unit("/kubepods.slice/kubepods-pod0a1b2c3d_4e5f_6a7b_8c9d_0e1f2a3b4c5d.slice")
        self.assertEqual((u["qos"], u["container"]), ("guaranteed", ""))
        self.assertEqual(oom_analyzer.cgroup_unit("/")["type"], "root")
        self.assertEqual(oom_analyzer.cgroup_unit("/user.slice/user-1000.slice/session-4.scope")["type"], "scope")
        self.assertEqual(oom_analyzer.quantity_kb("512Mi"), 524288)
        self.assertEqual(oom_analyzer.quantity_kb("1G"), 1e9 / 1024)
        self.assertEqual(oom_analyzer.pool_key("php-fpm8.2"), "php-fpm")
        self.assertEqual(oom_analyzer.pool_key("nodejs-helper"), "")


if __name__ == "__main__":
    unittest.main()
