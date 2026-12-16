import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import english_interview as e  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "english_interview.py")


def fx(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def run(*args):
    p = subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True)
    return p.returncode, p.stdout, p.stderr


def one(q, a, info=None):
    return e.score_answer(q, a, info)


class JobAdTests(unittest.TestCase):
    def test_company_role_terms(self):
        info = e.parse_jobad(fx("jobad.txt"))
        self.assertEqual(info["company"], "Harbor Lane Software")
        self.assertEqual(info["role"], "Customer Support Specialist")
        words = [t[1] for t in info["terms"]]
        self.assertIn("tickets", words)
        self.assertNotIn("experience", words)


class PlanTests(unittest.TestCase):
    def test_plan_shape(self):
        p = e.build_plan(fx("jobad.txt"), "general", 8)
        qs = p["questions"]
        self.assertEqual(len(qs), 8)
        self.assertEqual(qs[0]["cat"], "opening")
        self.assertEqual(qs[-1]["cat"], "closing")
        self.assertIn("Harbor Lane Software", json.dumps(qs))
        self.assertNotIn("{company}", json.dumps(qs))

    def test_types_filter_questions(self):
        fresh = [q["id"] for q in e.build_plan(None, "fresh-graduate", 20)["questions"]]
        general = [q["id"] for q in e.build_plan(None, "general", 20)["questions"]]
        self.assertIn("fresh-1", fresh)
        self.assertNotIn("fresh-1", general)

    def test_unknown_type(self):
        with self.assertRaises(e.InputError):
            e.build_plan(None, "astronaut", 5)


class GrammarTests(unittest.TestCase):
    def test_indonesian_patterns_found(self):
        text = ("I am agree. I am graduated from a good school. I have 2 years experience. "
                "We discuss about it and then return back. Many informations are more better.")
        found = [h["fix"] for h in e.grammar_hits(text)]
        self.assertIn("I agree", found)
        self.assertIn("two years of experience", found)
        self.assertEqual(len(found), 7)

    def test_correct_english_has_no_hits(self):
        text = ("I agree. I graduated from a good school. I have two years of experience. "
                "We discussed it and I am interested in working here. I have worked there for three years.")
        self.assertEqual(e.grammar_hits(text), [])

    def test_present_tense_in_past_story(self):
        hits = e.grammar_hits("Last year I make a report for my manager.")
        self.assertEqual(len(hits), 1)
        self.assertIn("past", hits[0]["problem"])


class ScoreTests(unittest.TestCase):
    def test_good_session(self):
        res = e.score_transcript(fx("good.txt"), fx("jobad.txt"))
        self.assertGreaterEqual(res["overall"], 80)
        self.assertEqual(res["high_findings"], 0)
        self.assertEqual(res["recurring_grammar"], [])

    def test_weak_session(self):
        res = e.score_transcript(fx("weak.txt"), fx("jobad.txt"))
        self.assertLess(res["overall"], 65)
        self.assertGreaterEqual(res["high_findings"], 2)
        problems = [r["problem"] for r in res["recurring_grammar"]]
        self.assertTrue(any("missing 'of'" in p for p in problems))

    def test_badmouthing_is_severe(self):
        r = one("Tell me about a time you disagreed with a teammate.",
                "My boss is toxic and lazy so he always disagree with me.")
        self.assertTrue(any(f["severity"] == "high" and "badly" in f["message"] for f in r["findings"]))
        self.assertEqual(r["parts"]["tone"], 0.0)

    def test_star_complete_vs_missing(self):
        q = "Tell me about a time you had a tight deadline."
        full = ("Last year, during my internship, we had five days to finish a report. My task was to collect "
                "data from 12 shops. First, I asked each shop for a file, then I merged them. As a result we "
                "finished one day early and I learned to ask early.")
        r_full = one(q, full)
        self.assertEqual(r_full["star"], {"S": True, "T": True, "A": True, "R": True})
        r_none = one(q, "I think deadlines are important for every company and everybody should respect them.")
        self.assertFalse(r_none["star"]["S"])
        self.assertTrue(any("STAR is incomplete" in f["message"] for f in r_none["findings"]))

    def test_translation_pause_and_apology(self):
        r = one("Tell me about yourself.",
                "Sorry my English is not good. I work in, how to say, logistics, and I like it because it is stable.")
        msgs = " ".join(f["message"] for f in r["findings"])
        self.assertIn("apologise", msgs)
        self.assertIn("search for a word", msgs)

    def test_mostly_indonesian_answer(self):
        r = one("Tell me about yourself.",
                "Saya lulusan teknik dan saya tidak punya pengalaman kerja karena saya baru lulus dan jadi saya mau belajar.")
        self.assertTrue(any(f["severity"] == "high" and "Indonesian" in f["message"] for f in r["findings"]))

    def test_salary_range_ok_and_anything_not(self):
        q = "What are your salary expectations?"
        ok = one(q, "Based on my research I am looking for 6 to 7 million rupiah and I am open to discuss.")
        bad = one(q, "Anything is fine for me.")
        self.assertFalse(any("Anything" in f["message"] for f in ok["findings"]))
        self.assertTrue(any("Anything" in f["message"] for f in bad["findings"]))

    def test_closing_without_question(self):
        r = one("Do you have any questions for us?", "No, that's all. Thank you.")
        self.assertTrue(any("No question asked" in f["message"] for f in r["findings"]))

    def test_empty_answer_scores_zero(self):
        r = one("Tell me about yourself.", "")
        self.assertEqual(r["score"], 0)


class TranscriptTests(unittest.TestCase):
    def test_not_a_transcript(self):
        with self.assertRaises(e.InputError):
            e.parse_transcript(fx("not_transcript.txt"))

    def test_multiline_answer(self):
        pairs = e.parse_transcript("Q: One?\nA: First line\nsecond line\nQ: Two?\nA: Yes.")
        self.assertEqual(pairs[0][1], "First line second line")
        self.assertEqual(len(pairs), 2)


class CliTests(unittest.TestCase):
    def test_exit_codes(self):
        code, out, _ = run("score", os.path.join(FIX, "good.txt"), "--jobad", os.path.join(FIX, "jobad.txt"))
        self.assertEqual(code, 0)
        self.assertIn("Interview ready", out)
        code, out, _ = run("score", os.path.join(FIX, "weak.txt"), "--jobad", os.path.join(FIX, "jobad.txt"))
        self.assertEqual(code, 1)
        code, _, err = run("score", os.path.join(FIX, "not_transcript.txt"))
        self.assertEqual(code, 2)
        self.assertIn("Transcript not recognised", err)
        self.assertNotIn("Traceback", err)
        code, _, err = run("score", os.path.join(FIX, "missing.txt"))
        self.assertEqual(code, 2)

    def test_json_and_plan(self):
        code, out, _ = run("score", os.path.join(FIX, "good.txt"), "--json")
        self.assertEqual(code, 0)
        self.assertIn("overall", json.loads(out))
        code, out, _ = run("plan", "--jobad", os.path.join(FIX, "jobad.txt"), "--type", "remote", "--n", "5")
        self.assertEqual(code, 0)
        self.assertIn("Sentence starter", out)


if __name__ == "__main__":
    unittest.main()
