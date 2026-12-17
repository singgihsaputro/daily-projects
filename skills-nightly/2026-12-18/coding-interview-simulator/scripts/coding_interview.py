#!/usr/bin/env python3
"""Coding interview simulator: plan a session, show problems, and score a solution.

  list                         the problem bank
  plan --level mid [--job-ad jobad.txt] [--count 2]
  show PROBLEM [--interviewer]  the statement (and the interviewer's notes)
  starter PROBLEM               a Python file to start from
  run PROBLEM solution.py [--transcript t.txt] [--claimed "O(n)"] [--json]

`run` executes the candidate's Python solution in a separate process against the
examples and hidden edge-case tests, times it on growing inputs to estimate how
it scales, reads the interview transcript for process signals and prints a
scored report. Exit codes: 0 all tests pass at the expected efficiency,
1 something failed, 2 input not recognised. Standard library only, no network.
"""

import argparse
import json
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import problems  # noqa: E402

TESTS_TIMEOUT = 8
ONE_TEST_TIMEOUT = 3
GROWTH_TIMEOUT = 40
MIN_FIT_SECONDS = 5e-5
TOO_FAST = 1e-4

LEVEL_SLOTS = {
    "junior": ["easy", "medium"],
    "mid": ["medium", "medium"],
    "senior": ["medium", "hard"],
}

TOPIC_WORDS = {
    "hashing": ["cache", "caching", "lookup", "dedup", "deduplication", "backend", "api", "redis", "index"],
    "graphs": ["graph", "network", "routing", "maps", "dependency", "dependencies", "microservice",
               "microservices", "build system", "workflow", "social"],
    "intervals": ["schedule", "scheduling", "calendar", "booking", "reservation", "shift", "logistics",
                  "time slot", "time slots"],
    "dynamic programming": ["optimization", "optimisation", "pricing", "payment", "payments", "billing",
                            "fintech", "inventory"],
    "strings": ["text", "parsing", "parser", "search", "nlp", "log", "logs", "compiler", "editor"],
    "binary search": ["database", "storage", "large-scale", "high-traffic", "latency", "performance"],
    "grids": ["game", "image", "geospatial", "gis", "robotics"],
    "arrays": ["data", "analytics", "metrics", "streaming", "sensor", "trading"],
}

CANDIDATE_LABELS = {"candidate", "me", "you", "c", "a", "kandidat", "answer", "applicant"}
INTERVIEWER_LABELS = {"interviewer", "i", "q", "question", "agent", "claude", "assistant", "pewawancara"}

CODE_START = re.compile(r"```|\bdef \w+\(|let me (?:code|write|implement)|start (?:coding|writing)|"
                        r"writes? (?:the|some) code|i'?ll (?:code|write|implement)", re.I)
APPROACH = re.compile(r"\b(?:approach|idea is|brute[- ]force|naive|i'?ll use|i will use|we can use|i would use|"
                      r"hash ?map|dictionary|\bdict\b|set\b|two pointers?|sliding window|sort(?:ing|ed)?|heap|stack|"
                      r"queue|bfs|dfs|breadth|depth[- ]first|binary search|dynamic programming|\bdp\b|"
                      r"memo|prefix|topological|union[- ]find)", re.I)
EDGE = re.compile(r"\b(?:empty|edge cases?|corner cases?|null|none|single|one element|duplicates?|negative|"
                  r"zeros?|overflow|no solution|not found|cycle|recursion limit)\b", re.I)
TESTED = re.compile(r"\b(?:trace|tracing|walk(?:ing)? through|dry[- ]run|let me test|test (?:it|this|with)|"
                    r"run through|check (?:it )?with|step through|on the example|with the example)\b", re.I)
BIG_O = re.compile(r"\bO\(\s*([^)]{1,30})\)")
WORD_CLASS = [
    (re.compile(r"\b(?:constant|logarithmic|log n)\s+time\b", re.I), problems.SUBLINEAR),
    (re.compile(r"\b(?:linear|n log n)\s+time\b", re.I), problems.LINEAR),
    (re.compile(r"\bquadratic\b", re.I), problems.QUADRATIC),
]


class InputError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def complexity_class(text):
    """Map 'O(n log n)', 'n^2', 'O(V+E)' and friends to a growth class."""
    t = text.lower().replace(" ", "").replace("²", "^2").replace("³", "^3")
    if re.search(r"\d\^n|2\*\*n|n!", t):
        return 3
    if re.search(r"\^3|n\*n\*n", t):
        return 3
    if re.search(r"\^2|n\*n|n\*\*2", t):
        return problems.QUADRATIC
    stripped = re.sub(r"log\w*\(?\w*\)?", "", t).strip("()*+ ")
    if t in ("1", "c") or (stripped == "" and "log" in t):
        return problems.SUBLINEAR
    return problems.LINEAR


def fit_exponent(points):
    pts = [(n, s) for n, s in points if s >= MIN_FIT_SECONDS]
    if len(pts) < 2:
        return None
    xs = [math.log(n) for n, _ in pts]
    ys = [math.log(s) for _, s in pts]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def exponent_class(exp):
    if exp < 0.45:
        return problems.SUBLINEAR
    if exp < 1.75:
        return problems.LINEAR
    if exp < 2.5:
        return problems.QUADRATIC
    return 3


def need_problem(pid):
    p = problems.get(pid)
    if not p:
        raise InputError("unknown problem '%s'. Run `list` to see the ids." % pid)
    return p


# ---------------------------------------------------------------- running

def harness(mode, pid, solution, timeout, only=None):
    cmd = [sys.executable, "-I", os.path.join(HERE, "harness.py"), mode, pid, solution]
    if only is not None:
        cmd.append(str(only))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                            cwd=os.path.dirname(os.path.abspath(solution)))
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        timed_out = True
    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    crashed = (not timed_out and proc.returncode not in (0, None)
               and not any(e.get("event") in ("test", "growth", "load_error") for e in events[-1:]))
    return events, timed_out, crashed, err.strip().splitlines()[-1:] if err.strip() else []


def run_tests(problem, solution):
    total = len(problem["examples"]) + len(problem["tests"])
    results = {}
    load_error, name = None, None
    pending = list(range(total))
    first = True
    while pending:
        only = None if first else pending[0]
        timeout = TESTS_TIMEOUT if first else ONE_TEST_TIMEOUT
        events, timed_out, crashed, err = harness("tests", problem["id"], solution, timeout, only)
        current = None
        for e in events:
            if e["event"] == "load_error":
                load_error = e["error"]
            elif e["event"] == "loaded":
                name = e["name"]
            elif e["event"] == "start":
                current = e["index"]
            elif e["event"] == "test":
                results[e["index"]] = e
                current = None
        if load_error:
            break
        if (timed_out or crashed) and current is not None:
            case = (problem["examples"] + [t["args"] for t in problem["tests"]])[current]
            n_ex = len(problem["examples"])
            tag = ("example %d" % (current + 1)) if current < n_ex else problem["tests"][current - n_ex]["tag"]
            results[current] = {"index": current, "tag": tag, "input": _short(case),
                                "expected": _short(problem["reference"](*json.loads(json.dumps(case)))),
                                "status": "timeout" if timed_out else "error",
                                "error": ("no answer within %d s (infinite loop?)" % timeout) if timed_out
                                else "the process crashed: %s" % (err[0] if err else "no message")}
        pending = [i for i in range(total) if i not in results]
        if first and pending and not (timed_out or crashed):
            break
        first = False
    return [results[i] for i in sorted(results)], load_error, name


def run_growth(problem, solution):
    events, timed_out, crashed, err = harness("growth", problem["id"], solution, GROWTH_TIMEOUT)
    points, issue, started, wrong = [], None, None, None
    for e in events:
        if e["event"] == "start":
            started = e["n"]
        elif e["event"] == "wrong":
            wrong = e
        elif e["event"] == "growth":
            started = None
            if e["status"] in ("ok", "slow"):
                points.append((e["n"], e["seconds"]))
                if e["status"] == "slow":
                    issue = {"kind": "slow", "n": e["n"], "seconds": e["seconds"]}
            else:
                issue = dict(e, kind=e["status"])
    if issue is None and started is not None:
        issue = {"kind": "slow" if timed_out else "error", "n": started,
                 "error": "" if timed_out else "the process crashed: %s" % (err[0] if err else "no message")}
    return points, issue, wrong


def growth_verdict(problem, points, issue, wrong=None):
    sizes = problems.sizes_for(problem)
    word = problem.get("size_word", "n")
    exp = fit_exponent(points)
    measured = exponent_class(exp) if exp is not None else None
    v = {"exponent": None if exp is None else round(exp, 2), "measured_class": measured,
         "expected_class": problem["expected_class"], "largest_n": points[-1][0] if points else None,
         "target_n": sizes[-1], "points": [[n, s] for n, s in points], "size_word": word}
    if issue and issue["kind"] == "slow":
        if exp is None or measured <= problem["expected_class"]:
            measured = max(problem["expected_class"] + 1, measured or 0)
            v["measured_class"] = measured
        secs = issue.get("seconds")
        took = "took %.2f s" % secs if secs else "did not finish in %d s" % GROWTH_TIMEOUT
        grows = " Run time grows like %s^%.1f." % (word, exp) if exp is not None else ""
        v.update(status="too slow", text="One call %s at %s = %d; the target is %s = %d.%s Expected %s."
                 % (took, word, issue["n"], word, sizes[-1], grows, problem["expected"]))
    elif issue:
        rec = issue.get("recursion")
        v.update(status="crashes at scale", recursion=bool(rec),
                 text="%s at %s = %d.%s" % (issue.get("error") or "Crash", word, issue["n"],
                                            " Python's recursion limit is about 1,000 frames: use an explicit "
                                            "stack, a queue or a bottom-up loop." if rec else ""))
    elif points and points[-1][1] < TOO_FAST:
        v.update(status="ok", measured_class=min(problem["expected_class"], measured or 0),
                 text="Finished every size up to %s = %d in under 0.1 ms per call." % (word, sizes[-1]))
    elif measured is not None and measured > problem["expected_class"]:
        v.update(status="slower than expected",
                 text="Run time grows like %s^%.1f (%s); expected %s." % (word, exp, problems.CLASS_NAMES[measured],
                                                                       problem["expected"]))
    else:
        v.update(status="ok", text="Run time grows like %s^%.1f up to %s = %d: matches %s."
                 % (word, exp if exp is not None else 1.0, word, sizes[-1], problem["expected"]))
    if wrong:
        v["wrong_at_scale"] = {"n": wrong["n"], "detail": wrong["detail"]}
    return v


# ---------------------------------------------------------------- transcript

def parse_transcript(text):
    turns, speaker = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^\**([A-Za-z ]{1,20})\**\s*[:>]\s*(.*)$", line)
        label = m.group(1).strip().lower() if m else None
        if label in CANDIDATE_LABELS:
            speaker = "candidate"
            turns.append([speaker, m.group(2)])
        elif label in INTERVIEWER_LABELS:
            speaker = "interviewer"
            turns.append([speaker, m.group(2)])
        elif turns:
            turns[-1][1] += "\n" + line
    if not any(s == "candidate" for s, _ in turns):
        raise InputError("the transcript has no candidate lines. Start them with 'Candidate:' "
                         "and the interviewer's with 'Interviewer:'.")
    return turns


def analyse_transcript(turns, claimed=None):
    cand = [t for s, t in turns if s == "candidate"]
    code_at = next((i for i, t in enumerate(cand) if CODE_START.search(t)), len(cand))
    before = cand[:code_at] if code_at else []
    allc = "\n".join(cand)
    questions = [q.strip() for t in (before or cand[:1]) for q in re.findall(r"[^.?!\n]*\?", t) if len(q.strip()) > 3]
    approach = any(APPROACH.search(t) for t in before)
    brute = bool(re.search(r"brute[- ]force|naive", "\n".join(before), re.I))
    stated = claimed
    if not stated:
        found = BIG_O.findall(allc)
        if found:
            stated = "O(%s)" % found[-1].strip()
        else:
            for rx, cls in WORD_CLASS:
                if rx.search(allc):
                    stated = {0: "O(log n)", 1: "O(n)", 2: "O(n^2)"}[cls]
    edges = sorted({m.lower() for m in EDGE.findall(allc)})
    tested = bool(TESTED.search("\n".join(cand[code_at:] if code_at < len(cand) else cand)))
    hints = sum(1 for s, t in turns if s == "interviewer" and re.search(r"\bhint\b", t, re.I))
    words = sum(len(t.split()) for t in cand)
    return {"clarifying_questions": questions[:5], "approach_before_code": approach, "mentioned_brute_force": brute,
            "code_started_turn": code_at + 1 if code_at < len(cand) else None, "stated_complexity": stated,
            "edge_cases_mentioned": edges, "tested_or_traced": tested, "hints_given": hints,
            "candidate_words": words}


# ---------------------------------------------------------------- scoring

ADVICE = {
    "empty": "Handle the empty input first (return 0, [], -1 or True as the problem says).",
    "deep recursion": "The recursion goes deeper than Python's limit (about 1,000 frames). Use an explicit stack, "
                      "a queue or a bottom-up loop.",
    "touching": "Use <= when comparing an interval's start with the previous end.",
    "greedy fails": "Taking the largest coin first is not always optimal; use dynamic programming.",
    "left edge must not move back": "Move the window's left edge with max(left, last_seen + 1).",
    "two zeros": "Zeros break the division trick; build products from the left and the right instead.",
    "one zero": "Zeros break the division trick; build products from the left and the right instead.",
    "close on empty stack": "Check that the stack is not empty before popping.",
    "unclosed": "At the end, the stack must be empty.",
    "self loop": "A course that requires itself is a cycle.",
}


def score(tests, load_error, growth, process):
    total = len(tests) or 1
    passed = sum(1 for t in tests if t["status"] == "pass") if not load_error else 0
    correctness = 60.0 * passed / total
    eff_points = {"ok": 25, "slower than expected": 10}.get(growth["status"], 0) if growth else 0
    result = {"tests_passed": passed, "tests_total": total, "correctness_points": round(correctness, 1),
              "efficiency_points": eff_points}
    raw = correctness + eff_points
    if process is not None:
        p = 0
        p += 3 if process["clarifying_questions"] else 0
        p += 3 if process["approach_before_code"] else 0
        stated = process["stated_complexity"]
        if stated:
            ok = growth and growth.get("measured_class") is not None and \
                complexity_class(stated.strip("O()")) == growth["measured_class"]
            p += 3 if ok else 1
        p += 3 if process["edge_cases_mentioned"] else 0
        p += 3 if process["tested_or_traced"] else 0
        result["process_points"] = p
        raw += p
        result["score"] = round(raw)
    else:
        result["process_points"] = None
        result["score"] = round(raw / 85.0 * 100)
    clean = not load_error and passed == total and growth and growth["status"] == "ok"
    result["all_clear"] = bool(clean)
    if clean and result["score"] >= 85:
        result["band"] = "Strong"
    elif result["score"] >= 60:
        result["band"] = "Mixed"
    else:
        result["band"] = "Needs work"
    return result


def practice_plan(problem, tests, load_error, growth, process):
    plan = []
    if load_error:
        plan.append("Get the file to load: %s" % load_error)
    failed = [t for t in tests if t["status"] != "pass"]
    tags = [t["tag"] for t in failed if not t["tag"].startswith("example") and t["tag"] != "generated inputs"]
    if tags:
        plan.append("Before coding, list the edge cases out loud. Missed here: %s." % ", ".join(sorted(set(tags))))
    elif failed:
        plan.append("Trace the examples by hand before running anything: the given examples fail.")
    if growth and growth.get("recursion"):
        plan.append("Rewrite the recursion as a loop with an explicit stack or queue, then test the largest "
                    "input size from the constraints.")
    elif growth and growth["status"] == "crashes at scale":
        plan.append("Run your code on the largest input from the constraints before calling it done.")
    elif growth and growth["status"] != "ok":
        plan.append("Practise turning the brute force into %s: say the bottleneck, then pick the data "
                    "structure that removes it." % problem["expected"])
    if growth and growth.get("wrong_at_scale"):
        plan.append("Compare your function with a simple brute force on many random small inputs to find the "
                    "case that breaks it.")
    if process is not None:
        if not process["clarifying_questions"]:
            plan.append("Ask at least two clarifying questions (input size, empty input, duplicates) before "
                        "designing anything.")
        if not process["approach_before_code"]:
            plan.append("Explain the approach and get a nod before writing code.")
        if not process["stated_complexity"]:
            plan.append("State time and space complexity at the end without being asked.")
        if not process["tested_or_traced"]:
            plan.append("Trace your code on a small example, line by line, before saying you are done.")
        if process["hints_given"] >= 2:
            plan.append("You needed %d hints: redo this problem tomorrow without help." % process["hints_given"])
    if not plan:
        plan.append("Move up a level: try a harder problem from `plan` and the follow-up questions for this one.")
    return plan[:5]


# ---------------------------------------------------------------- output

def _short(value, limit=160):
    text = repr(value)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def render_run(rep):
    p = rep["problem"]
    s = rep["score"]
    out = ["# Coding interview report: %s (%s)" % (p["title"], p["difficulty"]), ""]
    out.append("**Score %d/100, %s.** Tests passed: %d of %d. Efficiency: %s. Practice feedback only, not a "
               "hiring decision." % (s["score"], s["band"], s["tests_passed"], s["tests_total"],
                                     rep["growth"]["status"] if rep["growth"] else "not measured"))
    out.append("")
    if rep["load_error"]:
        out += ["## The solution did not load", "", "- " + rep["load_error"], ""]
    else:
        out.append("Function under test: `%s`" % rep["function"])
        out.append("")
        out += ["## Correctness (%s / 60)" % s["correctness_points"], ""]
        failed = [t for t in rep["tests"] if t["status"] != "pass"]
        if not failed:
            out.append("All %d tests pass, including the hidden edge cases." % s["tests_total"])
        else:
            out += ["| # | Case | Result | Input | Expected | Got |", "|---|---|---|---|---|---|"]
            for t in failed:
                got = t.get("got") or t.get("error", "")
                out.append("| %d | %s | %s | `%s` | `%s` | %s |" % (
                    t["index"] + 1, t["tag"], t["status"], t["input"].replace("|", "\\|"),
                    t["expected"].replace("|", "\\|"), ("`%s`" % got.replace("|", "\\|")) if t.get("got") else got))
            advice = []
            for t in failed:
                a = ADVICE.get(t["tag"])
                if t.get("recursion"):
                    a = ADVICE["deep recursion"]
                if "ZeroDivisionError" in t.get("error", ""):
                    a = ADVICE["one zero"]
                if a and a not in advice:
                    advice.append(a)
            if advice:
                out.append("")
                out += ["- " + a for a in advice]
            passed = [t["tag"] for t in rep["tests"] if t["status"] == "pass" and not t["tag"].startswith("example")]
            if passed:
                out += ["", "Passed: %s." % ", ".join(passed)]
        out.append("")
        g = rep["growth"]
        out += ["## Efficiency (%d / 25)" % s["efficiency_points"], "", g["text"]]
        if g["points"]:
            out += ["", "| %s | time per call |" % g["size_word"], "|---|---|"]
            for n, sec in g["points"]:
                out.append("| %d | %s |" % (n, _fmt_time(sec)))
        out.append("")
    pr = rep["process"]
    if pr is not None:
        out += ["## Process (%d / 15)" % s["process_points"], ""]
        q = pr["clarifying_questions"]
        out.append("- Clarifying questions: %s" % ("; ".join('"%s"' % x for x in q[:3]) if q else "none asked"))
        out.append("- Approach explained before coding: %s%s" % ("yes" if pr["approach_before_code"] else "no",
                                                                 " (started from a brute force)" if pr["mentioned_brute_force"] else ""))
        st = pr["stated_complexity"]
        g = rep["growth"]
        if st and g and g.get("measured_class") is not None:
            same = complexity_class(st.strip("O()")) == g["measured_class"]
            out.append("- Complexity stated: %s; measured: %s%s" % (st, problems.CLASS_NAMES[g["measured_class"]],
                                                                 "" if same else " (does not match)"))
        else:
            out.append("- Complexity stated: %s" % (st or "no"))
        out.append("- Edge cases mentioned: %s" % (", ".join(pr["edge_cases_mentioned"]) or "none"))
        out.append("- Tested or traced the code: %s" % ("yes" if pr["tested_or_traced"] else "no"))
        out.append("- Hints given: %d" % pr["hints_given"])
        out.append("")
    out += ["## Practice plan", ""] + ["%d. %s" % (i + 1, x) for i, x in enumerate(rep["plan"])]
    out += ["", "_The tests are a fixed set and the timing is measured on this machine; a pass does not prove the "
                "code correct for every input._"]
    return "\n".join(out) + "\n"


def _fmt_time(sec):
    if sec < 1e-3:
        return "%.0f µs" % (sec * 1e6)
    if sec < 1:
        return "%.1f ms" % (sec * 1e3)
    return "%.2f s" % sec


# ---------------------------------------------------------------- commands

def cmd_run(args):
    problem = need_problem(args.problem)
    if not os.path.isfile(args.solution):
        raise InputError("solution file not found: %s" % args.solution)
    if not args.solution.endswith(".py"):
        raise InputError("the solution must be a Python file ending in .py")
    process = None
    if args.transcript:
        try:
            with open(args.transcript, encoding="utf-8") as fh:
                process = analyse_transcript(parse_transcript(fh.read()), args.claimed)
        except OSError as exc:
            raise InputError("cannot read the transcript: %s" % exc)
    solution = os.path.abspath(args.solution)
    tests, load_error, fname = run_tests(problem, solution)
    growth = None
    if not load_error:
        points, issue, wrong = run_growth(problem, solution)
        growth = growth_verdict(problem, points, issue, wrong)
        tests.append({"index": len(tests), "tag": "generated inputs", "note": "the timed inputs, checked once each",
                      "input": "generated, %s = %d" % (growth["size_word"], wrong["n"]) if wrong else "generated",
                      "expected": "reference answer", "status": "fail" if wrong else "pass",
                      "got": wrong["detail"] if wrong else None})
    sc = score(tests, load_error, growth, process)
    rep = {"problem": {k: problem[k] for k in ("id", "title", "difficulty", "expected")}, "function": fname,
           "load_error": load_error, "tests": tests, "growth": growth, "process": process, "score": sc}
    rep["plan"] = practice_plan(problem, tests, load_error, growth, process)
    if growth and args.claimed and process is None and growth.get("measured_class") is not None:
        if complexity_class(args.claimed.strip("O()")) != growth["measured_class"]:
            rep["plan"].insert(0, "You claimed %s, but the measured growth is %s."
                               % (args.claimed, problems.CLASS_NAMES[growth["measured_class"]]))
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_run(rep))
    return 0 if sc["all_clear"] else 1


def cmd_list(args):
    rows = [{"id": p["id"], "title": p["title"], "difficulty": p["difficulty"], "topics": p["topics"],
             "expected": p["expected"]} for p in problems.PROBLEMS]
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    print("| id | title | difficulty | topics | target |")
    print("|---|---|---|---|---|")
    for r in rows:
        print("| %s | %s | %s | %s | %s |" % (r["id"], r["title"], r["difficulty"], ", ".join(r["topics"]),
                                               r["expected"]))
    return 0


def job_topics(text):
    low = text.lower()
    found = {}
    for topic, words in TOPIC_WORDS.items():
        hits = [w for w in words if re.search(r"\b%s\b" % re.escape(w), low)]
        if hits:
            found[topic] = hits
    return found


def cmd_plan(args):
    topics = {}
    if args.job_ad:
        try:
            with open(args.job_ad, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise InputError("cannot read the job ad: %s" % exc)
        if len(text.split()) < 15:
            raise InputError("the job ad is too short to read (under 15 words); paste the full text.")
        topics = job_topics(text)
    slots = list(LEVEL_SLOTS[args.level])
    while len(slots) < args.count:
        slots.append("medium")
    slots = slots[:args.count]
    chosen, covered = [], set()
    for diff in slots:
        pool = [p for p in problems.PROBLEMS if p["difficulty"] == diff and p not in chosen]
        if not pool:
            pool = [p for p in problems.PROBLEMS if p not in chosen]

        def rank(p):
            fresh = set(p["topics"]) - covered
            return (-sum(len(topics[t]) for t in fresh if t in topics), -len(fresh))

        pool.sort(key=rank)
        chosen.append(pool[0])
        covered |= set(pool[0]["topics"])
    minutes = 45 if args.level != "junior" else 40
    plan = {"level": args.level, "job_ad_topics": topics, "minutes_per_problem": minutes,
            "problems": [{"id": p["id"], "title": p["title"], "difficulty": p["difficulty"],
                          "why": ("matches the job ad: " + ", ".join(sorted(set(p["topics"]) & set(topics))))
                          if set(p["topics"]) & set(topics) else "level fit",
                          "expected": p["expected"]} for p in chosen],
            "timeline": ["0-5 min: candidate restates the problem and asks clarifying questions",
                         "5-12 min: approach out loud, brute force first, then the better idea and its complexity",
                         "12-32 min: code in the solution file, talking while typing",
                         "32-38 min: trace an example and name the edge cases",
                         "38-%d min: one follow-up question" % minutes]}
    if args.json:
        print(json.dumps(plan, indent=2))
        return 0
    print("# Coding interview plan (%s)" % args.level)
    print()
    if args.job_ad:
        if topics:
            print("Job ad topics: " + "; ".join("%s (%s)" % (t, ", ".join(w)) for t, w in topics.items()))
        else:
            print("No topic keywords found in the job ad; problems chosen by level only.")
        print()
    print("| # | Problem | Difficulty | Why | Target |")
    print("|---|---|---|---|---|")
    for i, p in enumerate(plan["problems"], 1):
        print("| %d | %s (`%s`) | %s | %s | %s |" % (i, p["title"], p["id"], p["difficulty"], p["why"],
                                                     p["expected"]))
    print()
    print("Each problem, about %d minutes:" % minutes)
    for step in plan["timeline"]:
        print("- " + step)
    return 0


def cmd_show(args):
    p = need_problem(args.problem)
    if args.json:
        data = {k: p[k] for k in ("id", "title", "difficulty", "signature", "statement", "constraints")}
        data["examples"] = [{"args": a, "output": p["reference"](*json.loads(json.dumps(a)))} for a in p["examples"]]
        if args.interviewer:
            data.update(clarifications=p["clarifications"], hints=p["hints"], follow_ups=p["follow_ups"],
                        hidden_tests=[t["tag"] for t in p["tests"]], expected=p["expected"])
        print(json.dumps(data, indent=2))
        return 0
    print("# %s (%s)" % (p["title"], p["difficulty"]))
    print()
    print(p["statement"])
    print()
    print("```python\n%s\n```" % p["signature"])
    print()
    print("Constraints: " + p["constraints"])
    print()
    for i, a in enumerate(p["examples"], 1):
        print("Example %d: %s(%s) -> %r" % (i, p["func"], ", ".join(repr(x) for x in a),
                                            p["reference"](*json.loads(json.dumps(a)))))
    if args.interviewer:
        print()
        print("## Interviewer notes (do not show the candidate)")
        print()
        print("Target: " + p["expected"])
        print()
        print("Answers to clarifying questions:")
        for q, a in p["clarifications"]:
            print("- %s %s" % (q, a))
        print()
        print("Hints, one at a time, only when the candidate is stuck or asks:")
        for i, h in enumerate(p["hints"], 1):
            print("%d. %s" % (i, h))
        print()
        print("Hidden tests: " + ", ".join(t["tag"] for t in p["tests"]))
        print()
        print("Follow-ups: " + " | ".join(p["follow_ups"]))
    return 0


def cmd_starter(args):
    p = need_problem(args.problem)
    params = re.search(r"\((.*)\)", p["signature"]).group(1)
    names = [x.split(":")[0].strip() for x in params.split(",")]
    print('"""%s. Write your solution below; keep the function name."""' % p["title"])
    print()
    print()
    print("def %s(%s):" % (p["func"], ", ".join(names)))
    print('    """%s."""' % p["statement"].split(". ")[0].rstrip("."))
    print("    raise NotImplementedError")
    return 0


def build_parser():
    ap = argparse.ArgumentParser(description="Coding interview simulator")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("list", help="list the problem bank")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("plan", help="pick problems for a session")
    s.add_argument("--level", choices=sorted(LEVEL_SLOTS), default="mid")
    s.add_argument("--job-ad", help="text file with the job ad")
    s.add_argument("--count", type=int, default=2, choices=[1, 2, 3])
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("show", help="print a problem statement")
    s.add_argument("problem")
    s.add_argument("--interviewer", action="store_true", help="include hints, clarifications and hidden test names")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("starter", help="print a starter Python file")
    s.add_argument("problem")
    s = sub.add_parser("run", help="test and score a solution")
    s.add_argument("problem")
    s.add_argument("solution")
    s.add_argument("--transcript", help="interview transcript with Interviewer:/Candidate: lines")
    s.add_argument("--claimed", help='complexity the candidate stated, e.g. "O(n)"')
    s.add_argument("--json", action="store_true")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return {"list": cmd_list, "plan": cmd_plan, "show": cmd_show, "starter": cmd_starter,
                "run": cmd_run}[args.cmd](args)
    except InputError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
