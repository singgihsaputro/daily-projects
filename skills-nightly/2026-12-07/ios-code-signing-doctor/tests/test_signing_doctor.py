import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import signing_doctor as sd  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fx(name):
    return os.path.join(FIX, name)


def run(*argv, today="2026-12-07"):
    buf = io.StringIO()
    args = [a if a.startswith("--") or not os.path.exists(fx(a)) else fx(a) for a in argv]
    with redirect_stdout(buf), redirect_stderr(io.StringIO()):
        code = sd.main(args + ["--today", today])
    return code, buf.getvalue()


def report(*argv, today="2026-12-07"):
    code, out = run(*(argv + ("--json",)), today=today)
    return code, json.loads(out)


def by_kind(res):
    out = {}
    for f in res["findings"]:
        out.setdefault(f["kind"], []).append(f)
    return out


class AppStoreExport(unittest.TestCase):
    def setUp(self):
        self.code, self.res = report("appstore_export.log", "Kasir_AppStore.mobileprovision",
                                     "NotificationService_AdHoc.mobileprovision", "identities.txt",
                                     "Kasir.entitlements", "ExportOptions.plist", "Kasir.xcodeproj/project.pbxproj")
        self.k = by_kind(self.res)

    def test_profile_without_the_renewed_certificate(self):
        self.assertEqual(self.code, 1)
        f = self.k["cert_not_in_profile"][0]
        self.assertEqual(self.res["findings"][0]["kind"], "cert_not_in_profile")
        joined = "\n".join(f["evidence"])
        self.assertIn("SHA-1 F53B9D55, expires 2026-10-02", joined)       # what the profile allows
        self.assertIn("SHA-1 A9BA6163", joined)                           # the renewed one in the keychain
        self.assertIn("Edit, tick the certificate", f["fix"])

    def test_missing_capability_is_traced_to_the_entitlements_file(self):
        f = self.k["entitlement_missing"][0]          # log line and profile check merge into one finding
        self.assertIn("lacks Associated Domains", f["title"])
        self.assertTrue(any("requires a provisioning profile with the Associated Domains" in e
                            for e in f["evidence"]))
        self.assertTrue(any("applinks:kasir.tokomaju.example" in e for e in f["evidence"]))

    def test_expiry_checks_use_the_certificates_inside_the_profile(self):
        self.assertIn("Kasir AppStore", self.k["profile_certs_expired"][0]["title"])
        self.assertIn("expired on 2026-11-30", self.k["profile_expired"][0]["detail"])

    def test_export_options_and_project_settings(self):
        self.assertIn("com.tokomaju.kasir.NotificationService", self.k["export_missing"][0]["title"])
        self.assertIn("NotificationService AdHoc", self.k["conflict"][0]["detail"])
        info = {f["kind"] for f in self.res["findings"] if f["severity"] == "info"}
        self.assertEqual(info, {"aps_value", "method_renamed"})
        self.assertEqual(self.res["findings"][-1]["severity"], "info")    # errors first


class Logs(unittest.TestCase):
    def test_device_missing_from_development_profile(self):
        code, res = report("device_build.log", "Kasir_Development.plist")
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual(f["kind"], "device_missing")
        self.assertIn("00008110-001A2B3C4D5E801E", f["detail"])
        self.assertIn("Kasir_Development.plist: 3 devices", f["evidence"])
        self.assertEqual(res["profiles"][0]["type"], "Development")
        self.assertTrue(res["profiles"][0]["xcode_managed"])

    def test_errsec_on_ci_gives_keychain_commands(self):
        code, res = report("ci_errsec.log")
        self.assertEqual([f["kind"] for f in res["findings"]], ["errsec"])
        self.assertIn("set-key-partition-list", res["findings"][0]["fix"])

    def test_settings_errors_and_long_lines_are_cut_on_a_word(self):
        code, out = run("settings_build.log")
        self.assertEqual(code, 1)
        self.assertIn("No profile installed for com.tokomaju.kasir", out)
        self.assertIn("Target NotificationService has no development team", out)
        self.assertIn("Conflicting signing settings in Kasir", out)
        self.assertIn("To enable automatic signing, ...", out)


class Healthy(unittest.TestCase):
    def test_matching_profile_identity_and_entitlements_exit_zero(self):
        code, out = run("Kasir_Development.plist", "identities_dev_only.txt", "Kasir.entitlements",
                        "--bundle-id", "com.tokomaju.kasir")
        self.assertEqual(code, 0)
        self.assertIn("No signing problem found in the files given", out)
        self.assertIn("| Apple Development: Budi Santoso (X9Y8Z7W6V5) | 8280CC2F | valid |", out)

    def test_expiring_soon_is_a_warning(self):
        code, res = report("Kasir_Development.plist", today="2027-01-15")
        self.assertEqual(code, 1)
        self.assertEqual([(f["kind"], f["severity"]) for f in res["findings"]], [("profile_expiring", "warning")])
        self.assertIn("expires in 17 days", res["findings"][0]["title"])


class Parsing(unittest.TestCase):
    def test_raw_cms_profile_and_der_certificates(self):
        with open(fx("NotificationService_AdHoc.mobileprovision"), "rb") as fh:
            kind, p = sd.classify_file("x.mobileprovision", fh.read())
        self.assertEqual(kind, "profile")
        self.assertEqual(p["type"], "ad-hoc")
        self.assertEqual(p["teams"], ["A1B2C3D4E5"])
        self.assertEqual(p["bundle"], "com.tokomaju.kasir.NotificationService")
        self.assertEqual([c["sha1"][:8] for c in p["certs"]], ["F53B9D55", "A9BA6163"])
        self.assertEqual(p["certs"][1]["team"], "A1B2C3D4E5")

    def test_identity_list_with_invalid_entries(self):
        with open(fx("identities.txt"), "rb") as fh:
            kind, ids = sd.classify_file("identities.txt", fh.read())
        self.assertEqual(kind, "identities")
        self.assertEqual(len(ids), 3)
        self.assertEqual(ids[2]["status"], "CSSMERR_TP_CERT_EXPIRED")

    def test_app_id_wildcards_and_prefix_expansion(self):
        self.assertTrue(sd.appid_matches("com.tokomaju.*", "com.tokomaju.kasir"))
        self.assertTrue(sd.appid_matches("*", "com.tokomaju.kasir"))
        self.assertFalse(sd.appid_matches("com.tokomaju.kasir", "com.tokomaju.kasir.dev"))
        self.assertEqual(sd.expand("$(AppIdentifierPrefix)com.tokomaju.kasir", "A1B2C3D4E5", "x"),
                         "A1B2C3D4E5.com.tokomaju.kasir")


class Cli(unittest.TestCase):
    def test_not_signing_input_and_bad_arguments(self):
        code, out = run("not_signing.txt")
        self.assertEqual(code, 2)
        self.assertIn("Nothing to check", out)
        self.assertEqual(run("missing.log")[0], 2)
        self.assertEqual(run("ci_errsec.log", today="07-12-2026")[0], 2)

    def test_unrecognised_files_are_listed_beside_a_report(self):
        code, out = run("ci_errsec.log", "not_signing.txt")
        self.assertEqual(code, 1)
        self.assertIn("Ignored (nothing recognised): not_signing.txt", out)


if __name__ == "__main__":
    unittest.main()
