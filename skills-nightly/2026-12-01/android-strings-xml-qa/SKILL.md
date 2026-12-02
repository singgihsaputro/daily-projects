---
name: android-strings-xml-qa
description: Checks an Android app's translations (res/values-*/strings.xml) against the default language and fixes what breaks at runtime or fails the build. Finds format arguments that don't match (%1$s vs %d, which crash with IllegalFormatException), unescaped apostrophes (aapt2 errors), plurals missing the quantities a language needs (Russian few/many, Arabic zero..many) or using "zero" where Android never picks it, string-array length mismatches, keys only in one locale, translated translatable="false" strings, lost HTML markup, and missing translations with per-locale coverage. Use when the user adds or reviews translations, gets a translation-related crash or aapt2 error, or asks to check or localize Android strings.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android strings.xml Translation QA

Translations break apps in quiet ways: a translator swaps `%1$s` and `%2$d` and the
screen crashes only in that language; an apostrophe in French fails the build; a
Russian plural without `few` reads wrong for 2, 3 and 4. This skill checks every
`values-*` folder against the default one and fixes what it finds.

## What you need

The module's `res/` folder, usually `app/src/main/res` (repeat for each module and
flavor that has strings, e.g. `feature/cart/src/main/res`, `app/src/pro/res`).

## Steps

1. Run the checker (Python 3.8+, standard library only; it only reads files):

   ```bash
   python3 scripts/strings_qa.py app/src/main/res
   ```

   Options: `--base values` (the default-language folder), `--base-lang en` (its
   language, used for region folders such as `values-en-rGB`), `--all` (also
   show notes), `--json`, `--strict` (exit 1 on warnings too). It exits 1 when there
   are errors, so it can run in CI.

2. Fix the **errors** first; each one is a crash, a build failure or wrong text:

   | Check | Fix |
   |---|---|
   | `format` | Make the translation use the same arguments and types as the base. Positions may move (`%2$d … %1$s` is fine); types may not (`%1$s` → `%1$d` crashes). |
   | `apostrophe` | Write `\'`, or wrap the whole text in double quotes. |
   | `plurals` | Add the missing quantities; `references/plurals.md` lists them per language with examples. |
   | `array` | Make the `string-array` the same length and order as the base. |
   | `extra` | Add the key to the base language, or delete it if the base key was renamed. |
   | `xml` | Fix the XML (unclosed tag, `&` not written as `&amp;`). |

3. Then the **warnings**: `missing` translations (send the list to the translators
   or translate them yourself if the user asks), `markup` lost or added (`<b>`, `<a>`),
   `not-translatable` strings that were translated, `quantity "zero"` in a language
   that never uses it (use a separate string for "no items").

4. When you translate or fix text yourself, keep the placeholders, `<xliff:g>` blocks
   and markup exactly, write natural text for the locale, and use the plural forms
   that language needs. Re-run the checker until it reports no errors.

## Output

A short summary (locales, coverage, error count), then the fixes as edits to the
right `values-*/…xml` files. For strings you can't translate confidently, list them
for a human translator instead of guessing.

## Limits

- It compares translations with the default language; it doesn't know whether a
  string is used, or whether a translation is good.
- `values-xx-rYY` folders are treated as overlays on `values-xx` (or on the default
  when `xx` is the base language), so their missing keys aren't reported.
- Strings that are not used with `getString(id, args)` but contain `%` should carry
  `formatted="false"`; without it, the checker treats `%x` as an argument.
