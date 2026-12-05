import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "r8_doctor.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import r8_doctor as r8  # noqa: E402


def run(*names, **kw):
    texts = []
    for n in names:
        with open(os.path.join(FIX, n), encoding="utf-8") as f:
            texts.append((n, f.read()))
    return r8.analyze(texts, **kw)


def kinds(r):
    return [f["kind"] for f in r["findings"]]


class MissingClassTest(unittest.TestCase):
    def test_flutter_play_core_is_safe_with_one_rule(self):
        r = run("flutter_play_core.log")
        self.assertEqual(r["verdict"], "R8 stopped on 11 missing classes, all safe to ignore")
        self.assertEqual(r["rules"], ["-dontwarn com.google.android.play.core.**"])
        self.assertEqual({m["library"] for m in r["missing"]}, {"Flutter engine"})
        field_ctx = [m for m in r["missing"] if m["class"].endswith(".SplitInstallManager")][0]
        self.assertEqual(field_ctx["referenced_from"],
                         "io.flutter.embedding.engine.deferredcomponents.PlayStoreDeferredComponentManager")
        self.assertIn("feature-delivery", r["findings"][0]["fix"])

    def test_missing_rules_file_alone(self):
        r = run("missing_rules.txt")
        self.assertEqual(len(r["missing"]), 11)
        self.assertEqual(r["rules"], ["-dontwarn com.google.android.play.core.**"])

    def test_real_problems_are_not_silenced(self):
        r = run("pos_release.log", app_package="com.tokomaju.pos")
        self.assertEqual(r["verdict"], "R8 stopped on 22 missing classes, 16 safe to ignore, 6 need a closer look")
        self.assertEqual(kinds(r), ["missing_safe", "missing_support", "missing_own", "missing_dependency", "missing_jvm"])
        cats = {m["class"]: m["category"] for m in r["missing"]}
        self.assertEqual(cats["io.reactivex.rxjava3.core.Observable"], "dependency")
        self.assertEqual(cats["android.support.v4.content.ContextCompat"], "support")
        self.assertEqual(cats["com.tokomaju.pos.debug.DebugMenuActivity"], "own")
        self.assertEqual(cats["java.beans.Transient"], "jvm")
        joined = "\n".join(r["rules"])
        for unsafe in ("rxjava3", "android.support", "com.tokomaju"):
            self.assertNotIn(unsafe, joined)
        self.assertIn("-dontwarn org.conscrypt.**", r["rules"])
        self.assertIn("-dontwarn org.slf4j.impl.StaticLoggerBinder", r["rules"])

    def test_rule_present_but_not_applied_and_full_mode_off(self):
        r = run("pos_release.log", "proguard-rules.pro", "gradle.properties", app_package="com.tokomaju.pos")
        nap = [f for f in r["findings"] if f["kind"] == "rules_not_applied"][0]
        self.assertEqual(nap["title"], "1 class already has a -dontwarn rule but R8 still reports it")
        self.assertIn("proguardFiles", nap["fix"])
        self.assertIn("full_mode_off", kinds(r))

    def test_proguard_style_warning(self):
        text = ("Warning: okhttp3.internal.platform.ConscryptPlatform: can't find referenced class org.conscrypt.Conscrypt\n"
                "Warning: there were 1 unresolved references to classes or interfaces.\n")
        r = r8.analyze([("build.log", text)])
        self.assertEqual(r["missing"][0]["class"], "org.conscrypt.Conscrypt")
        self.assertEqual(r["missing"][0]["library"], "OkHttp")


class RuntimeTest(unittest.TestCase):
    def test_retrofit_generic_signature(self):
        r = run("crash_retrofit.txt")
        self.assertEqual(kinds(r), ["generic_signature", "obfuscated"])
        self.assertIn("-keep,allowobfuscation,allowshrinking interface retrofit2.Call", r["rules"])
        self.assertIn("-keep,allowobfuscation,allowshrinking class * extends com.google.gson.reflect.TypeToken", r["rules"])
        self.assertEqual(len([x for x in r["rules"] if x.startswith("-keepattributes Signature")]), 1)

    def test_gson_abstract_class_keeps_model_package(self):
        r = run("crash_gson.txt")
        self.assertEqual(r["findings"][0]["kind"], "gson_model")
        self.assertEqual(r["rules"], ["-keep class com.tokomaju.pos.data.model.** { <init>(...); <fields>; }"])

    def test_class_loaded_by_name(self):
        r = run("crash_reflection.txt")
        self.assertEqual(r["findings"][0]["kind"], "reflection")
        self.assertTrue(r["findings"][0]["evidence"].startswith("Caused by: java.lang.ClassNotFoundException"))
        self.assertEqual(r["rules"], ["-keep class com.tokomaju.pos.payment.QrisPaymentProvider { <init>(...); }"])

    def test_no_such_method_constructor(self):
        text = "java.lang.NoSuchMethodException: com.tokomaju.pos.sync.SyncWorker.<init> [class android.content.Context]\n"
        r = r8.analyze([("crash.txt", text)])
        self.assertEqual(r["rules"], ["-keep class com.tokomaju.pos.sync.SyncWorker { <init>(...); }"])


class RulesAuditTest(unittest.TestCase):
    def test_bad_rules(self):
        r = run("bad_rules.pro")
        self.assertEqual(kinds(r), ["dontwarn_all", "ignorewarnings", "keep_everything", "dontobfuscate"])
        self.assertEqual(r["verdict"], "-dontwarn ** silences every missing class")

    def test_normal_rules_file_is_quiet(self):
        r = run("proguard-rules.pro")
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["verdict"], "No R8 problem found")


class CliTest(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def test_exit_codes_and_markdown(self):
        p = self.cli(os.path.join(FIX, "flutter_play_core.log"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("```proguard\n-dontwarn com.google.android.play.core.**\n```", p.stdout)
        self.assertEqual(self.cli(os.path.join(FIX, "proguard-rules.pro")).returncode, 0)
        self.assertEqual(self.cli(os.path.join(FIX, "not_android.txt")).returncode, 2)
        self.assertEqual(self.cli(os.path.join(FIX, "nope.log")).returncode, 2)

    def test_json(self):
        p = self.cli("--json", "--app-package", "com.tokomaju.pos", os.path.join(FIX, "pos_release.log"))
        data = json.loads(p.stdout)
        self.assertEqual(data["summary"]["own"], 1)
        self.assertEqual(data["summary"]["optional"], 10)


if __name__ == "__main__":
    unittest.main()
