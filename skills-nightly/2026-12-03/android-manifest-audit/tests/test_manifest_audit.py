import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "manifest_audit.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import manifest_audit as ma  # noqa: E402


class ManifestAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = ma.audit(os.path.join(FIX, "merged_bad.xml"), res_dir=os.path.join(FIX, "res"))
        cls.by_check = {}
        for f in cls.r["findings"]:
            cls.by_check.setdefault(f["check"], []).append(f)

    def items(self, check):
        return [i for f in self.by_check.get(check, []) for i in f["items"]]

    def test_reads_package_and_sdk_from_the_merged_manifest(self):
        app = self.r["app"]
        self.assertEqual((app["package"], app["targetSdk"], app["minSdk"]), ("com.tokomaju.kasir", 34, 24))
        self.assertEqual(self.r["warnings"], [])

    def test_errors_that_break_builds_installs_or_security(self):
        errors = {f["check"] for f in self.r["findings"] if f["severity"] == "error"}
        self.assertEqual(errors, {"debuggable", "target-sdk", "exported-missing", "provider-exported", "fgs-permission"})
        self.assertEqual(self.items("exported-missing"), ["<activity> com.tokomaju.kasir.ui.PromoActivity"])
        self.assertIn("FOREGROUND_SERVICE_LOCATION", self.by_check["fgs-permission"][0]["snippet"])

    def test_launcher_and_boot_receiver_are_not_flagged_but_others_are(self):
        self.assertEqual(self.items("exported-unprotected"),
                         ["<activity> com.tokomaju.kasir.ui.ReportActivity", "<service> com.tokomaju.kasir.sync.SyncService"])

    def test_network_security_config(self):
        self.assertTrue(self.by_check.get("user-ca"))
        self.assertEqual(len(self.by_check["cleartext"]), 2)  # manifest attribute and base-config
        self.assertEqual(self.items("cleartext-domains"), ["192.168.1.10"])

    def test_links_notifications_and_play_policy(self):
        self.assertEqual(self.items("app-links"), ["com.tokomaju.kasir.ui.OrderLinkActivity (kasir.tokomaju.example)"])
        self.assertEqual(self.items("custom-scheme"), ["com.tokomaju.kasir.ui.OrderLinkActivity (tokomaju://)"])
        self.assertTrue(self.by_check.get("notifications"))
        self.assertEqual(sorted(self.items("play-policy")),
                         ["ACCESS_BACKGROUND_LOCATION", "QUERY_ALL_PACKAGES", "READ_MEDIA_IMAGES", "READ_SMS",
                          "USE_FULL_SCREEN_INTENT"])
        # Firebase's messaging service is bound by the system, not a foreground service.
        self.assertEqual(self.items("fgs-type"), ["com.tokomaju.kasir.upload.UploadService"])

    def test_clean_manifest_has_no_findings(self):
        r = ma.audit(os.path.join(FIX, "merged_clean.xml"))
        self.assertEqual(r["findings"], [])

    def test_source_manifest_with_gradle(self):
        r = ma.audit(os.path.join(FIX, "source", "AndroidManifest.xml"), gradle=os.path.join(FIX, "source", "build.gradle.kts"))
        self.assertEqual((r["app"]["package"], r["app"]["targetSdk"]), ("com.tokomaju.harga", 30))
        checks = [f["check"] for f in r["findings"]]
        self.assertIn("target-sdk", checks)
        unprotected = [i for f in r["findings"] if f["check"] == "exported-unprotected" for i in f["items"]]
        self.assertEqual(unprotected, ["<receiver> com.tokomaju.harga.PriceAlarmReceiver (exported implicitly: intent filter, targetSdk < 31)"])
        self.assertTrue(any("source manifest" in w for w in r["warnings"]))
        # The same app at targetSdk 31+ must declare exported, or it won't build.
        r31 = ma.audit(os.path.join(FIX, "source", "AndroidManifest.xml"), target_sdk=34)
        self.assertIn("exported-missing", [f["check"] for f in r31["findings"]])

    def test_play_target_is_configurable(self):
        r = ma.audit(os.path.join(FIX, "merged_bad.xml"), play_target=34)
        self.assertNotIn("target-sdk", [f["check"] for f in r["findings"]])

    def test_cli_exit_codes(self):
        def code(*args):
            return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)
        p = code(os.path.join(FIX, "merged_bad.xml"), "--res", os.path.join(FIX, "res"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("## ERROR: android:debuggable", p.stdout)
        self.assertEqual(code(os.path.join(FIX, "merged_clean.xml")).returncode, 0)
        p = code(os.path.join(FIX, "not_manifest.xml"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("not <manifest>", p.stderr)


if __name__ == "__main__":
    unittest.main()
