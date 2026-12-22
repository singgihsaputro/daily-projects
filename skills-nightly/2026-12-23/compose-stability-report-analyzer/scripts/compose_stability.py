#!/usr/bin/env python3
"""Explain Jetpack Compose compiler reports: which composables cannot skip, and why.

Reads the files the Compose compiler writes (*-composables.txt, *-classes.txt,
*-module.json). Standard library only, no network, read-only
unless --output is given.

Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
import argparse
import json
import os
import re
import sys

READONLY = {"List", "Set", "Map", "Collection", "Iterable", "Sequence", "Iterator"}
IMMUTABLE_NAME = {"List": "ImmutableList", "Set": "ImmutableSet", "Map": "ImmutableMap",
                  "Collection": "ImmutableCollection", "Iterable": "ImmutableList",
                  "Sequence": "ImmutableList", "Iterator": "ImmutableList"}
MUTABLE = {"MutableList", "MutableSet", "MutableMap", "MutableCollection", "MutableIterable",
           "ArrayList", "HashMap", "HashSet", "LinkedHashMap", "LinkedHashSet", "ArrayDeque",
           "LinkedList", "TreeMap", "TreeSet", "ConcurrentHashMap", "SparseArray"}
ARRAYS = {"Array", "IntArray", "LongArray", "FloatArray", "DoubleArray", "ByteArray",
          "CharArray", "ShortArray", "BooleanArray"}
# Immutable library types the compiler cannot see into: safe in a stability config file.
SAFE_LIBRARY = {n: "java.time." + n for n in (
    "LocalDate", "LocalDateTime", "LocalTime", "Instant", "Duration", "Period", "ZonedDateTime",
    "OffsetDateTime", "OffsetTime", "ZoneId", "ZoneOffset", "Year", "YearMonth", "MonthDay")}
SAFE_LIBRARY.update({"BigDecimal": "java.math.BigDecimal", "BigInteger": "java.math.BigInteger",
                     "UUID": "java.util.UUID", "Locale": "java.util.Locale",
                     "Currency": "java.util.Currency", "URI": "java.net.URI",
                     "URL": "java.net.URL", "Uri": "android.net.Uri", "File": "java.io.File"})
MUTABLE_LIBRARY = {"Date", "Calendar", "GregorianCalendar", "SimpleDateFormat", "StringBuilder",
                   "Bundle", "Intent", "JSONObject", "JSONArray", "Bitmap"}
STREAMS = {"Flow", "StateFlow", "SharedFlow", "MutableStateFlow", "MutableSharedFlow", "Channel",
           "LiveData", "MutableLiveData", "Observable", "Single", "Flowable", "Maybe"}
HOLDER = re.compile(r"(ViewModel|Repository|UseCase|Presenter|Dao|Service|Manager|NavController)$")
# Generic types that are stable when their type arguments are.
WRAPPERS = {"ImmutableList", "ImmutableSet", "ImmutableMap", "ImmutableCollection",
            "PersistentList", "PersistentSet", "PersistentMap", "PersistentCollection",
            "Pair", "Triple", "Result"}
SKIP_DIRS = {".git", ".gradle", "node_modules", ".idea"}

HEADER = re.compile(r'^(?P<mods>(?:[a-z]+ )*?)(?:scheme\("(?:[^"\\]|\\.)*"\) )?fun (?P<name>[^\s(]+)\(')
PARAM = re.compile(r'^  (?P<unused>unused )?(?:(?P<stab>stable|unstable) )?(?P<name><this>|[^\s:]+): (?P<type>.+)$')
CLASS = re.compile(r'^(?P<stab>stable|unstable|runtime) class (?P<name>\S+) \{')
FIELD = re.compile(r'^  (?P<stab>stable|unstable|runtime) (?P<kind>va[lr]) (?P<name>[^\s:]+): (?P<type>.+)$')
RUNTIME = re.compile(r'^  <runtime stability> =\s*(?P<v>.*)$')
SUFFIXES = ("-composables.txt", "-classes.txt", "-module.json")


class InputError(Exception):
    pass


def split_top(text, sep=","):
    """Split at separators that are outside every bracket."""
    out, depth, cur = [], 0, ""
    for i, ch in enumerate(text):
        if ch in "<([{":
            depth += 1
        elif ch in ")]}" or (ch == ">" and (i == 0 or text[i - 1] != "-")):
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def parse_type(text):
    """'Map<String, Foo?>?' -> ('Map', ['String', 'Foo?'])"""
    text = text.strip().rstrip("?")
    m = re.match(r"([^<]+)<(.*)>$", text)
    if not m:
        return text, []
    args = [re.sub(r"^(in|out) ", "", a) for a in split_top(m.group(2))]
    return m.group(1), [a for a in args if a != "*"]


def read(path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            return fh.read()
    except OSError as exc:
        raise InputError("Cannot read %s: %s" % (path, exc.strerror))


def parse_composables(text, module):
    out, cur = [], None
    for line in text.splitlines():
        m = HEADER.match(line)
        if m:
            mods = m.group("mods").split()
            cur = {"module": module, "name": m.group("name"), "params": [],
                   "restartable": "restartable" in mods, "skippable": "skippable" in mods}
            out.append(cur)
            if line[m.end():].startswith(")"):
                cur = None
            continue
        if cur is None:
            continue
        if line.startswith(")"):
            cur = None
            continue
        p = PARAM.match(line)
        if p:
            typ = re.split(r" = (?=@static|@dynamic|$)", p.group("type"))[0]
            cur["params"].append({"name": p.group("name"), "type": typ.strip(),
                                  "stability": p.group("stab") or "runtime",
                                  "unused": bool(p.group("unused"))})
    return out


def parse_classes(text, module):
    out, cur = [], None
    for line in text.splitlines():
        m = CLASS.match(line)
        if m:
            cur = {"module": module, "name": m.group("name"), "stability": m.group("stab"),
                   "fields": [], "annotated": m.group("stab") == "stable"}
            out.append(cur)
        elif cur is not None and line.startswith("}"):
            cur = None
        elif cur is not None:
            f = FIELD.match(line)
            if f:
                cur["fields"].append({"name": f.group("name"), "kind": f.group("kind"),
                                      "type": f.group("type").strip(),
                                      "stability": f.group("stab")})
            elif RUNTIME.match(line):
                # The compiler leaves this line out when it takes the stability as promised.
                cur["annotated"] = False
    return out


def find_reports(paths):
    found = {}
    for path in paths:
        if os.path.isdir(path):
            files = []
            for root, dirs, names in os.walk(path):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                files += [os.path.join(root, n) for n in sorted(names)]
        elif os.path.exists(path):
            files = [path]
        else:
            raise InputError("No such file or folder: %s" % path)
        for f in files:
            base = os.path.basename(f)
            for suffix in SUFFIXES:
                if base.endswith(suffix) and len(base) > len(suffix):
                    found.setdefault(base[:-len(suffix)], {}).setdefault(suffix, f)
    return found


def load(paths):
    """Read every module's reports. Returns a dict with modules, composables, classes, notes."""
    found = find_reports(paths)
    if not any("-composables.txt" in v for v in found.values()):
        raise InputError(
            "No *-composables.txt found in: %s\nThese are the Compose compiler reports. Turn them on "
            "with composeCompiler { reportsDestination = ...; metricsDestination = ... } and "
            "recompile the release variant (add --rerun, a cached build writes nothing)."
            % ", ".join(paths))
    notes = []
    for name in sorted(found):
        if name.endswith("_debug"):
            if name[:-6] + "_release" in found:
                del found[name]
                notes.append("%s skipped: its release report is here too." % name)
            else:
                notes.append("%s is a debug report. Use the release variant for final numbers; "
                             "debug tooling can change defaults and groups." % name)
    data = {"modules": [], "composables": [], "classes": [], "notes": notes}
    unread = []
    for name in sorted(found):
        files = found[name]
        text = read(files["-composables.txt"]) if "-composables.txt" in files else ""
        comps = parse_composables(text, name)
        if text.strip() and not comps:
            unread.append(files["-composables.txt"])
            continue
        if "-composables.txt" in files and "-classes.txt" not in files:
            notes.append("%s has no -classes.txt, so causes inside its classes are not traced." % name)
        classes = parse_classes(read(files["-classes.txt"]), name) if "-classes.txt" in files else []
        flag = None
        if "-module.json" in files:
            try:
                meta = json.loads(read(files["-module.json"]) or "{}")
                flag = meta.get("featureFlags", {}).get("StrongSkipping")
            except (ValueError, AttributeError):
                notes.append("%s-module.json is not valid JSON; ignored." % name)
        if flag is None:
            flag = infer_strong(comps)
        for c in comps:
            c["strong"] = flag
        data["modules"].append({"name": name, "strong": flag})
        data["composables"] += comps
        data["classes"] += classes
    if unread:
        if not data["composables"]:
            raise InputError("Not in the Compose compiler's report format: %s" % ", ".join(unread))
        notes.append("Not in the report format, ignored: %s" % ", ".join(unread))
    return data


def unstable_params(comp):
    return [p for p in comp["params"] if p["stability"] == "unstable" and not p["unused"]]


def infer_strong(comps):
    """Without featureFlags in module.json: a skippable composable with a used unstable
    parameter only exists under strong skipping."""
    hit = [c["skippable"] for c in comps if c["restartable"] and unstable_params(c)]
    return None if not hit else any(hit)


class Tracer(object):
    """Follows an unstable type down to the things that make it unstable."""

    def __init__(self, data):
        self.by_name = {}
        for c in data["classes"]:
            self.by_name.setdefault(c["name"], []).append(c)
        # Types seen without generics somewhere in the reports, with the compiler's own verdict.
        self.seen_unstable = set()
        # (module, "List") when the module's stability config already trusts List.
        self.trusted = set()
        for owner in data["composables"]:
            self._observe(owner["params"], owner["module"])
        for owner in data["classes"]:
            self._observe(owner["fields"], owner["module"])

    def _observe(self, items, module):
        for i in items:
            head, args = parse_type(i["type"])
            if i["stability"] == "unstable" and not args:
                self.seen_unstable.add(head)
            if i["stability"] == "stable" and head in READONLY:
                self.trusted.add((module, head))

    def lookup(self, name, module):
        options = self.by_name.get(name.split(".")[-1], [])
        same = [c for c in options if c["module"] == module]
        return (same or options or [None])[0]

    def roots(self, typ, module, path=(), is_argument=False, stack=()):
        """List of (kind, name, path). path is the chain of fields from the parameter."""
        head, args = parse_type(typ)
        out = []
        if (module, head) in self.trusted:
            for a in args:
                out += self.roots(a, module, path + ("element type %s" % a,), True, stack)
            return out or [("collection", head, path)]
        if head in READONLY or head in MUTABLE or head in ARRAYS:
            kind = "collection" if head in READONLY else "mutable"
            out.append((kind, head, path))
        elif head in STREAMS:
            return [("stream", head, path)]
        elif head in WRAPPERS:
            pass
        else:
            cls = self.lookup(head, module)
            if cls is not None:
                if cls["stability"] != "unstable" or head in stack:
                    return []
                for f in cls["fields"]:
                    step = path + ("%s.%s: %s" % (cls["name"], f["name"], f["type"]),)
                    if f["kind"] == "var" and "$delegate" not in f["name"]:
                        out.append(("var", cls["name"], step))
                    if f["stability"] == "unstable":
                        out += self.roots(f["type"], cls["module"], step, False, stack + (head,))
                return out or [("parent", head, path)]
            if is_argument and head not in self.seen_unstable and head not in SAFE_LIBRARY \
                    and head not in MUTABLE_LIBRARY:
                return []
            if head in SAFE_LIBRARY:
                return [("library", head, path)]
            if head in MUTABLE_LIBRARY:
                return [("mutable", head, path)]
            if HOLDER.search(head):
                return [("holder", head, path)]
            return [("external", head, path)]
        for a in args:
            out += self.roots(a, module, path + ("element type %s" % a,), True, stack)
        return out


# ---------------------------------------------------------------- Kotlin sources (optional)

FRESH = re.compile(
    r"\.(filter\w*|map\w*|flatMap|sorted\w*|reversed|take(?:Last)?(?:While)?|drop(?:Last)?(?:While)?|distinct\w*|groupBy|"
    r"associate\w*|partition|chunked|zip|plus|minus|toList|toSet|toMap|toMutable\w+|copy)\b\s*[({]?"
    r"|\b(listOf|setOf|mapOf|mutableListOf|mutableSetOf|mutableMapOf|arrayListOf|arrayOf|buildList)\s*[(<{]")

# Picks an existing element, so the result is not a new object.
PICKS = re.compile(r"\.(first|last|single|find|elementAt|maxBy|minBy|getOrNull|random)\w*\s*[({][^.]*$")


def mask(text):
    """Blank out comments and string contents, keeping every offset and newline."""
    pattern = re.compile(r'"""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*[\s\S]*?\*/')

    def blank(m):
        s = m.group(0)
        keep = '"' if s[0] == '"' else " "
        body = re.sub(r"[^\n]", " ", s)
        return keep + body[1:-1] + keep if len(s) > 1 else s
    return pattern.sub(blank, text)


def balanced(text, start):
    """text[start] is '('; returns the index of its closing ')', or -1."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] in "([{":
            depth += 1
        elif text[i] in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return -1


class Sources(object):
    def __init__(self, folder):
        self.classes, self.funs, self.imports, self.files = {}, {}, {}, []
        if not os.path.isdir(folder):
            raise InputError("--source is not a folder: %s" % folder)
        for root, dirs, names in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and d != "build")
            for n in sorted(names):
                if n.endswith((".kt", ".java")):
                    path = os.path.join(root, n)
                    raw = read(path)
                    code = mask(raw)
                    rel = os.path.relpath(path, folder)
                    pk = re.search(r"^\s*package\s+([\w.]+)", code, re.M)
                    pk = pk.group(1) + "." if pk else ""
                    for m in re.finditer(r"^\s*import\s+([\w.]+\.(\w+))\s*;?\s*$", code, re.M):
                        self.imports.setdefault(m.group(2), set()).add(m.group(1))
                    for m in re.finditer(r"\b(?:class|interface|object|enum)\s+([A-Z]\w*)", code):
                        self.classes.setdefault(m.group(1), []).append(
                            (pk + m.group(1), "%s:%d" % (rel, line_of(code, m.start()))))
                    if n.endswith(".kt"):
                        self.files.append((rel, raw, code))
                        for m in re.finditer(r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w.<>?]+\.)?(\w+)\s*\(", code):
                            if "@Composable" in annotations_before(code, m.start()):
                                self.funs.setdefault(m.group(1), []).append(
                                    "%s:%d" % (rel, line_of(code, m.start())))

    def where_class(self, name):
        hits = self.classes.get(name, [])
        return hits[0] if len(hits) == 1 else None

    def full_name(self, name):
        """The one fully qualified name the sources use for this simple name, or None."""
        hit = self.where_class(name)
        options = {hit[0]} if hit else self.imports.get(name, set())
        return sorted(options)[0] if len(options) == 1 else None

    def where_fun(self, name):
        hits = self.funs.get(name, [])
        return hits[0] if len(hits) == 1 else None

    def fresh_calls(self, comps):
        """Arguments that build a new object on every recomposition, for unstable parameters."""
        targets = {}
        for c in comps:
            targets.setdefault(c["name"], []).append(c)
        targets = {k: v[0] for k, v in targets.items() if len(v) == 1}
        out = []
        for rel, raw, code in self.files:
            for m in re.finditer(r"(?<![\w.@])([A-Za-z_]\w*)\s*\(", code):
                comp = targets.get(m.group(1))
                if comp is None or re.search(r"\bfun\s+(?:<[^>]*>\s*)?[\w.<>?]*$", code[:m.start()][-200:]):
                    continue
                end = balanced(code, m.end() - 1)
                if end < 0 or in_preview(code, m.start()):
                    continue
                names = [p["name"] for p in comp["params"] if p["name"] != "<this>"]
                risky = {p["name"]: p["type"] for p in unstable_params(comp)}
                for index, (a, b) in enumerate(argument_spans(code, m.end(), end)):
                    arg = code[a:b]
                    named = re.match(r"\s*(\w+)\s*=(?!=)\s*", arg)
                    pname = named.group(1) if named else (names[index] if index < len(names) else None)
                    value = arg[named.end():] if named else arg
                    if pname not in risky or value.lstrip().startswith("{") or "remember" in value:
                        continue
                    if FRESH.search(value) and not PICKS.search(value):
                        shown = " ".join(raw[b - len(value):b].split())
                        pos = a + len(arg) - len(arg.lstrip())
                        out.append({"composable": comp["name"], "param": pname, "type": risky[pname],
                                    "argument": shown[:100], "where": "%s:%d" % (rel, line_of(code, pos))})
        return out


def argument_spans(code, start, end):
    spans, depth, a = [], 0, start
    for i in range(start, end):
        if code[i] in "([{":
            depth += 1
        elif code[i] in ")]}":
            depth -= 1
        elif code[i] == "," and depth == 0:
            spans.append((a, i))
            a = i + 1
    if code[a:end].strip():
        spans.append((a, end))
    return spans


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def annotations_before(code, pos):
    """The text between the previous declaration's end and this one."""
    chunk = code[max(0, pos - 600):pos]
    return chunk[max(chunk.rfind("}"), chunk.rfind(";"), chunk.rfind("\n\n")) + 1:]


def in_preview(code, pos):
    funs = [m.start() for m in re.finditer(r"\bfun\s", code[:pos])]
    return bool(funs) and "Preview" in annotations_before(code, funs[-1])


# ---------------------------------------------------------------- analysis

def fix_text(kind, name, sources, strong):
    fqn = sources.full_name(name) if sources else None
    if kind == "collection" and strong:
        return ("Pass the same instance: build it once in the ViewModel or in remember(keys), and "
                "leave the type alone. Switch to %s only when the instance cannot be kept and a "
                "benchmark shows a gain, because it is compared element by element."
                % IMMUTABLE_NAME[name])
    if kind == "collection":
        return ("Change the type to %s (kotlinx-collections-immutable) and convert once with "
                "to%s() where the state is built. Or list kotlin.collections.%s in the stability "
                "config file, if nobody mutates these after passing them."
                % (IMMUTABLE_NAME[name], IMMUTABLE_NAME[name].replace("Collection", "List"), name))
    if kind == "library":
        return "Immutable library type: list %s in the stability config file%s." % (
            fqn or SAFE_LIBRARY[name],
            "" if fqn else " (check the import: use the package your code imports)")
    if kind == "mutable":
        return ("%s can change without Compose noticing. Pass an immutable copy or type instead; "
                "do not hide it with @Immutable or the config file." % name)
    if kind == "var":
        return ("Make the var properties val and replace the object with copy(), or back them "
                "with mutableStateOf if the object must stay mutable.")
    if kind == "stream":
        return ("Collect it in the caller (collectAsStateWithLifecycle) and pass the value, "
                "not the %s." % name)
    if kind == "holder":
        return "Pass the state and lambdas the composable needs instead of the whole %s." % name
    if kind == "parent":
        return ("No property explains it: check its superclass and its type parameters. "
                "Annotate it @Stable or @Immutable only if that is true.")
    return ("Compiled without the Compose compiler, or a library class. Apply the Compose compiler "
            "plugin to its module, map it to a UI model, or, if all its properties are immutable, "
            "list %s in the stability config file." % (fqn or "its full name"))


def analyse(data, sources=None):
    tracer = Tracer(data)
    affected, opted_out, runtime = [], [], []
    for c in data["composables"]:
        if not c["restartable"]:
            continue
        bad = unstable_params(c)
        if bad:
            entry = {"name": c["name"], "module": c["module"], "skippable": c["skippable"],
                     "strong": c["strong"], "params": [], "comp": c}
            for p in bad:
                roots = tracer.roots(p["type"], c["module"])
                if not roots:
                    roots = [("external", parse_type(p["type"])[0], ())]
                entry["params"].append({"name": p["name"], "type": p["type"], "roots": roots})
            entry["causes"] = sorted({(r[0], r[1]) for p in entry["params"] for r in p["roots"]})
            entry["where"] = sources.where_fun(c["name"]) if sources else None
            affected.append(entry)
        elif not c["skippable"]:
            opted_out.append(c)
        maybe = [p for p in c["params"] if p["stability"] == "runtime" and not p["unused"]]
        if maybe:
            runtime.append((c, maybe))

    blocked = [e for e in affected if not e["skippable"]]
    by_instance = [e for e in affected if e["skippable"]]
    stale = [e for e in affected if any(k in ("var", "mutable") for k, _ in e["causes"])]

    strong = bool(affected) and not blocked
    causes = {}
    for e in affected:
        for p in e["params"]:
            for kind, name, path in p["roots"]:
                cause = causes.setdefault((kind, name), {"kind": kind, "name": name,
                                                         "composables": [], "places": []})
                label = e["name"]
                if label not in cause["composables"]:
                    cause["composables"].append(label)
                place = path_place(path) or "%s(%s: %s)" % (e["name"], p["name"], p["type"])
                if place not in cause["places"]:
                    cause["places"].append(place)
    # Widest cause first; among equals, the one that frees the most composables by itself.
    todo, order, done = dict(causes), [], set()
    while todo:
        def gain(key):
            freed = sum(1 for e in affected if set(e["causes"]) <= done | {key}
                        and not set(e["causes"]) <= done)
            return (freed, len(todo[key]["composables"]))
        key = sorted(todo, key=lambda k: (-gain(k)[1], -gain(k)[0], k))[0]
        done.add(key)
        cause = todo.pop(key)
        cause["freed_so_far"] = sum(1 for e in affected if set(e["causes"]) <= done)
        cause["fix"] = fix_text(key[0], key[1], sources, strong)
        hit = sources.where_class(key[1]) if sources and key[0] in ("var", "external", "parent") else None
        cause["declared"] = hit[1] if hit else None
        order.append(cause)

    promises = []
    for c in data["classes"]:
        if c["annotated"]:
            wrong = ["%s %s: %s" % (f["kind"], f["name"], f["type"]) for f in c["fields"]
                     if (f["kind"] == "var" and "$delegate" not in f["name"])
                     or parse_type(f["type"])[0] in MUTABLE | ARRAYS | MUTABLE_LIBRARY]
            if wrong:
                promises.append({"class": c["name"], "module": c["module"], "fields": wrong})

    config = []
    for (kind, name) in sorted(causes):
        if kind == "library":
            config.append((sources and sources.full_name(name)) or SAFE_LIBRARY[name])
    fresh = sources.fresh_calls([e["comp"] for e in by_instance]) if sources else []
    return {"affected": affected, "blocked": blocked, "by_instance": by_instance, "stale": stale,
            "causes": order, "promises": promises, "opted_out": opted_out, "runtime": runtime,
            "strong": strong, "config": sorted(config), "fresh": fresh}


def path_place(path):
    steps = [s for s in path if not s.startswith("element type")]
    return steps[-1] if steps else None


def signature(entry):
    return (entry["module"], entry["name"],
            tuple(sorted("%s: %s" % (p["name"], p["type"]) for p in entry["params"])))


def regressions(result, base):
    before = {signature(e) for e in base["affected"]}
    before_blocked = {signature(e) for e in base["blocked"]}
    out = []
    for e in result["affected"]:
        sig = signature(e)
        if sig not in before or (not e["skippable"] and sig not in before_blocked):
            out.append(e)
    now = {(e["module"], e["name"]) for e in result["affected"]}
    fixed = sorted({(e["module"], e["name"]) for e in base["affected"]} - now)
    return out, fixed


# ---------------------------------------------------------------- output

def chain(root):
    kind, name, path = root
    steps = [s for s in path if not s.startswith("element type")]
    if not steps:
        return "`%s` itself" % name
    return " -> ".join(["`%s`" % s.split(":")[0] for s in steps[:-1]] + ["`%s`" % steps[-1]])


def cut(items, top):
    return items if top == 0 else items[:top]


def more(items, top, lines, what):
    if top and len(items) > top:
        lines.append("- ... and %d more %s (use --top 0 to list all)" % (len(items) - top, what))


KIND_LABEL = {"collection": "read-only collection interface", "library": "library type",
              "mutable": "mutable type", "var": "class with var properties",
              "stream": "stream passed as a parameter", "holder": "state holder passed down",
              "parent": "unstable class", "external": "class outside these reports"}


def plural(n, one, many):
    return "%d %s" % (n, one if n == 1 else many)


def verdict(data, r, reg, strict):
    if reg is not None:
        if reg[0]:
            return 1, "%s since the baseline." % plural(
                len(reg[0]), "composable got worse", "composables got worse")
        return 0, "No composable got worse since the baseline."
    problems = []
    if r["blocked"]:
        problems.append("%s skip recomposition" % plural(
            len(r["blocked"]), "composable cannot", "composables cannot"))
    stale_now = [e for e in r["stale"] if e["skippable"]]
    if stale_now:
        problems.append("%s stale data after an in-place change" % plural(
            len(stale_now), "composable can show", "composables can show"))
    if r["fresh"]:
        problems.append("%s on every recomposition" % plural(
            len(r["fresh"]), "call site builds a new argument", "call sites build a new argument"))
    if r["promises"]:
        problems.append("%s mutable properties" % plural(
            len(r["promises"]), "class promised as stable has", "classes promised as stable have"))
    if problems:
        return 1, "; ".join(problems) + "."
    if r["by_instance"]:
        return (1 if strict else 0), (
            "Nothing is blocked. %s unstable parameters, so skipping needs the very same object, "
            "not an equal one." % plural(len(r["by_instance"]), "composable has", "composables have"))
    return 0, "Nothing to fix: every parameter that matters for skipping is stable."


def markdown(data, r, reg, code_text, top):
    lines = ["# Compose stability report", "", "**Verdict:** " + code_text, ""]
    lines += ["| Module | Strong skipping | Restartable | Skippable | With unstable parameters |",
              "|---|---|---|---|---|"]
    for m in data["modules"]:
        comps = [c for c in data["composables"] if c["module"] == m["name"] and c["restartable"]]
        bad = [c for c in comps if unstable_params(c)]
        state = {True: "on", False: "off", None: "not stated"}[m["strong"]]
        lines.append("| %s | %s | %d | %d | %d |" % (
            m["name"], state, len(comps), sum(c["skippable"] for c in comps), len(bad)))
    lines.append("")
    for n in data["notes"]:
        lines.append("Note: " + n)
    if data["notes"]:
        lines.append("")

    if reg is not None:
        lines += ["## Worse than the baseline", ""]
        for e in reg[0]:
            lines.append("- **%s** (%s): %s" % (e["name"], e["module"], ", ".join(
                "`%s: %s`" % (p["name"], p["type"]) for p in e["params"])))
        if not reg[0]:
            lines.append("- none")
        if reg[1]:
            lines += ["", "Improved or removed: " + ", ".join(n for _, n in reg[1])]
        lines.append("")

    if r["fresh"]:
        lines += ["## New objects at the call site", "",
                  "These arguments are built again each time the caller recomposes, so the composable "
                  "gets a different object and cannot skip. Move the work to the ViewModel or wrap it "
                  "in `remember(keys)`.", ""]
        for f in cut(r["fresh"], top):
            lines.append("- %s: `%s(%s = %s)`" % (f["where"], f["composable"], f["param"], f["argument"]))
        more(r["fresh"], top, lines, "call sites")
        lines.append("")

    stale = r["stale"]
    if stale:
        off = all(not e["skippable"] for e in stale)
        lines += ["## Stale UI risk" + (" if you turn strong skipping on" if off else ""), "",
                  "The object can be changed in place. Under strong skipping the composable then sees "
                  "the same object, skips, and keeps showing the old values.", ""]
        for e in cut(stale, top):
            why = sorted({"%s (%s)" % (n, KIND_LABEL[k]) for k, n in e["causes"] if k in ("var", "mutable")})
            lines.append("- **%s**%s: %s" % (e["name"], at(e), ", ".join(why)))
        more(stale, top, lines, "composables")
        lines.append("")

    if r["promises"]:
        lines += ["## Promises to check", "",
                  "Marked @Stable or @Immutable (or listed in the stability config) but with "
                  "properties that can change without Compose knowing:", ""]
        for p in cut(r["promises"], top):
            lines.append("- **%s** (%s): %s" % (p["class"], p["module"], ", ".join("`%s`" % f for f in p["fields"])))
        more(r["promises"], top, lines, "classes")
        lines.append("")

    if r["causes"]:
        total = len(r["affected"])
        if r["strong"]:
            lines += ["## Why the parameters are unstable, widest cause first", "",
                      "Strong skipping is on, so these composables already skip when they get the same "
                      "object. Act on a cause here only when new but equal objects keep arriving and "
                      "profiling shows the recomposition matters.", ""]
        else:
            lines += ["## Root causes, widest first", "",
                      "Strong skipping (default since Kotlin 2.0.20) lets all of these skip for the same "
                      "object without touching the types. Fix any stale UI risk above first, then turn "
                      "it on. If you must stay without it, work through this list.", ""]
        for i, c in enumerate(cut(r["causes"], top), 1):
            lines.append("%d. **%s** - %s%s. Affects %s; after this step %d of %d are fully stable." % (
                i, c["name"], KIND_LABEL[c["kind"]],
                ", declared at " + c["declared"] if c["declared"] else "",
                plural(len(c["composables"]), "composable", "composables"), c["freed_so_far"], total))
            lines.append("   - Where: %s%s" % (", ".join("`%s`" % p for p in c["places"][:6]),
                         " and %d more" % (len(c["places"]) - 6) if len(c["places"]) > 6 else ""))
            lines.append("   - Fix: " + c["fix"])
        more(r["causes"], top, lines, "causes")
        lines.append("")

    for title, group in (("Composables that cannot skip", r["blocked"]),
                         ("Composables that skip only for the same object", r["by_instance"])):
        if group:
            lines += ["## " + title, ""]
            for e in cut(group, top):
                lines.append("- **%s**%s" % (e["name"], at(e)))
                for p in e["params"]:
                    lines.append("  - `%s: %s`: %s" % (p["name"], p["type"], "; ".join(
                        dict.fromkeys(chain(x) for x in p["roots"]))))
            more(group, top, lines, "composables")
            lines.append("")

    if r["config"]:
        lines += ["## Stability config file", "",
                  "Safe entries for the library types above (save as `compose-stability.conf`):", "",
                  "```"] + r["config"] + ["```", ""]
    if r["opted_out"]:
        lines += ["Not skippable although no parameter is unstable (usually "
                  "`@NonSkippableComposable`): " + ", ".join(sorted({c["name"] for c in r["opted_out"]})), ""]
    if r["runtime"]:
        shown = ["%s(%s)" % (c["name"], ", ".join("%s: %s" % (p["name"], p["type"]) for p in ps))
                 for c, ps in r["runtime"]]
        lines += ["Decided at run time (interface, generic or class from another module; no action "
                  "unless profiling shows them recomposing): " + ", ".join(shown[:15])
                  + (" and %d more" % (len(shown) - 15) if len(shown) > 15 else ""), ""]
    return "\n".join(lines).rstrip() + "\n"


def at(entry):
    return " (%s)" % (entry["where"] or entry["module"])


def as_json(data, r, reg, code, text):
    def entry(e):
        return {"name": e["name"], "module": e["module"], "skippable": e["skippable"], "where": e["where"],
                "params": [{"name": p["name"], "type": p["type"],
                            "causes": [{"kind": k, "name": n, "path": list(path)} for k, n, path in p["roots"]]}
                           for p in e["params"]]}
    out = {"exit_code": code, "verdict": text, "modules": data["modules"], "notes": data["notes"],
           "cannot_skip": [entry(e) for e in r["blocked"]],
           "skip_only_same_object": [entry(e) for e in r["by_instance"]],
           "stale_ui_risk": [e["name"] for e in r["stale"]],
           "root_causes": r["causes"], "promises_to_check": r["promises"],
           "new_objects_at_call_site": r["fresh"], "stability_config": r["config"],
           "opted_out": sorted({c["name"] for c in r["opted_out"]})}
    if reg is not None:
        out["regressions"] = [entry(e) for e in reg[0]]
        out["improved_or_removed"] = [n for _, n in reg[1]]
    return json.dumps(out, indent=2, ensure_ascii=False) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain Jetpack Compose compiler stability reports.")
    ap.add_argument("reports", nargs="+", help="report folder(s), or a project folder to search")
    ap.add_argument("--source", help="Kotlin source folder: adds file:line and finds arguments rebuilt at call sites")
    ap.add_argument("--baseline", help="earlier report folder; exit 1 only when something got worse")
    ap.add_argument("--strict", action="store_true", help="exit 1 for unstable parameters under strong skipping too")
    ap.add_argument("--top", type=int, default=20, help="entries per section, 0 for all (default 20)")
    ap.add_argument("--json", action="store_true", help="JSON instead of Markdown")
    ap.add_argument("--output", help="write the report to this file instead of stdout")
    args = ap.parse_args(argv)
    try:
        data = load(args.reports)
        sources = Sources(args.source) if args.source else None
        result = analyse(data, sources)
        reg = regressions(result, analyse(load([args.baseline]))) if args.baseline else None
        code, text = verdict(data, result, reg, args.strict)
        out = as_json(data, result, reg, code, text) if args.json else markdown(
            data, result, reg, text, max(0, args.top))
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(out)
        else:
            sys.stdout.write(out)
    except (InputError, OSError) as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
