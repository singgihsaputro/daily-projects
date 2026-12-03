import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "peer_conflicts.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import peer_conflicts as pc  # noqa: E402


def read(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


PKG = json.loads(read("package.json"))


class PeerConflictsTest(unittest.TestCase):
    def test_semver_ranges(self):
        cases = [("18.3.1", "^16.8.5 || ^17.0.0", False), ("17.0.2", "^16.8.5 || ^17.0.0", True),
                 ("9.14.0", "^8.0.0", False), ("0.2.5", "^0.2.0", True), ("0.3.0", "^0.2.0", False),
                 ("4.9.5", "^3.2.1 || ^4", True), ("5.0.0", "^3.2.1 || ^4", False), ("1.2.3", ">=1 <2", True),
                 ("2.0.0", "1.x", False), ("1.4.0", "~1.3.0", False), ("1.3.9", "~1.3.0", True),
                 ("2.5.0", "1.0.0 - 2.9.9", True)]
        for v, r, want in cases:
            self.assertEqual(pc.satisfies(v, r), want, (v, r))
        self.assertEqual(pc.majors_allowed("^16.8.5 || ^17.0.0"), "16, 17")

    def test_npm10_eresolve(self):
        r = pc.analyze(read("npm10_eresolve.txt"), PKG)
        self.assertEqual(r["tool"], "npm")
        [g] = r["conflicts"]
        self.assertEqual(g["required_by"], "react-beautiful-dnd@13.1.1")
        self.assertEqual(g["peers"][0], {"peer": "react", "wanted": "^16.8.5 || ^17.0.0", "found": "18.3.1",
                                         "kind": "peer", "satisfies": False, "majors": "16, 17"})
        self.assertTrue(g["direct_dependency"])
        self.assertIn("@hello-pangea/dnd", g["options"][0]["text"])

    def test_npm8_optional_peer_uses_conflicting_line_and_known_fix(self):
        [g] = pc.analyze(read("npm8_could_not_resolve.txt"), PKG)["conflicts"]
        self.assertEqual(g["severity"], "low")
        self.assertEqual(g["peers"][0]["found"], "18.3.3")
        self.assertIn("renderHook", g["options"][0]["text"])

    def test_pnpm_groups_peers_per_package(self):
        r = pc.analyze(read("pnpm_unmet.txt"), PKG)
        self.assertEqual(r["tool"], "pnpm")
        self.assertEqual(r["peer_mismatches"], 3)
        self.assertEqual([g["required_by"] for g in r["conflicts"]], ["react-beautiful-dnd@13.1.1", "eslint-plugin-kasir@2.1.0"])
        override = json.loads(r["conflicts"][0]["options"][-1]["snippet"])
        self.assertEqual(override, {"overrides": {"react-beautiful-dnd": {"react": "$react", "react-dom": "$react-dom"}}})
        eslint = r["conflicts"][1]
        self.assertFalse(eslint["direct_dependency"])
        self.assertIn("flat config", eslint["options"][0]["text"])
        # eslint isn't a root dependency, so the override pins the version found instead of "$eslint".
        self.assertIn('"eslint": "9.14.0"', eslint["options"][-1]["snippet"])

    def test_yarn_berry(self):
        r = pc.analyze(read("yarn_berry.txt"))
        self.assertEqual(r["tool"], "yarn")
        self.assertEqual(r["conflicts"][0]["peers"][0]["found"], "18.3.1")

    def test_clean_install_has_nothing(self):
        self.assertEqual(pc.analyze(read("clean_install.txt")), {"tool": None, "conflicts": [], "peer_mismatches": 0})

    def test_cli(self):
        def run(*a):
            return subprocess.run([sys.executable, SCRIPT] + list(a), capture_output=True, text=True)
        p = run(os.path.join(FIX, "npm10_eresolve.txt"), "--package-json", os.path.join(FIX, "package.json"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("## 1. react-beautiful-dnd@13.1.1", p.stdout)
        self.assertIn("Last resort for all of them", p.stdout)
        self.assertEqual(run(os.path.join(FIX, "clean_install.txt")).returncode, 2)
        self.assertIn('"tool": "npm"', run(os.path.join(FIX, "npm10_eresolve.txt"), "--json").stdout)


if __name__ == "__main__":
    unittest.main()
