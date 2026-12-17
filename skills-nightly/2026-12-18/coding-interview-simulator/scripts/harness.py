"""Child process that runs a candidate's solution.

coding_interview.py starts it with `python -I harness.py MODE PROBLEM SOLUTION [INDEX]`.
It writes one JSON object per line to stdout. Output the candidate's code prints
is captured and never mixed into the results.

MODE tests   runs every example and hidden test (or only test INDEX).
MODE growth  runs the solution on growing generated inputs and times each call.
"""

import copy
import gc
import importlib.util
import io
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import problems  # noqa: E402

OUT = sys.stdout
SLOW_CALL = 1.0       # seconds: one call slower than this ends the growth run
MEASURE = 0.03        # seconds of calls to measure per size (the fastest call counts)
MAX_REPEATS = 60


def fast_copy(value):
    """Copy the lists the solution may change; ints and strings are immutable."""
    if isinstance(value, list):
        if value and isinstance(value[0], list):
            return [fast_copy(v) for v in value]
        return value[:]
    return value


def emit(obj):
    OUT.write(json.dumps(obj) + "\n")
    OUT.flush()


def camel(name):
    head, *rest = name.split("_")
    return head + "".join(w.title() for w in rest)


def load_function(problem, path):
    spec = importlib.util.spec_from_file_location("candidate_solution", path)
    module = importlib.util.module_from_spec(spec)
    sys.stdout = io.StringIO()
    try:
        spec.loader.exec_module(module)
    finally:
        sys.stdout = OUT
    names = [problem["func"], camel(problem["func"])] + problem.get("aliases", [])
    for name in names:
        fn = getattr(module, name, None)
        if callable(fn) and not isinstance(fn, type):
            return fn, name
    cls = getattr(module, "Solution", None)
    if isinstance(cls, type):
        inst = cls()
        for name in names:
            fn = getattr(inst, name, None)
            if callable(fn):
                return fn, "Solution." + name
    return None, None


def short_repr(value, limit=160):
    text = repr(value)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def error_text(exc):
    tb = traceback.extract_tb(exc.__traceback__)
    where = ""
    for frame in reversed(tb):
        if "candidate_solution" in frame.filename or frame.filename.endswith(os.path.basename(SOLUTION)):
            where = " (line %d)" % frame.lineno
            break
    return "%s: %s%s" % (type(exc).__name__, str(exc)[:200], where)


def call(fn, args):
    """Time one call with the garbage collector off, as timeit does."""
    sys.stdout = io.StringIO()
    gc.collect()
    gc.disable()
    try:
        start = time.perf_counter()
        got = fn(*args)
        elapsed = time.perf_counter() - start
    finally:
        gc.enable()
        sys.stdout = OUT
    return got, elapsed


def run_tests(problem, fn, only=None):
    cases = [{"args": a, "tag": "example %d" % (i + 1), "note": ""} for i, a in enumerate(problem["examples"])]
    cases += problem["tests"]
    for i, case in enumerate(cases):
        if only is not None and i != only:
            continue
        args = case["args"]
        expected = problem["reference"](*copy.deepcopy(args))
        emit({"event": "start", "index": i})
        result = {"event": "test", "index": i, "tag": case["tag"], "note": case["note"],
                  "input": short_repr(args), "expected": short_repr(expected)}
        try:
            got, elapsed = call(fn, copy.deepcopy(args))
            ok = problems.is_correct(problem, args, got, expected)
            result.update(status="pass" if ok else "fail", got=short_repr(got), seconds=round(elapsed, 6))
        except RecursionError as exc:
            result.update(status="error", error=error_text(exc), recursion=True)
        except Exception as exc:  # the candidate's bug, reported, not raised
            result.update(status="error", error=error_text(exc))
        emit(result)


def first_difference(problem, got, expected):
    if not problem.get("check") and isinstance(got, (list, tuple)) and isinstance(expected, list):
        for i, (g, x) in enumerate(zip(got, expected)):
            if problems._norm(g) != problems._norm(x):
                return "first difference at position %d: got %s, expected %s" % (
                    i, short_repr(g, 60), short_repr(x, 60))
        return "got %d items, expected %d" % (len(got), len(expected))
    return "got %s, expected %s" % (short_repr(got, 80), short_repr(expected, 80))


def run_growth(problem, fn):
    wrong_reported = False
    for n in problems.sizes_for(problem):
        args = problems.make_input(problem, n)
        expected = problem["reference"](*copy.deepcopy(args))
        emit({"event": "start", "n": n})
        best, calls, total, slow = None, 0, 0.0, False
        try:
            while True:
                call_args = args if problem.get("no_copy") else fast_copy(args)
                got, elapsed = call(fn, call_args)
                if calls == 0 and not wrong_reported and not problems.is_correct(problem, args, got, expected):
                    wrong_reported = True
                    emit({"event": "wrong", "n": n, "detail": first_difference(problem, got, expected)})
                total += elapsed
                calls += 1
                best = elapsed if best is None else min(best, elapsed)
                if elapsed > SLOW_CALL:
                    slow = True
                    break
                if total >= MEASURE or calls >= MAX_REPEATS:
                    break
        except RecursionError as exc:
            emit({"event": "growth", "n": n, "status": "error", "error": error_text(exc), "recursion": True})
            return
        except Exception as exc:
            emit({"event": "growth", "n": n, "status": "error", "error": error_text(exc)})
            return
        emit({"event": "growth", "n": n, "status": "slow" if slow else "ok",
              "seconds": best, "calls": calls})
        if slow:
            return


SOLUTION = ""


def main(argv):
    global SOLUTION
    mode, problem_id, SOLUTION = argv[1], argv[2], argv[3]
    only = int(argv[4]) if len(argv) > 4 else None
    problem = problems.get(problem_id)
    try:
        fn, name = load_function(problem, SOLUTION)
    except SyntaxError as exc:
        emit({"event": "load_error", "error": "SyntaxError: %s (line %s)" % (exc.msg, exc.lineno)})
        return
    except Exception as exc:
        emit({"event": "load_error", "error": error_text(exc)})
        return
    if fn is None:
        emit({"event": "load_error", "error": "no function named %s (or %s, or a Solution class method) in the file"
              % (problem["func"], camel(problem["func"]))})
        return
    emit({"event": "loaded", "name": name})
    if mode == "tests":
        run_tests(problem, fn, only)
    else:
        run_growth(problem, fn)


if __name__ == "__main__":
    main(sys.argv)
