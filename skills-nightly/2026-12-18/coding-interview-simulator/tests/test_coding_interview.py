import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "scripts", "coding_interview.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import coding_interview as ci  # noqa: E402
import problems  # noqa: E402


def run(*args):
    proc = subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def run_json(problem, solution, *extra):
    code, out, err = run("run", problem, os.path.join(FIX, solution), "--json", *extra)
    return code, json.loads(out)


def failed_tags(rep):
    return sorted(t["tag"] for t in rep["tests"] if t["status"] != "pass")


class BankTests(unittest.TestCase):
    def test_reference_solutions_pass_their_own_tests(self):
        for p in problems.PROBLEMS:
            for args in p["examples"] + [t["args"] for t in p["tests"]]:
                expected = p["reference"](*json.loads(json.dumps(args)))
                self.assertTrue(problems.is_correct(p, args, expected, expected), p["id"])

    def test_known_answers(self):
        self.assertEqual(problems.ref_coin_change([1, 3, 4], 6), 2)
        self.assertEqual(problems.ref_trap_rain_water([0, 1, 0, 2, 1, 0, 1, 3, 2, 1, 2, 1]), 6)
        self.assertEqual(problems.ref_merge_intervals([[1, 4], [4, 5]]), [[1, 5]])
        self.assertEqual(problems.ref_min_meeting_rooms([[1, 5], [5, 10]]), 1)
        self.assertFalse(problems.ref_course_schedule(1, [[0, 0]]))
        self.assertEqual(problems.ref_longest_unique_substring("abba"), 2)

    def test_two_sum_generator_has_one_answer_at_the_end(self):
        nums, target = problems.make_input(problems.get("two-sum"), 1000)
        pairs = [(i, j) for i in range(len(nums)) for j in range(i + 1, len(nums)) if nums[i] + nums[j] == target]
        self.assertEqual(pairs, [(998, 999)])


class ClassifierTests(unittest.TestCase):
    def test_complexity_words(self):
        self.assertEqual(ci.complexity_class("1"), problems.SUBLINEAR)
        self.assertEqual(ci.complexity_class("log n"), problems.SUBLINEAR)
        self.assertEqual(ci.complexity_class("n log n"), problems.LINEAR)
        self.assertEqual(ci.complexity_class("V + E"), problems.LINEAR)
        self.assertEqual(ci.complexity_class("m*n"), problems.LINEAR)
        self.assertEqual(ci.complexity_class("n^2"), problems.QUADRATIC)
        self.assertEqual(ci.complexity_class("n²"), problems.QUADRATIC)
        self.assertEqual(ci.complexity_class("2^n"), 3)

    def test_exponent_fit(self):
        linear = [(n, n * 1e-7) for n in (1000, 2000, 4000, 8000)]
        quad = [(n, n * n * 1e-9) for n in (1000, 2000, 4000)]
        self.assertAlmostEqual(ci.fit_exponent(linear), 1.0, places=3)
        self.assertEqual(ci.exponent_class(ci.fit_exponent(quad)), problems.QUADRATIC)
        self.assertIsNone(ci.fit_exponent([(1000, 1e-7), (2000, 2e-7)]))

    def test_transcript_signals(self):
        with open(os.path.join(FIX, "transcript_good.txt"), encoding="utf-8") as fh:
            good = ci.analyse_transcript(ci.parse_transcript(fh.read()))
        self.assertGreaterEqual(len(good["clarifying_questions"]), 2)
        self.assertTrue(good["approach_before_code"] and good["mentioned_brute_force"])
        self.assertEqual(good["stated_complexity"], "O(n)")
        self.assertTrue(good["tested_or_traced"])
        with open(os.path.join(FIX, "transcript_rushed.txt"), encoding="utf-8") as fh:
            rushed = ci.analyse_transcript(ci.parse_transcript(fh.read()))
        self.assertEqual(rushed["clarifying_questions"], [])
        self.assertFalse(rushed["approach_before_code"])
        self.assertFalse(rushed["tested_or_traced"])
        self.assertEqual(rushed["hints_given"], 2)


class RunTests(unittest.TestCase):
    def test_good_solution_is_clean(self):
        code, rep = run_json("two-sum", "two_sum_good.py", "--transcript", os.path.join(FIX, "transcript_good.txt"))
        self.assertEqual(code, 0)
        self.assertEqual(failed_tags(rep), [])
        self.assertEqual(rep["growth"]["status"], "ok")
        self.assertEqual(rep["score"]["band"], "Strong")
        self.assertEqual(rep["score"]["process_points"], 15)

    def test_brute_force_is_too_slow(self):
        code, rep = run_json("two-sum", "two_sum_brute.py")
        self.assertEqual(code, 1)
        self.assertEqual(failed_tags(rep), [])
        self.assertEqual(rep["growth"]["status"], "too slow")
        self.assertLess(rep["growth"]["largest_n"], 128000)

    def test_reusing_an_index_fails_the_hidden_test(self):
        code, rep = run_json("two-sum", "two_sum_reuse_bug.py")
        self.assertEqual(code, 1)
        self.assertIn("no reuse", failed_tags(rep))

    def test_recursive_dfs_crashes_at_scale(self):
        code, rep = run_json("num-islands", "islands_recursive.py")
        self.assertEqual(code, 1)
        self.assertEqual(rep["function"], "Solution.numIslands")
        self.assertEqual(failed_tags(rep), ["deep recursion"])
        self.assertEqual(rep["growth"]["status"], "crashes at scale")
        self.assertTrue(rep["growth"]["recursion"])

    def test_division_fails_on_zeros(self):
        code, rep = run_json("product-except-self", "product_division.py")
        self.assertEqual(code, 1)
        self.assertIn("one zero", failed_tags(rep))
        errors = [t["error"] for t in rep["tests"] if t["status"] == "error"]
        self.assertTrue(all("ZeroDivisionError" in e for e in errors))

    def test_touching_intervals_and_generated_inputs(self):
        code, rep = run_json("merge-intervals", "merge_touching_bug.py")
        self.assertEqual(code, 1)
        self.assertEqual(failed_tags(rep), ["generated inputs", "touching"])
        self.assertIn("first difference", rep["growth"]["wrong_at_scale"]["detail"])

    def test_linear_scan_is_slower_than_log_n(self):
        code, rep = run_json("search-rotated", "search_linear.py", "--claimed", "O(log n)")
        self.assertEqual(code, 1)
        self.assertEqual(failed_tags(rep), [])
        self.assertEqual(rep["growth"]["status"], "slower than expected")
        self.assertIn("You claimed O(log n)", rep["plan"][0])

    def test_infinite_loop_times_out(self):
        code, rep = run_json("valid-parentheses", "infinite_loop.py")
        self.assertEqual(code, 1)
        timeouts = sorted(t["tag"] for t in rep["tests"] if t["status"] == "timeout")
        self.assertEqual(timeouts, ["close on empty stack", "wrong order"])

    def test_files_that_do_not_load(self):
        code, rep = run_json("two-sum", "syntax_error.py")
        self.assertEqual(code, 1)
        self.assertIn("SyntaxError", rep["load_error"])
        code, rep = run_json("two-sum", "wrong_name.py")
        self.assertEqual(code, 1)
        self.assertIn("no function named two_sum", rep["load_error"])

    def test_markdown_report(self):
        code, out, _ = run("run", "two-sum", os.path.join(FIX, "two_sum_reuse_bug.py"))
        self.assertEqual(code, 1)
        self.assertIn("# Coding interview report: Two Sum", out)
        self.assertIn("| no reuse |", out)
        self.assertIn("not a hiring decision", out)


class CliTests(unittest.TestCase):
    def test_bad_input_exits_2(self):
        self.assertEqual(run("run", "no-such-problem", os.path.join(FIX, "two_sum_good.py"))[0], 2)
        self.assertEqual(run("run", "two-sum", os.path.join(FIX, "missing.py"))[0], 2)
        code, _, err = run("run", "two-sum", os.path.join(FIX, "two_sum_good.py"),
                           "--transcript", os.path.join(FIX, "not_transcript.txt"))
        self.assertEqual(code, 2)
        self.assertIn("no candidate lines", err)
        self.assertNotIn("Traceback", err)

    def test_plan_follows_the_job_ad(self):
        code, out, _ = run("plan", "--level", "mid", "--job-ad", os.path.join(FIX, "jobad_backend.txt"), "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertIn("graphs", plan["job_ad_topics"])
        self.assertEqual(plan["problems"][0]["id"], "num-islands")
        self.assertEqual(len({p["id"] for p in plan["problems"]}), 2)

    def test_show_hides_notes_unless_asked(self):
        _, out, _ = run("show", "coin-change")
        self.assertNotIn("Hints", out)
        _, out, _ = run("show", "coin-change", "--interviewer")
        self.assertIn("greedy fails", out)

    def test_starter_file_compiles(self):
        for p in problems.PROBLEMS:
            code, out, _ = run("starter", p["id"])
            self.assertEqual(code, 0)
            compile(out, p["id"], "exec")


if __name__ == "__main__":
    unittest.main()
