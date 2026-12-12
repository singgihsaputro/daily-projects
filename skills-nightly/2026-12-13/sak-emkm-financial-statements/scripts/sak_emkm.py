#!/usr/bin/env python3
"""Draft SAK EMKM financial statements for an Indonesian micro or small business, and flag the bookkeeping
mistakes that make them wrong.

Reads a general journal (jurnal umum) or a cash book (buku kas) saved as CSV from a spreadsheet or a bookkeeping
app, plus optional opening balances (saldo awal). Produces the Laporan Laba Rugi, the Laporan Posisi Keuangan with
the balance check, and draft Catatan atas Laporan Keuangan (CALK). Findings come with adjusting entries:
unbalanced entries, negative cash, personal spending booked as a business expense, equipment expensed instead of
capitalised, missing depreciation, loan instalments booked as expense, loans or owner's money booked as revenue,
periodic HPP without a stock count, missing opening balances and accounts it cannot classify.

Usage:
  sak_emkm.py jurnal.csv [saldo_awal.csv] [--closing-stock 14250000] [--entity "UD Contoh"] [--adjust] [--json]
  sak_emkm.py buku_kas.csv --map "Transfer=Modal Pemilik"
Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
from collections import OrderedDict, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


class InputError(Exception):
    pass


SECTION = {
    "cash": "ca", "receivable": "ca", "inventory": "ca", "other_current": "ca",
    "fixed": "nca", "land": "nca", "accum_dep": "nca", "liab_short": "cl", "liab_long": "ncl",
    "capital": "eq", "drawings": "eq", "retained": "eq",
    "revenue": "pl", "contra_revenue": "pl", "other_income": "pl", "cogs": "pl", "purchases": "pl",
    "purchase_contra": "pl", "freight_in": "pl", "expense": "pl", "dep_expense": "pl", "other_expense": "pl",
    "tax": "pl",
}
PL = set(k for k, v in SECTION.items() if v == "pl")
DEBIT_NORMAL = {"cash", "receivable", "inventory", "other_current", "fixed", "land", "drawings", "contra_revenue",
                "cogs", "purchases", "freight_in", "expense", "dep_expense", "other_expense", "tax"}
EXPENSE_LIKE = {"expense", "other_expense", "purchases", "cogs"}

DEFAULT_COA = OrderedDict([
    ("1-1100", ("Kas", "cash")), ("1-1200", ("Bank", "cash")), ("1-1300", ("Piutang Usaha", "receivable")),
    ("1-1400", ("Persediaan Barang Dagang", "inventory")), ("1-1500", ("Perlengkapan", "other_current")),
    ("1-1600", ("Sewa Dibayar di Muka", "other_current")), ("1-2100", ("Peralatan", "fixed")),
    ("1-2200", ("Kendaraan", "fixed")), ("1-2300", ("Bangunan", "fixed")), ("1-2400", ("Tanah", "land")),
    ("1-2900", ("Akumulasi Penyusutan", "accum_dep")), ("2-1100", ("Utang Usaha", "liab_short")),
    ("2-1200", ("Utang Gaji", "liab_short")), ("2-1300", ("Utang Pajak", "liab_short")),
    ("2-2100", ("Utang Bank", "liab_long")), ("3-1000", ("Modal Pemilik", "capital")),
    ("3-2000", ("Prive", "drawings")), ("3-3000", ("Saldo Laba", "retained")), ("4-1000", ("Penjualan", "revenue")),
    ("4-1100", ("Retur dan Potongan Penjualan", "contra_revenue")), ("5-1000", ("Harga Pokok Penjualan", "cogs")),
    ("5-1100", ("Pembelian", "purchases")), ("5-1200", ("Retur dan Potongan Pembelian", "purchase_contra")),
    ("5-1300", ("Ongkos Angkut Pembelian", "freight_in")), ("6-1000", ("Beban Gaji", "expense")),
    ("6-1100", ("Beban Sewa", "expense")), ("6-1200", ("Beban Listrik, Air dan Telepon", "expense")),
    ("6-1300", ("Beban Transportasi", "expense")), ("6-1400", ("Beban Perlengkapan", "expense")),
    ("6-1500", ("Beban Penyusutan", "dep_expense")), ("6-1600", ("Beban Pemasaran", "expense")),
    ("6-1700", ("Beban Perbaikan dan Pemeliharaan", "expense")), ("6-1900", ("Beban Lain-lain", "expense")),
    ("7-1000", ("Pendapatan Lain-lain", "other_income")), ("8-1000", ("Beban Bunga", "other_expense")),
    ("8-1100", ("Beban Administrasi Bank", "other_expense")), ("8-2000", ("Beban Pajak Penghasilan", "tax")),
])
COA_BY_DIGITS = dict((re.sub(r"\D", "", k), v) for k, v in DEFAULT_COA.items())
GROUP = {"1": {"cash", "receivable", "inventory", "other_current", "fixed", "land", "accum_dep"},
         "2": {"liab_short", "liab_long"}, "3": {"capital", "drawings", "retained"},
         "4": {"revenue", "contra_revenue", "other_income"}, "5": {"cogs", "purchases", "purchase_contra", "freight_in"},
         "6": {"expense", "dep_expense", "other_expense", "tax"}, "7": {"other_income"},
         "8": {"other_expense", "tax", "expense"}, "9": {"tax", "other_expense"}}
CLASS_NAME = {"cash": "Kas", "receivable": "Piutang Usaha", "inventory": "Persediaan Barang Dagang",
              "other_current": "Aset Lancar Lain", "fixed": "Peralatan", "land": "Tanah",
              "accum_dep": "Akumulasi Penyusutan", "liab_short": "Utang Usaha", "liab_long": "Utang Bank",
              "capital": "Modal Pemilik", "drawings": "Prive", "retained": "Saldo Laba", "revenue": "Penjualan",
              "contra_revenue": "Retur Penjualan", "other_income": "Pendapatan Lain-lain",
              "cogs": "Harga Pokok Penjualan", "purchases": "Pembelian", "purchase_contra": "Retur Pembelian",
              "freight_in": "Ongkos Angkut Pembelian", "expense": "Beban Lain-lain",
              "dep_expense": "Beban Penyusutan", "other_expense": "Beban Lain di Luar Usaha",
              "tax": "Beban Pajak Penghasilan"}

NAME_RULES = [(re.compile(rx), cls) for rx, cls in [
    (r"akum(?:ulasi)?\.? *(?:peny|depr)", "accum_dep"),
    (r"penyusutan|depresiasi", "dep_expense"),
    (r"\bprive\b|pengambilan pribadi|penarikan pemilik|ambil pribadi|keperluan pribadi|gaji (?:pemilik|owner)",
     "drawings"),
    (r"laba ditahan|saldo laba|rugi ditahan", "retained"),
    (r"\bmodal\b|ekuitas|setoran pemilik|saldo awal", "capital"),
    (r"retur penjualan|potongan penjualan|diskon penjualan", "contra_revenue"),
    (r"retur pembelian|potongan pembelian|diskon pembelian", "purchase_contra"),
    (r"(?:ongkos|biaya) angkut pembelian|ongkir pembelian|angkut masuk", "freight_in"),
    (r"\bhpp\b|harga pokok|beban pokok", "cogs"),
    (r"\bpph\b|pajak penghasilan", "tax"),
    (r"(?:beban|biaya) bunga|bunga pinjaman|(?:beban|biaya) (?:adm(?:inistrasi)? )?bank|adm(?:inistrasi)? bank",
     "other_expense"),
    (r"pendapatan (?:lain|bunga|di luar)|bunga (?:bank|tabungan|deposito)|jasa giro", "other_income"),
    (r"dibayar di ?muka|uang muka (?:sewa|pembelian)", "other_current"),
    (r"(?:\butang|\bhutang|pinjaman)\b.*\b(?:bank|kur|jangka panjang|leasing)|\bkur\b|kredit usaha rakyat|"
     r"pinjaman|leasing", "liab_long"),
    (r"\butang\b|\bhutang\b|uang muka (?:pelanggan|penjualan)|pendapatan diterima di ?muka|titipan", "liab_short"),
    (r"piutang|kas ?bon", "receivable"),
    (r"persediaan|stok barang|inventory", "inventory"),
    (r"^(?:beban|biaya)\b", "expense"),
    (r"bensin|\bbbm\b|solar|pertalite|\boli\b|servis|service|perbaikan|perawatan|pemeliharaan|parkir|\btol\b|"
     r"\bsewa\b|stnk|asuransi", "expense"),
    (r"\btanah\b", "land"),
    (r"peralatan|\bmesin\b|kendaraan|\bmotor\b|\bmobil\b|gedung|bangunan|inventaris|komputer|laptop|etalase|"
     r"aset tetap|furnitur|mebel", "fixed"),
    (r"\bkas\b|\bbank\b|\bgiro\b|tabungan|e-?wallet|dompet|\bqris\b|petty cash|\bcash\b", "cash"),
    (r"pembelian|belanja (?:barang|stok|dagangan|bahan)|kulakan|beli (?:barang|stok|dagangan|bahan)|restock",
     "purchases"),
    (r"perlengkapan", "other_current"),
    (r"penjualan|pendapatan|omzet|omset|\bjualan\b|\bjual\b|penerimaan usaha", "revenue"),
    (r"gaji|upah|honor|listrik|\bair\b|pdam|telepon|internet|wifi|pulsa|transport|iklan|promosi|kebersihan|"
     r"keamanan|retribusi|konsumsi|\batk\b|alat tulis|kemasan|plastik|ongkir|ongkos kirim|lain|zakat|sumbangan|"
     r"pajak|perizinan|operasional", "expense"),
]]

PERSONAL_RX = re.compile(r"pribadi|keluarga|rumah tangga|dapur rumah|belanja rumah|keperluan rumah|kebutuhan rumah|"
                         r"uang sekolah|sekolah anak|\bspp\b|jajan anak|susu anak|\banak\b(?! ?buah)|\bistri\b|"
                         r"\bsuami\b|arisan|kondangan|liburan|mudik|pulang kampung|gaji (?:pemilik|owner|saya)|"
                         r"cicilan rumah|\bkpr\b|skincare")
ASSET_RX = re.compile(r"etalase|showcase|kulkas|freezer|lemari|\brak\b|\bmeja\b|kursi|\bmotor\b|\bmobil\b|"
                      r"pick ?up|\btruk\b|laptop|komputer|\bpc\b|printer|\bmesin\b|timbangan|\bac\b|kompor|\boven\b|"
                      r"mixer|blender|gerobak|\bbooth\b|tenda|cctv|handphone|\bhp\b|smartphone|tablet|genset|"
                      r"pompa air|renovasi|dispenser|chiller|rice cooker|grinder")
NOT_ASSET_RX = re.compile(r"servis|service|perbaikan|reparasi|\bsewa\b|bensin|\bbbm\b|\boli\b|cicilan|angsuran|"
                          r"pulsa|paket data|parkir|cuci|tune ?up|ganti (?:ban|aki|oli)|spare ?part|suku cadang|"
                          r"pajak")
LOAN_PAY_RX = re.compile(r"angsuran|cicilan|bayar (?:pinjaman|utang|hutang|kur|kredit|leasing)|"
                         r"pelunasan (?:pinjaman|utang|hutang|kredit)|pokok pinjaman|setoran (?:kur|kredit|pinjaman)")
LOAN_IN_RX = re.compile(r"pencairan|pinjaman|\bkur\b|kredit usaha|\butang\b|\bhutang\b|leasing|dana talangan")
CAPITAL_IN_RX = re.compile(r"setoran modal|tambahan modal|modal (?:awal|usaha|pemilik|tambahan|sendiri)|"
                           r"suntikan (?:dana|modal)|dana (?:dari )?(?:pemilik|investor|owner)|uang pribadi|"
                           r"dari (?:pemilik|owner|tabungan pribadi)")
NOT_FUNDING_RX = re.compile(r"penjualan kredit|jual kredit|kartu kredit|bunga")
LIFE_RULES = [(re.compile(r"mobil|pick ?up|truk"), 8, "Kendaraan"), (re.compile(r"motor|kendaraan"), 8, "Kendaraan"),
              (re.compile(r"bangunan|gedung|renovasi"), 20, "Bangunan")]

HEADERS = [(k, re.compile(rx)) for k, rx in [
    ("date", r"^(?:tanggal|tgl|date|tanggal transaksi|waktu)$"),
    ("ref", r"^(?:no|nomor|no bukti|nomor bukti|bukti|ref|referensi|no ref|no jurnal|nomor jurnal|no transaksi|"
            r"voucher|no voucher)$"),
    ("code", r"^(?:kode|kode akun|kode perkiraan|kode rekening|no akun|nomor akun|account code|code)$"),
    ("account", r"^(?:akun|nama akun|perkiraan|nama perkiraan|rekening|nama rekening|account|account name)$"),
    ("desc", r"^(?:keterangan|uraian|deskripsi|description|memo|catatan|transaksi|detail)$"),
    ("debit", r"^(?:debit|debet|dr|mutasi debit)$"),
    ("credit", r"^(?:kredit|credit|cr|mutasi kredit)$"),
    ("in", r"^(?:masuk|uang masuk|pemasukan|penerimaan|kas masuk|cash in)$"),
    ("out", r"^(?:keluar|uang keluar|pengeluaran|kas keluar|cash out)$"),
    ("category", r"^(?:kategori|category|jenis|pos|kelompok)$"),
    ("cash", r"^(?:dompet|sumber dana|kas bank|akun kas|rekening kas|metode|metode bayar|wallet)$"),
    ("balance", r"^(?:saldo|balance|saldo akhir|saldo awal)$"),
]]
MONTHS = {"jan": 1, "januari": 1, "january": 1, "feb": 2, "februari": 2, "pebruari": 2, "february": 2, "mar": 3,
          "maret": 3, "march": 3, "apr": 4, "april": 4, "mei": 5, "may": 5, "jun": 6, "juni": 6, "june": 6,
          "jul": 7, "juli": 7, "july": 7, "agu": 8, "agt": 8, "ags": 8, "agustus": 8, "aug": 8, "august": 8,
          "sep": 9, "sept": 9, "september": 9, "okt": 10, "oktober": 10, "oct": 10, "october": 10, "nov": 11,
          "nopember": 11, "november": 11, "des": 12, "desember": 12, "dec": 12, "december": 12}
BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]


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


def months_between(a, b):
    """Months from the month of a to the month of b, both counted."""
    return (b.year * 12 + b.month) - (a.year * 12 + a.month) + 1


def open_text(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except (IOError, OSError) as e:
        raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def life_for(text, default):
    t = norm(text)
    for rx, years, name in LIFE_RULES:
        if rx.search(t):
            return years, name
    return default, "Peralatan"


# ---------------------------------------------------------------- accounts and ledger

class Account(object):
    def __init__(self, key, code, name, cls):
        self.key, self.code, self.name, self.cls = key, code, name, cls

    @property
    def label(self):
        if self.code and self.name and self.name != self.code:
            return "%s %s" % (self.code, self.name)
        return self.name or self.code


def classify(digits, name):
    named = None
    n = norm(name)
    for rx, cls in NAME_RULES:
        if rx.search(n):
            named = cls
            break
    if digits and digits[0] in GROUP:
        if named in GROUP[digits[0]]:
            return named
        if digits in COA_BY_DIGITS:
            return COA_BY_DIGITS[digits][1]
        g, s = digits[0], digits[1:2] or "0"
        if g == "1":
            return "other_current" if s in "01" else "fixed"
        if g == "2":
            return "liab_short" if s in "01" else "liab_long"
        return {"3": "capital", "4": "revenue", "5": "cogs", "6": "expense", "7": "other_income",
                "8": "other_expense", "9": "tax"}[g]
    return named


CODE_NAME_RE = re.compile(r"^(\d+(?:[.\-]\d+)*)(?:\s*[-.:]\s*|\s+)(\D.*)$")
CODE_ONLY_RE = re.compile(r"^(\d+(?:[.\-]\d+)*)$")


class Posting(object):
    __slots__ = ("date", "ref", "key", "desc", "dr", "cr", "src")

    def __init__(self, date, ref, key, desc, dr, cr, src):
        self.date, self.ref, self.key, self.desc, self.dr, self.cr, self.src = date, ref, key, desc, dr, cr, src


class Ledger(object):
    def __init__(self, mapping=None):
        self.accounts = OrderedDict()
        self.mapping = mapping or {}
        self.entries = []       # list of dicts: src, ref, date, lines
        self.opening = defaultdict(int)
        self.opening_src = []
        self.notes = []         # findings found while reading
        self.files = []

    def account(self, code, name, force_cls=None):
        code, name = (code or "").strip(), re.sub(r"\s+", " ", (name or "").strip())
        if not code:
            m = CODE_NAME_RE.match(name) or CODE_ONLY_RE.match(name)
            if m:
                code, name = m.group(1), (m.group(2) if m.lastindex and m.lastindex > 1 else "").strip()
        target = self.mapping.get(norm(name)) or self.mapping.get(norm(("%s %s" % (code, name)).strip()))
        if target and not force_cls:
            if target in SECTION:
                force_cls = target
            else:
                code, name = "", target
                m = CODE_NAME_RE.match(name) or CODE_ONLY_RE.match(name)
                if m:
                    code, name = m.group(1), (m.group(2) if m.lastindex and m.lastindex > 1 else "").strip()
        digits = re.sub(r"\D", "", code)
        if not name and digits in COA_BY_DIGITS:
            name = COA_BY_DIGITS[digits][0]
        key = digits or norm(name) or "(tanpa akun)"
        if key in self.accounts:
            acct = self.accounts[key]
            if force_cls and acct.cls is None:
                acct.cls = force_cls
            return acct
        cls = force_cls or classify(digits, name)
        acct = Account(key, code, name or code or "(tanpa akun)", cls)
        self.accounts[key] = acct
        return acct

    def postings(self):
        for e in self.entries:
            for p in e["lines"]:
                yield p


# ---------------------------------------------------------------- reading files

def header_key(cell):
    n = re.sub(r"[^a-z0-9]+", " ", (cell or "").lower())
    n = re.sub(r"\b(?:rp|idr)\b", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    for key, rx in HEADERS:
        if rx.match(n):
            return key
    return None


def detect_table(text, path):
    best = None
    for delim in (",", ";", "\t", "|"):
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        except csv.Error:
            continue
        for i, row in enumerate(rows[:15]):
            keys = [header_key(c) for c in row]
            n = len(set(k for k in keys if k))
            if n >= 2 and (best is None or n > best[0]):
                best = (n, delim, i, keys, rows)
    if not best:
        raise InputError("%s: no header row found. Expected a journal (Tanggal, Akun, Debit, Kredit), a cash book "
                         "(Tanggal, Keterangan, Kategori, Masuk, Keluar) or opening balances (Akun, Debit, Kredit "
                         "or Akun, Saldo)." % path)
    n, delim, i, keys, rows = best
    cols = {}
    for idx, k in enumerate(keys):
        if k and k not in cols:
            cols[k] = idx
    has_acct = "account" in cols or "code" in cols
    if "in" in cols or "out" in cols:
        kind = "cashbook"
    elif has_acct and "debit" in cols and "credit" in cols:
        kind = "journal" if "date" in cols else "opening"
    elif has_acct and "balance" in cols and "date" not in cols:
        kind = "opening"
    elif "debit" in cols and "credit" in cols and not has_acct:
        raise InputError("%s: has Debit and Kredit columns but no account column. For a cash book, name the money "
                         "columns Masuk and Keluar (a bank statement's Debit means money out); for a journal, add "
                         "an Akun column." % path)
    else:
        found = ", ".join(row for row in rows[i] if row.strip())
        raise InputError("%s: not a journal, cash book or opening balance file (columns found: %s). Expected "
                         "Tanggal, Akun, Debit, Kredit (journal), Tanggal, Kategori, Masuk, Keluar (cash book) or "
                         "Akun, Debit, Kredit (opening balances)." % (path, found))
    return kind, cols, rows, i


def read_file(ledger, path):
    text = open_text(path)
    kind, cols, rows, hdr = detect_table(text, path)
    base = os.path.basename(path)
    bad = []

    def cell(row, k):
        return row[cols[k]].strip() if k in cols and cols[k] < len(row) else ""

    def amount(row, k, line):
        try:
            v = parse_amount(cell(row, k))
        except ValueError:
            bad.append("%s:%d column %s: '%s'" % (base, line, k, cell(row, k)))
            return 0
        return v or 0

    count = 0
    if kind == "journal":
        cur = None
        last_date = None
        for line, row in enumerate(rows[hdr + 1:], start=hdr + 2):
            if not any(c.strip() for c in row):
                continue
            code, name, desc = cell(row, "code"), cell(row, "account"), cell(row, "desc")
            dr, cr = amount(row, "debit", line), amount(row, "credit", line)
            if not code and not name:
                if re.match(r"(?i)^(?:total|jumlah|saldo)\b", desc or cell(row, "ref") or "") or not (dr or cr):
                    continue
            if re.match(r"(?i)^(?:total|jumlah)\b", name) and not cell(row, "date"):
                continue
            raw_date = cell(row, "date")
            date = parse_date(raw_date) if raw_date else last_date
            if raw_date and date is None:
                bad.append("%s:%d column date: '%s'" % (base, line, raw_date))
                date = last_date
            ref = cell(row, "ref")
            if "ref" in cols:
                new = cur is None or (ref and ref != cur["ref"])
            else:
                new = cur is None or (raw_date and date != cur["date"]) or (
                    cur["lines"] and sum(p.dr - p.cr for p in cur["lines"]) == 0 and (raw_date or desc))
            if new:
                cur = {"src": "%s:%d" % (base, line), "ref": ref or "", "date": date, "lines": [], "desc": desc}
                ledger.entries.append(cur)
            acct = ledger.account(code, name)
            cur["lines"].append(Posting(date or cur["date"], cur["ref"], acct.key, desc or cur["desc"], dr, cr,
                                        "%s:%d" % (base, line)))
            last_date = date or last_date
            count += 1
        ledger.files.append(OrderedDict([("file", base), ("type", "journal"), ("lines", count)]))
    elif kind == "cashbook":
        running = None
        mismatch = None
        last_date = None
        for line, row in enumerate(rows[hdr + 1:], start=hdr + 2):
            if not any(c.strip() for c in row):
                continue
            inn, out = amount(row, "in", line), amount(row, "out", line)
            bal_txt = cell(row, "balance")
            try:
                bal = parse_amount(bal_txt) if bal_txt else None
            except ValueError:
                bad.append("%s:%d column balance: '%s'" % (base, line, bal_txt))
                bal = None
            raw_date = cell(row, "date")
            date = parse_date(raw_date) if raw_date else last_date
            if raw_date and date is None:
                bad.append("%s:%d column date: '%s'" % (base, line, raw_date))
                date = last_date
            last_date = date or last_date
            cash_acct = ledger.account("", cell(row, "cash") or "Kas")
            if cash_acct.cls is None:
                cash_acct.cls = "cash"
            desc = cell(row, "desc")
            if bal is not None:
                if running is None:
                    opening = bal - inn + out
                    if opening:
                        ledger.notes.append(("inferred_opening", base, line, cash_acct.key, opening))
                    running = bal
                    if inn == 0 and out == 0:
                        continue
                else:
                    running += inn - out
                    if running != bal and mismatch is None:
                        mismatch = (line, running, bal)
                        ledger.notes.append(("saldo_mismatch", base, line, running, bal))
                    running = bal
            elif running is not None:
                running += inn - out
            if not inn and not out:
                continue
            text = cell(row, "account") or cell(row, "category")
            if text:
                counter = ledger.account("", text)
            else:
                cls = classify("", desc)
                counter = ledger.account("", CLASS_NAME[cls], force_cls=cls) if cls else \
                    ledger.account("", "Tanpa kategori")
            src = "%s:%d" % (base, line)
            lines = []
            if inn:
                lines += [Posting(date, "", cash_acct.key, desc, inn, 0, src),
                          Posting(date, "", counter.key, desc, 0, inn, src)]
            if out:
                lines += [Posting(date, "", counter.key, desc, out, 0, src),
                          Posting(date, "", cash_acct.key, desc, 0, out, src)]
            ledger.entries.append({"src": src, "ref": "", "date": date, "lines": lines, "desc": desc})
            count += 1
        ledger.files.append(OrderedDict([("file", base), ("type", "cash book"), ("lines", count)]))
    else:
        for line, row in enumerate(rows[hdr + 1:], start=hdr + 2):
            if not any(c.strip() for c in row):
                continue
            code, name = cell(row, "code"), cell(row, "account")
            if not code and not name or re.match(r"(?i)^(?:total|jumlah)\b", name):
                continue
            acct = ledger.account(code, name)
            if "debit" in cols:
                v = amount(row, "debit", line) - amount(row, "credit", line)
            else:
                v = amount(row, "balance", line)
                if acct.cls is not None and acct.cls not in DEBIT_NORMAL and acct.cls != "accum_dep":
                    v = -v
                elif acct.cls == "accum_dep":
                    v = -abs(v)
            ledger.opening[acct.key] += v
            ledger.opening_src.append((acct.key, "%s:%d" % (base, line)))
            count += 1
        ledger.files.append(OrderedDict([("file", base), ("type", "opening balances"), ("lines", count)]))
    if bad:
        ledger.notes.append(("bad_cells", bad))


# ---------------------------------------------------------------- statements

def compute(ledger, closing_stock, extra=None):
    acc = ledger.accounts
    per = defaultdict(int)
    for p in list(ledger.postings()) + list(extra or []):
        per[p.key] += p.dr - p.cr
    opn = ledger.opening
    keys = list(acc)

    def cls(k):
        return acc[k].cls

    def per_sum(classes):
        return sum(per[k] for k in keys if cls(k) in classes)

    def lines(classes, src, sign=1):
        out = [(acc[k].label, sign * src(k)) for k in keys if cls(k) in classes and src(k)]
        return out

    open_pl = sum(opn[k] for k in keys if cls(k) in PL)
    rev_lines = lines({"revenue"}, lambda k: per[k], -1)
    rev = sum(v for _, v in rev_lines)
    contra = per_sum({"contra_revenue"})
    net_rev = rev - contra
    inv_keys = [k for k in keys if cls(k) == "inventory"]
    inv_open = sum(opn[k] for k in inv_keys)
    inv_move = sum(per[k] for k in inv_keys)
    inv_book = inv_open + inv_move
    cogs_direct = per_sum({"cogs"})
    has_purch = any(per[k] for k in keys if cls(k) in ("purchases", "freight_in", "purchase_contra"))
    hpp = OrderedDict()
    if has_purch:
        purch, freight, pret = per_sum({"purchases"}), per_sum({"freight_in"}), -per_sum({"purchase_contra"})
        inv_end = closing_stock if closing_stock is not None else inv_book
        method = "periodic"
        hpp["Persediaan awal"] = inv_open
        if inv_move:
            hpp["Mutasi akun persediaan"] = inv_move
        hpp["Pembelian"] = purch
        if freight:
            hpp["Ongkos angkut pembelian"] = freight
        if pret:
            hpp["Retur dan potongan pembelian"] = -pret
        hpp["Persediaan akhir"] = -inv_end
        if cogs_direct:
            hpp["HPP dicatat langsung"] = cogs_direct
        cogs = inv_book + purch + freight - pret - inv_end + cogs_direct
    elif closing_stock is not None and inv_keys:
        method = "perpetual_count"
        inv_end = closing_stock
        hpp["HPP menurut catatan"] = cogs_direct
        hpp["Selisih stock opname"] = inv_book - closing_stock
        cogs = cogs_direct + inv_book - closing_stock
    else:
        method = "perpetual"
        inv_end = inv_book
        cogs = cogs_direct
    gross = net_rev - cogs
    opex = sorted(lines({"expense", "dep_expense"}, lambda k: per[k]), key=lambda x: -x[1])
    opex_total = sum(v for _, v in opex)
    op = gross - opex_total
    oi_lines = lines({"other_income"}, lambda k: per[k], -1)
    oe_lines = lines({"other_expense"}, lambda k: per[k])
    oi, oe = sum(v for _, v in oi_lines), sum(v for _, v in oe_lines)
    pbt = op + oi - oe
    tax = per_sum({"tax"})
    net = pbt - tax
    inc = OrderedDict([("revenue", rev_lines), ("revenue_total", rev), ("contra_revenue", contra),
                       ("net_revenue", net_rev), ("cogs_method", method), ("cogs_detail", list(hpp.items())),
                       ("cogs", cogs), ("gross_profit", gross), ("operating_expenses", opex),
                       ("operating_expenses_total", opex_total), ("operating_profit", op),
                       ("other_income", oi_lines), ("other_expenses", oe_lines), ("profit_before_tax", pbt),
                       ("income_tax", tax), ("net_profit", net)])

    end = dict((k, opn[k] + per[k]) for k in keys)
    ca = lines({"cash"}, end.get) + lines({"receivable"}, end.get)
    if method == "perpetual":
        ca += lines({"inventory"}, end.get)
    elif inv_end:
        ca.append(("Persediaan barang dagang", inv_end))
    ca += lines({"other_current"}, end.get)
    nca = lines({"fixed", "land"}, end.get) + lines({"accum_dep"}, end.get)
    unk_dr = [("Akun belum diklasifikasi: %s" % acc[k].label, end[k]) for k in keys if cls(k) is None and end[k] > 0]
    unk_cr = [("Akun belum diklasifikasi: %s" % acc[k].label, -end[k]) for k in keys if cls(k) is None and end[k] < 0]
    cl = lines({"liab_short"}, end.get, -1)
    ncl = lines({"liab_long"}, end.get, -1)
    eq = lines({"capital"}, end.get, -1)
    retained = -sum(end[k] for k in keys if cls(k) == "retained") - open_pl
    if retained:
        eq.append(("Saldo laba awal", retained))
    eq += lines({"drawings"}, end.get, -1)
    eq.append(("Laba (rugi) periode berjalan", net))
    total_ca, total_nca = sum(v for _, v in ca), sum(v for _, v in nca)
    total_assets = total_ca + total_nca + sum(v for _, v in unk_dr)
    total_l = sum(v for _, v in cl) + sum(v for _, v in ncl) + sum(v for _, v in unk_cr)
    total_eq = sum(v for _, v in eq)
    pos = OrderedDict([("current_assets", ca), ("current_assets_total", total_ca), ("non_current_assets", nca),
                       ("non_current_assets_total", total_nca), ("unclassified_assets", unk_dr),
                       ("total_assets", total_assets), ("current_liabilities", cl), ("non_current_liabilities", ncl),
                       ("unclassified_liabilities", unk_cr), ("total_liabilities", total_l), ("equity", eq),
                       ("total_equity", total_eq), ("total_liabilities_and_equity", total_l + total_eq),
                       ("difference", total_assets - total_l - total_eq)])
    return {"income_statement": inc, "financial_position": pos, "per": per, "end": end, "inv_end": inv_end,
            "inv_book": inv_book, "inv_open": inv_open, "method": method, "open_pl": open_pl}


# ---------------------------------------------------------------- checks

def finding(sev, fid, title, explanation, evidence, fixes, entries=None):
    f = OrderedDict([("severity", sev), ("id", fid), ("title", title), ("explanation", explanation),
                     ("evidence", evidence[:8] + (["... and %d more" % (len(evidence) - 8)] if len(evidence) > 8
                                                  else [])),
                     ("fixes", fixes)])
    f["adjusting_entries"] = entries or []
    return f


def ev(ledger, p):
    a = ledger.accounts[p.key]
    amt = p.dr or p.cr
    return "%s %s %s%s %s Rp %s%s" % (p.src, p.date.isoformat() if p.date else "", p.ref + " " if p.ref else "",
                                     a.label, "debit" if p.dr else "credit", fmt(amt),
                                     (" - " + p.desc) if p.desc else "")


def find_or_make(ledger, classes, name, cls, contains=None):
    for a in ledger.accounts.values():
        if a.cls in classes and (contains is None or contains in norm(a.name)):
            return a
    return ledger.account("", name, force_cls=cls)


def check(ledger, opts, period, base):
    out = []
    acc = ledger.accounts
    start, end = period
    months = months_between(start, end)
    adjust_postings = []

    def adj(lines_):
        """lines_: list of (account, dr, cr). Returns display rows and stores postings for --adjust."""
        rows = []
        for a, dr, cr in lines_:
            rows.append(OrderedDict([("account", a.label), ("debit", dr), ("credit", cr)]))
            adjust_postings.append(Posting(end, "ADJ", a.key, "penyesuaian", dr, cr, "adjustment"))
        return rows

    for note in ledger.notes:
        if note[0] == "bad_cells":
            out.append(finding("error", "unreadable_cells", "%d cells could not be read" % len(note[1]),
                               "These amounts or dates are not numbers or dates the script understands; they were "
                               "counted as 0 or as the previous date, so the statements are incomplete.",
                               note[1], ["Fix the cells in the spreadsheet (amounts like 1.250.000 or 1250000, dates "
                                         "like 31/01/2026 or 2026-01-31) and run again."]))
    unbalanced = []
    total_diff = 0
    for e in ledger.entries:
        d = sum(p.dr for p in e["lines"]) - sum(p.cr for p in e["lines"])
        if d:
            total_diff += d
            unbalanced.append("%s %s %s: debit Rp %s, credit Rp %s, difference Rp %s%s" % (
                e["src"], e["date"].isoformat() if e["date"] else "", e["ref"], fmt(sum(p.dr for p in e["lines"])),
                fmt(sum(p.cr for p in e["lines"])), fmt(d), (" - " + e["desc"]) if e["desc"] else ""))
    if unbalanced:
        out.append(finding("error", "unbalanced_entries", "%d journal entr%s not balance (difference %s)" % (
            len(unbalanced), "y does" if len(unbalanced) == 1 else "ies do", rp(total_diff)),
            "Every entry needs equal debits and credits. Until they balance, the statement of financial position "
            "is off by the same amount.", unbalanced,
            ["Check each entry against its receipt or invoice and correct the wrong amount or the missing line."]))
    open_diff = sum(ledger.opening.values())
    if ledger.opening and open_diff:
        out.append(finding("error", "opening_unbalanced", "Opening balances do not balance (difference %s)" % rp(
            open_diff), "Total opening debits must equal total opening credits; the difference usually belongs in "
            "Modal Pemilik or Saldo Laba.", ["sum of opening debits minus credits: Rp %s" % fmt(open_diff)],
            ["Recount the opening assets and debts; put the remaining difference in Modal Pemilik."]))
    unknown = OrderedDict()
    for p in ledger.postings():
        if acc[p.key].cls is None:
            unknown.setdefault(p.key, []).append(p)
    for k, v in ledger.opening.items():
        if acc[k].cls is None and k not in unknown:
            unknown[k] = []
    if unknown:
        evid = ["%s: %d line%s, first %s" % (acc[k].label, len(v), "" if len(v) == 1 else "s",
                                             v[0].src if v else "opening balances") for k, v in unknown.items()]
        out.append(finding("error", "unknown_accounts", "%d account%s or categor%s could not be classified" % (
            len(unknown), "" if len(unknown) == 1 else "s", "y" if len(unknown) == 1 else "ies"),
            "The script cannot tell whether these are assets, debts, equity, income or expenses, so they are shown "
            "separately and the statements are not final.", evid,
            ["Give each a code from the chart of accounts in references/sak-emkm.md (1 assets, 2 liabilities, "
             "3 equity, 4 revenue, 5 HPP, 6 expenses, 7 other income, 8 other expenses) or a standard name, or "
             "map it when running: --map \"%(n)s=Modal Pemilik\" (owner's money), --map \"%(n)s=Utang Bank\" "
             "(loan) or --map \"%(n)s=Beban Lain-lain\" (expense)." % {"n": acc[list(unknown)[0]].name}]))
    for note in ledger.notes:
        if note[0] == "saldo_mismatch":
            _, base_, line, calc, bal = note
            out.append(finding("warning", "saldo_mismatch", "The Saldo column disagrees with the money in and out "
                               "from %s:%d" % (base_, line),
                               "Running the Masuk and Keluar columns gives %s, the Saldo column says %s. A row was "
                               "edited, deleted or typed wrongly." % (rp(calc), rp(bal)),
                               ["%s:%d computed %s, file says %s" % (base_, line, rp(calc), rp(bal))],
                               ["Check the rows just before this line against the receipts; the statements use "
                                "the Masuk and Keluar amounts, not the Saldo column."]))
    # negative cash, per cash account, end of each day
    cash_keys = [k for k in acc if acc[k].cls == "cash"]
    for k in cash_keys:
        daily = defaultdict(int)
        for p in ledger.postings():
            if p.key == k and p.date:
                daily[p.date] += p.dr - p.cr
        bal = ledger.opening.get(k, 0)
        neg_days = []
        for d in sorted(daily):
            bal += daily[d]
            if bal < 0:
                neg_days.append((d, bal))
        if neg_days:
            low = min(neg_days, key=lambda x: x[1])
            evid = ["end of %s: %s" % (d.isoformat(), rp(b)) for d, b in neg_days]
            fixes = ["Find the missing receipt or the expense entered twice around %s; bank accounts can be checked "
                     "against the bank statement (rekening koran)." % neg_days[0][0].isoformat(),
                     "If the owner paid from personal money, record it: debit %s, credit Modal Pemilik." %
                     acc[k].label]
            if not ledger.opening.get(k):
                fixes.append("If the business had cash before the first entry, add it as an opening balance "
                             "(saldo awal) for %s." % acc[k].label)
            out.append(finding("error", "negative_cash", "%s goes negative on %d day%s, lowest %s on %s" % (
                acc[k].label, len(neg_days), "" if len(neg_days) == 1 else "s", rp(low[1]), low[0].isoformat()),
                "Cash and bank balances cannot be below zero: money was spent before it was recorded as received, "
                "or an entry is missing or doubled.", evid, fixes))
    # personal spending booked as business cost
    personal = [p for p in ledger.postings() if p.dr and acc[p.key].cls in EXPENSE_LIKE and
                PERSONAL_RX.search(norm(p.desc))]
    if personal:
        total = sum(p.dr for p in personal)
        by_acct = OrderedDict()
        for p in personal:
            by_acct[p.key] = by_acct.get(p.key, 0) + p.dr
        prive = find_or_make(ledger, {"drawings"}, "Prive", "drawings")
        entries = [adj([(prive, total, 0)] + [(acc[k], 0, v) for k, v in by_acct.items()])]
        out.append(finding("warning", "personal_expense", "Personal spending of %s is booked as a business "
                           "expense" % rp(total),
                           "SAK EMKM treats the business as separate from its owner: household, family and other "
                           "personal spending paid with business money is Prive (owner's drawings), which reduces "
                           "equity, not profit. Profit is understated by %s." % rp(total),
                           [ev(ledger, p) for p in personal],
                           ["Move these amounts to Prive with the adjusting entry below, and pay personal costs "
                            "from a separate personal account from now on."], entries))
    # equipment expensed
    assets = [p for p in ledger.postings() if p.dr >= opts.cap_threshold and acc[p.key].cls == "expense" and
              ASSET_RX.search(norm(p.desc)) and not NOT_ASSET_RX.search(norm(p.desc)) and
              not PERSONAL_RX.search(norm(p.desc))]
    if assets:
        entries = []
        dep_acct = find_or_make(ledger, {"dep_expense"}, "Beban Penyusutan", "dep_expense")
        total_dep = 0
        evid = []
        for p in assets:
            life, group = life_for(p.desc, opts.useful_life)
            fixed = find_or_make(ledger, {"fixed"}, group, "fixed", contains=norm(group))
            accum = find_or_make(ledger, {"accum_dep"}, "Akumulasi Penyusutan %s" % group, "accum_dep",
                                 contains=norm(group))
            m = months_between(p.date or start, end)
            dep = (p.dr * m * 2 + life * 12) // (life * 24)
            total_dep += dep
            evid.append("%s; %d-year life, %d month%s to %s: depreciation %s" % (
                ev(ledger, p), life, m, "" if m == 1 else "s", end.isoformat(), rp(dep)))
            entries.append(adj([(fixed, p.dr, 0), (acc[p.key], 0, p.dr)]))
            entries.append(adj([(dep_acct, dep, 0), (accum, 0, dep)]))
        total = sum(p.dr for p in assets)
        out.append(finding("warning", "asset_expensed", "%d equipment purchase%s (%s) booked as expense" % (
            len(assets), "" if len(assets) == 1 else "s", rp(total)),
            "Items used for more than a year (display cases, fridges, machines, vehicles) are fixed assets: "
            "record them at cost and spread the cost over their useful life with depreciation. Expensing them at "
            "once understates profit now and overstates it later. Net effect on this period's profit: %s." % rp(
                total - total_dep), evid,
            ["Capitalise each item and book depreciation (straight line, counting the month of purchase) with the "
             "entries below. Useful lives are estimates: %d years for equipment (change with --useful-life), 8 "
             "for vehicles, 20 for buildings." % opts.useful_life,
             "Items under %s can stay as expense (set the threshold with --cap-threshold)." % rp(opts.cap_threshold)],
            entries))
    # loan or owner's money booked as revenue
    funding = []
    for p in ledger.postings():
        if p.cr and acc[p.key].cls in ("revenue", "other_income"):
            t = norm(p.desc + " " + acc[p.key].name)
            if NOT_FUNDING_RX.search(t):
                continue
            if CAPITAL_IN_RX.search(t):
                funding.append((p, "capital"))
            elif LOAN_IN_RX.search(t):
                funding.append((p, "loan"))
    if funding:
        total = sum(p.cr for p, _ in funding)
        entries = []
        for p, kind in funding:
            target = find_or_make(ledger, {"liab_long"}, "Utang Bank", "liab_long") if kind == "loan" else \
                find_or_make(ledger, {"capital"}, "Modal Pemilik", "capital")
            entries.append(adj([(acc[p.key], p.cr, 0), (target, 0, p.cr)]))
        out.append(finding("error", "funding_as_revenue", "%s of loans or owner's money is booked as revenue" %
                           rp(total), "Money from a bank loan (KUR, kredit) is a liability and money the owner puts "
                           "in is capital. Neither is income, so profit is overstated by %s and the debt is missing "
                           "from the statement of financial position." % rp(total),
                           ["%s (%s)" % (ev(ledger, p), "loan" if k == "loan" else "owner's capital")
                            for p, k in funding],
                           ["Reverse them out of revenue with the entries below (loan to Utang Bank, owner's money "
                            "to Modal Pemilik)."], entries))
    # loan instalments booked as expense
    inst = [p for p in ledger.postings() if p.dr and acc[p.key].cls in ("expense", "other_expense") and
            LOAN_PAY_RX.search(norm(p.desc)) and not PERSONAL_RX.search(norm(p.desc))]
    if inst:
        total = sum(p.dr for p in inst)
        loans = [a for a in acc.values() if a.cls == "liab_long"]
        fixes = ["Split each instalment using the bank's repayment schedule (jadwal angsuran): the principal "
                 "(pokok) is debited to %s, only the interest (bunga) and fees are expense." % (
                     loans[0].label if loans else "Utang Bank")]
        if not loans:
            fixes.append("No loan account exists, so the loan itself was never recorded: record the amount "
                         "received (debit Kas or Bank, credit Utang Bank) and the instalments against it.")
        out.append(finding("warning", "loan_instalment_expensed", "Loan instalments of %s are booked as expense" %
                           rp(total), "An instalment repays part of the loan (a reduction of the debt) and pays "
                           "interest (an expense). Booking all of it as expense understates profit by the principal "
                           "part and leaves the loan too high on the statement of financial position.",
                           [ev(ledger, p) for p in inst], fixes))
    # fixed assets without depreciation
    fixed_keys = [k for k in acc if acc[k].cls == "fixed" and base["end"].get(k, 0) > 0]
    has_dep = any(acc[p.key].cls == "dep_expense" and p.dr for p in ledger.postings()) or \
        any(acc[p.key].cls == "accum_dep" and p.cr for p in ledger.postings())
    if fixed_keys and not has_dep:
        dep_acct = find_or_make(ledger, {"dep_expense"}, "Beban Penyusutan", "dep_expense")
        book_value = sum(base["end"].get(k, 0) for k in acc if acc[k].cls in ("fixed", "accum_dep"))
        evid, entries, total_dep = [], [], 0
        for k in fixed_keys:
            life, _group = life_for(acc[k].name, opts.useful_life)
            dep = (ledger.opening.get(k, 0) * months * 2 + life * 12) // (life * 24) if ledger.opening.get(k) else 0
            added = [p for p in ledger.postings() if p.key == k and p.dr]
            for p in added:
                dep += (p.dr * months_between(p.date or start, end) * 2 + life * 12) // (life * 24)
            dep = max(0, min(dep, book_value - total_dep))
            if not dep:
                continue
            total_dep += dep
            accum = find_or_make(ledger, {"accum_dep"}, "Akumulasi Penyusutan %s" % acc[k].name, "accum_dep")
            evid.append("%s: cost %s, %d-year life: depreciation for this period about %s" % (
                acc[k].label, rp(base["end"][k]), life, rp(dep)))
            entries.append(adj([(dep_acct, dep, 0), (accum, 0, dep)]))
        if entries:
            out.append(finding("warning", "missing_depreciation", "No depreciation recorded for fixed assets "
                               "(about %s for this period)" % rp(total_dep),
                               "Fixed assets other than land lose value with use; SAK EMKM requires depreciation "
                               "each period. Without it profit is overstated and the assets are shown too high.",
                               evid, ["Book depreciation with the entries below (straight line, %d month%s, items "
                                      "bought during the period from their month of purchase). Adjust the useful "
                                      "life to your own estimate." % (months, "" if months == 1 else "s")],
                               entries))
    # HPP and stock count
    inc = base["income_statement"]
    if base["method"] == "periodic":
        detail = " ".join(("- " if v < 0 else "+ ") + "%s %s" % (k, rp(abs(v))) for k, v in inc["cogs_detail"])
        detail = detail[2:] + " = HPP %s" % rp(inc["cogs"])
        if opts.closing_stock is None:
            out.append(finding("warning", "hpp_without_stock_count", "HPP is all purchases (%s): no closing stock "
                               "count was given" % rp(inc["cogs"]),
                               "With purchases booked to a Pembelian account (periodic method), HPP is opening "
                               "stock plus purchases minus the stock left at the end. Without the closing stock, "
                               "the report assumes stock did not change, so profit and inventory are wrong by the "
                               "change in stock.", [detail],
                               ["Count the stock on %s (stock opname), value it at cost, and run again with "
                                "--closing-stock <amount>." % end.isoformat()]))
        else:
            out.append(finding("info", "hpp_periodic", "HPP %s from the stock count" % rp(inc["cogs"]),
                               "HPP = opening stock + net purchases - closing stock.", [detail],
                               ["Closing entry: debit Persediaan %s and HPP %s; credit Persediaan (awal) %s and the "
                                "purchase accounts." % (rp(base["inv_end"]), rp(inc["cogs"]),
                                                        rp(base["inv_open"]))]))
    elif base["method"] == "perpetual_count":
        diff = base["inv_book"] - base["inv_end"]
        if diff:
            out.append(finding("info", "stock_count_difference", "The stock count is %s %s the books" % (
                rp(abs(diff)), "below" if diff > 0 else "above"),
                "The statements use the counted stock; the difference is added to HPP.",
                ["inventory in the books %s, counted %s" % (rp(base["inv_book"]), rp(base["inv_end"]))],
                ["Book it: debit HPP (selisih persediaan), credit Persediaan %s (reverse the sides if the count is "
                 "higher), and look for unrecorded sales, waste or theft if the gap is large." % rp(abs(diff))]))
    # no opening balances, no capital
    has_capital = any(acc[k].cls in ("capital", "retained") for k in acc if
                      ledger.opening.get(k) or base["per"].get(k))
    inferred = [n for n in ledger.notes if n[0] == "inferred_opening"]
    if not ledger.opening and not has_capital and not inferred:
        out.append(finding("warning", "no_opening_balances", "No opening balances and no owner's capital",
                           "The statements start from zero, so equity is only this period's profit and any cash, "
                           "stock or equipment owned before the first entry is missing.",
                           ["first entry %s, no saldo awal file, no Modal account used" % start.isoformat()],
                           ["Make an opening balance file (Akun, Debit, Kredit) with what the business owned and "
                            "owed on %s, with the difference as Modal Pemilik, and pass it as a second file." %
                            start.isoformat()]))
    for n in inferred:
        _, base_, line, key, amount = n
        out.append(finding("info", "opening_from_saldo", "Opening %s of %s taken from the Saldo column" % (
            acc[key].label, rp(amount)),
            "The first Saldo value minus that row's money in and out gives the cash on hand before the first "
            "row. It is recorded as opening cash against Modal Pemilik.", ["%s:%d" % (base_, line)],
            ["If the business also had stock, equipment or debts at the start, add an opening balance file."]))
    if base["open_pl"]:
        out.append(finding("info", "opening_profit_accounts", "Income and expense accounts in the opening balances "
                           "were moved to Saldo Laba",
                           "Opening balances should only hold assets, liabilities and equity; last period's income "
                           "and expenses were closed into Saldo laba awal (%s)." % rp(-base["open_pl"]),
                           [acc[k].label for k in ledger.opening if acc[k].cls in PL and ledger.opening[k]], []))
    # wrong-side balances
    wrong = []
    for k, a in acc.items():
        b = base["end"].get(k, 0)
        if a.cls in ("receivable", "other_current", "fixed", "land") and b < 0:
            wrong.append("%s: %s (credit balance)" % (a.label, rp(b)))
        elif a.cls == "inventory" and base["method"] == "perpetual" and b < 0:
            wrong.append("%s: %s (credit balance)" % (a.label, rp(b)))
        elif a.cls in ("liab_short", "liab_long") and b > 0:
            wrong.append("%s: %s (debit balance: more was paid than recorded as owed)" % (a.label, rp(b)))
        elif a.cls == "accum_dep" and b > 0:
            wrong.append("%s: %s (debit balance)" % (a.label, rp(b)))
    if wrong:
        out.append(finding("warning", "wrong_side_balances", "%d account%s end on the wrong side" % (
            len(wrong), "" if len(wrong) == 1 else "s"),
            "A receivable, stock or asset below zero, or a debt above zero, means an entry used the wrong account "
            "or the opening balance is missing.", wrong,
            ["Look at the entries for each account; often a receipt from a customer was booked to the wrong "
             "account, or a debt was paid that was never recorded."]))
    rank = {"error": 0, "warning": 1, "info": 2}
    out.sort(key=lambda f: rank[f["severity"]])
    return out, adjust_postings


# ---------------------------------------------------------------- notes (CALK)

def calk(entity, period, res, opts, ledger, adjusted):
    start, end = period
    inc, pos = res["income_statement"], res["financial_position"]
    acc = ledger.accounts
    n = []
    n.append(("Umum", "%s adalah usaha mikro atau kecil. Laporan keuangan ini mencakup periode %s sampai %s. "
                      "Lengkapi: bentuk badan usaha, nama pemilik, alamat, NIB dan kegiatan usaha." % (
                          entity or "Entitas pelapor", id_date(start), id_date(end))))
    n.append(("Pernyataan kepatuhan", "Laporan keuangan disusun berdasarkan Standar Akuntansi Keuangan Entitas "
                                      "Mikro, Kecil, dan Menengah (SAK EMKM)."))
    n.append(("Dasar penyusunan", "Dasar akrual dan biaya historis, dalam Rupiah penuh. Laporan keuangan terdiri "
                                  "atas laporan posisi keuangan, laporan laba rugi, dan catatan atas laporan "
                                  "keuangan." + (" Angka sudah termasuk jurnal penyesuaian yang diusulkan."
                                                 if adjusted else "")))
    cash = [(a.label, res["end"][k]) for k, a in acc.items() if a.cls == "cash" and res["end"].get(k)]
    if cash:
        n.append(("Kas dan setara kas", "; ".join("%s %s" % (l, rp(v)) for l, v in cash) + "."))
    rec = sum(res["end"].get(k, 0) for k, a in acc.items() if a.cls == "receivable")
    if rec:
        n.append(("Piutang usaha", "Piutang usaha sebesar %s dicatat sebesar jumlah yang akan diterima." % rp(rec)))
    if res["inv_end"] or res["method"] != "perpetual":
        how = {"periodic": "metode periodik; HPP = persediaan awal + pembelian bersih - persediaan akhir",
               "perpetual_count": "metode perpetual, disesuaikan dengan hasil stock opname",
               "perpetual": "metode perpetual"}[res["method"]]
        if opts.closing_stock is not None:
            src = "Persediaan akhir %s berdasarkan stock opname per %s." % (rp(res["inv_end"]), id_date(end))
        elif res["method"] == "periodic":
            src = "Persediaan akhir belum didukung stock opname; dipakai %s, sama dengan persediaan awal." % rp(
                res["inv_end"])
        else:
            src = "Persediaan akhir %s menurut catatan persediaan." % rp(res["inv_end"])
        n.append(("Persediaan", "Persediaan diukur sebesar biaya perolehan (%s). %s" % (how, src)))
    cost = sum(res["end"].get(k, 0) for k, a in acc.items() if a.cls in ("fixed", "land"))
    if cost:
        accum = -sum(res["end"].get(k, 0) for k, a in acc.items() if a.cls == "accum_dep")
        n.append(("Aset tetap", "Aset tetap dicatat sebesar biaya perolehan %s dikurangi akumulasi penyusutan %s, "
                                "nilai tercatat %s. Penyusutan dihitung dengan metode garis lurus selama taksiran "
                                "masa manfaat (sebutkan masa manfaat tiap kelompok aset); tanah tidak disusutkan." % (
                                    rp(cost), rp(accum), rp(cost - accum))))
    debts = [(l, v) for l, v in pos["current_liabilities"] + pos["non_current_liabilities"] if v]
    if debts:
        n.append(("Liabilitas", "; ".join("%s %s" % (l, rp(v)) for l, v in debts) + "."))
    prive = sum(res["end"].get(k, 0) for k, a in acc.items() if a.cls == "drawings")
    eq = "Ekuitas pada akhir periode %s" % rp(pos["total_equity"])
    if prive:
        eq += ", setelah pengambilan pribadi pemilik (prive) %s" % rp(prive)
    n.append(("Ekuitas", eq + "."))
    n.append(("Pendapatan dan beban", "Pendapatan diakui saat barang diserahkan atau jasa diberikan, beban saat "
                                      "terjadi. Pendapatan bersih %s, %s bersih %s." % (
                                          rp(inc["net_revenue"]), "laba" if inc["net_profit"] >= 0 else "rugi",
                                          rp(abs(inc["net_profit"])))))
    if inc["income_tax"]:
        n.append(("Pajak penghasilan", "Beban pajak penghasilan periode ini %s. Pastikan tarif dan dasar "
                                       "pengenaannya sesuai ketentuan pajak yang berlaku untuk usaha ini." %
                  rp(inc["income_tax"])))
    return n


# ---------------------------------------------------------------- driver

def analyse(paths, opts):
    ledger = Ledger(opts.mapping)
    for p in paths:
        read_file(ledger, p)
    dates = [p.date for p in ledger.postings() if p.date]
    if not dates:
        raise InputError("No dated transactions found in %s. Give a journal or cash book with a Tanggal column; "
                         "an opening balance file alone is not enough." % ", ".join(os.path.basename(p)
                                                                                    for p in paths))
    for n in ledger.notes:
        if n[0] == "inferred_opening":
            _, _, _, key, amount = n
            cap = ledger.account("", "Modal Pemilik")
            ledger.opening[key] += amount
            ledger.opening[cap.key] -= amount
    first, last = min(dates), max(dates)
    nxt = datetime.date(last.year + (last.month == 12), last.month % 12 + 1, 1)
    period = (first.replace(day=1), nxt - datetime.timedelta(days=1))
    base = compute(ledger, opts.closing_stock)
    findings, adjust = check(ledger, opts, period, base)
    res = compute(ledger, opts.closing_stock, adjust if opts.adjust else None)
    errs = [f for f in findings if f["severity"] == "error"]
    warns = [f for f in findings if f["severity"] == "warning"]
    inc, pos = res["income_statement"], res["financial_position"]
    balanced = pos["difference"] == 0
    v = "%s %s for %s to %s. Assets %s %s liabilities %s + equity %s%s." % (
        "Net profit" if inc["net_profit"] >= 0 else "Net loss", rp(abs(inc["net_profit"])),
        period[0].isoformat(), period[1].isoformat(), rp(pos["total_assets"]), "=" if balanced else "<>",
        rp(pos["total_liabilities"]), rp(pos["total_equity"]),
        "" if balanced else " (NOT balanced, difference %s)" % rp(pos["difference"]))
    if errs or warns:
        v += " %d error%s and %d warning%s to fix before the statements are final; first: %s." % (
            len(errs), "" if len(errs) == 1 else "s", len(warns), "" if len(warns) == 1 else "s",
            (errs or warns)[0]["title"])
    else:
        v += " No bookkeeping problems found; the statements are ready for the owner's review."
    if opts.adjust:
        applied = [f["id"] for f in findings if f["adjusting_entries"]]
        v += " Statements include the proposed adjusting entries (%s)." % (", ".join(applied) or "none")
    out = OrderedDict()
    out["entity"] = opts.entity or ""
    out["period"] = OrderedDict([("start", period[0].isoformat()), ("end", period[1].isoformat()),
                                 ("months", months_between(*period))])
    out["files"] = ledger.files
    out["verdict"] = v
    out["balanced"] = balanced
    out["adjustments_applied"] = bool(opts.adjust)
    out["findings"] = findings
    out["income_statement"] = inc
    out["financial_position"] = pos
    out["notes"] = [OrderedDict([("title", t), ("text", x)]) for t, x in calk(opts.entity, period, res, opts,
                                                                               ledger, opts.adjust)]
    return out


def table(rows, title):
    out = ["| %s | Rp |" % title, "|---|---:|"]
    for label, val, bold in rows:
        if val is None:
            out.append("| **%s** | |" % label)
        else:
            out.append("| **%s** | **%s** |" % (label, fmt(val)) if bold else "| %s | %s |" % (label, fmt(val)))
    return out


def to_markdown(r):
    p = r["period"]
    s = datetime.date(*map(int, p["start"].split("-")))
    e = datetime.date(*map(int, p["end"].split("-")))
    out = ["# Laporan keuangan SAK EMKM%s" % (": " + r["entity"] if r["entity"] else ""), "",
           "**Verdict:** " + r["verdict"], "",
           "Period %s to %s (%d month%s). Read %s." % (p["start"], p["end"], p["months"],
                                                        "" if p["months"] == 1 else "s",
                                                        ", ".join("%s (%s, %d lines)" % (f["file"], f["type"],
                                                                                         f["lines"])
                                                                  for f in r["files"])), ""]
    if r["findings"]:
        out += ["## Findings", ""]
        for i, f in enumerate(r["findings"], 1):
            out += ["### %d. [%s] %s" % (i, f["severity"], f["title"]), "", f["explanation"], ""]
            out += ["- " + x for x in f["evidence"]]
            if f["fixes"]:
                out += ["", "Fix:", ""] + ["- " + x for x in f["fixes"]]
            if f["adjusting_entries"]:
                out += ["", "| Jurnal penyesuaian | Debit | Kredit |", "|---|---:|---:|"]
                for entry in f["adjusting_entries"]:
                    for row in entry:
                        out.append("| %s%s | %s | %s |" % ("" if row["debit"] else "&nbsp;&nbsp;", row["account"],
                                                          fmt(row["debit"]) if row["debit"] else "",
                                                          fmt(row["credit"]) if row["credit"] else ""))
            out.append("")
    inc, pos = r["income_statement"], r["financial_position"]
    tag = " (after the proposed adjustments)" if r["adjustments_applied"] else ""
    out += ["## Laporan Laba Rugi%s" % tag, "", "Untuk periode %s sampai %s." % (id_date(s), id_date(e)), ""]
    rows = [(l, v, False) for l, v in inc["revenue"]]
    if inc["contra_revenue"]:
        rows.append(("Retur dan potongan penjualan", -inc["contra_revenue"], False))
    rows.append(("Pendapatan bersih", inc["net_revenue"], True))
    rows += [("&nbsp;&nbsp;" + l, v, False) for l, v in inc["cogs_detail"]]
    rows += [("Harga pokok penjualan", -inc["cogs"], False), ("Laba kotor", inc["gross_profit"], True)]
    rows += [(l, -v, False) for l, v in inc["operating_expenses"]]
    rows += [("Jumlah beban usaha", -inc["operating_expenses_total"], False),
             ("Laba usaha", inc["operating_profit"], True)]
    rows += [(l, v, False) for l, v in inc["other_income"]] + [(l, -v, False) for l, v in inc["other_expenses"]]
    if inc["other_income"] or inc["other_expenses"] or inc["income_tax"]:
        rows.append(("Laba sebelum pajak", inc["profit_before_tax"], True))
    if inc["income_tax"]:
        rows.append(("Beban pajak penghasilan", -inc["income_tax"], False))
    rows.append(("Laba (rugi) bersih", inc["net_profit"], True))
    out += table(rows, "Keterangan") + [""]
    out += ["## Laporan Posisi Keuangan%s" % tag, "", "Per %s." % id_date(e), ""]
    rows = [("ASET", None, True), ("Aset lancar", None, True)]
    rows += [(l, v, False) for l, v in pos["current_assets"]]
    rows.append(("Jumlah aset lancar", pos["current_assets_total"], True))
    rows.append(("Aset tidak lancar", None, True))
    rows += [(l, v, False) for l, v in pos["non_current_assets"]]
    rows.append(("Jumlah aset tidak lancar", pos["non_current_assets_total"], True))
    rows += [(l, v, False) for l, v in pos["unclassified_assets"]]
    rows.append(("JUMLAH ASET", pos["total_assets"], True))
    rows.append(("LIABILITAS", None, True))
    if pos["current_liabilities"]:
        rows += [("Liabilitas jangka pendek", None, True)] + [(l, v, False) for l, v in pos["current_liabilities"]]
    if pos["non_current_liabilities"]:
        rows += [("Liabilitas jangka panjang", None, True)] + [(l, v, False)
                                                              for l, v in pos["non_current_liabilities"]]
    rows += [(l, v, False) for l, v in pos["unclassified_liabilities"]]
    rows.append(("Jumlah liabilitas", pos["total_liabilities"], True))
    rows.append(("EKUITAS", None, True))
    rows += [(l, v, False) for l, v in pos["equity"]]
    rows.append(("Jumlah ekuitas", pos["total_equity"], True))
    rows.append(("JUMLAH LIABILITAS DAN EKUITAS", pos["total_liabilities_and_equity"], True))
    out += table(rows, "Keterangan") + [""]
    out.append("Balance check: %s" % ("assets equal liabilities plus equity." if r["balanced"] else
                                      "NOT balanced, difference %s; fix the errors above." % rp(pos["difference"])))
    out += ["", "## Catatan atas Laporan Keuangan (draft)", ""]
    out += ["%d. **%s.** %s" % (i, n["title"], n["text"]) for i, n in enumerate(r["notes"], 1)]
    return "\n".join(out) + "\n"


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Draft SAK EMKM financial statements from a journal or cash book CSV "
                                             "and flag bookkeeping mistakes.")
    ap.add_argument("files", nargs="+", help="journal or cash book CSV, and optionally an opening balance CSV")
    ap.add_argument("--closing-stock", help="stock left at the end of the period at cost (stock opname), in Rupiah")
    ap.add_argument("--entity", default="", help="business name for the report headings")
    ap.add_argument("--cap-threshold", default="1000000",
                    help="equipment bought for at least this amount is a fixed asset (default 1000000)")
    ap.add_argument("--useful-life", type=int, default=4, help="useful life of equipment in years (default 4)")
    ap.add_argument("--map", action="append", default=[], metavar="NAME=ACCOUNT",
                    help="treat an account or category as another account, e.g. \"Transfer=Modal Pemilik\"")
    ap.add_argument("--adjust", action="store_true", help="show the statements after the proposed adjusting entries")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    try:
        args.closing_stock = parse_amount(args.closing_stock) if args.closing_stock else None
        args.cap_threshold = parse_amount(args.cap_threshold) or 0
    except ValueError as e:
        raise InputError("Not an amount: %s" % e)
    if args.useful_life < 1:
        raise InputError("--useful-life must be at least 1 year")
    args.mapping = {}
    for m in args.map:
        if "=" not in m:
            raise InputError("--map needs NAME=ACCOUNT, got '%s'" % m)
        k, v = m.split("=", 1)
        args.mapping[norm(k)] = v.strip()
    return args


def main(argv=None):
    try:
        args = parse_args(argv)
        res = analyse(args.files, args)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if args.json else to_markdown(res), end="\n" if args.json else "")
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
