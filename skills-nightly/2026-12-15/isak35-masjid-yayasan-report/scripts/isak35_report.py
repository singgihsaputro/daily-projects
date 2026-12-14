#!/usr/bin/env python3
"""ISAK 35 report for a masjid, musala or yayasan, from its cash book (buku kas).

Produces the per-fund cash report (laporan kas per dana), an optional weekly report for the Friday announcement, and
draft ISAK 35 statements: Laporan Posisi Keuangan, Laporan Penghasilan Komprehensif and Laporan Perubahan Aset Neto.
Checks how restricted money was used: negative fund balances (one fund paying for another), zakat spent outside the
eight asnaf, amil share over the limit, wakaf principal spent, zakat fitrah and qurban money left over, restricted
money moved to other funds, spending that does not match a fund's purpose, and bookkeeping errors (unreadable rows,
duplicates, unmatched transfers, Saldo column mismatches, negative cash).

Python 3.8+, standard library only, no network calls.
Exit codes: 0 nothing to review, 1 findings to review, 2 input not recognised.
"""
from __future__ import print_function

import argparse
import configparser
import csv
import datetime
import io
import json
import os
import re
import sys
from collections import Counter, OrderedDict, defaultdict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

VERSION = "1.0"
SEV = {"error": 0, "warning": 1, "info": 2}
BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]
MONTHS = {"jan": 1, "januari": 1, "january": 1, "feb": 2, "februari": 2, "pebruari": 2, "february": 2, "mar": 3,
          "maret": 3, "march": 3, "apr": 4, "april": 4, "mei": 5, "may": 5, "jun": 6, "juni": 6, "june": 6,
          "jul": 7, "juli": 7, "july": 7, "agu": 8, "agt": 8, "ags": 8, "agustus": 8, "aug": 8, "august": 8,
          "sep": 9, "sept": 9, "september": 9, "okt": 10, "oktober": 10, "oct": 10, "october": 10, "nov": 11,
          "nopember": 11, "november": 11, "des": 12, "desember": 12, "dec": 12, "december": 12}
DAYS = {"senin": 0, "mon": 0, "monday": 0, "selasa": 1, "tue": 1, "tuesday": 1, "rabu": 2, "wed": 2,
        "wednesday": 2, "kamis": 3, "thu": 3, "thursday": 3, "jumat": 4, "fri": 4, "friday": 4, "sabtu": 5,
        "sat": 5, "saturday": 5, "minggu": 6, "ahad": 6, "sun": 6, "sunday": 6}
HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


class InputError(Exception):
    pass


# ---------------------------------------------------------------- words that decide the checks

ASNAF_RE = re.compile(r"fakir|miskin|d[h]?u'?afa|amil|panitia zakat|mu'?all?af|riqab|gharim|terlilit|utang|hutang|"
                      r"fi ?sabilillah|sabilillah|ibnu ?sabil|musafir|santunan")
AMIL_RE = re.compile(r"\bamil\b|hak amil|bagian amil|ujrah amil|operasional amil|panitia zakat")
FIDYAH_RE = re.compile(r"fakir|miskin|d[h]?u'?afa|santunan|makan|beras|sembako|nasi")
RETURN_RE = re.compile(r"\bhasil\b|bagi hasil|nisbah|imbal hasil|margin|keuntungan|return|bonus")
OPENING_RE = re.compile(r"saldo awal|saldo (?:bulan |pekan |minggu |periode )?lalu|saldo sebelumnya|opening balance")
TRANSFER_RE = re.compile(
    r"^(?:transfer|tf|pindah ?buku|pemindah ?bukuan|pemindahan(?: dana| kas| saldo)?|mutasi(?: kas| dana| saldo)?|"
    r"antar (?:rekening|kas|dana)|setor(?:an)?(?: tunai)?|tarik(?: tunai)?|penarikan(?: tunai)?|ambil tunai|"
    r"alokasi(?: dana)?|transfer antar \w+)$|"
    r"^(?:transfer|setor(?:an)?|tarik|penarikan|pindah|pindahkan|pemindahan|alokasi)\b.*\b(?:ke|dari) "
    r"(?:kas|bank|rekening|dana|brankas)\b")
RESTRICTED_KINDS = ("zakat", "zakat_fitrah", "fidyah", "wakaf", "wakaf_pokok", "qurban", "purpose")
KIND_NAMES = {"general": "umum", "zakat": "zakat", "zakat_fitrah": "zakat fitrah", "fidyah": "fidyah",
              "wakaf": "wakaf", "wakaf_pokok": "wakaf uang (pokok dijaga)", "qurban": "qurban",
              "purpose": "terikat tujuan"}
KIND_ALIASES = {"umum": "general", "general": "general", "operasional": "general", "bebas": "general",
                "zakat": "zakat", "zakat mal": "zakat", "zakat maal": "zakat", "zakat fitrah": "zakat_fitrah",
                "fitrah": "zakat_fitrah", "fidyah": "fidyah", "wakaf": "wakaf", "wakaf pokok": "wakaf_pokok",
                "wakaf uang": "wakaf_pokok", "wakaf tunai": "wakaf_pokok", "qurban": "qurban", "kurban": "qurban",
                "tujuan": "purpose", "terikat": "purpose", "purpose": "purpose"}
FUND_RULES = [
    (re.compile(r"\bzakat\s*fit(?:h)?r(?:ah|i)\b|\bfit(?:h)?rah\b"), "zakat_fitrah"),
    (re.compile(r"\bzakat\b"), "zakat"),
    (re.compile(r"\bfid(?:y)?ah\b"), "fidyah"),
    (re.compile(r"\bwakaf\s*(?:uang|tunai|produktif|abadi)\b"), "wakaf_pokok"),
    (re.compile(r"\bwakaf\b"), "wakaf"),
    (re.compile(r"\bq[ou]rban\b|\bkurban\b"), "qurban"),
    (re.compile(r"yatim|piatu|d[h]?u'?afa|santunan|beasiswa|pembangunan|renovasi|\bbangun|perluasan|bencana|banjir|"
                r"gempa|longsor|palestina|gaza|kemanusiaan|ramad[h]?an|takjil|buka puasa|ambulan|pendidikan|"
                r"\btpa\b|\btpq\b|tahfi[d]?z|madrasah|pesantren|sumur|air bersih|sembako|titipan"), "purpose"),
]
PURPOSE_GROUPS = [
    (re.compile(r"pembangunan|renovasi|\bbangun|perluasan|kubah|menara"),
     "pembangunan renovasi bangun material semen pasir bata batako besi baja keramik granit cat kayu genteng atap "
     "plafon kusen pintu jendela tukang mandor upah kontraktor borongan kubah menara pagar lantai toilet wudhu wudu "
     "arsitek imb pbg instalasi"),
    (re.compile(r"yatim|piatu"), "yatim piatu santunan beasiswa sekolah seragam spp bingkisan"),
    (re.compile(r"d[h]?u'?afa|santunan|sembako"), "santunan dhuafa duafa fakir miskin sembako bantuan bingkisan beras"),
    (re.compile(r"pendidikan|\btpa\b|\btpq\b|tahfi[d]?z|madrasah|pesantren|beasiswa"),
     "pendidikan ustadz ustaz ustadzah ustazah guru pengajar honor insentif buku iqro iqra quran mushaf kitab "
     "seragam atk santri wisuda beasiswa spp tpa tpq tahfidz tahfiz"),
    (re.compile(r"ramad[h]?an|takjil|buka puasa|ifthar|iftar"),
     "takjil buka puasa ifthar iftar sahur kurma nasi snack konsumsi penceramah kultum tarawih itikaf ramadhan "
     "ramadan nuzulul"),
    (re.compile(r"bencana|banjir|gempa|longsor|palestina|gaza|kemanusiaan"),
     "bantuan donasi sembako logistik penyaluran salur kirim relawan korban pengungsi posko"),
    (re.compile(r"ambulan"), "ambulan ambulance bbm bensin solar pertalite pertamax servis service sopir driver oli "
     "ban stnk tol parkir"),
    (re.compile(r"sumur|air bersih"), "sumur air pompa pipa toren tandon bor"),
]
STOPWORDS = set("dana infak infaq sedekah shadaqah shodaqoh sodaqoh sedekah donasi program untuk khusus titipan "
                "masjid musala mushola musholla yayasan dan kas wakaf the fund amanah jariyah jariah".split())

HEADERS = [(k, re.compile(rx)) for k, rx in [
    ("date", r"^(?:tanggal|tgl|date|tanggal transaksi|waktu)$"),
    ("ref", r"^(?:no|nomor|no bukti|nomor bukti|bukti|ref|referensi|no ref|no transaksi|kuitansi|no kuitansi)$"),
    ("desc", r"^(?:keterangan|uraian|deskripsi|description|memo|catatan|transaksi|detail)$"),
    ("fund", r"^(?:dana|nama dana|jenis dana|sumber dana|pos dana|program|fund)$"),
    ("category", r"^(?:kategori|category|jenis|pos|akun|perkiraan|kelompok|mata anggaran)$"),
    ("in", r"^(?:masuk|uang masuk|pemasukan|penerimaan|kas masuk|cash in)$"),
    ("out", r"^(?:keluar|uang keluar|pengeluaran|kas keluar|cash out)$"),
    ("amount", r"^(?:jumlah|nominal|nilai|amount)$"),
    ("cash", r"^(?:kas|akun kas|kas bank|rekening|rekening kas|dompet|sumber kas|wallet|cash account)$"),
    ("balance", r"^(?:saldo|balance|saldo akhir)$"),
]]


# ---------------------------------------------------------------- small helpers

def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[_]", " ", (s or "").strip().lower()))


def fmt(n):
    s = "{:,}".format(abs(int(n))).replace(",", ".")
    return "(%s)" % s if n < 0 else s


def rp(n):
    return ("-Rp %s" if n < 0 else "Rp %s") % "{:,}".format(abs(int(n))).replace(",", ".")


def id_date(d):
    return "%d %s %d" % (d.day, BULAN[d.month], d.year)


def parse_amount(s):
    """Rupiah amount from '1.250.000', '1,250,000', 'Rp 1.250.000,50', '(500.000)', '-'. None if empty."""
    t = (s or "").strip()
    if t in ("", "-", "--"):
        return None
    neg = False
    if t.startswith("(") and t.endswith(")"):
        neg, t = True, t[1:-1].strip()
    if t.startswith("-"):
        neg, t = not neg, t[1:].strip()
    t = re.sub(r"^(?:idr|rp)\.?", "", t, flags=re.I).strip()
    if t.startswith("-"):
        neg, t = not neg, t[1:].strip()
    t = t.replace(" ", "").replace(chr(160), "")
    t = re.sub(r"(?i)(?:idr|rp)$", "", t)
    if not re.match(r"^[\d.,]+$", t) or not re.search(r"\d", t):
        raise ValueError(s)
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", "") if re.match(r"^\d{1,3}(?:,\d{3})+$", t) else t.replace(",", ".")
    elif "." in t and re.match(r"^\d{1,3}(?:\.\d{3})+$", t):
        t = t.replace(".", "")
    try:
        n = int(Decimal(t).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        raise ValueError(s)
    return -n if neg else n


def parse_date(s):
    t = (s or "").strip().lower()
    t = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?$", "", t)
    t = re.sub(r"^(?:senin|selasa|rabu|kamis|jum'?at|sabtu|minggu|ahad),?\s+", "", t)
    y = mo = d = None
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = m or re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})$", t)
    if m and y is None:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if mo > 12 >= d:
            d, mo = mo, d
    if not m:
        m = re.match(r"^(\d{1,2})[ -]+([a-z]+)\.?[ -,]+(\d{2,4})$", t)
        if m and m.group(2) in MONTHS:
            d, mo, y = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
    if y is None:
        return None
    if y < 100:
        y += 2000
    try:
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def open_text(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except (IOError, OSError) as e:
        raise InputError("cannot read %s: %s" % (path, e.strerror or e))
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def header_key(cell):
    n = re.sub(r"[^a-z0-9]+", " ", (cell or "").lower())
    n = re.sub(r"\b(?:rp|idr)\b", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    for key, rx in HEADERS:
        if rx.match(n):
            return key
    return None


def read_table(text, path):
    best = None
    for delim in (",", ";", "\t", "|"):
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        except csv.Error:
            continue
        for i, row in enumerate(rows[:15]):
            keys = [header_key(c) for c in row]
            ks = set(k for k in keys if k)
            if "date" in ks and ("in" in ks or "out" in ks or "amount" in ks):
                if best is None or len(ks) > best[0]:
                    best = (len(ks), i, keys, rows)
    if not best:
        raise InputError("%s: not a cash book. Expected a header row with Tanggal and Masuk/Keluar (or Jumlah), plus "
                         "optional Dana, Kategori, Keterangan, Kas/Rekening and Saldo columns." % path)
    _, i, keys, rows = best
    cols = {}
    for idx, k in enumerate(keys):
        if k and k not in cols:
            cols[k] = idx
    return cols, rows, i


# ---------------------------------------------------------------- funds

class Fund(object):
    def __init__(self, key, name):
        self.key, self.name = key, name
        self.restricted, self.kind, self.purpose, self.source = False, "general", [], "default"


def purpose_words(name):
    n = norm(name)
    words = [w for w in re.findall(r"[a-z']+", n) if len(w) >= 3 and w not in STOPWORDS]
    for rx, group in PURPOSE_GROUPS:
        if rx.search(n):
            words += group.split()
    out = []
    for w in words:
        if w not in out:
            out.append(w)
    return out


def classify_fund(fund, conf):
    n = norm(fund.name)
    kind = "general"
    for rx, k in FUND_RULES:
        if rx.search(n):
            kind = k
            break
    fund.kind, fund.restricted, fund.source = kind, kind in RESTRICTED_KINDS, "fund name"
    if kind in ("purpose", "wakaf"):
        fund.purpose = purpose_words(fund.name)
        if kind == "wakaf":
            fund.purpose = [w for w in fund.purpose if w != "wakaf"]
    if conf:
        fund.source = "funds file"
        k = KIND_ALIASES.get(norm(conf.get("jenis") or conf.get("type") or ""))
        if k:
            fund.kind = k
            fund.restricted = k in RESTRICTED_KINDS
        r = norm(conf.get("pembatasan") or conf.get("restriction") or "")
        if r:
            fund.restricted = r in ("dengan", "dengan pembatasan", "with", "ya", "yes", "terikat", "restricted")
            if not fund.restricted and fund.kind in RESTRICTED_KINDS and not k:
                fund.kind = "general"
        t = conf.get("tujuan") or conf.get("purpose")
        if t is not None:
            fund.purpose = [norm(w) for w in t.split(",") if w.strip()]
            if fund.restricted and fund.kind == "general":
                fund.kind = "purpose"


def read_funds_file(path):
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(open_text(path))
    except configparser.Error as e:
        raise InputError("%s: cannot read the funds file: %s" % (path, str(e).splitlines()[0]))
    conf, aliases = {}, {}
    for sec in cp.sections():
        d = dict((k.lower(), v) for k, v in cp.items(sec))
        d["_name"] = sec.strip()
        conf[norm(sec)] = d
        for a in (d.get("alias") or "").split(","):
            if a.strip():
                aliases[norm(a)] = norm(sec)
    return conf, aliases


# ---------------------------------------------------------------- the book

class Row(object):
    __slots__ = ("date", "ref", "desc", "cat", "fund", "acct", "amount", "src", "opening", "transfer", "order")

    def text(self):
        return norm("%s %s" % (self.cat, self.desc))


class Book(object):
    def __init__(self, opts, conf=None, aliases=None):
        self.opts = opts
        self.conf, self.aliases = conf or {}, aliases or {}
        self.funds = OrderedDict()
        self.accounts = OrderedDict()
        self.rows = []
        self.findings = []
        self.files = []

    def find(self, sev, fid, title, detail, action, rows=None):
        for f in self.findings:
            if f["id"] == fid and f["title"] == title:
                for r in rows or []:
                    if r not in f["rows"] and len(f["rows"]) < 12:
                        f["rows"].append(r)
                return f
        f = OrderedDict([("severity", sev), ("id", fid), ("title", title), ("detail", detail),
                         ("action", action), ("rows", list(rows or [])[:12])])
        self.findings.append(f)
        return f

    def fund(self, raw):
        key = norm(raw)
        key = self.aliases.get(key, key)
        if key not in self.funds:
            conf = self.conf.get(key)
            f = Fund(key, conf["_name"] if conf else re.sub(r"\s+", " ", raw.strip()))
            classify_fund(f, conf)
            self.funds[key] = f
        return key

    def account(self, raw):
        key = norm(raw)
        if key not in self.accounts:
            self.accounts[key] = re.sub(r"\s+", " ", raw.strip())
        return key

    def read(self, path):
        name = os.path.basename(path)
        text = open_text(path)
        cols, rows, hi = read_table(text, path)
        stem = os.path.splitext(name)[0]
        has_fund = "fund" in cols
        if not has_fund:
            self.find("info", "no-fund-column", "No Dana column: all money is treated as one unrestricted fund",
                      "%s has no Dana (fund) column, so zakat, wakaf and other restricted money cannot be told apart "
                      "from general infak." % name,
                      "Add a Dana column (e.g. Infak Umum, Zakat Fitrah, Infak Pembangunan) to get the checks on "
                      "restricted funds.")
        balance = {}
        blank_fund = []
        n_rows = 0
        for n, r in enumerate(rows[hi + 1:], start=hi + 2):
            if not any(c.strip() for c in r):
                continue

            def cell(k):
                return r[cols[k]].strip() if k in cols and cols[k] < len(r) else ""

            src = "%s:%d" % (name, n)
            ds = cell("date")
            if not ds:
                continue
            d = parse_date(ds)
            if d is None:
                self.find("error", "bad-date", "Rows with a date that cannot be read (skipped)",
                          "These rows are left out of every total.", "Write dates as 31/01/2026, 2026-01-31 or "
                          "31 Januari 2026.", ["%s (%s)" % (src, ds)])
                continue
            try:
                if "in" in cols or "out" in cols:
                    a_in = parse_amount(cell("in")) or 0
                    a_out = abs(parse_amount(cell("out")) or 0)
                    if a_in and a_out:
                        self.find("warning", "in-and-out", "Rows with both Masuk and Keluar filled",
                                  "The difference (Masuk - Keluar) is used.", "Split each into two rows.", [src])
                    amt = a_in - a_out
                else:
                    amt = parse_amount(cell("amount")) or 0
                bal = parse_amount(cell("balance")) if "balance" in cols and cell("balance") else None
            except ValueError:
                self.find("error", "bad-amount", "Rows with an amount that cannot be read (skipped)",
                          "These rows are left out of every total.", "Write amounts as 1.250.000 or 1250000.", [src])
                continue
            desc, cat = cell("desc"), cell("category")
            opening = bool(OPENING_RE.search(norm(cat)) or OPENING_RE.search(norm(desc)))
            acct = self.account(cell("cash") or stem)
            st = balance.get(acct)
            if opening and amt == 0 and bal is not None:
                amt = bal - (st["run"] if st else 0)
            if bal is not None:
                if st is None:
                    balance[acct] = {"run": bal, "implied": bal - amt, "src": src, "opening_seen": opening}
                else:
                    if st["run"] + amt != bal and not st.get("reported"):
                        st["reported"] = True
                        self.find("warning", "saldo-mismatch", "Saldo column does not follow from Masuk and Keluar",
                                  "From %s on, the running balance of %s differs from the Saldo column (expected %s, "
                                  "Saldo says %s). A row is missing, doubled or mistyped above this row."
                                  % (src, self.accounts[acct], rp(st["run"] + amt), rp(bal)),
                                  "Check the rows just above it against the receipts.", [src])
                    st["run"] = bal
                    st["opening_seen"] = st["opening_seen"] or opening
            elif st is not None:
                st["run"] += amt
            if amt == 0:
                continue
            fraw = cell("fund")
            if not fraw:
                if has_fund:
                    blank_fund.append(src)
                fraw = "(tanpa dana)" if has_fund else "Kas Umum"
            row = Row()
            row.date, row.ref, row.desc, row.cat = d, cell("ref"), desc, cat
            row.fund, row.acct, row.amount, row.src = self.fund(fraw), acct, amt, src
            row.opening = opening
            row.transfer = not opening and bool(TRANSFER_RE.search(norm(cat)) or
                                                (not cat and TRANSFER_RE.search(norm(desc))))
            row.order = len(self.rows)
            self.rows.append(row)
            n_rows += 1
        if blank_fund:
            self.find("warning", "blank-fund", "Rows without a fund (Dana)",
                      "%d row(s) have an empty Dana cell; they are put in a fund named \"(tanpa dana)\", treated as "
                      "unrestricted." % len(blank_fund), "Fill in the fund for each row.", blank_fund)
        for acct, st in balance.items():
            if st["implied"] and not st["opening_seen"]:
                row = Row()
                row.date, row.ref, row.desc, row.cat = datetime.date(1900, 1, 1), "", "Saldo awal dari kolom Saldo", ""
                row.fund, row.acct, row.amount, row.src = self.fund("Saldo awal belum dibagi"), acct, st["implied"], \
                    st["src"]
                row.opening, row.transfer, row.order = True, False, len(self.rows)
                self.rows.append(row)
                self.find("warning", "opening-unsplit", "Opening balance not split by fund",
                          "The Saldo column implies an opening balance of %s for %s, but there is no Saldo Awal row "
                          "per fund. It is shown as the fund \"Saldo awal belum dibagi\"." % (rp(st["implied"]),
                                                                                              self.accounts[acct]),
                          "Add one Saldo Awal row per fund (kategori \"Saldo Awal\") with the amount each fund held.",
                          [st["src"]])
        self.files.append(OrderedDict([("file", name), ("rows", n_rows)]))


# ---------------------------------------------------------------- analysis

def week_end(d, wd):
    return d + datetime.timedelta(days=(wd - d.weekday()) % 7)


def analyse(book, opts):
    rows = sorted(book.rows, key=lambda r: (r.date, r.order))
    if not any(not r.opening for r in rows):
        raise InputError("no transactions found in the files given")
    dated = [r.date for r in rows if not r.opening]
    known = [r.date for r in rows if r.date.year > 1900]
    start = opts.date_from or min(known)
    end = opts.date_to or max(dated)
    if end < start:
        raise InputError("--to is before --from")
    before = [r for r in rows if r.opening or r.date < start]
    period = [r for r in rows if not r.opening and start <= r.date <= end]
    after = [r for r in rows if not r.opening and r.date > end]
    if after:
        book.find("info", "after-period", "Rows after the period were left out",
                  "%d row(s) dated after %s." % (len(after), id_date(end)), "None needed.", [after[0].src])

    F = OrderedDict((k, OrderedDict([("open", 0), ("income", 0), ("spending", 0), ("transfer_in", 0),
                                     ("transfer_out", 0), ("close", 0)])) for k in book.funds)
    A = OrderedDict((k, OrderedDict([("open", 0), ("in", 0), ("out", 0), ("close", 0)])) for k in book.accounts)
    for r in before:
        F[r.fund]["open"] += r.amount
        A[r.acct]["open"] += r.amount
    inc_cat, spend_cat, rinc_fund = Counter(), Counter(), Counter()
    for r in period:
        f = F[r.fund]
        if r.transfer:
            f["transfer_in" if r.amount > 0 else "transfer_out"] += abs(r.amount)
        elif r.amount > 0:
            f["income"] += r.amount
            if book.funds[r.fund].restricted:
                rinc_fund[book.funds[r.fund].name] += r.amount
            else:
                inc_cat[r.cat.strip() or "Penerimaan lain-lain"] += r.amount
        else:
            f["spending"] += -r.amount
            spend_cat[r.cat.strip() or "Beban lain-lain"] += -r.amount
        A[r.acct]["in" if r.amount > 0 else "out"] += abs(r.amount)
    for f in F.values():
        f["close"] = f["open"] + f["income"] - f["spending"] + f["transfer_in"] - f["transfer_out"]
    for a in A.values():
        a["close"] = a["open"] + a["in"] - a["out"]

    check_running(book, before, period, start)
    check_transfers(book, period)
    check_restricted(book, period, F, start, end)
    check_duplicates(book, period)
    statements = build_statements(book, F, A, inc_cat, spend_cat, rinc_fund, end)
    weekly = build_weekly(book, before, period, start, end) if opts.weekly else None
    return start, end, F, A, statements, weekly


def check_running(book, before, period, start):
    fb, ab = defaultdict(int), defaultdict(int)
    for r in before:
        fb[r.fund] += r.amount
        ab[r.acct] += r.amount
    neg_f, neg_a = OrderedDict(), OrderedDict()
    restricted_held = lambda: sum(v for k, v in fb.items() if book.funds[k].restricted and v > 0)
    days = OrderedDict()
    for r in period:
        days.setdefault(r.date, []).append(r)
    for d, rs in days.items():
        for r in rs:
            fb[r.fund] += r.amount
            ab[r.acct] += r.amount
        for k in set(r.fund for r in rs):
            if fb[k] < 0:
                e = neg_f.setdefault(k, {"first": d, "first_value": fb[k], "min": fb[k], "min_date": d,
                                         "src": [r.src for r in rs if r.fund == k][-1],
                                         "restricted_held": restricted_held()})
                if fb[k] < e["min"]:
                    e["min"], e["min_date"] = fb[k], d
        for k in set(r.acct for r in rs):
            if ab[k] < 0:
                e = neg_a.setdefault(k, {"first": d, "first_value": ab[k], "min": ab[k], "min_date": d,
                                         "src": [r.src for r in rs if r.acct == k][-1]})
                if ab[k] < e["min"]:
                    e["min"], e["min_date"] = ab[k], d
    for k, e in neg_f.items():
        f = book.funds[k]
        other = ""
        if e["restricted_held"] > 0 and not f.restricted:
            other = " The money came from the other funds, which then held %s of restricted money (zakat, wakaf, " \
                    "infak terikat)." % rp(e["restricted_held"])
        book.find("error", "fund-negative", "Fund %s went below zero" % f.name,
                  "%s fell to %s on %s (lowest %s on %s): it spent more than it had, so another fund's money paid "
                  "for it.%s" % (f.name, rp(e["first_value"]), id_date(e["first"]), rp(e["min"]),
                                 id_date(e["min_date"]), other),
                  "Record it as a loan between funds (dana talangan) approved by the pengurus and pay it back, or move "
                  "the spending to the right fund.", [e["src"]])
    for k, e in neg_a.items():
        book.find("error", "cash-negative", "%s went below zero" % book.accounts[k],
                  "The balance of %s was %s at the end of %s (lowest %s on %s). Cash cannot be negative: a receipt is "
                  "missing, a date is wrong, or the opening balance is too low." % (
                      book.accounts[k], rp(e["first_value"]), id_date(e["first"]), rp(e["min"]),
                      id_date(e["min_date"])),
                  "Check the rows around that date against the receipts and the bank statement.", [e["src"]])


def check_transfers(book, period):
    groups = OrderedDict()
    for r in period:
        if r.transfer:
            groups.setdefault((r.date, abs(r.amount)), []).append(r)
    unmatched = []
    for (d, amt), rs in groups.items():
        if sum(r.amount for r in rs) != 0:
            unmatched += [r.src for r in rs]
    if unmatched:
        book.find("warning", "transfer-unmatched", "Transfers without a matching other side",
                  "A transfer (setor tunai, tarik tunai, pindah buku, pemindahan dana) needs two rows on the same "
                  "date with the same amount: out of one account or fund and into another. These have no partner, so "
                  "cash per account or per fund is off.",
                  "Give the other cash book too (e.g. the bank account), or add the missing row.", unmatched)
    for (d, amt), rs in groups.items():
        outs = [r for r in rs if r.amount < 0]
        ins = [r for r in rs if r.amount > 0]
        for o in outs:
            src_f = book.funds[o.fund]
            if not src_f.restricted:
                continue
            targets = [book.funds[i.fund] for i in ins if i.fund != o.fund]
            if not targets:
                continue
            text = norm("%s %s %s" % (o.cat, o.desc, " ".join(i.desc for i in ins)))
            if src_f.kind in ("zakat", "zakat_fitrah") and AMIL_RE.search(text):
                continue
            book.find("warning", "restricted-moved", "Restricted money moved to another fund",
                      "%s moved out of %s (dana dengan pembatasan) into %s on %s. Restricted money may only be used "
                      "for the purpose the giver set." % (rp(amt), src_f.name, ", ".join(t.name for t in targets),
                                                          id_date(d)),
                      "Keep the basis for the move (the donor's consent, or a pengurus decision for an allowed use); "
                      "otherwise reverse it.", [o.src])


def check_restricted(book, period, F, start, end):
    by_fund = defaultdict(list)
    for r in period:
        by_fund[r.fund].append(r)
    for key, f in book.funds.items():
        rs = by_fund.get(key, [])
        spend = [r for r in rs if r.amount < 0 and not r.transfer]
        income = [r for r in rs if r.amount > 0 and not r.transfer]
        inc_total = sum(r.amount for r in income)
        if f.kind in ("zakat", "zakat_fitrah"):
            bad = [r for r in spend if not ASNAF_RE.search(r.text())]
            if bad:
                book.find("warning", "zakat-non-asnaf", "%s spent on items that do not name an asnaf" % f.name,
                          "%d payment(s), %s, do not mention one of the eight asnaf (fakir, miskin, amil, mualaf, "
                          "riqab, gharim, fisabilillah, ibnu sabil). Examples: %s." % (
                              len(bad), rp(-sum(r.amount for r in bad)),
                              "; ".join("%s %s" % (r.cat or r.desc, rp(-r.amount)) for r in bad[:3])),
                          "Check each with the amil or dewan pengurus. If it was not for an asnaf, pay it back from "
                          "the right fund; if it was, write the asnaf in Keterangan.", [r.src for r in bad])
            amil = -sum(r.amount for r in rs if r.amount < 0 and AMIL_RE.search(r.text()))
            if inc_total > 0 and amil * 100.0 > book.opts.amil_max * inc_total:
                book.find("warning", "amil-over", "Amil share of %s is over %s%%" % (f.name, fmt_pct(book.opts.amil_max)),
                          "Amil took %s of %s collected in the period (%s%%). The limit used is %s%% (1/8, one of "
                          "the eight asnaf); your amil's own rule may differ." % (
                              rp(amil), rp(inc_total), fmt_pct(amil * 100.0 / inc_total),
                              fmt_pct(book.opts.amil_max)),
                          "Return the excess to the zakat fund, or record the basis for the higher share. Use "
                          "--amil-max to set your rule.", [r.src for r in rs if r.amount < 0 and
                                                           AMIL_RE.search(r.text())])
        if f.kind == "zakat_fitrah" and income and F[key]["close"] > 0:
            last = max(r.date for r in income)
            late = (end - last).days > 14
            book.find("warning" if late else "info", "fitrah-left",
                      "Zakat fitrah left over: %s" % rp(F[key]["close"]),
                      "%s still holds %s at %s; the last fitrah was received on %s. Zakat fitrah is normally "
                      "distributed before the Idulfitri prayer." % (f.name, rp(F[key]["close"]), id_date(end),
                                                                    id_date(last)),
                      "Distribute it to the mustahik now, or record why it is held (e.g. a list of recipients still "
                      "to be visited).", [income[-1].src])
        if f.kind == "fidyah":
            bad = [r for r in spend if not FIDYAH_RE.search(r.text())]
            if bad:
                book.find("warning", "fidyah-use", "%s spent on items other than food for the poor" % f.name,
                          "%d payment(s), %s." % (len(bad), rp(-sum(r.amount for r in bad))),
                          "Fidyah is given to fakir and miskin as food or its value; check these payments.",
                          [r.src for r in bad])
        if f.kind == "wakaf_pokok":
            principal = sum(r.amount for r in income if not RETURN_RE.search(r.text()))
            returns = sum(r.amount for r in income if RETURN_RE.search(r.text()))
            spent = -sum(r.amount for r in spend)
            if spent > returns:
                book.find("error", "wakaf-principal-spent", "Wakaf uang principal of %s was spent" % f.name,
                          "%s was paid out but only %s came in as investment returns (hasil); the rest, %s, came out "
                          "of the wakaf principal (%s received in the period). The principal of a cash waqf must "
                          "be kept whole; only its returns may be used." % (rp(spent), rp(returns), rp(spent - returns),
                                                                            rp(principal)),
                          "Put the amount back into the wakaf fund from the fund that should carry the cost, and pay "
                          "beneficiaries only from returns (keep returns in a separate fund, e.g. \"Hasil Wakaf\").",
                          [r.src for r in spend])
        if f.kind in ("purpose", "wakaf") and f.purpose:
            bad = [r for r in spend if not any(w in r.text() for w in f.purpose)]
            if bad:
                book.find("warning", "purpose-mismatch", "%s spent on items outside its purpose" % f.name,
                          "%d payment(s), %s, do not match the fund's purpose words (%s). Examples: %s." % (
                              len(bad), rp(-sum(r.amount for r in bad)), ", ".join(f.purpose[:8]),
                              "; ".join("%s %s" % (r.cat or r.desc, rp(-r.amount)) for r in bad[:3])),
                          "If the spending was for another purpose, move it to the right fund. If it fits, write the "
                          "purpose in Keterangan or add the word to `tujuan` in the funds file.", [r.src for r in bad])
        if f.kind == "qurban" and income and F[key]["close"] > 0 and spend:
            last = max(r.date for r in spend)
            if (end - last).days > 14:
                book.find("info", "qurban-left", "Qurban money left over: %s" % rp(F[key]["close"]),
                          "%s still holds %s at %s, %d days after the last qurban payment." % (
                              f.name, rp(F[key]["close"]), id_date(end), (end - last).days),
                          "Return it to the shohibul qurban, use it as they agreed, or record it as a deposit for "
                          "next year.", [spend[-1].src])


def fmt_pct(x):
    s = ("%.2f" % x).rstrip("0").rstrip(".")
    return s.replace(".", ",")


def check_duplicates(book, period):
    seen = defaultdict(list)
    for r in period:
        seen[(r.date, r.fund, r.acct, r.amount, norm(r.desc), norm(r.cat), r.ref)].append(r.src)
    dups = [srcs for srcs in seen.values() if len(srcs) > 1]
    if dups:
        book.find("warning", "duplicate", "Rows that look entered twice",
                  "%d group(s) of rows with the same date, fund, cash account, amount and description." % len(dups),
                  "Check them against the receipts or the counting sheet (berita acara penghitungan kotak infak) and "
                  "delete the extra row if it is a duplicate.", [" = ".join(s) for s in dups])


# ---------------------------------------------------------------- statements

def build_statements(book, F, A, inc_cat, spend_cat, rinc_fund, end):
    U = [k for k, f in book.funds.items() if not f.restricted]
    R = [k for k, f in book.funds.items() if f.restricted]

    def tot(keys, field):
        return sum(F[k][field] for k in keys)

    u_income, r_income = tot(U, "income"), tot(R, "income")
    u_spend, r_spend = tot(U, "spending"), tot(R, "spending")
    u_tnet = tot(U, "transfer_in") - tot(U, "transfer_out")
    r_tnet = tot(R, "transfer_in") - tot(R, "transfer_out")
    u_surplus = u_income + r_spend - (u_spend + r_spend) + u_tnet
    r_surplus = r_income - r_spend + r_tnet
    posisi = OrderedDict([
        ("tanggal", end.isoformat()),
        ("kas_dan_setara_kas", OrderedDict((book.accounts[k], a["close"]) for k, a in A.items())),
        ("total_aset", sum(a["close"] for a in A.values())),
        ("liabilitas", 0),
        ("aset_neto_tanpa_pembatasan", tot(U, "close")),
        ("aset_neto_dengan_pembatasan", OrderedDict((book.funds[k].name, F[k]["close"]) for k in R)),
        ("total_aset_neto", tot(U, "close") + tot(R, "close")),
    ])
    penghasilan = OrderedDict([
        ("tanpa_pembatasan", OrderedDict([
            ("pendapatan", OrderedDict(inc_cat.most_common())),
            ("aset_neto_dibebaskan_dari_pembatasan", r_spend),
            ("beban", OrderedDict(spend_cat.most_common())),
            ("pemindahan_antar_dana_bersih", u_tnet),
            ("surplus", u_surplus)])),
        ("dengan_pembatasan", OrderedDict([
            ("pendapatan", OrderedDict(rinc_fund.most_common())),
            ("aset_neto_dibebaskan_dari_pembatasan", -r_spend),
            ("pemindahan_antar_dana_bersih", r_tnet),
            ("surplus", r_surplus)])),
        ("total_penghasilan_komprehensif", u_surplus + r_surplus),
    ])
    perubahan = OrderedDict([
        ("tanpa_pembatasan", OrderedDict([("saldo_awal", tot(U, "open")), ("surplus", u_surplus),
                                          ("saldo_akhir", tot(U, "close"))])),
        ("dengan_pembatasan", OrderedDict([("saldo_awal", tot(R, "open")), ("surplus", r_surplus),
                                           ("saldo_akhir", tot(R, "close"))])),
        ("total_aset_neto", tot(U, "close") + tot(R, "close")),
    ])
    return OrderedDict([("posisi_keuangan", posisi), ("penghasilan_komprehensif", penghasilan),
                        ("perubahan_aset_neto", perubahan)])


def build_weekly(book, before, period, start, end):
    wd = book.opts.week_ends
    bal = defaultdict(int)
    for r in before:
        bal[r.fund] += r.amount
    weeks = []
    we = week_end(start, wd)
    i = 0
    while True:
        ws = max(start, we - datetime.timedelta(days=6))
        stop = min(we, end)
        opening = sum(bal.values())
        per = OrderedDict((k, [bal[k], 0, 0, 0]) for k in book.funds)
        m_in = m_out = m_tr = 0
        while i < len(period) and period[i].date <= stop:
            r = period[i]
            v = per[r.fund]
            if r.transfer:
                v[3] += r.amount
                m_tr += r.amount
            elif r.amount > 0:
                v[1] += r.amount
                m_in += r.amount
            else:
                v[2] += -r.amount
                m_out += -r.amount
            bal[r.fund] += r.amount
            i += 1
        weeks.append(OrderedDict([("from", ws.isoformat()), ("to", stop.isoformat()), ("opening", opening),
                                  ("in", m_in), ("out", m_out), ("transfers_net", m_tr),
                                  ("closing", sum(bal.values())),
                                  ("funds", [OrderedDict([("fund", book.funds[k].name), ("opening", v[0]),
                                                          ("in", v[1]), ("out", v[2]), ("transfers_net", v[3]),
                                                          ("closing", v[0] + v[1] - v[2] + v[3])])
                                             for k, v in per.items() if any(v)])]))
        if we >= end:
            break
        we += datetime.timedelta(days=7)
    return weeks


# ---------------------------------------------------------------- output

def result(book, opts):
    start, end, F, A, st, weekly = analyse(book, opts)
    funds = []
    for k, f in book.funds.items():
        v = F[k]
        funds.append(OrderedDict([("fund", f.name), ("restricted", f.restricted), ("kind", f.kind),
                                  ("classified_from", f.source), ("purpose_words", f.purpose)] +
                                 [(x, v[x]) for x in v]))
    accounts = [OrderedDict([("account", book.accounts[k])] + list(a.items())) for k, a in A.items()]
    finds = sorted(book.findings, key=lambda f: SEV[f["severity"]])
    ne = sum(1 for f in finds if f["severity"] == "error")
    nw = sum(1 for f in finds if f["severity"] == "warning")
    if ne or nw:
        verdict = "%d error(s) and %d warning(s) to resolve before the report is presented." % (ne, nw)
    else:
        verdict = "No problems found; the statements are ready for the pengurus to review and sign."
    return OrderedDict([("tool", "isak35-masjid-yayasan-report"), ("version", VERSION), ("entity", opts.entity),
                        ("period", OrderedDict([("from", start.isoformat()), ("to", end.isoformat())])),
                        ("files", book.files), ("verdict", verdict), ("funds", funds), ("accounts", accounts),
                        ("statements", st), ("weekly", weekly), ("findings", finds)])


def d_of(s):
    return datetime.date(*map(int, s.split("-")))


def line(label, n, bold=False):
    lab = "**%s**" % label if bold else label
    val = "**%s**" % fmt(n) if bold else fmt(n)
    return "| %s | %s |" % (lab, val)


def to_markdown(res):
    start, end = d_of(res["period"]["from"]), d_of(res["period"]["to"])
    st = res["statements"]
    out = ["# ISAK 35 report: %s" % res["entity"], "",
           "Period: %s to %s. Amounts in Rupiah; figures in brackets are negative." % (id_date(start), id_date(end)),
           "", "**Verdict:** " + res["verdict"], ""]
    out += ["## Laporan kas per dana", "",
            "| Dana | Pembatasan | Saldo awal | Penerimaan | Pengeluaran | Pemindahan (bersih) | Saldo akhir |",
            "|---|---|---:|---:|---:|---:|---:|"]
    for f in res["funds"]:
        out.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            f["fund"], "dengan" if f["restricted"] else "tanpa", fmt(f["open"]), fmt(f["income"]),
            fmt(f["spending"]), fmt(f["transfer_in"] - f["transfer_out"]), fmt(f["close"])))
    t = lambda k: sum(f[k] for f in res["funds"])
    out.append("| **Jumlah** | | **%s** | **%s** | **%s** | **%s** | **%s** |" % (
        fmt(t("open")), fmt(t("income")), fmt(t("spending")), fmt(t("transfer_in") - t("transfer_out")),
        fmt(t("close"))))
    out += ["", "## Kas dan bank", "", "| Kas / rekening | Saldo awal | Masuk | Keluar | Saldo akhir |",
            "|---|---:|---:|---:|---:|"]
    for a in res["accounts"]:
        out.append("| %s | %s | %s | %s | %s |" % (a["account"], fmt(a["open"]), fmt(a["in"]), fmt(a["out"]),
                                                  fmt(a["close"])))
    p = st["posisi_keuangan"]
    out += ["", "## Laporan Posisi Keuangan per %s" % id_date(end), "", "| Pos | Rp |", "|---|---:|",
            "| **ASET** | |"]
    for name, v in p["kas_dan_setara_kas"].items():
        out.append(line("Kas dan setara kas - %s" % name, v))
    out += [line("Jumlah aset", p["total_aset"], True), "| **LIABILITAS** | |", line("Jumlah liabilitas", 0, True),
            "| **ASET NETO** | |", line("Aset neto tanpa pembatasan dari pemberi sumber daya",
                                       p["aset_neto_tanpa_pembatasan"])]
    rsum = sum(p["aset_neto_dengan_pembatasan"].values())
    out.append(line("Aset neto dengan pembatasan dari pemberi sumber daya", rsum))
    for name, v in p["aset_neto_dengan_pembatasan"].items():
        out.append(line("&nbsp;&nbsp;&nbsp;%s" % name, v))
    out += [line("Jumlah aset neto", p["total_aset_neto"], True),
            line("Jumlah liabilitas dan aset neto", p["total_aset_neto"], True)]
    pk = st["penghasilan_komprehensif"]
    u, r = pk["tanpa_pembatasan"], pk["dengan_pembatasan"]
    out += ["", "## Laporan Penghasilan Komprehensif, %s s.d. %s" % (id_date(start), id_date(end)), "",
            "| Pos | Rp |", "|---|---:|", "| **TANPA PEMBATASAN DARI PEMBERI SUMBER DAYA** | |", "| Pendapatan | |"]
    for k, v in u["pendapatan"].items():
        out.append(line("&nbsp;&nbsp;&nbsp;%s" % k, v))
    out.append(line("&nbsp;&nbsp;&nbsp;Aset neto yang dibebaskan dari pembatasan", u["aset_neto_dibebaskan_dari_"
                                                                                       "pembatasan"]))
    out.append(line("Jumlah pendapatan", sum(u["pendapatan"].values()) + u["aset_neto_dibebaskan_dari_pembatasan"],
                    True))
    out.append("| Beban | |")
    for k, v in u["beban"].items():
        out.append(line("&nbsp;&nbsp;&nbsp;%s" % k, -v))
    out.append(line("Jumlah beban", -sum(u["beban"].values()), True))
    if u["pemindahan_antar_dana_bersih"]:
        out.append(line("Pemindahan antar dana (bersih)", u["pemindahan_antar_dana_bersih"]))
    out += [line("Surplus (defisit) tanpa pembatasan", u["surplus"], True),
            "| **DENGAN PEMBATASAN DARI PEMBERI SUMBER DAYA** | |", "| Pendapatan | |"]
    for k, v in r["pendapatan"].items():
        out.append(line("&nbsp;&nbsp;&nbsp;%s" % k, v))
    out.append(line("Aset neto yang dibebaskan dari pembatasan", r["aset_neto_dibebaskan_dari_pembatasan"]))
    if r["pemindahan_antar_dana_bersih"]:
        out.append(line("Pemindahan antar dana (bersih)", r["pemindahan_antar_dana_bersih"]))
    out += [line("Surplus (defisit) dengan pembatasan", r["surplus"], True),
            line("Penghasilan komprehensif lain", 0),
            line("TOTAL PENGHASILAN KOMPREHENSIF", pk["total_penghasilan_komprehensif"], True)]
    pa = st["perubahan_aset_neto"]
    out += ["", "## Laporan Perubahan Aset Neto, %s s.d. %s" % (id_date(start), id_date(end)), "",
            "| Pos | Rp |", "|---|---:|", "| **Aset neto tanpa pembatasan dari pemberi sumber daya** | |",
            line("Saldo awal", pa["tanpa_pembatasan"]["saldo_awal"]),
            line("Surplus (defisit) tahun berjalan", pa["tanpa_pembatasan"]["surplus"]),
            line("Saldo akhir", pa["tanpa_pembatasan"]["saldo_akhir"], True),
            "| **Aset neto dengan pembatasan dari pemberi sumber daya** | |",
            line("Saldo awal", pa["dengan_pembatasan"]["saldo_awal"]),
            line("Surplus (defisit) tahun berjalan", pa["dengan_pembatasan"]["surplus"]),
            line("Saldo akhir", pa["dengan_pembatasan"]["saldo_akhir"], True),
            line("TOTAL ASET NETO", pa["total_aset_neto"], True)]
    if res["weekly"]:
        we = HARI[d_of(res["weekly"][0]["to"]).weekday()] if len(res["weekly"]) > 1 else None
        title = "## Weekly report" + (" (weeks ending %s)" % we if we else "")
        out += ["", title, "", "| Pekan | Saldo awal | Penerimaan | Pengeluaran | Saldo akhir |",
                "|---|---:|---:|---:|---:|"]
        for w in res["weekly"]:
            out.append("| %s - %s | %s | %s | %s | %s |" % (id_date(d_of(w["from"])), id_date(d_of(w["to"])),
                                                           fmt(w["opening"]), fmt(w["in"]), fmt(w["out"]),
                                                           fmt(w["closing"])))
        last = res["weekly"][-1]
        out += ["", "Last week by fund (%s - %s):" % (id_date(d_of(last["from"])), id_date(d_of(last["to"]))), "",
                "| Dana | Saldo pekan lalu | Penerimaan | Pengeluaran | Saldo akhir |", "|---|---:|---:|---:|---:|"]
        for f in last["funds"]:
            out.append("| %s | %s | %s | %s | %s |" % (f["fund"], fmt(f["opening"]), fmt(f["in"]), fmt(f["out"]),
                                                     fmt(f["closing"])))
    out += ["", "## Findings", ""]
    if not res["findings"]:
        out += ["None.", ""]
    for f in res["findings"]:
        out += ["### [%s] %s" % (f["severity"], f["title"]), "", f["detail"], "", "What to do: " + f["action"], ""]
        if f["rows"]:
            out += ["Rows: " + ", ".join(f["rows"]), ""]
    out += ["## How the funds were classified", "", "| Dana | Pembatasan | Jenis | From | Purpose words checked |",
            "|---|---|---|---|---|"]
    for f in res["funds"]:
        out.append("| %s | %s | %s | %s | %s |" % (f["fund"], "dengan" if f["restricted"] else "tanpa",
                                                  KIND_NAMES[f["kind"]], f["classified_from"],
                                                  ", ".join(f["purpose_words"][:10]) or "-"))
    out += ["", "Draft from the cash book only: no receivables, payables, fixed assets, depreciation or Laporan Arus "
            "Kas and CALK. Review with the pengurus before publishing."]
    return "\n".join(out).rstrip() + "\n"


def parse_args(argv):
    ap = argparse.ArgumentParser(description="ISAK 35 statements and fund checks from a masjid or yayasan cash book.")
    ap.add_argument("files", nargs="+", help="cash book CSV files (one per cash account, or one with a Kas column)")
    ap.add_argument("--funds", help="INI file that classifies funds (see references/isak35-funds.md)")
    ap.add_argument("--entity", default="Masjid / Yayasan", help="name shown in the report title")
    ap.add_argument("--from", dest="date_from", help="first day of the period (earlier rows become opening balance)")
    ap.add_argument("--to", dest="date_to", help="last day of the period (later rows are left out)")
    ap.add_argument("--weekly", action="store_true", help="add the weekly report (for the Friday announcement)")
    ap.add_argument("--week-ends", default="kamis", help="last day of each week for --weekly (default kamis)")
    ap.add_argument("--amil-max", type=float, default=12.5, help="amil share limit in %% of zakat collected "
                    "(default 12.5)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    opts = ap.parse_args(argv)
    for name in ("date_from", "date_to"):
        v = getattr(opts, name)
        if v:
            d = parse_date(v)
            if d is None:
                ap.error("cannot read the date %r" % v)
            setattr(opts, name, d)
    wd = DAYS.get(norm(opts.week_ends).replace("'", ""))
    if wd is None:
        ap.error("--week-ends takes a day name such as kamis or thursday")
    opts.week_ends = wd
    return opts


def main(argv=None):
    opts = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        conf, aliases = read_funds_file(opts.funds) if opts.funds else ({}, {})
        book = Book(opts, conf, aliases)
        for p in opts.files:
            book.read(p)
        res = result(book, opts)
    except InputError as e:
        print("isak35_report: %s" % e, file=sys.stderr)
        return 2
    if opts.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
