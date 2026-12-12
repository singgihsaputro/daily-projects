import gzip
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import gradle_doctor  # noqa: E402


def fx(*names):
    return [os.path.join(FIX, n) for n in names]


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = gradle_doctor.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, (json.loads(out) if out.strip() else None), err


def from_text(text, name="build.log"):
    return gradle_doctor.analyse([(name, gradle_doctor.file_kind(name, text), text)])


def ids(res):
    return [f["id"] for f in res["findings"]]


PROJECT = ["project/build.gradle.kts", "project/gradle-wrapper.properties", "project/gradle.properties",
           "project/libs.versions.toml"]


class EnvironmentTest(unittest.TestCase):
    def test_jdk_and_project_versions(self):
        code, res, _ = run_json(fx("jdk_agp.txt", *PROJECT))
        self.assertEqual(code, 1)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(ids(res)[:3], ["agp_jdk", "compat_agp_gradle", "compat_namespace"])
        self.assertIn("JDK 17", res["findings"][0]["title"])
        self.assertIn("gradle-8.7-bin.zip", res["findings"][1]["fixes"][0])
        self.assertIn("compat_jvm_target", ids(res))
        self.assertIn("compat_jcenter", ids(res))
        heap = [f for f in res["findings"] if f["id"] == "compat_heap"][0]
        self.assertEqual(heap["severity"], "info")
        self.assertTrue(res["versions"]["AGP"].startswith("8.5.2"))
        self.assertTrue(res["versions"]["JDK"].startswith("11"))

    def test_class_file_major_version(self):
        code, res, _ = run_json(fx("class_major.txt", "gradle_version.txt"))
        f = res["findings"][0]
        self.assertEqual(f["id"], "class_major")
        self.assertIn("Gradle 7.5.1 cannot run on Java 21", f["title"])
        self.assertIn("gradle-8.5-bin.zip", " ".join(f["fixes"]))
        self.assertNotIn("cache", ids(res))
        self.assertNotIn("compat_jdk_gradle", ids(res))

    def test_flutter_kotlin_and_ndk(self):
        code, res, _ = run_json(fx("flutter_kotlin_ndk.txt", "flutter_project/settings.gradle"))
        self.assertEqual(res["versions"]["Project"], "Flutter")
        self.assertEqual(ids(res)[:2], ["kotlin_metadata", "ndk_flutter"])
        k = res["findings"][0]
        self.assertIn("2.1.0 or later", k["fixes"][0])
        self.assertIn("1.8.22", k["fixes"][0])
        self.assertIn('ndkVersion = "27.0.12077973"', res["findings"][1]["fixes"][0])
        compile_errors = [f for f in res["findings"] if f["id"] == "compile_errors"][0]
        self.assertEqual(len(compile_errors["evidence"]), 1)
        self.assertIn("setup problems above first", compile_errors["explanation"])


class DependencyTest(unittest.TestCase):
    def test_aar_metadata(self):
        _, res, _ = run_json(fx("aar_metadata.txt"))
        agp, sdk = res["findings"][0], res["findings"][1]
        self.assertEqual(agp["id"], "agp_for_dependency")
        self.assertIn("uses 8.2.2", agp["title"])
        self.assertFalse(agp["title"].endswith(".."))
        self.assertIn("Gradle 8.7", agp["fixes"][0])
        self.assertEqual(sdk["id"], "compile_sdk")
        self.assertIn("compileSdk = 35", sdk["fixes"][0])

    def test_repositories(self):
        _, res, _ = run_json(fx("deps_jcenter.txt"))
        self.assertEqual(ids(res)[:2], ["jcenter", "dep_not_found"])
        dep = res["findings"][1]
        self.assertIn("com.github.tokokita:barcode-scanner:2.1.0", dep["title"])
        self.assertIn("jitpack", dep["fixes"][0])

    def test_manifest(self):
        _, res, _ = run_json(fx("manifest_merger.txt"))
        self.assertEqual(res["versions"]["Project"], "React Native")
        self.assertEqual(ids(res), ["manifest_minsdk", "manifest_exported"])
        self.assertIn("minSdk = 23", res["findings"][0]["fixes"][0])


class ReleaseTest(unittest.TestCase):
    def test_r8_and_signing(self):
        _, res, _ = run_json(fx("rn_release.txt"))
        self.assertEqual(res["failed_tasks"], [":app:minifyReleaseWithR8", ":app:packageRelease"])
        self.assertEqual(ids(res), ["r8_missing", "sign_password"])
        self.assertIn("missing_rules.txt", res["findings"][0]["fixes"][0])

    def test_memory_and_dex(self):
        _, res, _ = run_json(fx("oom_dex.txt"))
        self.assertEqual(ids(res), ["oom", "dex_limit"])
        self.assertIn("-Xmx4g", res["findings"][0]["fixes"][0])


class InlineRulesTest(unittest.TestCase):
    def test_namespace_in_plugin(self):
        res = from_text("* What went wrong:\nA problem occurred configuring project ':image_cropper'.\n> Could not "
                        "create an instance of type com.android.build.api.variant.impl.LibraryVariantBuilderImpl.\n"
                        "   > Namespace not specified. Specify a namespace in the module's build file: "
                        "/Users/rina/.pub-cache/hosted/pub.dev/image_cropper-2.0.3/android/build.gradle. See "
                        "https://d.android.com/r/tools/upgrade-assistant/set-namespace for information.\n"
                        "BUILD FAILED in 3s\n")
        f = res["findings"][0]
        self.assertEqual(f["id"], "namespace")
        self.assertIn(".pub-cache/hosted/pub.dev/image_cropper-2.0.3/android/build.gradle", f["fixes"][0])

    def test_jvm_target_and_signing_file(self):
        res = from_text("Execution failed for task ':app:compileDebugKotlin'.\n> Inconsistent JVM-target "
                        "compatibility detected for tasks 'compileDebugJavaWithJavac' (1.8) and 'compileDebugKotlin' "
                        "(17).\nKeystore file '/home/ci/app/release.jks' not found for signing config 'release'.\n"
                        "BUILD FAILED in 1s\n")
        self.assertEqual(ids(res), ["jvm_target", "sign_missing"])
        self.assertIn("1.8 vs 17", res["findings"][0]["title"])

    def test_install_aapt_and_box_characters(self):
        res = from_text("> Task :app:processDebugResources FAILED\n"
                        "ERROR: /home/dimas/app/src/main/res/layout/activity_kasir.xml:12: AAPT: error: resource "
                        "drawable/ic_struk (aka com.tokokita.pos:drawable/ic_struk) not found.\n"
                        "\u2502 Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: Existing package signatures do not match]"
                        " \u2502\nBUILD FAILED in 5s\n")
        got = {f["id"]: f for f in res["findings"]}
        self.assertIn("ic_struk", got["aapt"]["title"])
        self.assertIn("adb uninstall", got["install"]["fixes"][0])

    def test_unrecognised_failure(self):
        res = from_text("FAILURE: Build failed with an exception.\n\n* What went wrong:\nSomething odd happened in "
                        "the toko plugin.\n\n* Try:\n> Run with --stacktrace\n\nBUILD FAILED in 1s\n")
        self.assertEqual(ids(res), ["unrecognised"])
        self.assertIn("Something odd happened", res["findings"][0]["evidence"][0])

    def test_version_tables(self):
        self.assertEqual(gradle_doctor.min_gradle_for_agp("8.5.2"), "8.7")
        self.assertEqual(gradle_doctor.min_gradle_for_agp("7.4.2"), "7.5")
        self.assertEqual(gradle_doctor.min_gradle_for_agp("8.13.0"), "8.13")
        self.assertEqual(gradle_doctor.min_gradle_for_java(21), "8.5")
        self.assertEqual(gradle_doctor.min_gradle_for_java(17), "7.3")
        self.assertEqual(gradle_doctor.jdk_for_agp("7.4.2"), 11)


class InputTest(unittest.TestCase):
    def test_success_exits_zero(self):
        code, md, _ = run(fx("success.txt"))
        self.assertEqual(code, 0)
        self.assertIn("The build succeeded.", md)

    def test_not_gradle_exits_two(self):
        code, out, err = run(fx("not_gradle.txt"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("No Gradle build output", err)
        code, _, err = run([os.path.join(FIX, "nope.log")])
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", err)

    def test_markdown(self):
        code, md, _ = run(fx("aar_metadata.txt"))
        self.assertEqual(code, 1)
        self.assertIn("# Android build failure report", md)
        self.assertIn("## 1. [error] A library needs Android Gradle plugin 8.6.0", md)

    def test_gzip_and_stdin(self):
        tmp = tempfile.mkdtemp()
        try:
            gz = os.path.join(tmp, "build.log.gz")
            with open(os.path.join(FIX, "rn_release.txt"), "rb") as src, gzip.open(gz, "wb") as dst:
                shutil.copyfileobj(src, dst)
            _, res, _ = run_json([gz])
            self.assertEqual(ids(res)[0], "r8_missing")
        finally:
            shutil.rmtree(tmp)
        with open(os.path.join(FIX, "oom_dex.txt"), "rb") as fh:
            data = fh.read()

        class FakeStdin(object):
            buffer = io.BytesIO(data)
        old = sys.stdin
        sys.stdin = FakeStdin()
        try:
            _, res, _ = run_json(["-"])
        finally:
            sys.stdin = old
        self.assertEqual(ids(res)[0], "oom")


if __name__ == "__main__":
    unittest.main()
