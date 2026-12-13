import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import deeplink_doctor as dd  # noqa: E402

FX = os.path.join(HERE, "fixtures")


def fx(folder):
    d = os.path.join(FX, folder)
    return sorted(os.path.join(d, f) for f in os.listdir(d))


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = dd.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, (json.loads(out) if out.strip() else None), err


def ids(res):
    return [f["id"] for f in res["findings"]]


class Temp(object):
    def __enter__(self):
        self.dir = tempfile.mkdtemp()
        return self

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def __exit__(self, *a):
        shutil.rmtree(self.dir)


MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="%s">
  <application>
    <activity android:name=".MainActivity" android:exported="true">
      <intent-filter android:autoVerify="true">
        <action android:name="android.intent.action.VIEW" />
        <category android:name="android.intent.category.DEFAULT" />
        <category android:name="android.intent.category.BROWSABLE" />
        <data android:scheme="https" android:host="%s" />
      </intent-filter>
    </activity>
  </application>
</manifest>
"""

FP = ":".join(["AB"] * 32)


def assetlinks(pkg, fps):
    return json.dumps([{"relation": [dd.HANDLE_ALL_URLS], "target": {
        "namespace": "android_app", "package_name": pkg, "sha256_cert_fingerprints": fps}}])


class AndroidTests(unittest.TestCase):
    def test_messy_android_project(self):
        code, res, _ = run_json(fx("android") + ["--url", "https://shop.example.com/produk/mawar",
                                                  "--url", "tokobunga://keranjang"])
        self.assertEqual(code, 1)
        found = ids(res)
        for fid in ("no_auto_verify", "html_instead_of_json", "fingerprint_mismatch", "device_not_verified",
                    "mixed_schemes", "android11_all_hosts"):
            self.assertIn(fid, found)
        mism = [f for f in res["findings"] if f["id"] == "fingerprint_mismatch"][0]
        self.assertIn("Play App Signing", mism["explanation"])
        rows = {r["url"]: r["android"] for r in res["urls"]}
        self.assertTrue(rows["https://shop.example.com/produk/mawar"].startswith("browser: the filter matches"))
        self.assertIn("only with host promo.example.com", rows["tokobunga://keranjang"])

    def test_clean_android_project(self):
        code, res, _ = run_json(fx("android_ok") + ["--url", "https://shop.example.com/produk/mawar"])
        self.assertEqual(code, 0, res["findings"])
        self.assertEqual(res["findings"], [])
        self.assertTrue(res["urls"][0]["android"].startswith("app"))

    def test_fingerprint_formats(self):
        apksigner = "Signer #1 certificate DN: CN=Toko\nSigner #1 certificate SHA-256 digest: %s\n" % (
            "ab" * 32)
        keytool = "Alias name: upload\nCertificate fingerprints:\n\t SHA1: %s\n\t SHA256: %s\n" % (
            ":".join(["11"] * 20), FP)
        self.assertEqual(dd.read_fingerprints("a", apksigner)[0][1], FP)
        self.assertEqual(dd.read_fingerprints("k", keytool), [("alias upload", FP, "k")])
        with Temp() as t:
            m = t.write("AndroidManifest.xml", MANIFEST % ("com.contoh.app", "shop.example.com"))
            a = t.write("al.json", assetlinks("com.contoh.app", [":".join(["CD"] * 20)]))
            code, res, _ = run_json([m, "shop.example.com=" + a])
        self.assertEqual(code, 1)
        bad = [f for f in res["findings"] if f["id"] == "bad_fingerprint"][0]
        self.assertIn("SHA-1", bad["explanation"])

    def test_package_mismatch_and_wildcard_root_file(self):
        with Temp() as t:
            m = t.write("AndroidManifest.xml", MANIFEST % ("com.contoh.app", "*.example.com"))
            a = t.write("al.json", assetlinks("com.contoh.app", [FP]))
            code, res, _ = run_json([m, "example.com=" + a, "--url", "https://toko.example.com/x"])
            self.assertEqual(code, 0, res["findings"])
            self.assertTrue(res["urls"][0]["android"].startswith("app"))
            a2 = t.write("al2.json", assetlinks("com.contoh.app.debug", [FP]))
            code, res, _ = run_json([m, "example.com=" + a2])
        self.assertEqual(code, 1)
        self.assertIn("package_mismatch", ids(res))

    def test_path_patterns(self):
        g = dd.android_simple_glob
        self.assertTrue(g("/order/.*").match("/order/123"))
        self.assertFalse(g("/order/.*").match("/orders/1"))
        self.assertTrue(g("/a*b").match("/aaab"))
        self.assertTrue(g("/a*b").match("/b"))
        self.assertTrue(g("/x\\.html").match("/x.html"))
        self.assertFalse(g("/x\\.html").match("/xyhtml"))


class IosTests(unittest.TestCase):
    def test_messy_ios_project(self):
        code, res, _ = run_json(fx("ios") + ["--url", "https://shop.example.com/produk/mawar"])
        self.assertEqual(code, 1)
        found = ids(res)
        for fid in ("bad_entitlement", "redirect", "cdn_stale"):
            self.assertIn(fid, found)
        self.assertNotIn("host_not_entitled", found)
        row = res["urls"][0]["ios"]
        self.assertTrue(row.startswith("Safari"))
        self.assertIn("app once the CDN updates", row)

    def test_clean_ios_project(self):
        code, res, _ = run_json(fx("ios_ok") + ["--url", "https://shop.example.com/akun/profil",
                                                "--url", "https://shop.example.com/promo/natal?kode=A1"])
        self.assertEqual(code, 0, res["findings"])
        rows = [r["ios"] for r in res["urls"]]
        self.assertTrue(rows[0].startswith("Safari: excluded"))
        self.assertTrue(rows[1].startswith("app"))

    def test_component_and_path_matching(self):
        data = {"applinks": {"details": [{"appIDs": ["AB12CD34EF.com.x"], "components": [
            {"/": "/akun/*", "exclude": True},
            {"/": "/p/*", "?": {"ref": "?*"}},
            {"/": "/Help", "caseSensitive": False}]}]}}
        app = "AB12CD34EF.com.x"
        self.assertFalse(dd.ios_url(data, app, "https://h.example.com/akun/1")[0])
        self.assertTrue(dd.ios_url(data, app, "https://h.example.com/p/1?ref=ig")[0])
        self.assertFalse(dd.ios_url(data, app, "https://h.example.com/p/1")[0])
        self.assertTrue(dd.ios_url(data, app, "https://h.example.com/help")[0])
        self.assertFalse(dd.ios_url(data, "AB12CD34EF.com.other", "https://h.example.com/p/1?ref=x")[0])
        old = {"applinks": {"apps": [], "details": [{"appID": app, "paths": ["NOT /admin/*", "*"]}]}}
        self.assertFalse(dd.ios_url(old, app, "https://h.example.com/admin/x")[0])
        self.assertTrue(dd.ios_url(old, app, "https://h.example.com/anything")[0])

    def test_codesign_text_entitlements_and_team_mismatch(self):
        dump = ("Executable=/Users/dev/Build/TokoBunga.app/TokoBunga\n[Dict]\n\t[Key] application-identifier\n"
                "\t[Value]\n\t\t[String] AB12CD34EF.com.contoh.tokobunga\n"
                "\t[Key] com.apple.developer.associated-domains\n\t[Value]\n\t\t[Array]\n"
                "\t\t\t[String] applinks:shop.example.com\n")
        aasa = json.dumps({"applinks": {"details": [{"appIDs": ["ZZ99YY88XX.com.contoh.tokobunga"],
                                                     "components": [{"/": "/*"}]}]}})
        with Temp() as t:
            e = t.write("dump.txt", dump)
            a = t.write("aasa.json", aasa)
            code, res, _ = run_json([e, "shop.example.com=" + a])
        self.assertEqual(code, 1)
        self.assertEqual(res["ios"]["app_id"], "AB12CD34EF.com.contoh.tokobunga")
        f = [x for x in res["findings"] if x["id"] == "app_id_missing"][0]
        self.assertIn("another team ID", f["explanation"])


class CliTests(unittest.TestCase):
    def test_unrecognised_and_missing_input(self):
        code, out, err = run([os.path.join(FX, "not_deeplink.txt")])
        self.assertEqual(code, 2)
        self.assertIn("not recognised", err)
        self.assertEqual(out, "")
        code, _, err = run([os.path.join(FX, "nope.xml")])
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", err)

    def test_markdown_report(self):
        code, out, _ = run(fx("android") + fx("ios"))
        self.assertEqual(code, 1)
        self.assertIn("**Verdict:** Android App Links:", out)
        self.assertIn("iOS Universal Links:", out)
        self.assertIn("## What each URL opens", out)
        self.assertNotIn("Traceback", out)


if __name__ == "__main__":
    unittest.main()
