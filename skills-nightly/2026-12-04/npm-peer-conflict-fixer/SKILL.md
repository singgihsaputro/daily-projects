---
name: npm-peer-conflict-fixer
description: Explains and fixes npm "ERESOLVE unable to resolve dependency tree" / "ERESOLVE could not resolve" errors, pnpm "unmet peer" warnings and yarn YN0060 peer-dependency mismatches. Groups the conflicts by the package that declares the peer, shows which version the project has against the range it wants, and gives the ways out in order (known replacements such as react-beautiful-dnd to @hello-pangea/dnd or react-hooks to renderHook, upgrading the package, moving the peer, a scoped npm override) with the risk of --legacy-peer-deps and --force. Use when npm install fails with ERESOLVE, CI breaks after a React/ESLint/TypeScript upgrade, or the user asks whether to use --legacy-peer-deps.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# npm Peer Conflict Fixer

`ERESOLVE unable to resolve dependency tree` means a package declared which versions
of another package it works with (a *peer*), and the project has a different one.
The error text says which, but buried in 20 lines. The usual reaction,
`--legacy-peer-deps`, turns off the check for every package. This skill reads the
output and picks the narrowest fix.

## What you need

The full failing output, from the terminal or the CI log:

```bash
npm install 2>&1 | tee install.txt        # or: pnpm install / yarn install
```

and the project's `package.json` (to tell direct from transitive dependencies).

## Steps

1. Run the analyzer (Python 3.8+, standard library only, offline):

   ```bash
   python3 scripts/peer_conflicts.py install.txt --package-json package.json
   ```

   It handles npm 7-10, pnpm and yarn berry output. `--json` for machine-readable
   output; exit code 1 means conflicts were found.

2. For each package in the report, take the first option that applies:
   1. **Known fix**: an unmaintained package with a maintained replacement, or a
      package whose job moved into another (`references/known-conflicts.md`).
   2. **Upgrade the package** that declares the peer: run the `npm view` commands
      the report gives; if a newer version lists the peer version you have, upgrade.
   3. **Move the peer** to a version the package accepts, if nothing else in the
      project needs the newer one.
   4. **Scoped override**: when the package works fine with the newer peer and only
      its declared range is stale, add the `overrides` snippet (npm 8.3+;
      `pnpm.peerDependencyRules.allowedVersions` for pnpm; `packageExtensions` for
      yarn), install, and run the tests and the app.

3. Make the change in `package.json`, run the install again (delete
   `node_modules` and the lockfile only if the user agrees), and run the tests.

4. Only suggest `--legacy-peer-deps` when nothing else is possible, and say what it
   costs: it turns off peer checks for every package, in CI too. Never suggest
   `--force`.

## Output

Per conflicting package: what it wants, what the project has, the fix you chose and
why, and the exact `package.json` change. If you ran `npm view`, quote what it said.

## Limits

- Offline: it doesn't know which newer versions exist; it gives the `npm view`
  commands to find out.
- An override makes npm accept a version the package's authors haven't declared;
  only tests and use show whether it really works.
