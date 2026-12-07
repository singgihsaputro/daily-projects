import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "pub_doctor.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import pub_doctor  # noqa: E402


def run(*files, extra=()):
    paths = [f if os.path.isabs(f) else os.path.join(FIX, f) for f in files]
    p = subprocess.run([sys.executable, SCRIPT] + paths + list(extra), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True)
    return p.returncode, p.stdout


def report(*files, extra=()):
    code, out = run(*files, extra=list(extra) + ["--json"])
    return code, json.loads(out)


def first(res, kind):
    return [f for f in res["findings"] if f["kind"] == kind][0]


class ConstraintTests(unittest.TestCase):
    def test_caret_rules_follow_dart(self):
        self.assertTrue(pub_doctor.allows("^0.18.1", "0.18.9"))
        self.assertFalse(pub_doctor.allows("^0.18.1", "0.19.0"))
        self.assertTrue(pub_doctor.allows("^1.2.3", "1.99.0"))
        self.assertFalse(pub_doctor.allows("^1.2.3", "2.0.0"))
        self.assertTrue(pub_doctor.allows("^0.0.3", "0.0.9"))
        self.assertFalse(pub_doctor.allows(">=3.3.0 <4.0.0", "3.2.3"))
        self.assertFalse(pub_doctor.allows("<2.0.0", "2.0.0-dev.1"))

    def test_overlaps(self):
        self.assertFalse(pub_doctor.overlaps("^2.32.0", "^3.0.0"))
        self.assertTrue(pub_doctor.overlaps("^2.15.1", "^2.32.0"))
        self.assertFalse(pub_doctor.overlaps("0.19.0", "^0.18.1"))
        self.assertTrue(pub_doctor.overlaps("any", "1.0.0"))
        self.assertTrue(pub_doctor.overlaps(">=1.0.0 <1.5.0 or >=2.0.0", "^2.1.0"))


class ConflictTests(unittest.TestCase):
    def test_sdk_pinned_intl(self):
        code, res = report("intl_pinned.txt", "pubspec.yaml", "pubspec.lock")
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual(f["kind"], "conflict")
        self.assertIn("intl is pinned by the Flutter SDK", f["title"])
        self.assertIn("to ^0.19.0", f["fix"][0])
        self.assertIn("(line 14, under dependencies)", f["fix"][0])
        self.assertIn("pubspec.lock currently has intl 0.18.1", f["detail"])
        self.assertIn("`intl: ^0.18.1`", f["fix"][-1])

    def test_two_packages_disagree(self):
        code, res = report("firebase_conflict.txt")
        f = first(res, "conflict")
        self.assertIn("firebase_core: cloud_firestore and firebase_auth", f["title"])
        self.assertTrue(f["fix"][0].startswith("cloud_firestore is behind"))
        self.assertIn("firebase_core ^3.0.0", f["fix"][0])
        self.assertIn("`firebase_auth: '<5.0.0'`", f["fix"][1])
        self.assertEqual(res["root"], "kasir_toko")
        by = sorted(r["by"] for r in res["requirements"]["firebase_core"])
        self.assertEqual(by, ["cloud_firestore", "firebase_auth"])

    def test_flutter_test_pins_collection(self):
        code, res = report("collection_flutter_test.txt", "pubspec.yaml")
        f = first(res, "conflict")
        self.assertIn("collection is pinned", f["title"])
        self.assertIn("to ^1.18.0", f["fix"][0])

    def test_multi_step_derivation(self):
        code, res = report("web_chain.txt", "pubspec.yaml")
        self.assertEqual(len(res["derivation"]), 4)
        f = first(res, "conflict")
        self.assertEqual(f["title"], "flutter_web_plugins pins web 0.5.1, but http needs ^1.0.0")
        self.assertIn("Keep http below 1.2.2", f["fix"][0])
        self.assertIn("(line 19, under dependencies)", f["fix"][0])
        reqs = res["requirements"]
        self.assertIn("shared_preferences_web", reqs)
        self.assertEqual([r["constraint"] for r in reqs["web"]], ["^1.0.0", "0.5.1"])


class SdkAndMissingTests(unittest.TestCase):
    def test_dart_too_old(self):
        code, res = report("sdk_too_old.txt")
        f = first(res, "sdk_package")
        self.assertEqual(f["title"], "go_router >=13.1.0 needs Dart >=3.3.0 <4.0.0, you have 3.2.3")
        self.assertIn("Flutter 3.19 and later", f["fix"][0])
        self.assertIn("`go_router: '<13.1.0'`", f["fix"][1])
        self.assertIn("go_router:^13.0.1", f["fix"][2])

    def test_flutter_version_from_file(self):
        p = os.path.join(FIX, "flutter_sdk_req.txt")
        with open(p) as fh:
            text = fh.read().replace("The current Flutter SDK version is 3.16.9.\n", "")
        d = tempfile.mkdtemp()
        q = os.path.join(d, "pub.txt")
        with open(q, "w") as fh:
            fh.write(text)
        code, res = report(q, "flutter_version.txt")
        self.assertEqual(res["flutter"], "3.16.9")
        self.assertEqual(res["dart"], "3.2.6")
        f = first(res, "sdk_package")
        self.assertIn("you have 3.16.9", f["title"])
        code, res = report(q, extra=["--flutter", "3.22.0"])
        self.assertFalse([x for x in res["findings"] if x["kind"] == "sdk_package"])

    def test_dart2_root(self):
        code, res = report("dart2_project.txt")
        self.assertEqual(code, 1)
        self.assertEqual([f["kind"] for f in res["findings"]], ["sdk_root_dart2"])
        self.assertIn("you have 3.4.3", res["findings"][0]["detail"])

    def test_typo_path_and_missing_versions(self):
        code, res = report("not_found.txt")
        self.assertIn("Did you mean shared_preferences?", first(res, "not_found")["fix"][0])
        code, res = report("path_missing.txt", "pubspec.yaml")
        self.assertEqual(first(res, "path_missing")["title"], "Path dependency toko_core not found at ../toko_core")
        code, res = report("no_versions.txt", "pubspec.lock")
        f = first(res, "no_versions")
        self.assertTrue(any("`shared_preferences: ^2.2.3`" in x for x in f["fix"]))

    def test_network(self):
        code, res = report("network.txt")
        self.assertEqual(code, 1)
        self.assertEqual([f["kind"] for f in res["findings"]], ["network"])


class PubspecTests(unittest.TestCase):
    def test_pubspec_parsed(self):
        with open(os.path.join(FIX, "pubspec.yaml")) as fh:
            ps = pub_doctor.parse_pubspec(fh.read())
        self.assertEqual(ps["name"], "kasir_toko")
        self.assertEqual(ps["sdk"], ">=3.2.0 <4.0.0")
        deps = ps["sections"]["dependencies"]
        self.assertEqual(deps["intl"]["constraint"], "^0.18.1")
        self.assertEqual(deps["flutter_localizations"]["source"], "sdk")
        self.assertEqual(deps["toko_core"]["detail"], "../toko_core")
        self.assertEqual(deps["printer_bluetooth_kasir"]["source"], "git")
        self.assertEqual(ps["sections"]["dependency_overrides"]["esc_pos_utils"]["constraint"], "1.1.0")

    def test_pubspec_alone(self):
        code, res = report("pubspec.yaml")
        self.assertEqual(code, 1)
        kinds = [f["kind"] for f in res["findings"]]
        self.assertEqual(kinds, ["overrides", "dup_dev", "any", "exact_pins", "git_no_ref"])
        self.assertIn("esc_pos_utils: 1.1.0 (line 38)", res["findings"][0]["evidence"])

    def test_markdown(self):
        code, out = run("intl_pinned.txt", "pubspec.yaml")
        self.assertIn("# flutter pub get report", out)
        self.assertIn("**Verdict:** intl is pinned by the Flutter SDK", out)
        self.assertIn("| intl | flutter_localizations (from the Flutter SDK) | `0.19.0` |", out)
        self.assertIn("## Pub's suggestions", out)

    def test_unrecognised(self):
        code, out = run("bukan_pub.txt")
        self.assertEqual(code, 2)
        self.assertIn("Nothing recognised in bukan_pub.txt", out)
        code, out = run("intl_pinned.txt", extra=["--dart", "tiga"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
