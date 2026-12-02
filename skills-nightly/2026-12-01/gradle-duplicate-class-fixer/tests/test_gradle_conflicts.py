import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import gradle_conflicts as gc  # noqa: E402


def read(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


class GradleConflictsTest(unittest.TestCase):
    def setUp(self):
        self.r = gc.analyze(read("build.txt"), read("deps.txt"))
        self.by_cause = {c["cause"]: c for c in self.r["conflicts"]}

    def test_groups_duplicates_by_module_pair(self):
        self.assertEqual(self.r["duplicate_classes"], 9)
        # jdk7 and jdk8 halves merge into one Kotlin entry; then Guava, Lifecycle, okio vs the SDK
        self.assertEqual([c["cause"] for c in self.r["conflicts"]],
                         ["Kotlin stdlib jdk7/jdk8 split", "Guava and listenablefuture",
                          "AndroidX artifacts at different versions", "Two libraries ship the same classes"])

    def test_kotlin_stdlib_split_uses_the_bom_at_the_stdlib_version(self):
        c = self.by_cause["Kotlin stdlib jdk7/jdk8 split"]
        self.assertEqual(c["class_count"], 4)
        self.assertIn("org.jetbrains.kotlin:kotlin-stdlib-jdk7:1.6.21", c["modules"])
        self.assertEqual(c["fixes"][1]["lang"], "groovy")
        self.assertIn('platform("org.jetbrains.kotlin:kotlin-bom:1.9.22")', c["fixes"][0]["code"])
        self.assertIn("com.legacy:charts:1.3.0 → org.jetbrains.kotlin:kotlin-stdlib-jdk8:1.6.21",
                      c["pulled_in_by"]["org.jetbrains.kotlin:kotlin-stdlib-jdk8:1.6.21"][0])

    def test_guava_listenablefuture(self):
        c = self.by_cause["Guava and listenablefuture"]
        self.assertIn("9999.0-empty-to-avoid-conflict-with-guava", c["fixes"][0]["code"])
        chains = c["pulled_in_by"]["com.google.guava:listenablefuture:1.0"]
        self.assertEqual(chains, ["androidx.work:work-runtime:2.8.1 → com.google.guava:listenablefuture:1.0"])

    def test_androidx_split_declares_the_old_artifact_at_the_new_version(self):
        c = self.by_cause["AndroidX artifacts at different versions"]
        self.assertEqual(c["fixes"][0]["code"],
                         'dependencies {\n    implementation("androidx.lifecycle:lifecycle-common-java8:2.6.1")\n}')

    def test_unknown_pair_gets_an_exclude_from_the_top_level_dependency(self):
        c = self.by_cause["Two libraries ship the same classes"]
        self.assertEqual(c["class_count"], 2)
        codes = "\n".join(f["code"] for f in c["fixes"])
        self.assertIn('exclude(group = "com.squareup.okio", module = "okio-jvm")', codes)
        self.assertIn('implementation("com.acme:payments-sdk:2.4.0")', codes)

    def test_d8_paths_bouncycastle_and_local_jar(self):
        r = gc.analyze(read("d8.txt"))
        causes = [c["cause"] for c in r["conflicts"]]
        self.assertIn("Bouncy Castle jdk15on next to jdk18on", causes)
        self.assertIn("A local jar duplicates a dependency", causes)
        bc = next(c for c in r["conflicts"] if c["cause"].startswith("Bouncy"))
        self.assertIn("org.bouncycastle:bcprov-jdk15on:1.70", bc["modules"])
        self.assertIn('module = "bcprov-jdk15on"', bc["fixes"][0]["code"])
        jar = next(c for c in r["conflicts"] if c["cause"].startswith("A local jar"))
        self.assertIn('exclude("vendor-utils.jar")', jar["fixes"][0]["code"])
        self.assertTrue(jar["fixes"][1]["title"].startswith("Or keep the jar and exclude com.vendor:utils"))
        self.assertTrue(any("--deps" in w for w in r["warnings"]))

    def test_resolved_versions_in_chains(self):
        tree = gc.parse_tree(read("deps.txt"))
        chains = gc.pulled_in_by(tree, "org.jetbrains.kotlin:kotlin-stdlib:1.9.22")
        self.assertIn("androidx.core:core-ktx:1.12.0 → org.jetbrains.kotlin:kotlin-stdlib:1.9.22", chains)

    def test_nothing_found(self):
        r = gc.analyze("BUILD SUCCESSFUL in 4s\n")
        self.assertEqual(r["conflicts"], [])
        self.assertTrue(r["warnings"])

    def test_cli_exit_code_and_markdown(self):
        script = os.path.join(HERE, "..", "scripts", "gradle_conflicts.py")
        p = subprocess.run([sys.executable, script, os.path.join(HERE, "fixtures", "build.txt"),
                            "--deps", os.path.join(HERE, "fixtures", "deps.txt")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)  # conflicts found: non-zero, usable in CI
        self.assertIn("## 1. Kotlin stdlib jdk7/jdk8 split", p.stdout)


if __name__ == "__main__":
    unittest.main()
