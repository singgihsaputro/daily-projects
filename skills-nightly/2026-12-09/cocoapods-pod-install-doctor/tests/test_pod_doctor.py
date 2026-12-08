import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import pod_doctor  # noqa: E402

FX = os.path.join(HERE, "fixtures")


def fx(*names):
    return [os.path.join(FX, n) for n in names]


def run(*args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = pod_doctor.main(list(args))
    return code, buf.getvalue()


def run_json(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def kinds(res):
    return [f["kind"] for f in res["findings"]]


def find(res, kind):
    return [f for f in res["findings"] if f["kind"] == kind][0]


class ConflictTests(unittest.TestCase):
    def test_flutter_plugins_need_different_firebase(self):
        code, res = run_json(*fx("flutter_conflict.txt", "flutter/Podfile"))
        self.assertEqual(code, 1)
        self.assertEqual(res["framework"], "flutter")
        self.assertEqual(kinds(res)[0], "conflict")
        f = find(res, "conflict")
        self.assertIn("firebase_messaging and firebase_core", f["title"])
        self.assertIn("flutter pub upgrade --major-versions firebase_messaging firebase_core", " ".join(f["fix"]))
        self.assertIn("no_platform", kinds(res))
        self.assertEqual(kinds(res).count("no_platform"), 1)
        via = [r["via"] for r in res["requirements"][0]["reqs"]]
        self.assertEqual(via, ["", "Firebase/Messaging"])

    def test_lockfile_pin_is_stale(self):
        code, res = run_json(*fx("lock_stale.txt", "native/Podfile", "native/Podfile.lock"))
        self.assertEqual(code, 1)
        f = find(res, "lock_stale")
        self.assertIn("pins GoogleUtilities/Environment 7.11.5", f["title"])
        self.assertIn("~> 7.13", f["title"])
        self.assertEqual(f["commands"], ["pod update GoogleUtilities"])
        self.assertNotIn("conflict", kinds(res))

    def test_deployment_target_is_not_reported_as_a_conflict(self):
        code, res = run_json(*fx("flutter_mlkit.txt", "flutter/Podfile"))
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res)[0], "deployment_target")
        self.assertNotIn("conflict", kinds(res))
        self.assertIn("pod spec cat GoogleMLKit", find(res, "deployment_target")["fix"][0])

    def test_typo_in_pod_name(self):
        code, out = run(*fx("typo.txt"))
        self.assertEqual(code, 1)
        self.assertIn("Did you mean Alamofire?", out)


class ToolchainTests(unittest.TestCase):
    def test_xcode_errors_with_pod_env(self):
        code, res = run_json(*fx("xcode_build.txt", "pod_env.txt"))
        self.assertEqual(code, 1)
        k = kinds(res)
        for want in ("libarclite", "dt_toolchain", "script_sandbox", "system_ruby", "old_platform"):
            self.assertIn(want, k)
        self.assertEqual(k.count("dt_toolchain"), 1)
        self.assertEqual(res["versions"]["cocoapods"], "1.12.1")
        self.assertEqual(res["versions"]["xcode"], "15.1")

    def test_crash_report_ffi(self):
        code, res = run_json(*fx("crash_report_ffi.txt"))
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res)[0], "ffi")
        self.assertIn("system_ruby", kinds(res))
        self.assertIn("incompatible architecture", find(res, "ffi")["evidence"][0])

    def test_activesupport_logger(self):
        code, res = run_json(*fx("rn_activesupport.txt"))
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res), ["activesupport_logger"])

    def test_cdn_unreachable(self):
        code, res = run_json(*fx("ci_cdn.txt"))
        self.assertEqual(kinds(res), ["cdn"])
        self.assertIn("CocoaPods-version.yml", find(res, "cdn")["detail"])

    def test_lockfile_newer_than_cocoapods(self):
        code, res = run_json(*fx("lock_stale.txt", "native/Podfile.lock", "pod_env.txt"))
        f = find(res, "lockfile_version")
        self.assertIn("1.12.1", f["title"])
        self.assertIn("1.15.2", f["title"])


class PodfileTests(unittest.TestCase):
    def test_podfile_checks(self):
        code, res = run_json(*fx("native/Podfile"))
        self.assertEqual(code, 1)
        k = kinds(res)
        for want in ("old_platform", "post_install_target", "git_unpinned", "git_specs"):
            self.assertIn(want, k)
        self.assertIn("line 10", find(res, "git_unpinned")["detail"])

    def test_flutter_podfile_text_does_not_trigger_output_rules(self):
        code, res = run_json(*fx("flutter/Podfile"))
        self.assertNotIn("generated_xcconfig", kinds(res))
        self.assertEqual(res["framework"], "flutter")


class CleanAndBadInputTests(unittest.TestCase):
    def test_success_exits_zero(self):
        code, out = run(*fx("success.txt"))
        self.assertEqual(code, 0)
        self.assertIn("2 dependencies, 2 pods; nothing to fix", out)

    def test_not_cocoapods(self):
        code, out = run(*fx("bukan_pod.txt"))
        self.assertEqual(code, 2)
        self.assertIn("Nothing recognised", out)

    def test_missing_file(self):
        code, out = run(os.path.join(FX, "tidak_ada.txt"))
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", out)

    def test_unknown_error_is_still_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "out.txt")
            with open(p, "w") as fh:
                fh.write("Analyzing dependencies\n[!] Something nobody has seen before\n")
            code, res = run_json(p)
        self.assertEqual(code, 1)
        self.assertEqual(kinds(res), ["unexplained"])


class VersionTests(unittest.TestCase):
    def test_requirements(self):
        self.assertTrue(pod_doctor.satisfiable("~> 10.18", ">= 10.20"))
        self.assertFalse(pod_doctor.satisfiable("= 10.3.0", "= 10.25.0"))
        self.assertFalse(pod_doctor.satisfiable("= 7.11.5, ~> 7.8", "~> 7.13"))
        self.assertFalse(pod_doctor.satisfiable("~> 5.0", ">= 6.0"))
        self.assertTrue(pod_doctor.satisfiable("~> 5.0.0", "< 5.1"))
        self.assertEqual(pod_doctor.bump("10.18"), "11")
        self.assertEqual(pod_doctor.bump("6.0.0"), "6.1")
        self.assertEqual(pod_doctor.vcmp("7.8", "7.11.5"), -1)
        self.assertEqual(pod_doctor.plain("= 7.11.5, ~> 7.8"), "7.11.5")


if __name__ == "__main__":
    unittest.main()
