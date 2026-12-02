import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "k8s_triage.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import k8s_triage as kt  # noqa: E402


def read(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def run(name, logs=None):
    return kt.analyze([read(name)], [read(logs)] if logs else [])


class K8sTriageTest(unittest.TestCase):
    def test_parses_describe_output(self):
        [p] = kt.parse(read("oomkilled.txt"))
        [c] = p["containers"]
        self.assertEqual((p["name"], p["namespace"], p["node"], p["status"]),
                         ("api-7d9c8b6f5-x2k4p", "tokomaju", "pool-1-node-b", "Running"))
        self.assertEqual((c["state_reason"], c["last_reason"], c["exit_code"], c["restarts"]), ("CrashLoopBackOff", "OOMKilled", 137, 14))
        self.assertEqual(c["limits"], {"cpu": "1", "memory": "256Mi"})
        self.assertEqual([e["reason"] for e in p["events"]], ["Scheduled", "Pulled", "BackOff"])
        self.assertEqual(kt.count_of(p["events"][2]), 63)

    def test_oomkilled_with_logs(self):
        [pod] = run("oomkilled.txt", "oomkilled_previous.log")["pods"]
        f = pod["findings"][0]
        self.assertIn("OOMKilled", f["title"])
        self.assertIn("memory: 512Mi", f["snippet"])
        self.assertEqual(pod["findings"][1]["signals"][0], "memory")

    def test_image_pull_causes_in_one_file(self):
        r = run("image_pull.txt")
        self.assertEqual([p["pod"] for p in r["pods"]], ["worker-5c6d7f8b9-qwert", "admin-6f7d8c9b5-zxcvb"])
        self.assertIn("CPU architecture", r["pods"][0]["findings"][0]["fix"])
        self.assertIn("imagePullSecret", r["pods"][1]["findings"][0]["fix"])

    def test_pending_names_memory_and_taints(self):
        [pod] = run("pending.txt")["pods"]
        fix = pod["findings"][0]["fix"]
        self.assertIn("enough free memory for the pod's requests (cpu 2, memory 8Gi)", fix)
        self.assertIn("node-role.kubernetes.io/control-plane", fix)
        self.assertIsNone(pod["node"])

    def test_missing_secret(self):
        [pod] = run("config_error.txt")["pods"]
        self.assertIn("payment-gateway-keys", pod["findings"][0]["fix"])
        self.assertIn("namespace tokomaju", pod["findings"][0]["fix"])

    def test_liveness_kills_with_throttled_cpu(self):
        [pod] = run("liveness.txt")["pods"]
        f = pod["findings"][0]
        self.assertEqual(f["title"], "container order is restarted by its liveness probe")
        self.assertIn("CPU limit is 250m", f["fix"])
        self.assertIn("path: /actuator/health/liveness, port: 8080", f["snippet"])
        self.assertEqual(len(pod["findings"]), 1)  # readiness failures are part of the same story

    def test_exit_1_with_dns_error_in_logs(self):
        [pod] = run("crash_exit1.txt", "crash_exit1_previous.log")["pods"]
        self.assertEqual(pod["verdict"], "container notify crashes: application error (exit 1)")
        self.assertEqual(pod["findings"][1]["signals"], ["dns", "crash"])

    def test_healthy_pod(self):
        [pod] = run("healthy.txt")["pods"]
        self.assertEqual((pod["verdict"], pod["findings"]), ("healthy", []))

    def test_cli_exit_codes(self):
        def code(*args):
            return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)
        p = code(os.path.join(FIX, "pending.txt"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("Verdict: **Pending: the scheduler can't place the pod**", p.stdout)
        self.assertEqual(code(os.path.join(FIX, "healthy.txt")).returncode, 0)
        p = code(os.path.join(FIX, "not_k8s.txt"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("No pods found", p.stderr)


if __name__ == "__main__":
    unittest.main()
