#!/usr/bin/env python3
"""Explain npm ERESOLVE / pnpm / yarn peer-dependency conflicts and the fix for each.

Reads the failing install output (npm 7+ "ERESOLVE unable to resolve dependency tree"
or "could not resolve", pnpm "unmet peer", yarn berry YN0060) and, optionally,
package.json, then reports for every conflict: which package wants which peer
range, what the project has, which way out exists (upgrade or replace the package,
move the peer, an npm override, or --legacy-peer-deps and its risk), and the
commands to check before changing anything.

Usage:
    python3 peer_conflicts.py INSTALL_OUTPUT.txt [--package-json package.json] [--json]

Standard library only, offline: it suggests `npm view` commands instead of calling
the registry. Exit code 1 when it finds conflicts, 2 when it finds nothing to read.
"""
import argparse
import json
import re
import sys

PREFIX = re.compile(r"^(?:npm (?:ERR!|error|warn|WARN)\s?)")
WHILE = re.compile(r"While resolving: (\S+)")
FOUND = re.compile(r"^Found: (\S+)")
COULD_NOT = re.compile(r"^Could not resolve dependency:")
PEER_LINE = re.compile(r"^(peer|peerOptional|dev|optional)?\s*(@?[^@\s\"]+)@\"([^\"]*)\" from (.+?)\s*$")
CONFLICTING = re.compile(r"^Conflicting peer dependency: (\S+)")
PNPM_PARENT = re.compile(r"^[\s│├└┬─]*[├└]─[┬─]\s+(@?[^\s]+)\s+(\S+)\s*$")
PNPM_UNMET = re.compile(r"✕ (?:unmet|missing) peer (@?[^@\s]+)@\"?([^\":]+)\"?(?::\s*found\s+(\S+))?")
YARN = re.compile(r"(@?[\w./-]+) is listed by your project with version (\S+), which doesn't satisfy what (@?[\w./-]+) "
                  r"(?:and other dependencies )?requests? \(([^)]+)\)")

# Well-known conflicts: (peer package, requiring package) -> advice.
KNOWN = [
    (("react", "react-beautiful-dnd"),
     "react-beautiful-dnd is no longer maintained and never declared React 18 support. Replace it with "
     "@hello-pangea/dnd, a maintained fork with the same API: change the import paths and the package name."),
    (("react", "@testing-library/react-hooks"),
     "@testing-library/react-hooks only supports React 16/17. From @testing-library/react 13.1 on, renderHook is "
     "built in: uninstall react-hooks and import { renderHook } from '@testing-library/react'."),
    (("@types/react", "@testing-library/react-hooks"),
     "@testing-library/react-hooks only supports React 16/17 types. Use renderHook from @testing-library/react "
     "13.1+ and uninstall @testing-library/react-hooks."),
    (("react", "enzyme-adapter-react-16"),
     "Enzyme has no official adapter for React 17 or 18. Migrate the tests to React Testing Library."),
    (("typescript", "react-scripts"),
     "react-scripts 5 (Create React App) declares TypeScript ^3.2.1 || ^4 and is no longer developed. Keep "
     "TypeScript 4.9, or move the app to Vite (the usual way out of CRA)."),
    (("eslint", None),
     "ESLint 9 changed the config format (flat config); many plugins only declare eslint ^8. Upgrade the plugin to a "
     "version that lists ^9, or stay on eslint 8 until it does."),
]


def strip(line):
    line = line.rstrip("\n")
    line = PREFIX.sub("", line)
    return line


def split_pkg(spec):
    """'@scope/name@1.2.3' -> ('@scope/name', '1.2.3')."""
    if spec.startswith("@"):
        name, _, ver = spec[1:].partition("@")
        return "@" + name, ver
    name, _, ver = spec.partition("@")
    return name, ver


# ---------- a small semver range checker ----------

def parse_ver(v):
    m = re.match(r"^v?(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?(?:-([\w.]+))?", v.strip())
    if not m:
        return None
    parts = [m.group(1), m.group(2), m.group(3)]
    nums = tuple(int(p) if p and p.isdigit() else None for p in parts)
    return nums, m.group(4)


def _cmp(a, b):
    for x, y in zip(a, b):
        if x != y:
            return -1 if x < y else 1
    return 0


def _comparators(part):
    """One space-separated set like '>=16.8.0 <18' or '^17.0.0' -> list of (op, (maj, min, pat))."""
    part = part.strip()
    if not part or part in ("*", "x", "latest"):
        return []
    hy = re.match(r"^(\S+)\s+-\s+(\S+)$", part)
    if hy:
        return _comparators(">=" + hy.group(1)) + [("<=", _full(parse_ver(hy.group(2))[0]))]
    out = []
    for tok in part.split():
        m = re.match(r"^(\^|~|>=|<=|>|<|=)?(.+)$", tok)
        op, v = m.group(1) or "", m.group(2)
        pv = parse_ver(v)
        if not pv:
            continue
        (maj, mi, pa), _ = pv
        if op == "^":
            lo = (maj, mi or 0, pa or 0)
            if maj > 0 or mi is None:
                hi = (maj + 1, 0, 0)
            elif (mi or 0) > 0 or pa is None:
                hi = (0, (mi or 0) + 1, 0)
            else:
                hi = (0, 0, (pa or 0) + 1)
            out += [(">=", lo), ("<", hi)]
        elif op == "~":
            lo = (maj, mi or 0, pa or 0)
            hi = (maj, (mi or 0) + 1, 0) if mi is not None else (maj + 1, 0, 0)
            out += [(">=", lo), ("<", hi)]
        elif op in ("", "=") and (mi is None or pa is None):
            lo = (maj, mi or 0, 0)
            hi = (maj + 1, 0, 0) if mi is None else (maj, mi + 1, 0)
            out += [(">=", lo), ("<", hi)]
        else:
            out.append((op or "=", _full((maj, mi, pa))))
    return out


def _full(t):
    return tuple(x or 0 for x in t)


def satisfies(version, rng):
    """True/False when it can tell, None when the range is too exotic."""
    pv = parse_ver(version)
    if not pv:
        return None
    v = _full(pv[0])
    for alt in rng.split("||"):
        comps = _comparators(alt)
        ok = True
        for op, bound in comps:
            c = _cmp(v, bound)
            if not {"=": c == 0, ">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0}[op]:
                ok = False
                break
        if ok:
            return True
    return False


def majors_allowed(rng):
    """Majors a range accepts, as a short text: '^16.8.0 || ^17.0.0' -> '16, 17'."""
    majors = []
    for alt in rng.split("||"):
        comps = _comparators(alt)
        exact = [b for op, b in comps if op == "="]
        if exact:
            majors.append(exact[0][0])
            continue
        lo = max([b for op, b in comps if op in (">=", ">")], default=(0, 0, 0))
        his = [(op, b) for op, b in comps if op in ("<", "<=")]
        if not his:
            majors.append("%d+" % lo[0])
            continue
        op, b = his[0]
        hi = b[0] - 1 if op == "<" and b[1:] == (0, 0) else b[0]
        majors += list(range(lo[0], hi + 1))
    seen = []
    for m in majors:
        if m not in seen:
            seen.append(m)
    return ", ".join(str(m) for m in seen) or rng


# ---------- parsing ----------

def parse(text):
    """Returns (tool, conflicts). A conflict: peer, wanted range, found version, required_by (pkg@ver), kind, chain."""
    lines = [strip(l) for l in text.splitlines()]
    conflicts = []
    if any("ERESOLVE" in l for l in lines):
        tool = "npm"
        found, found_by, resolving = None, [], None
        i = 0
        while i < len(lines):
            l = lines[i].strip()
            m = WHILE.search(l)
            if m:
                resolving = m.group(1)
            m = FOUND.match(l)
            if m:
                found = m.group(1)
                found_by = []
                j = i + 1
                while j < len(lines) and lines[j].strip() and not COULD_NOT.match(lines[j].strip()):
                    pm = PEER_LINE.match(lines[j].strip())
                    if pm:
                        found_by.append("%s (%s%s)" % (pm.group(4), pm.group(1) + " " if pm.group(1) else "", pm.group(3)))
                    j += 1
            if COULD_NOT.match(l) and i + 1 < len(lines):
                pm = PEER_LINE.match(lines[i + 1].strip())
                if pm:
                    kind, peer, wanted, by = pm.groups()
                    chain = []
                    j = i + 2
                    while j < len(lines) and lines[j].strip():
                        cm = PEER_LINE.match(lines[j].strip())
                        if cm:
                            chain.append("%s@\"%s\" from %s" % (cm.group(2), cm.group(3), cm.group(4)))
                        j += 1
                    fname, fver = split_pkg(found) if found else (peer, None)
                    conflicts.append({"peer": peer, "wanted": wanted, "found": fver if fname == peer else None,
                                      "required_by": by, "kind": kind or "peer", "chain": chain,
                                      "found_from": found_by, "resolving": resolving})
            m = CONFLICTING.match(l)
            if m and conflicts:
                conflicts[-1]["conflicting"] = m.group(1)
            i += 1
        return tool, conflicts
    if any("unmet peer" in l or "missing peer" in l for l in lines):
        tool, parent = "pnpm", None
        for l in lines:
            pm = PNPM_PARENT.match(l)
            if pm and "✕" not in l:
                parent = "%s@%s" % (pm.group(1), pm.group(2))
            um = PNPM_UNMET.search(l)
            if um:
                conflicts.append({"peer": um.group(1), "wanted": um.group(2).strip(), "found": um.group(3),
                                  "required_by": parent or "?", "kind": "peer", "chain": [], "found_from": []})
        return tool, conflicts
    ym = [m for m in (YARN.search(l) for l in lines) if m]
    if ym:
        for m in ym:
            conflicts.append({"peer": m.group(1), "wanted": m.group(4), "found": m.group(2), "required_by": m.group(3),
                              "kind": "peer", "chain": [], "found_from": ["the root project"]})
        return "yarn", conflicts
    return None, []


def advise(group, pkg_json=None):
    """One package that declares peers the project doesn't satisfy -> the ways out."""
    req = group[0]["required_by"]
    req_name, req_ver = split_pkg(req)
    root_deps = {}
    if pkg_json:
        for k in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            root_deps.update(pkg_json.get(k) or {})
    peers = []
    for c in group:
        found = c.get("found") or (split_pkg(c["conflicting"])[1] if c.get("conflicting") else None)
        peers.append({"peer": c["peer"], "wanted": c["wanted"], "found": found, "kind": c["kind"],
                      "satisfies": satisfies(found, c["wanted"]) if found else None,
                      "majors": majors_allowed(c["wanted"])})
    direct = req_name in root_deps if pkg_json else None
    chain = sorted({x for c in group for x in c.get("chain", [])})
    options = []
    for (peer, requirer), text in KNOWN:
        if any(p["peer"] == peer for p in peers) and (requirer is None or requirer == req_name):
            options.append({"title": "Known fix", "text": text})
            break
    have = ", ".join("%s %s" % (p["peer"], p["found"] or "(your version)") for p in peers)
    options.append({"title": "Upgrade %s" % req_name,
                    "text": "Check whether a newer %s declares support for %s. If one does, upgrade it%s." % (
                        req_name, have, "" if direct is not False else
                        " (it isn't in your package.json: `npm ls %s` shows which package brings it; upgrade that one)"
                        % req_name),
                    "commands": ["npm view %s version" % req_name, "npm view %s@latest peerDependencies" % req_name]})
    options.append({"title": "Or move the peer%s to what %s %s accepts" % ("s" if len(peers) > 1 else "", req_name, req_ver),
                    "text": "; ".join("%s %s (majors %s)" % (p["peer"], p["wanted"], p["majors"]) for p in peers) +
                            ". Only if the rest of the project works with those versions.",
                    "commands": ["npm ls %s" % " ".join(p["peer"] for p in peers)]})
    override = {p["peer"]: ("$" + p["peer"]) if (not pkg_json or p["peer"] in root_deps) else (p["found"] or "<version>")
                for p in peers}
    options.append({"title": "Or override, after checking it works",
                    "text": "If %s works with %s in practice (common for libraries that haven't updated their peer "
                            "range), accept it with an npm override scoped to this package (npm 8.3+), then run the "
                            "tests. pnpm: pnpm.peerDependencyRules.allowedVersions; yarn: packageExtensions." % (req_name, have),
                    "snippet": json.dumps({"overrides": {req_name: override}}, indent=2)})
    return {"required_by": req, "direct_dependency": direct, "chain": chain, "peers": peers,
            "severity": "low" if all(p["kind"] == "peerOptional" for p in peers) else "high", "options": options}


def analyze(text, pkg_json=None):
    tool, conflicts = parse(text)
    groups, seen = {}, set()
    for c in conflicts:
        k = (c["peer"], c["wanted"], c["required_by"])
        if k in seen:
            continue
        seen.add(k)
        groups.setdefault(c["required_by"], []).append(c)
    return {"tool": tool, "conflicts": [advise(g, pkg_json) for g in groups.values()],
            "peer_mismatches": len(seen)}


LAST_RESORT = ("**Last resort for all of them: `--legacy-peer-deps`** (or `legacy-peer-deps=true` in .npmrc). It skips "
               "peer checks for every package, now and in CI, and hides this conflict and any future one. Prefer a "
               "scoped override. Never use `--force`: it can install a broken tree.")


def to_markdown(r):
    out = ["# Peer dependency conflicts", ""]
    if not r["conflicts"]:
        return "\n".join(out + ["No peer-dependency conflict found in this output.", ""])
    n = len(r["conflicts"])
    out += ["%s: %d package%s with peer requirements the project doesn't meet." % (r["tool"], n, "" if n == 1 else "s"), ""]
    for i, g in enumerate(r["conflicts"], 1):
        out += ["## %d. %s" % (i, g["required_by"]), ""]
        out += ["- wants **%s %s**, the project has %s%s" % (
            p["peer"], p["wanted"], p["found"] or "another version",
            " (optional peer, often only TypeScript types)" if p["kind"] == "peerOptional" else "") for p in g["peers"]]
        out.append("")
        if g["chain"]:
            out += ["Pulled in by: " + "; ".join("`%s`" % x for x in g["chain"]), ""]
        for o in g["options"]:
            out += ["**%s.** %s" % (o["title"], o["text"]), ""]
            if o.get("commands"):
                out += ["```bash"] + o["commands"] + ["```", ""]
            if o.get("snippet"):
                out += ["```json", o["snippet"], "```", ""]
    out += [LAST_RESORT, ""]
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain npm/pnpm/yarn peer-dependency conflicts.")
    ap.add_argument("output", help="the failing install output (copy it from the terminal or CI log)")
    ap.add_argument("--package-json", help="the project's package.json, to tell direct from transitive dependencies")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    with open(args.output, encoding="utf-8", errors="replace") as f:
        text = f.read()
    pkg = None
    if args.package_json:
        with open(args.package_json, encoding="utf-8") as f:
            pkg = json.load(f)
    r = analyze(text, pkg)
    if r["tool"] is None:
        sys.stderr.write("No ERESOLVE, unmet-peer or YN0060 messages found. Paste the full install output.\n")
        return 2
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r))
    return 1 if r["conflicts"] else 0


if __name__ == "__main__":
    sys.exit(main())
