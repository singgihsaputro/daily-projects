#!/usr/bin/env python3
"""Write amounts in Indonesian words (terbilang) for invoices, kwitansi and cheques, and check them.

    python3 terbilang.py words 1250000                     # satu juta dua ratus lima puluh ribu rupiah
    python3 terbilang.py words "Rp1.250.000" --style title --wrap "#"
    python3 terbilang.py words 1250000 --lang en           # one million two hundred fifty thousand rupiah
    python3 terbilang.py number "seratus dua puluh lima ribu rupiah"      # 125000
    python3 terbilang.py check invoices.csv --amount total --words terbilang
    python3 terbilang.py fill invoices.csv --amount total --out with_words.csv

`check` reads a CSV and reports rows whose written amount doesn't match the figure
(exit code 1 when any do). `fill` writes a copy of the CSV with a terbilang column.
Standard library only; reads and writes only the files named.
"""
import argparse
import csv
import io
import json
import re
import sys
from decimal import Decimal, InvalidOperation

ONES = ["nol", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh", "delapan", "sembilan"]
SCALES = [(10 ** 15, "kuadriliun"), (10 ** 12, "triliun"), (10 ** 9, "miliar"), (10 ** 6, "juta"), (10 ** 3, "ribu")]
EN_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
           "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
EN_SCALES = [(10 ** 15, "quadrillion"), (10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (10 ** 3, "thousand")]
MAX = 10 ** 18 - 1


# ---------- number -> words ----------

def _below_1000_id(n):
    words = []
    hundreds, rest = divmod(n, 100)
    if hundreds == 1:
        words.append("seratus")
    elif hundreds:
        words += [ONES[hundreds], "ratus"]
    if rest == 10:
        words.append("sepuluh")
    elif rest == 11:
        words.append("sebelas")
    elif 12 <= rest <= 19:
        words += [ONES[rest - 10], "belas"]
    elif rest >= 20:
        tens, unit = divmod(rest, 10)
        words += [ONES[tens], "puluh"] + ([ONES[unit]] if unit else [])
    elif rest:
        words.append(ONES[rest])
    return words


def words_id(n):
    """Whole number -> Indonesian words, KBBI spelling (miliar, triliun)."""
    if n == 0:
        return "nol"
    words = []
    for value, name in SCALES:
        group, n = divmod(n, value)
        if group:
            if group == 1 and name == "ribu":
                words.append("seribu")
            else:
                words += _below_1000_id(group) + [name]
    words += _below_1000_id(n)
    return " ".join(words)


def _below_1000_en(n):
    words = []
    hundreds, rest = divmod(n, 100)
    if hundreds:
        words += [EN_ONES[hundreds], "hundred"]
    if rest >= 20:
        tens, unit = divmod(rest, 10)
        words.append(EN_TENS[tens] + ("-" + EN_ONES[unit] if unit else ""))
    elif rest:
        words.append(EN_ONES[rest])
    return words


def words_en(n):
    if n == 0:
        return "zero"
    words = []
    for value, name in EN_SCALES:
        group, n = divmod(n, value)
        if group:
            words += _below_1000_en(group) + [name]
    words += _below_1000_en(n)
    return " ".join(words)


def to_words(amount, lang="id", currency="rupiah", style="lower", wrap=None, cents="sen"):
    """Decimal amount -> words with currency. Cents (if any) as 'sen' / 'cents', or as digits after 'koma'."""
    amount = Decimal(amount)
    negative = amount < 0
    amount = abs(amount)
    whole = int(amount)
    if whole > MAX:
        raise ValueError("amount too large (max %d)" % MAX)
    frac = amount - whole
    spell = words_id if lang == "id" else words_en
    text = spell(whole)
    c = int((frac * 100).quantize(Decimal("1"))) if frac else 0
    if frac and (cents == "digits" or not currency or frac * 100 != c):
        # "dua belas koma lima": digit by digit, as Indonesian reads decimals.
        digits = format(frac.normalize(), "f").split(".")[1]
        names = ONES if lang == "id" else EN_ONES
        text += (" koma " if lang == "id" else " point ") + " ".join(names[int(d)] for d in digits)
        if currency:
            text += " " + currency
    else:
        if currency:
            text += " " + currency
        if c:
            # "... rupiah lima puluh sen" / "... rupiah and fifty cents"
            text += (" " + spell(c) + " sen") if lang == "id" else (" and " + spell(c) + (" cent" if c == 1 else " cents"))
    if negative:
        text = "minus " + text
    if style == "title":
        text = " ".join(w[:1].upper() + w[1:] for w in text.split(" "))
        text = "-".join(p[:1].upper() + p[1:] for p in text.split("-"))
    elif style == "upper":
        text = text.upper()
    elif style == "sentence":
        text = text[:1].upper() + text[1:]
    if wrap:
        text = "%s %s %s" % (wrap, text, wrap)
    return text


# ---------- words -> number ----------

ID_UNITS = {w: i for i, w in enumerate(ONES)}
ID_UNITS.update({"sepuluh": 10, "sebelas": 11, "seratus": 100, "seribu": 1000, "sejuta": 10 ** 6})
ID_SPELLINGS = {"milyar": "miliar", "milliar": "miliar", "trilyun": "triliun", "trilliun": "triliun",
                "kwadriliun": "kuadriliun", "empatbelas": "empat belas"}
ID_BIG = {"ribu": 10 ** 3, "juta": 10 ** 6, "miliar": 10 ** 9, "triliun": 10 ** 12, "kuadriliun": 10 ** 15}
EN_UNITS = {w: i for i, w in enumerate(EN_ONES)}
EN_UNITS.update({w: i * 10 for i, w in enumerate(EN_TENS) if w})
EN_BIG = {name: value for value, name in EN_SCALES}
CURRENCY_WORDS = {"rupiah", "rp", "idr", "dollar", "dollars", "only", "saja", "dan", "and"}


def to_number(text):
    """Indonesian or English words -> Decimal. Raises ValueError for words it doesn't know."""
    t = text.lower()
    t = re.sub(r"[#=*_()\[\].,:;/]+", " ", t)
    for wrong, right in ID_SPELLINGS.items():
        t = re.sub(r"\b%s\b" % wrong, right, t)
    t = t.replace("-", " ")
    tokens = [w for w in t.split() if w]
    if not tokens:
        raise ValueError("no words")
    negative = tokens[0] == "minus"
    if negative:
        tokens = tokens[1:]
    # Split off cents ("... rupiah lima puluh sen", "... and fifty cents") and "koma" decimals.
    cents_tokens, frac_digits = None, None
    if tokens and tokens[-1] in ("sen", "cent", "cents"):
        cut = max((i for i, w in enumerate(tokens) if w in ("rupiah", "dan", "and", "dollars", "dollar")), default=None)
        if cut is None:
            raise ValueError("can't tell where the cents start")
        cents_tokens, tokens = tokens[cut + 1:-1], tokens[:cut]
    for sep in ("koma", "point"):
        if sep in tokens:
            i = tokens.index(sep)
            frac_digits, tokens = [w for w in tokens[i + 1:] if w not in CURRENCY_WORDS], tokens[:i]
    words = [w for w in tokens if w not in CURRENCY_WORDS]
    whole = _parse_whole(words)
    value = Decimal(whole)
    if cents_tokens is not None:
        c = _parse_whole([w for w in cents_tokens if w not in CURRENCY_WORDS])
        if c >= 100:
            raise ValueError("cents must be below 100")
        value += Decimal(c) / 100
    if frac_digits is not None:
        digits = []
        for w in frac_digits:
            if w in ID_UNITS and ID_UNITS[w] < 10:
                digits.append(str(ID_UNITS[w]))
            elif w in EN_UNITS and EN_UNITS[w] < 10:
                digits.append(str(EN_UNITS[w]))
            else:
                raise ValueError("unknown digit word %r after koma/point" % w)
        value += Decimal("0." + "".join(digits)) if digits else 0
    return -value if negative else value


def _parse_whole(words):
    if not words:
        raise ValueError("no number words")
    total, group, current = 0, 0, 0
    last_big = None
    i = 0
    while i < len(words):
        w = words[i]
        if w in ("puluh", "belas", "ratus", "hundred"):
            raise ValueError("%r without a number before it" % w)
        if w in ID_UNITS or w in EN_UNITS:
            n = ID_UNITS.get(w, EN_UNITS.get(w))
            nxt = words[i + 1] if i + 1 < len(words) else None
            if w in ("seribu", "sejuta"):
                big = 1000 if w == "seribu" else 10 ** 6
                if (last_big is not None and big >= last_big) or group or current:
                    raise ValueError("%r is out of order" % w)
                total += big
                last_big = big
                i += 1
                continue
            if nxt == "belas":
                current += n + 10
                i += 2
            elif nxt == "puluh":
                current += n * 10
                i += 2
            elif nxt in ("ratus", "hundred"):
                if current:
                    raise ValueError("misplaced %r" % nxt)
                group += n * 100
                i += 2
            else:
                current += n
                i += 1
            continue
        if w in ID_BIG or w in EN_BIG:
            big = ID_BIG.get(w, EN_BIG.get(w))
            amount = group + current
            if last_big is not None and big >= last_big:
                raise ValueError("%r is out of order" % w)
            if amount == 0:
                raise ValueError("%r without a number before it" % w)
            total += amount * big
            group = current = 0
            last_big = big
            i += 1
            continue
        raise ValueError("unknown word %r" % w)
    return total + group + current


# ---------- amounts in text form ----------

def parse_amount(text, locale="id"):
    """'Rp1.250.000,50', '1250000', 'IDR 1,250,000.50' -> Decimal. locale decides a lone separator."""
    s = str(text).strip()
    negative = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = re.sub(r"(?i)^[-(]?\s*(rp\.?|idr|usd|\$)?\s*", "", s).rstrip(")").replace(" ", "").replace("\u00a0", "")
    s = re.sub(r"(?i)[,.]?-$", "", s)  # "Rp 50.000,-"
    if not re.match(r"^[\d.,]+$", s or "x"):
        raise ValueError("not an amount: %r" % text)
    if "." in s and "," in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        parts = s.split(sep)
        if len(parts) > 2 or (len(parts[-1]) == 3 and len(parts) == 2 and locale in ("id", "en") and
                              (sep == "." if locale == "id" else sep == ",")):
            dec = None  # thousands separators only
        else:
            dec = sep
    else:
        dec = None
    if dec:
        thousands = "." if dec == "," else ","
        s = s.replace(thousands, "").replace(dec, ".")
    else:
        s = s.replace(".", "").replace(",", "")
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ValueError("not an amount: %r" % text)
    return -value if negative else value


# ---------- CSV ----------

def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        data = f.read()
    try:
        dialect = csv.Sniffer().sniff(data[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(data), dialect))
    if not rows:
        raise ValueError("empty CSV")
    return rows[0], rows[1:], dialect


def column(header, name):
    lowered = [h.strip().lower() for h in header]
    if name.strip().lower() in lowered:
        return lowered.index(name.strip().lower())
    raise ValueError("no column %r; columns are: %s" % (name, ", ".join(header)))


def check_csv(path, amount_col, words_col, locale="id"):
    header, rows, _ = read_csv(path)
    a, w = column(header, amount_col), column(header, words_col)
    results = {"rows": len(rows), "ok": 0, "mismatches": [], "unreadable": []}
    for i, row in enumerate(rows, start=2):
        if len(row) <= max(a, w) or not row[a].strip():
            continue
        try:
            figure = parse_amount(row[a], locale)
        except ValueError as e:
            results["unreadable"].append({"line": i, "column": header[a], "value": row[a], "error": str(e)})
            continue
        try:
            written = to_number(row[w])
        except ValueError as e:
            results["unreadable"].append({"line": i, "column": header[w], "value": row[w], "error": str(e)})
            continue
        if written == figure:
            results["ok"] += 1
        else:
            results["mismatches"].append({"line": i, "figure": str(figure), "words": row[w], "words_mean": str(written),
                                          "should_be": to_words(figure)})
    return results


def fill_csv(path, out, amount_col, words_col="terbilang", locale="id", **style):
    header, rows, dialect = read_csv(path)
    a = column(header, amount_col)
    try:
        w = column(header, words_col)
    except ValueError:
        header.append(words_col)
        w = len(header) - 1
    errors = []
    for i, row in enumerate(rows, start=2):
        while len(row) < len(header):
            row.append("")
        if not row[a].strip():
            continue
        try:
            row[w] = to_words(parse_amount(row[a], locale), **style)
        except ValueError as e:
            errors.append({"line": i, "value": row[a], "error": str(e)})
    with open(out, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=dialect.delimiter, quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return {"rows": len(rows), "written": len(rows) - len(errors), "errors": errors, "out": out}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Indonesian amounts in words (terbilang): write, read and check.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    style_args = argparse.ArgumentParser(add_help=False)
    style_args.add_argument("--lang", choices=["id", "en"], default="id")
    style_args.add_argument("--currency", default=None, help='word after the amount (default "rupiah"; "" for none)')
    style_args.add_argument("--style", choices=["lower", "sentence", "title", "upper"], default="lower")
    style_args.add_argument("--wrap", help='characters around the words, e.g. "#" gives "# ... #"')
    style_args.add_argument("--cents", choices=["sen", "digits"], default="sen",
                            help="decimals as sen/cents (default) or digit by digit after koma")
    p = sub.add_parser("words", parents=[style_args], help="amount -> words")
    p.add_argument("amount", help="1250000, Rp1.250.000, 1.250.000,50 ...")
    p.add_argument("--locale", choices=["id", "en"], default="id", help="how to read a lone . or , (default id: 1.250 = 1250)")
    p = sub.add_parser("number", help="words -> amount")
    p.add_argument("words", nargs="+")
    for name in ("check", "fill"):
        p = sub.add_parser(name, parents=[style_args] if name == "fill" else [],
                           help="check a CSV's written amounts" if name == "check" else "add a terbilang column to a CSV")
        p.add_argument("csv")
        p.add_argument("--amount", required=True, help="column with the figure")
        p.add_argument("--words", default="terbilang", help="column with the words (default terbilang)")
        p.add_argument("--locale", choices=["id", "en"], default="id")
        if name == "fill":
            p.add_argument("--out", required=True, help="where to write the new CSV (never the input file)")
        p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "words":
            currency = args.currency if args.currency is not None else "rupiah"
            print(to_words(parse_amount(args.amount, args.locale), args.lang, currency, args.style, args.wrap, args.cents))
            return 0
        if args.cmd == "number":
            value = to_number(" ".join(args.words))
            print(format(value.normalize(), "f") if value != value.to_integral() else int(value))
            return 0
        if args.cmd == "check":
            r = check_csv(args.csv, args.amount, args.words, args.locale)
            if args.json:
                print(json.dumps(r, indent=2, ensure_ascii=False))
            else:
                print("%d rows: %d match, %d don't, %d unreadable." % (r["rows"], r["ok"], len(r["mismatches"]), len(r["unreadable"])))
                for m in r["mismatches"]:
                    print("- line %d: %s, but the words say %s (\"%s\"). Should be: %s"
                          % (m["line"], m["figure"], m["words_mean"], m["words"], m["should_be"]))
                for u in r["unreadable"]:
                    print("- line %d: can't read %s %r: %s" % (u["line"], u["column"], u["value"], u["error"]))
            return 1 if r["mismatches"] or r["unreadable"] else 0
        if args.cmd == "fill":
            if args.out == args.csv:
                raise ValueError("--out must be a new file, not the input")
            currency = args.currency if args.currency is not None else "rupiah"
            r = fill_csv(args.csv, args.out, args.amount, args.words, args.locale, lang=args.lang, currency=currency,
                         style=args.style, wrap=args.wrap, cents=args.cents)
            print(json.dumps(r, indent=2, ensure_ascii=False) if args.json else
                  "Wrote %s: %d rows with words%s." % (r["out"], r["written"],
                                                      ", %d unreadable amounts" % len(r["errors"]) if r["errors"] else ""))
            return 1 if r["errors"] else 0
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
