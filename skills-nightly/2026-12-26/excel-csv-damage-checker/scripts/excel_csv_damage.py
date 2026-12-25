#!/usr/bin/env python3
"""Find (and where provable, undo) the damage Excel does to a CSV file.

Python 3.8+, standard library only. Reads local files, never the network.
Exit code: 0 nothing found, 1 damage found, 2 the input could not be read.
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import zipfile
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from xml.etree import ElementTree

CERTAIN, LIKELY, POSSIBLE = "certain", "likely", "possible"
MAX_ROWS = {1048576: "Excel's limit (.xlsx)", 65536: "the limit of old Excel (.xls)"}
MAX_CELL = 32767
REPLACED = chr(0xFFFD)

MONTHS = {}
for _names in ("jan feb mar apr may jun jul aug sep oct nov dec",
               "jan feb mar apr mei jun jul agu sep okt nov des"):
    for _i, _name in enumerate(_names.split(), 1):
        MONTHS[_name] = _i
MONTHS.update({"agt": 8, "ags": 8, "sept": 9})
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
DAY_MONTH = re.compile(r"^(\d{1,2})-(%s)$" % _MON, re.I)
MONTH_YEAR = re.compile(r"^(%s)-(\d{2})$" % _MON, re.I)
FULL_DATE = re.compile(r"^(\d{1,4})[/.-](\d{1,2})[/.-](\d{1,4})$")
PAIR = re.compile(r"^(\d{1,2})\s?[-/.]\s?(\d{1,2})$")
NAMED = re.compile(r"^([A-Za-z]{3,9})[- ]?(\d{1,4})$")
SCI = re.compile(r"^([+-]?)(\d)(?:[.,](\d+))?[eE]([+-]?)(\d{1,3})$")
E_CODE = re.compile(r"^\d+[eE]\d+$")
ERRORS = {"#NAME?", "#REF!", "#VALUE!", "#DIV/0!", "#NUM!", "#NULL!", "#SPILL!", "#CALC!"}
LOST_CHAR = re.compile(r"[^\W\d_]\?[^\W\d_]")

PHONE_WORDS = {"phone", "tel", "telp", "telepon", "telephone", "hp", "wa", "whatsapp",
               "mobile", "msisdn", "cell", "cellphone", "ponsel", "handphone", "fax", "nohp"}
ZIP_WORDS = {"zip", "zipcode", "postal", "postcode", "kodepos", "plz"}
GTIN_WORDS = {"ean", "upc", "gtin", "barcode", "barkode"}
DATE_WORDS = {"date", "tanggal", "tgl", "day", "hari", "birthday", "dob", "period",
              "periode", "month", "bulan", "week"}
CODE_WORDS = {"size", "ukuran", "range", "age", "ages", "usia", "umur", "gene", "genes",
              "symbol", "sku", "code", "kode", "part", "lot", "batch", "model", "grade",
              "kelas", "score", "skor", "variant", "varian", "ratio", "house", "unit"}
ID_WORDS = CODE_WORDS | PHONE_WORDS | ZIP_WORDS | GTIN_WORDS | {
    "id", "no", "nomor", "number", "num", "account", "acct", "rekening", "rek", "order",
    "invoice", "faktur", "resi", "tracking", "awb", "imei", "serial", "card", "npwp",
    "nik", "ktp", "kk", "nip", "nisn", "nis", "bpjs", "ssn", "isbn", "routing", "aba",
    "vat", "employee", "customer", "iccid"}
FIXED_WIDTH = {"nisn": 10, "bpjs": 13, "ssn": 9}
# National mobile numbers that are written with a leading 0: first digits, lengths without it.
TRUNK = {"ID": (r"8[1-9]", 9, 12), "GB": (r"7", 10, 10), "AU": (r"4", 9, 9),
         "FR": (r"[67]", 9, 9), "DE": (r"1[567]", 10, 11), "NL": (r"6", 9, 9),
         "MY": (r"1", 9, 10)}
ZIP_WIDTH = {"US": 5, "DE": 5, "FR": 5, "IT": 5, "ES": 5, "MY": 5, "AU": 4}


class InputError(Exception):
    pass


# ---------------------------------------------------------------- reading

class Table(object):
    def __init__(self, path, header, rows, delimiter=",", encoding="utf-8", notes=None):
        self.path, self.header, self.rows = path, header, rows  # rows: [(sheet row, [cells])]
        self.delimiter, self.encoding, self.notes = delimiter, encoding, notes or []

    def column(self, index):
        for number, cells in self.rows:
            value = cells[index].strip() if index < len(cells) else ""
            if value:
                yield number, value


def decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16"), "utf-16"
    if data[:3] == b"\xef\xbb\xbf":
        try:
            return data[3:].decode("utf-8"), "utf-8 with BOM"
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return data.decode("cp1252"), "Windows-1252 (ANSI)"
        except UnicodeDecodeError:
            return data.decode("latin-1"), "latin-1"


def guess_delimiter(text):
    sample = text[:200000].splitlines()[:50]
    best, best_score = ",", 0.0
    for delimiter in ",;\t|":
        widths = [len(row) for row in csv.reader(sample, delimiter=delimiter) if row]
        if not widths or widths[0] < 2:
            continue
        score = sum(1 for w in widths if w == widths[0]) / float(len(widths)) + widths[0] / 1000.0
        if score > best_score:
            best, best_score = delimiter, score
    return best


def read_table(path, sheet=None, delimiter=None):
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as error:
        raise InputError("cannot read %s: %s" % (path, error.strerror))
    if not data.strip():
        raise InputError("%s is empty" % path)
    if data[:4] == b"PK\x03\x04":
        return read_xlsx(path, sheet)
    if data[:4] == b"\xd0\xcf\x11\xe0":
        raise InputError("%s is an old .xls workbook: save it as .xlsx first" % path)
    if b"\x00" in data[:2000] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise InputError("%s is a binary file, not a CSV" % path)
    text, encoding = decode(data)
    first = re.match(r"sep=(.)\r?\n", text)
    if first:
        delimiter = delimiter or first.group(1)
        text = text[first.end():]
    delimiter = delimiter or guess_delimiter(text)
    csv.field_size_limit(10 ** 9)
    try:
        records = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error as error:
        raise InputError("%s is not a readable CSV: %s" % (path, error))
    table = build(path, records)
    table.delimiter, table.encoding = delimiter, encoding
    return table


def build(path, records):
    start = next((i for i, row in enumerate(records) if any(c.strip() for c in row)), None)
    if start is None:
        raise InputError("%s has no rows" % path)
    header = [cell.strip() for cell in records[start]]
    rows = [(i + 1, row) for i, row in enumerate(records) if i > start and any(c.strip() for c in row)]
    if not rows:
        raise InputError("%s has a header but no data rows" % path)
    return Table(path, header, rows)


NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def read_xlsx(path, wanted=None):
    try:
        with zipfile.ZipFile(path) as book:
            return build(path, xlsx_records(book, path, wanted))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError):
        raise InputError("%s is not a readable .xlsx workbook" % path)


def xlsx_records(book, path, wanted):
    names = set(book.namelist())
    root = ElementTree.fromstring(book.read("xl/workbook.xml"))
    targets = {r.get("Id"): r.get("Target") for r in ElementTree.fromstring(
        book.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", NS)}
    sheets = [(s.get("name"), targets.get(s.get(REL), "")) for s in root.findall("m:sheets/m:sheet", NS)]
    if wanted is not None:
        sheets = [s for s in sheets if s[0] == wanted]
        if not sheets:
            raise InputError("%s has no sheet named %r" % (path, wanted))
    target = sheets[0][1]
    target = target.lstrip("/") if target.startswith("/") else "xl/" + target
    properties = root.find("m:workbookPr", NS)
    epoch = date(1904, 1, 1) if properties is not None and properties.get("date1904") in ("1", "true") \
        else date(1899, 12, 30)
    shared = []
    if "xl/sharedStrings.xml" in names:
        for item in ElementTree.fromstring(book.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append(text_of(item))
    formats = []
    if "xl/styles.xml" in names:
        styles = ElementTree.fromstring(book.read("xl/styles.xml"))
        custom = {f.get("numFmtId"): f.get("formatCode", "") for f in styles.findall("m:numFmts/m:numFmt", NS)}
        for xf in styles.findall("m:cellXfs/m:xf", NS):
            formats.append((int(xf.get("numFmtId", "0")), custom.get(xf.get("numFmtId"), "")))
    records = []
    for row in ElementTree.fromstring(book.read(target)).iter("{%s}row" % NS["m"]):
        number = int(row.get("r", len(records) + 1))
        while len(records) < number:
            records.append([])
        cells = records[number - 1]
        for cell in row.findall("m:c", NS):
            letters = re.match(r"[A-Z]+", cell.get("r", ""))
            index = len(cells)
            if letters:
                index = 0
                for letter in letters.group(0):
                    index = index * 26 + ord(letter) - 64
                index -= 1
            while len(cells) <= index:
                cells.append("")
            cells[index] = xlsx_value(cell, shared, formats, epoch)
    return records


def text_of(item):
    """Text of a string item, without the phonetic guides East Asian files carry."""
    parts = [t.text or "" for t in item.findall("m:t", NS)]
    parts += [t.text or "" for t in item.findall("m:r/m:t", NS)]
    return "".join(parts)


def xlsx_value(cell, shared, formats, epoch):
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        node = cell.find("m:is", NS)
        return text_of(node) if node is not None else ""
    node = cell.find("m:v", NS)
    raw = node.text if node is not None and node.text else ""
    if not raw:
        return ""
    if kind == "s":
        return shared[int(raw)]
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if kind in ("str", "e", "d"):
        return raw
    number_id, code = formats[int(cell.get("s", "0"))] if formats else (0, "")
    number = Decimal(raw)
    bare = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code).lower()
    if (14 <= number_id <= 22 and number_id not in (18, 19, 20, 21)) or re.search(r"d|y|mmm", bare):
        try:
            day = epoch + timedelta(days=int(number))
        except OverflowError:
            return plain(number)
        english = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month - 1]
        if number_id == 16 or bare in ("d-mmm", "dd-mmm"):
            return "%d-%s" % (day.day, english)
        if number_id == 17 or bare == "mmm-yy":
            return "%s-%02d" % (english, day.year % 100)
        return day.isoformat()
    text = plain(number)
    if re.match(r"^0{2,}$", bare) and text.isdigit():
        text = text.zfill(len(bare))
    return text


def plain(number):
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


# ---------------------------------------------------------------- helpers

def words(header):
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", header)
    return set(re.findall(r"[a-z]+", spaced.lower()))


def is_zip(tokens):
    return bool(tokens & ZIP_WORDS) or {"kode", "pos"} <= tokens


def gtin_ok(digits):
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0 and int(digits) > 0


def isbn10_ok(text):
    return bool(re.match(r"^\d{9}[\dXx]$", text)) and sum(
        (10 - i) * (10 if c in "Xx" else int(c)) for i, c in enumerate(text)) % 11 == 0


def routing_ok(digits):
    return len(digits) == 9 and int(digits) > 0 and sum(
        int(d) * w for d, w in zip(digits, (3, 7, 1) * 3)) % 10 == 0


def unmojibake(text):
    """'AndrÃ©' -> 'André'; None when the text is not double-encoded UTF-8."""
    if not any(0xC2 <= ord(c) <= 0xF4 for c in text):
        return None
    raw = bytearray()
    for char in text:
        try:
            raw += char.encode("cp1252")
        except UnicodeEncodeError:
            if ord(char) > 255:
                return None
            raw.append(ord(char))
    try:
        fixed = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return None
    return fixed if fixed != text else None


def sci_parts(value):
    """(significant digits, exponent, decimals) of 8.99123E+12, or None."""
    match = SCI.match(value)
    if not match:
        return None
    sign, lead, rest, minus, exponent = match.groups()
    exponent = int(exponent) * (-1 if minus == "-" else 1)
    return lead + (rest or ""), exponent, len(rest or "")


def sci_full(value):
    """The whole number when the notation still holds every digit, else None."""
    parts = sci_parts(value)
    if parts is None or parts[1] < 0 or value.startswith("-"):
        return None
    digits, exponent, _ = parts
    if len(digits) - 1 < exponent or len(digits) > 15 or digits[exponent + 1:].strip("0"):
        return None
    return digits[:exponent + 1]


def to_sci(number, decimals, trim):
    exponent = number.adjusted()
    mantissa = (number.scaleb(-exponent)).quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    if mantissa >= 10:
        mantissa, exponent = (mantissa / 10).quantize(Decimal(1).scaleb(-decimals)), exponent + 1
    text = str(mantissa)
    if trim and "." in text:
        text = text.rstrip("0").rstrip(".")
    return "%sE%s%02d" % (text, "-" if exponent < 0 else "+", abs(exponent))


def date_guesses(value, others):
    """What a value now showing as a date may have been typed as."""
    match = DAY_MONTH.match(value)
    if match:
        day, name = int(match.group(1)), match.group(2)
        month = MONTHS[name.lower()]
        if any(re.match(r"^\d+\.\d+$", o) for o in others) and \
                not any(re.match(r"^\d+\s?[-/]\s?\d+", o) for o in others):
            return ["%d.%d" % (day, month)]
        if any(re.match(r"^[A-Za-z]+\d", o) for o in others):
            return ["%s%d" % (name.upper(), day)]
        return ["%d-%d" % (month, day)] + (["%d-%d" % (day, month)] if day != month else [])
    match = MONTH_YEAR.match(value)
    if match:
        return ["%s-%s" % (match.group(1).upper(), match.group(2)),
                "%d-%s" % (MONTHS[match.group(1).lower()], match.group(2))]
    match = FULL_DATE.match(value)
    if match and len(match.group(3)) == 4:
        return ["%d-%d" % (int(match.group(1)), int(match.group(2)))]
    return []


# ---------------------------------------------------------------- checks on one file

class Finding(object):
    def __init__(self, kind, column, certainty, hits, total, text, advice, fixable=False):
        self.kind, self.column, self.certainty = kind, column, certainty
        self.hits = hits  # [(row, value, restored or None)]
        self.total, self.text, self.advice, self.fixable = total, text, advice, fixable

    def as_dict(self, mask):
        return {"kind": self.kind, "column": self.column, "certainty": self.certainty,
                "count": len(self.hits), "values_in_column": self.total, "what": self.text,
                "advice": self.advice, "fixable_without_original": self.fixable,
                "rows": [{"row": r, "value": mask(v), "restored": mask(n) if n else None}
                         for r, v, n in self.hits]}


NEED_ORIGINAL = ("The lost digits are not in this file. Get them from the source system or an "
                 "untouched export and run again with --original.")


def check_column(table, index, country, width):
    header = table.header[index] or "(column %d)" % (index + 1)
    tokens = words(header)
    values = list(table.column(index))
    if not values:
        return []
    found = []
    add = lambda *args, **kw: found.append(Finding(args[0], header, *args[1:], **kw))
    total = len(values)
    idlike = bool(tokens & ID_WORDS)

    # Cells Excel could not show, or evaluated as a formula.
    hashes = [(r, v, None) for r, v in values if re.match(r"^#{2,}$", v)]
    if hashes:
        add("hashes", CERTAIN, hashes, total, "The column was too narrow, and Excel saved the ##### it "
            "showed instead of the value.", "Widen the column in the workbook and save the CSV again.")
    errors = [(r, v, None) for r, v in values if v.upper() in ERRORS]
    if errors:
        add("formula_error", CERTAIN, errors, total, "Excel saved a formula error instead of a value. "
            "#NAME? also appears when text starts with =, + or - (such as -promo).",
            "Take these cells from the original; import the column as Text.")
    long_cells = [(r, v[:40] + "...", None) for r, v in values if len(v) == MAX_CELL]
    if long_cells:
        add("cell_limit", CERTAIN, long_cells, total, "The text is exactly 32,767 characters, the most an "
            "Excel cell holds: the rest was cut off.", NEED_ORIGINAL)

    # Text encoding.
    broken = [(r, v, unmojibake(v)) for r, v in values]
    broken = [hit for hit in broken if hit[2]]
    if broken:
        add("mojibake", CERTAIN, broken, total, "UTF-8 text was opened as Windows-1252, so accents and quotes "
            "turned into pairs such as Ã© or â€™.", "Reversible: --fix writes the right characters.",
            fixable=True)
    lost = [(r, v, None) for r, v in values if REPLACED in v or (
        re.match(r"^\?[? ]+$", v) or (LOST_CHAR.search(v) and "/" not in v and "=" not in v))]
    if lost:
        add("lost_characters", LIKELY, lost, total, "Characters were replaced by ? or by the "
            "replacement sign. Excel does "
            "this when it saves as \"CSV (Comma delimited)\", which has no room for them.",
            "Not reversible. Export again and save as \"CSV UTF-8 (Comma delimited)\".")

    # Codes that became dates.
    if not tokens & DATE_WORDS:
        dates = [(r, v) for r, v in values if DAY_MONTH.match(v) or MONTH_YEAR.match(v)]
        others = [v for _, v in values if not (DAY_MONTH.match(v) or MONTH_YEAR.match(v) or FULL_DATE.match(v))
                  and v.lower() not in ("-", "n/a", "na", "null", "none")]
        if any(PAIR.match(o) for o in others) or tokens & {"size", "ukuran"}:
            dates += [(r, v) for r, v in values if FULL_DATE.match(v) and len(FULL_DATE.match(v).group(3)) == 4]
        only_periods = not others and all(MONTH_YEAR.match(v) for _, v in dates)
        coded = bool(tokens & CODE_WORDS)
        if dates and (coded or not only_periods):
            level = CERTAIN if coded and others else LIKELY if coded or others else POSSIBLE
            hits = [(r, v, " or ".join(date_guesses(v, others)) + " ?") for r, v in sorted(dates)]
            add("dates", level, hits, total, "Codes, sizes or decimals were read as dates (1-2 becomes "
                "2-Jan or 1-Feb, MARCH1 becomes 1-Mar, 1.5 becomes 1-May where the comma is the decimal sign).",
                "The date does not say what was typed; the values shown are guesses and --fix leaves them "
                "alone. Use --original, or confirm each one.")

    # Numbers in scientific notation.
    sci = [(r, v, sci_full(v)) for r, v in values if sci_parts(v)]
    measured = any(sci_parts(v)[1] < 0 for _, v, _ in sci) or any(
        re.match(r"^-?\d*[.,]\d+$", v) for _, v in values)
    if sci and (idlike or not measured):
        long_ones = [h for h in sci if sci_parts(h[1])[1] >= 11 and h[2] is None]
        whole = [h for h in sci if h[2] is not None]
        codes = [h for h in sci if 0 <= sci_parts(h[1])[1] < 11 and h[2] is None and sci_parts(h[1])[2] == 2]
        if long_ones:
            kept = max(len(sci_parts(v)[0]) for _, v, _ in long_ones)
            distinct = len(set(v for _, v, _ in long_ones))
            text = "Numbers of 12 digits or more were saved in scientific notation. At most the first " \
                   "%d digits are left." % kept
            if distinct < len(long_ones):
                text += " %d rows now share %d values, so do not match or deduplicate on this column." % (
                    len(long_ones), distinct)
            add("scientific", CERTAIN if idlike else LIKELY, long_ones, total, text,
                "If you still have the workbook (.xlsx), it holds the first 15 digits: format the column "
                "as Number with 0 decimals and save the CSV again, or pass it as --original. Otherwise "
                "the digits have to come from the source system.")
        if whole:
            add("scientific_whole", LIKELY, whole, total, "Whole numbers were written in scientific notation, "
                "but every digit is still there.", "Reversible: --fix writes them out.", fixable=True)
        if codes and (idlike or len(codes) < total):
            hits = []
            for r, v, _ in codes:
                digits, exponent, _ = sci_parts(v)
                short = digits.rstrip("0") or "0"
                hits.append((r, v, "%sE%d ?" % (short, exponent - len(short) + 1)))
            add("e_codes", LIKELY, hits, total, "Codes made of digits around an E (such as 12E5) were read as "
                "scientific notation.", "The original could also have had more zeros (120E4), so --fix leaves "
                "them alone. Confirm them, or use --original.")

    # Whole numbers with .0 added by a data tool.
    dotted = [(r, v, v[:-2]) for r, v in values if re.match(r"^\d+\.0$", v)]
    clean = {r: v for r, v in values}
    clean.update({r: n for r, _, n in sci if n})
    if dotted and all(re.match(r"^\d+(\.0)?$", v) for _, v in values) and (
            idlike or min(len(v) for _, v, _ in dotted) >= 12):
        add("dot_zero", LIKELY, dotted, total, "The identifiers end in .0: a tool such as pandas stored the "
            "column as decimal numbers, usually because some cells were empty.",
            "Reversible: --fix removes the .0. In pandas, read the column with dtype=str.", fixable=True)
        clean.update({r: n for r, _, n in dotted})

    digits = [(r, v) for r, v in clean.items() if re.match(r"^\d+$", v)]
    if digits:
        found.extend(check_precision(header, digits, total))
        zeros = check_zeros(header, tokens, digits, [v for _, v in values], total, country, width)
        if zeros:
            raw = dict(values)
            zeros.hits = [(r, raw[r], n) for r, _, n in zeros.hits]
            found.append(zeros)
    if tokens & PHONE_WORDS:
        plus = [v for _, v in values if v.startswith("+")]
        prefixes = set(v[1:3] for v in plus)
        bare = [(r, v, "+" + v) for r, v in digits if v[:2] in prefixes and 10 <= len(v) <= 15]
        if bare:
            add("lost_plus", LIKELY, bare, total, "The + of the country code was dropped; other rows still "
                "have it.", "--fix puts the + back.", fixable=True)
    return found


def check_precision(header, digits, total):
    long_ones = [(r, v) for r, v in digits if len(v) >= 16]
    if not long_ones:
        return []
    hits = [(r, v, None) for r, v in long_ones if not v[15:].strip("0")]
    if not hits:
        return []
    chance = [10.0 ** -(len(v) - 15) for _, v in long_ones]
    expected = sum(chance)
    if len(hits) == len(long_ones):
        product = 1.0
        for p in chance:
            product *= p
        level = CERTAIN if product <= 0.0011 else POSSIBLE
    elif len(hits) >= 3 and len(hits) > expected + 4 * expected ** 0.5 + 1:
        level = LIKELY
    else:
        return []
    text = "Excel keeps 15 digits. In %d of the %d numbers with 16 digits or more, everything after the " \
           "15th digit is 0; by chance it would be about %s." % (
               len(hits), len(long_ones), "%d" % round(expected) if expected >= 1 else "none")
    if level == POSSIBLE:
        text += " With so few values this can still be a coincidence."
    return [Finding("precision", header, level, hits, total, text, NEED_ORIGINAL + " The workbook does not "
                    "have them either.")]


def check_zeros(header, tokens, digits, values, total, country, width):
    def finding(level, hits, text, fixable=True):
        advice = "--fix puts the zeros back." if fixable else \
            "Check one against the source. If it has a fixed length N, run again with --width \"%s=N\"." % header
        return Finding("leading_zeros", header, level, hits, total, text, advice, fixable) if hits else None

    def padded(size, shortest):
        return [(r, v, v.zfill(size)) for r, v in digits if shortest <= len(v) < size]

    if width:
        return finding(LIKELY, padded(width, 1), "Values are shorter than the %d digits you gave." % width)

    # Proof by check digit.
    if tokens & GTIN_WORDS or "sku" in tokens:
        good = [v for _, v in digits if 7 <= len(v) <= 14 and gtin_ok(v)]
        if tokens & GTIN_WORDS or len(good) >= 0.8 * len(digits):
            hits = [(r, v, v.zfill(8 if len(v) == 7 else 12)) for r, v in digits
                    if len(v) in (7, 9, 10, 11) and gtin_ok(v)]
            if hits:
                return finding(CERTAIN, hits, "Barcodes lost their leading zeros. The check digit is right "
                               "once the zeros are back.")
            return None
    if "isbn" in tokens:
        return finding(CERTAIN, [(r, v, v.zfill(10)) for r, v in digits if 7 <= len(v) < 10
                                 and isbn10_ok(v.zfill(10))],
                       "ISBN-10 numbers lost their leading 0. The check digit is right once it is back.")
    if tokens & {"routing", "aba"}:
        return finding(CERTAIN, [(r, v, v.zfill(9)) for r, v in digits if len(v) in (7, 8)
                                 and routing_ok(v.zfill(9))],
                       "US routing numbers lost their leading 0. The check digit is right once it is back.")

    if tokens & PHONE_WORDS:
        trunk = country if country in TRUNK else None
        if trunk is None and country is None and len(digits) >= 3:
            pattern = re.compile(r"^8[1-9]\d{7,10}$")
            local = [v for _, v in digits if pattern.match(v)]
            rest = [v for _, v in digits if not v.startswith(("62", "08", "8", "02"))]
            if len(local) >= 3 and not rest and len(set(len(v) for v in local)) > 1:
                trunk = "ID"
        if trunk:
            start, low, high = TRUNK[trunk]
            pattern = re.compile(r"^%s" % start)
            hits = [(r, v, "0" + v) for r, v in digits if low <= len(v) <= high and pattern.match(v)]
            return finding(LIKELY, hits, "Mobile numbers (%s) lost their leading 0." % trunk)
        return None

    if is_zip(tokens):
        if country == "ID" or {"kode", "pos"} <= tokens or "kodepos" in tokens:
            return None  # Indonesian postcodes start at 10110
        size = ZIP_WIDTH.get(country)
        if size is None:
            lengths = [len(v) for _, v in digits]
            size = max(set(lengths), key=lengths.count)
            if size < 4 or lengths.count(size) < 0.6 * len(lengths) or max(lengths) > size:
                return None
        return finding(LIKELY, padded(size, size - 2),
                       "Postcodes of %d digits lost their leading zeros." % size)

    for name, size in FIXED_WIDTH.items():
        if name in tokens:
            return finding(LIKELY, padded(size, size - 5), "A %s number has %d digits; these lost their "
                           "leading zeros." % (name.upper(), size))
    if "npwp" in tokens:
        size = 16 if any(len(v) == 16 for _, v in digits) else 15
        return finding(LIKELY, padded(size, 12), "NPWP numbers in this file have %d digits; these lost their "
                       "leading zeros." % size)

    # Some rows still have their zeros.
    zero_led = set(len(v) for _, v in digits if v.startswith("0") and len(v) > 1)
    if len(digits) == len(values) and len(zero_led) == 1:
        size = zero_led.pop()
        if size >= 3 and max(len(v) for _, v in digits) == size:
            return finding(LIKELY, padded(size, 1), "Other rows are padded with zeros to %d digits; these "
                           "are shorter." % size)
    # Fixed length with a few short values: only a hint.
    if tokens & ID_WORDS and not zero_led and len(digits) >= 8 and len(digits) == len(values):
        lengths = [len(v) for _, v in digits]
        size = max(set(lengths), key=lengths.count)
        numbers = [int(v) for _, v in digits]
        if size >= 5 and lengths.count(size) >= 0.7 * len(lengths) and max(lengths) == size \
                and numbers != sorted(numbers):
            return finding(POSSIBLE, padded(size, size - 2), "Nearly all values have %d digits and none "
                           "starts with 0; the shorter ones may have lost their zeros." % size, fixable=False)
    return None


# ---------------------------------------------------------------- comparing with the original

LABELS = {"leading_zeros": "leading zeros lost", "scientific": "scientific notation",
          "precision": "digits after the 15th set to 0", "dates": "turned into a date",
          "date_format": "date written in another format", "lost_plus": "leading + lost",
          "mojibake": "wrong text encoding", "lost_characters": "characters replaced by ?",
          "number_format": "number rewritten (trailing zeros lost)", "error": "##### or a formula error",
          "cell_limit": "text cut at 32,767 characters", "case": "true/false rewritten",
          "dot_zero": ".0 added"}


def number_forms(text):
    """What Excel may write for a typed number: {form: kind}."""
    forms = {}
    body = text[1:] if text.startswith("+") else text
    if re.match(r"^\d+$", body):
        stripped = body.lstrip("0") or "0"
        kept = stripped[:15] + "0" * (len(stripped) - 15) if len(stripped) > 15 else stripped
        if len(stripped) >= 12:
            for decimals in range(0, 15):
                forms[to_sci(Decimal(kept), decimals, False)] = "scientific"
                forms[to_sci(Decimal(kept), decimals, True)] = "scientific"
        if kept != stripped:
            forms[kept] = "precision"
        elif text.startswith("+"):
            forms[stripped] = "lost_plus"
        elif stripped != body:
            forms[stripped] = "leading_zeros"
        forms[kept + ".0"] = "dot_zero"
    elif re.match(r"^\d*\.\d+$", body) and len(body) <= 16:
        forms[plain(Decimal(body))] = "number_format"
    elif E_CODE.match(body) and int(re.split("[eE]", body)[1]) < 300:
        number = Decimal(body)
        if number:
            forms[to_sci(number, 2, False)] = "scientific"
            forms[to_sci(number, 5, True)] = "scientific"
            if number.adjusted() < 15:
                forms[plain(number)] = "scientific"
    forms.pop(text, None)
    return forms


def date_numbers(text):
    match = FULL_DATE.match(re.sub(r"[T ]\d{1,2}:\d{2}.*$", "", text))
    return tuple(int(g) for g in match.groups()) if match else None


def compare_cell(original, value):
    """Kind of Excel damage that turns original into value, or None for a real edit."""
    kind = number_forms(original).get(value)
    if kind:
        return kind
    if re.match(r"^#{2,}$", value) or value.upper() in ERRORS:
        return "error"
    if len(value) == MAX_CELL and original.startswith(value):
        return "cell_limit"
    if value.lower() == original.lower() and value in ("TRUE", "FALSE"):
        return "case"
    typed = date_numbers(original)
    shown = date_numbers(value)
    if typed and shown:
        short = lambda parts: sorted(p % 100 if p > 99 else p for p in parts)
        if short(typed) == short(shown):
            return "date_format"
    numbers = None
    pair, named = PAIR.match(original), NAMED.match(original)
    if pair:
        numbers = {int(pair.group(1)), int(pair.group(2))}
    elif named and named.group(1).lower()[:3] in MONTHS:
        numbers = {MONTHS[named.group(1).lower()[:3]], int(named.group(2)) % 100}
    if numbers:
        match = DAY_MONTH.match(value)
        if match and {int(match.group(1)), MONTHS[match.group(2).lower()]} == numbers:
            return "dates"
        match = MONTH_YEAR.match(value)
        if match and {MONTHS[match.group(1).lower()], int(match.group(2))} == numbers:
            return "dates"
        if shown and shown[2] > 99 and {shown[0], shown[1]} == numbers:
            return "dates"
        if shown and shown[0] > 99 and {shown[1], shown[2]} == numbers:
            return "dates"
    if unmojibake(value) == original:
        return "mojibake"
    if "?" in value and original.encode("cp1252", "replace").decode("cp1252") == value:
        return "lost_characters"
    return None


class Comparison(object):
    def __init__(self):
        self.damage = []      # (row, column index, value, original, kind)
        self.edits = []       # (row, column index, value, original)
        self.added, self.ambiguous, self.missing = [], [], []
        self.matched = 0
        self.key = None
        self.untrusted = set()  # columns where the original is damaged too
        self.new_columns = []


def match_columns(table, original):
    by_name = {name.lower(): i for i, name in reversed(list(enumerate(original.header)))}
    pairs = {}
    for i, name in enumerate(table.header):
        fixed = unmojibake(name) or name
        target = by_name.get(name.lower(), by_name.get(fixed.lower()))
        if target is not None:
            pairs[i] = target
    return pairs


def pick_key(table, original, pairs, name):
    if name:
        for i, target in pairs.items():
            if name.lower() in (table.header[i].lower(), original.header[target].lower()):
                return i
        raise InputError("--key %r is not a column of both files" % name)
    choices = []
    for i, target in pairs.items():
        values = [v for _, v in original.column(target)]
        if len(values) == len(original.rows) and len(set(values)) == len(values):
            forms = {}
            for value in values:
                for form in key_forms(value) | {value}:
                    forms[form] = forms.get(form, 0) + 1
            now = [v for _, v in table.column(i)]
            share = sum(1 for v in now if forms.get(v) == 1) / float(len(table.rows))
            named = bool(words(table.header[i]) & ID_WORDS) and share >= 0.5
            choices.append((not named, -round(share, 2), i))
    return min(choices)[2] if choices else None


def compare(table, original, key_name):
    pairs = match_columns(table, original)
    if not pairs:
        raise InputError("the two files have no column name in common")
    key = pick_key(table, original, pairs, key_name)
    if key is None:
        raise InputError("no column of the original is unique for every row: name one with --key")
    result = Comparison()
    result.key = table.header[key]
    result.new_columns = [i for i in range(len(table.header)) if i not in pairs]
    get = lambda cells, i: cells[i].strip() if i < len(cells) else ""
    exact, altered = {}, {}
    for position, (_, cells) in enumerate(original.rows):
        value = get(cells, pairs[key])
        if not value:
            continue
        exact.setdefault(value, []).append(position)
        for form in key_forms(value):
            if form != value:
                altered.setdefault(form, []).append(position)
    used = set()
    assigned = {}

    def score(cells, position):
        source = original.rows[position][1]
        return sum(1 for i, t in pairs.items() if i != key and get(cells, i) and (
            get(cells, i) == get(source, t) or compare_cell(get(source, t), get(cells, i))))

    postings = {}
    for position, (_, cells) in enumerate(original.rows):
        for i, target in pairs.items():
            if i != key:
                postings.setdefault((i, get(cells, target)), []).append(position)

    def best(cells, group, lossy):
        """(position, unclear): the original row that agrees most in the other columns."""
        candidates = [p for p in group if p not in used] if len(group) <= 50 else group
        if not candidates:
            return None, False
        filled = [i for i in pairs if i != key and get(cells, i)]
        if len(candidates) == 1 and (not lossy or not filled):
            return candidates[0], False
        if len(candidates) > 50:
            # Many rows share this damaged ID: first look for one that agrees everywhere.
            lists = [postings.get((i, get(cells, i)), []) for i in filled]
            lists = [found for found in lists if found]
            if lists:
                rare = min(lists, key=len)
                members = groups_as_sets.setdefault(id(group), set(group))
                full = [p for p in rare if p in members and p not in used and score(cells, p) == len(filled)]
                if full:
                    return (full[0], False) if len(full) == 1 else (None, True)
            candidates = [p for p in group if p not in used]
            if len(candidates) > 5000:
                return None, True
        ranked = sorted(((score(cells, p), p) for p in candidates), reverse=True)
        if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            return None, bool(ranked)
        if lossy and ranked[0][0] * 2 < len(filled):
            return None, True
        return ranked[0][1], False

    groups_as_sets = {}
    unclear = {}
    for index in (exact, altered):
        for number, cells in table.rows:
            if number in assigned:
                continue
            value = get(cells, key)
            position, tie = best(cells, index.get(value, []), bool(sci_parts(value)) or (
                index is altered and re.match(r"^\d{16,}$", value) is not None))
            unclear[number] = tie or unclear.get(number, False)
            if position is not None:
                assigned[number] = position
                used.add(position)
    for number, cells in table.rows:
        if number not in assigned:
            (result.ambiguous if unclear.get(number) else result.added).append(number)
            continue
        result.matched += 1
        source = original.rows[assigned[number]][1]
        for i, target in pairs.items():
            value, before = get(cells, i), get(source, target)
            if value == before:
                continue
            kind = compare_cell(before, value) if value and before else None
            if kind:
                result.damage.append((number, i, value, before, kind))
            else:
                result.edits.append((number, i, value, before))
    result.missing = [original.rows[p][0] for p in range(len(original.rows)) if p not in used]
    return result


def key_forms(value):
    forms = set(number_forms(value))
    pair, named = PAIR.match(value), NAMED.match(value)
    if pair:
        a, b = int(pair.group(1)), int(pair.group(2))
        couples = [(a, b), (b, a)]
    elif named and named.group(1).lower()[:3] in MONTHS:
        couples = [(int(named.group(2)), MONTHS[named.group(1).lower()[:3]])]
    else:
        couples = []
    for day, month in couples:
        if 1 <= day <= 31 and 1 <= month <= 12:
            for name, number in MONTHS.items():
                if number == month:
                    forms.add("%d-%s" % (day, name.title()))
                    forms.add("%02d-%s" % (day, name.title()))
    return forms


# ---------------------------------------------------------------- output

def make_mask(enabled):
    if not enabled:
        return lambda text: text
    return lambda text: re.sub(r"\d{7,}", lambda m: m.group(0)[:2] + "*" * (len(m.group(0)) - 4)
                               + m.group(0)[-2:], text)


def cell(text):
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= 60 else text[:57] + "..."


def plural(count, noun):
    return "%s %s%s" % (format(count, ","), noun, "" if count == 1 else "s")


def report_single(table, findings, notes, mask, examples):
    damage = [f for f in findings if f.certainty != POSSIBLE]
    maybe = [f for f in findings if f.certainty == POSSIBLE]
    out = ["# Excel damage report: %s" % os.path.basename(table.path), ""]
    if damage:
        cells = sum(len(f.hits) for f in damage)
        columns = []
        for f in damage:
            if f.column not in columns:
                columns.append(f.column)
        out.append("**%s in %s: %s.**" % (plural(cells, "damaged value"), plural(len(columns), "column"),
                                          ", ".join(columns)))
        fixable = sum(len(f.hits) for f in damage if f.fixable)
        out.append("%s can be restored from this file with `--fix`; %s." % (
            format(fixable, ","), "none needs the original" if fixable == cells
            else "the other %s need the original data" % format(cells - fixable, ",")))
    else:
        out.append("**No Excel damage found.**" if not maybe else
                   "**No clear damage found, but %s worth checking.**" % (
                       "1 thing is" if len(maybe) == 1 else "%d things are" % len(maybe)))
    out += ["", "%s, %s, separator `%s`, %s." % (
        plural(len(table.rows), "data row"), plural(len(table.header), "column"),
        {"\t": "tab"}.get(table.delimiter, table.delimiter), table.encoding)]
    out += ["", ] + ["- " + n for n in notes] if notes else []
    for title, group in (("", damage), ("## Worth checking", maybe)):
        if group and title:
            out += ["", title]
        for f in group:
            out += ["", "%s %s: %s" % ("###" if title else "##", f.column, HEADINGS[f.kind]), "",
                    "%s of %s (%s). %s" % (format(len(f.hits), ","), plural(f.total, "value"),
                                           f.certainty, f.text), ""]
            guess = f.kind in ("dates", "e_codes")
            shown = f.hits[:examples]
            if any(n for _, _, n in shown):
                out += ["| Row | In the file | %s |" % ("Perhaps" if guess else "Restored"), "|---|---|---|"]
                out += ["| %d | %s | %s |" % (r, cell(mask(v)), cell(mask((n or "").replace(" ?", ""))))
                        for r, v, n in shown]
            else:
                out += ["| Row | In the file |", "|---|---|"]
                out += ["| %d | %s |" % (r, cell(mask(v))) for r, v, _ in shown]
            if len(f.hits) > examples:
                out.append("\n...and %s." % plural(len(f.hits) - examples, "more row"))
            out += ["", f.advice]
    return "\n".join(out)


HEADINGS = {"hashes": "##### saved instead of values", "formula_error": "formula errors",
            "cell_limit": "text cut at 32,767 characters", "mojibake": "broken accents and symbols",
            "lost_characters": "characters replaced by ?", "dates": "codes turned into dates",
            "scientific": "digits lost to scientific notation",
            "scientific_whole": "scientific notation, digits intact",
            "e_codes": "codes with an E read as numbers", "dot_zero": ".0 added to identifiers",
            "precision": "digits after the 15th replaced by 0", "leading_zeros": "leading zeros lost",
            "lost_plus": "leading + lost"}


def report_compare(table, original, result, extra, notes, mask, examples):
    out = ["# Excel damage report: %s compared with %s" % (
        os.path.basename(table.path), os.path.basename(original.path)), ""]
    if result.damage:
        out.append("**%s changed by Excel, in %s.** %s can be restored with `--fix`." % (
            plural(len(result.damage), "value"), plural(len(set(d[1] for d in result.damage)), "column"),
            format(sum(1 for d in result.damage if d[1] not in result.untrusted), ",")))
    else:
        out.append("**Excel changed nothing in the rows that match.**")
    out += ["", "- Rows matched on `%s`: %s of %s" % (result.key, format(result.matched, ","),
                                                     format(len(table.rows), ","))]
    out.append("- Real edits (kept as they are): %s" % format(len(result.edits), ","))
    listing = lambda rows: ", ".join(str(r) for r in rows[:10]) + (", ..." if len(rows) > 10 else "")
    if result.added:
        out.append("- Rows not in the original (kept, not checked): %s (row %s)" % (
            format(len(result.added), ","), listing(result.added)))
    if result.ambiguous:
        out.append("- Rows whose damaged ID does not point to one original row (**not restored**): %s (row %s)" % (
            format(len(result.ambiguous), ","), listing(result.ambiguous)))
    if result.missing:
        out.append("- Original rows with no match in this file: %s (original row %s)" % (
            format(len(result.missing), ","), listing(result.missing)))
    out += ["- " + n for n in notes]
    groups = {}
    for number, i, value, before, kind in result.damage:
        groups.setdefault((i, kind), []).append((number, value, before))
    for (i, kind), hits in sorted(groups.items()):
        out += ["", "## %s: %s (%s)" % (table.header[i], LABELS[kind], format(len(hits), ",")), "",
                "| Row | In the file | Original |", "|---|---|---|"]
        out += ["| %d | %s | %s |" % (r, cell(mask(v)), cell(mask(b))) for r, v, b in hits[:examples]]
        if len(hits) > examples:
            out.append("\n...and %s." % plural(len(hits) - examples, "more row"))
    if result.edits:
        out += ["", "## Real edits, kept", "", "| Row | Column | In the file | Original |", "|---|---|---|---|"]
        out += ["| %d | %s | %s | %s |" % (r, table.header[i], cell(mask(v)) or "(empty)",
                                           cell(mask(b)) or "(empty)") for r, i, v, b in result.edits[:examples]]
        if len(result.edits) > examples:
            out.append("\n...and %s more." % format(len(result.edits) - examples, ","))
    if extra:
        out += ["", "## Damage the original does not explain", "",
                "In new rows or columns, or already in the original. Run again without `--original` for the "
                "details, on the `--fix` output if you made one.", ""]
        out += ["- %s: %s, %s (%s; row %s)" % (f.column, HEADINGS[f.kind], plural(len(f.hits), "value"),
                                               f.certainty, listing([h[0] for h in f.hits])) for f in extra]
    return "\n".join(out)


def write_fixed(table, changes, headers, path):
    rows = dict((number, list(cells)) for number, cells in table.rows)
    for (number, index), value in changes.items():
        rows[number][index] = value
    header = [headers.get(i, name) for i, name in enumerate(table.header)]
    try:
        with open(path, "x", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=table.delimiter)
            writer.writerow(header)
            for number, _ in table.rows:
                writer.writerow(rows[number])
    except FileExistsError:
        raise InputError("%s already exists: choose another name for --fix" % path)
    except OSError as error:
        raise InputError("cannot write %s: %s" % (path, error.strerror))


def table_notes(table):
    notes = []
    records = table.rows[-1][0]
    for limit, name in MAX_ROWS.items():
        if records == limit:
            notes.append("**The file ends at row %s, %s. Rows after that were probably cut off:** compare "
                         "the row count with the source." % (format(limit, ","), name))
    ragged = [r for r, cells in table.rows if len(cells) > len(table.header)
              and any(c.strip() for c in cells[len(table.header):])]
    if ragged:
        notes.append("%s more cells than the header (first: row %d); the extra cells are not checked." % (
            "1 row has" if len(ragged) == 1 else "%s rows have" % format(len(ragged), ","), ragged[0]))
    return notes


def parse_widths(items, table):
    widths = {}
    names = [h.lower() for h in table.header]
    for item in items or []:
        name, _, size = item.rpartition("=")
        if not name or not size.isdigit() or not 2 <= int(size) <= 40:
            raise InputError("--width needs COLUMN=DIGITS, for example --width \"Store Code=5\"")
        if name.strip().lower() not in names:
            raise InputError("--width: no column named %r" % name)
        widths[names.index(name.strip().lower())] = int(size)
    return widths


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find and undo what Excel did to a CSV file.")
    parser.add_argument("file", help="the CSV, TSV or .xlsx file to check")
    parser.add_argument("--original", help="an untouched export (CSV) or the workbook (.xlsx) to compare with")
    parser.add_argument("--key", help="column that identifies a row in both files (default: found by itself)")
    parser.add_argument("--fix", metavar="OUT.csv", help="write a repaired copy; the input is never changed")
    parser.add_argument("--country", help="two-letter country for phone numbers and postcodes, e.g. ID, US, GB")
    parser.add_argument("--width", action="append", metavar="COLUMN=N", help="fixed number of digits of a column")
    parser.add_argument("--sheet", help="sheet name for .xlsx files (default: the first)")
    parser.add_argument("--delimiter", help="separator, when the guess is wrong (use 'tab' for tabs)")
    parser.add_argument("--examples", type=int, default=5, help="rows shown per finding (default 5)")
    parser.add_argument("--mask", action="store_true", help="hide the middle of long numbers in the report")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        return run(args)
    except InputError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2


def run(args):
    delimiter = "\t" if args.delimiter in ("tab", "\\t") else args.delimiter
    if delimiter and len(delimiter) != 1:
        raise InputError("--delimiter must be one character")
    country = args.country.upper() if args.country else None
    if country and not re.match(r"^[A-Z]{2}$", country):
        raise InputError("--country needs a two-letter code such as ID or US")
    country = "GB" if country == "UK" else country
    table = read_table(args.file, args.sheet, delimiter)
    widths = parse_widths(args.width, table)
    notes = table_notes(table)
    mask = make_mask(args.mask)
    examples = max(1, args.examples)
    changes, original, result = {}, None, None
    headers = {i: unmojibake(h) for i, h in enumerate(table.header) if unmojibake(h)}
    if headers:
        notes.append("Column names with a broken encoding: %s." % ", ".join(
            "%s (%s)" % (table.header[i], h) for i, h in headers.items()))
    columns = range(len(table.header))
    if args.original:
        original = read_table(args.original, args.sheet if args.original.lower().endswith(".xlsx") else None)
        result = compare(table, original, args.key)
        columns = result.new_columns
        for i, target in match_columns(table, original).items():
            if any(f.certainty != POSSIBLE and f.kind in ("precision", "scientific", "hashes")
                   for f in check_column(original, target, country, None)):
                result.untrusted.add(i)
        if result.untrusted:
            notes.append("**The original is damaged too in: %s.** Its numbers are not the real ones there, so "
                         "nothing is restored in these columns. Get them from the source system." % ", ".join(
                             table.header[i] for i in sorted(result.untrusted)))
        for number, i, _, before, _ in result.damage:
            if i not in result.untrusted:
                changes[(number, i)] = before
    findings, checked = [], table
    if result:  # look at what is left once the original's values are back
        rows = {number: list(cells) for number, cells in table.rows}
        for (number, i), value in changes.items():
            rows[number][i] = value
        checked = Table(table.path, table.header, [(n, rows[n]) for n, _ in table.rows])
    for i in range(len(table.header)):
        if result and i in result.untrusted:
            continue
        for finding in check_column(checked, i, country, widths.get(i)):
            if result and i not in columns and finding.certainty == POSSIBLE:
                continue
            findings.append(finding)
            if i in columns and finding.fixable and finding.certainty != POSSIBLE:
                for number, _, restored in finding.hits:
                    changes[(number, i)] = restored
    order = {CERTAIN: 0, LIKELY: 1, POSSIBLE: 2}
    findings.sort(key=lambda f: order[f.certainty])
    if args.fix:
        write_fixed(table, changes, headers, args.fix)
    problem = bool(result and result.damage) or bool(headers) or any(
        f.certainty != POSSIBLE for f in findings) or any("cut off" in n for n in notes)
    if args.json:
        data = {"file": args.file, "rows": len(table.rows), "encoding": table.encoding,
                "delimiter": table.delimiter, "damaged": problem, "notes": notes,
                "findings": [f.as_dict(mask) for f in findings]}
        if result:
            data["comparison"] = {
                "original": args.original, "key": result.key, "matched": result.matched,
                "damage": [{"row": r, "column": table.header[i], "value": mask(v), "original": mask(b), "kind": k}
                           for r, i, v, b, k in result.damage],
                "edits": [{"row": r, "column": table.header[i], "value": mask(v), "original": mask(b)}
                          for r, i, v, b in result.edits],
                "added_rows": result.added, "ambiguous_rows": result.ambiguous,
                "missing_original_rows": result.missing,
                "original_damaged_in": [table.header[i] for i in sorted(result.untrusted)]}
        if args.fix:
            data["fixed"] = {"path": args.fix, "values_restored": len(changes)}
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(report_compare(table, original, result, findings, notes, mask, examples) if result
              else report_single(table, findings, notes, mask, examples))
        if args.fix:
            print("\nWrote %s with %s restored. The input file was not changed.\nDo not open it by "
                  "double-clicking in Excel: import it with the columns set to Text." % (
                      args.fix, plural(len(changes), "value")))
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
