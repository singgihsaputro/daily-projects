"""Fixtures are real output of the Compose compiler (Kotlin 2.1.21) for a made-up food app."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import compose_stability as cs  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fx(name):
    return os.path.join(FIX, name)


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cs.main(list(args))
    return code, out.getvalue(), err.getvalue()


def run_json(*args):
    code, out, _ = run(*(args + ("--json",)))
    return code, json.loads(out)


def causes(entry):
    return {(c["kind"], c["name"]) for p in entry["params"] for c in p["causes"]}


class WithReports(unittest.TestCase):
    def reports(self, composables, classes=None, module=None, name="app_release"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for suffix, text in (("-composables.txt", composables), ("-classes.txt", classes),
                             ("-module.json", module)):
            if text is not None:
                with open(os.path.join(tmp.name, name + suffix), "w") as fh:
                    fh.write(text)
        return tmp.name


class StrongSkippingOff(unittest.TestCase):
    def setUp(self):
        self.code, self.r = run_json(fx("strong-skipping-off"))
        self.by = {e["name"]: e for e in self.r["cannot_skip"]}

    def test_blocked_composables(self):
        self.assertEqual(self.code, 1)
        self.assertEqual(set(self.by), {
            "HomeScreen", "CartHeader", "MenuList", "MenuRow", "FilterBar", "CourierCard",
            "DeliveryDate", "OrderFooter", "Spacer2", "MenuEventList", "Body"})

    def test_non_restartable_and_value_returning_are_not_reported(self):
        for name in ("Thin", "rememberTotal", "currentLabel", "Wrap"):
            self.assertNotIn(name, self.by)

    def test_nested_causes_are_traced(self):
        self.assertEqual(causes(self.by["OrderFooter"]), {
            ("collection", "List"), ("external", "Money"), ("library", "BigDecimal"),
            ("library", "LocalDate")})

    def test_unused_unstable_parameter_is_ignored(self):
        self.assertEqual([p["name"] for p in self.by["OrderFooter"]["params"]], ["summary"])

    def test_element_type_counts(self):
        self.assertIn(("external", "Money"), causes(self.by["MenuList"]))

    def test_var_class_and_mutable_list(self):
        self.assertEqual(causes(self.by["FilterBar"]), {("var", "FilterUiState")})
        self.assertEqual(causes(self.by["Body"]), {("mutable", "MutableList")})

    def test_opted_out_is_separate(self):
        self.assertEqual(self.r["opted_out"], ["Clock"])

    def test_config_lists_only_library_types(self):
        self.assertEqual(self.r["stability_config"], ["java.math.BigDecimal", "java.time.LocalDate"])

    def test_last_step_frees_everything(self):
        self.assertEqual(self.r["root_causes"][-1]["freed_so_far"], len(self.by))


class StrongSkippingOn(unittest.TestCase):
    def test_only_changeable_objects_are_a_stale_risk(self):
        code, r = run_json(fx("strong-skipping-on"))
        self.assertEqual(code, 1)
        self.assertEqual(r["cannot_skip"], [])
        self.assertEqual(r["stale_ui_risk"], ["FilterBar", "Body"])

    def test_new_objects_at_call_sites(self):
        _, r = run_json(fx("strong-skipping-on"), "--source", fx("source"))
        found = [(f["composable"], f["param"]) for f in r["new_objects_at_call_site"]]
        # remember(), comments, previews and stable parameters are left alone
        self.assertEqual(found, [("MenuList", "items"), ("CartHeader", "state")])
        self.assertTrue(r["new_objects_at_call_site"][0]["where"].endswith("Home.kt:10"))

    def test_list_advice_depends_on_the_mode(self):
        fix = {}
        for name in ("strong-skipping-on", "strong-skipping-off"):
            _, r = run_json(fx(name))
            fix[name] = [c["fix"] for c in r["root_causes"] if c["name"] == "List"][0]
        self.assertTrue(fix["strong-skipping-on"].startswith("Pass the same instance"))
        self.assertTrue(fix["strong-skipping-off"].startswith("Change the type to ImmutableList"))

    def test_source_adds_full_names_and_lines(self):
        _, out, _ = run(fx("strong-skipping-on"), "--source", fx("source"))
        self.assertIn("list id.warungrasa.domain.Money in the stability config", out)
        self.assertIn("Models.kt:11", out)


class AfterTheFix(unittest.TestCase):
    def test_clean_and_fixed_exit_zero(self):
        for name in ("clean", "fixed"):
            code, out, _ = run(fx(name), "--strict")
            self.assertEqual(code, 0, name)
            self.assertIn("Nothing to fix", out)

    def test_trusted_list_blames_the_element_type(self):
        _, r = run_json(fx("list-in-config"))
        self.assertNotIn("List", [c["name"] for c in r["root_causes"]])
        entry = [e for e in r["cannot_skip"] if e["name"] == "MenuList"][0]
        self.assertEqual(causes(entry), {("external", "Money")})


class Baseline(unittest.TestCase):
    def test_worse_same_better(self):
        self.assertEqual(run(fx("strong-skipping-off"), "--baseline", fx("fixed"))[0], 1)
        self.assertEqual(run(fx("strong-skipping-off"), "--baseline", fx("strong-skipping-off"))[0], 0)
        code, r = run_json(fx("fixed"), "--baseline", fx("strong-skipping-off"))
        self.assertEqual((code, r["regressions"]), (0, []))
        self.assertIn("MenuRow", r["improved_or_removed"])

    def test_turning_strong_skipping_off_is_worse(self):
        self.assertEqual(run(fx("strong-skipping-off"), "--baseline", fx("strong-skipping-on"))[0], 1)


class SmallInputs(WithReports):
    LIST = "restartable skippable fun Rows(\n  unstable items: List<String>\n)\n"

    def test_instance_only_is_ok_unless_strict(self):
        folder = self.reports(self.LIST, "")
        self.assertEqual(run(folder)[0], 0)
        self.assertEqual(run(folder, "--strict")[0], 1)

    def test_mode_is_inferred_without_module_json(self):
        self.assertTrue(run_json(self.reports(self.LIST, ""))[1]["modules"][0]["strong"])
        off = self.LIST.replace("skippable ", "")
        self.assertFalse(run_json(self.reports(off, ""))[1]["modules"][0]["strong"])

    def test_existing_objects_are_not_new(self):
        folder = self.reports(self.LIST, "")
        with open(os.path.join(folder, "A.kt"), "w") as fh:
            fh.write("@Composable fun A(x: S) {\n  Rows(x.all.takeIf { it.any() })\n"
                     "  Rows(x.groups.sortedBy { it.size }.first())\n  Rows(x.all.take(3))\n}\n")
        _, r = run_json(folder, "--source", folder)
        self.assertEqual([f["argument"] for f in r["new_objects_at_call_site"]], ["x.all.take(3)"])

    def test_broken_promise(self):
        folder = self.reports("restartable skippable fun A(\n  stable s: S\n)\n",
                              "stable class S {\n  stable var n: Int\n  stable var ok$delegate: MutableState<Int>\n}\n")
        code, r = run_json(folder)
        self.assertEqual(code, 1)
        self.assertEqual(r["promises_to_check"][0]["fields"], ["var n: Int"])

    def test_recursive_class_ends(self):
        folder = self.reports(
            "restartable fun Tree(\n  unstable node: Node\n)\n",
            "unstable class Node {\n  unstable val next: Node?\n  unstable val kids: List<Node>\n"
            "  <runtime stability> = Unstable\n}\n")
        code, r = run_json(folder)
        self.assertEqual(code, 1)
        self.assertEqual(causes(r["cannot_skip"][0]), {("collection", "List")})

    def test_debug_report_is_dropped_when_release_exists(self):
        folder = self.reports(self.LIST, "")
        with open(os.path.join(folder, "app_debug-composables.txt"), "w") as fh:
            fh.write(self.LIST)
        _, r = run_json(folder)
        self.assertEqual([m["name"] for m in r["modules"]], ["app_release"])

    def test_bad_input_is_a_message(self):
        with tempfile.TemporaryDirectory() as empty:
            code, _, err = run(empty)
            self.assertEqual(code, 2)
            self.assertIn("reportsDestination", err)
        code, _, err = run(self.reports("hello\nworld\n"))
        self.assertEqual(code, 2)
        self.assertIn("report format", err)
        self.assertEqual(run("/no/such/folder")[0], 2)

    def test_output_file(self):
        folder = self.reports(self.LIST, "")
        target = os.path.join(folder, "report.md")
        code, out, _ = run(folder, "--output", target)
        self.assertEqual((code, out), (0, ""))
        with open(target) as fh:
            self.assertIn("# Compose stability report", fh.read())


if __name__ == "__main__":
    unittest.main()
