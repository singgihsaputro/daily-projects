#!/usr/bin/env python3
"""Rekonsiliasi fiskal dan PPh Badan (Indonesia) dari laporan laba rugi atau neraca saldo.

Reads an income statement (laporan laba rugi) or a trial balance (neraca saldo) exported as CSV and works
out, for one tax year: the koreksi fiskal (positive and negative) account by account, penghasilan neto
fiskal, kompensasi kerugian (5 years, oldest first), Penghasilan Kena Pajak rounded down to thousands,
PPh Badan terutang at the Pasal 17 rate with the Pasal 31E facility, the kredit pajak, PPh Pasal 29
(kurang bayar) or 28A (lebih bayar), next year's monthly PPh Pasal 25 and, for small companies, the
PP 55/2022 comparison.

Usage:
  pph_badan.py laba_rugi.csv --tahun 2025 [--bentuk pt] [--penyusutan-fiskal 185.400.000]
      [--rugi 2022=150.000.000 --rugi 2023=42.500.000] [--pph22 N] [--pph23 N] [--pph24 N] [--pph25 N]
      [--daftar-nominatif] [--map peta.csv] [--koreksi-lain "Label=-4.500.000"] [--neto-tahun-lalu N]
      [--peredaran-bruto N] [--terdaftar 2019] [--tanpa-31e] [--nama "PT Contoh"] [--json]
Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
import argparse
import csv
import datetime
import fnmatch
import io
import json
import os
import re
import sys
from collections import OrderedDict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

PB_FASILITAS = 4800000000
PB_MAKS_31E = 50000000000
BATAS_PP55 = 4800000000

BENTUK = OrderedDict([("pt", ("PT", 3)), ("cv", ("CV", 4)), ("firma", ("Firma", 4)), ("koperasi", ("Koperasi", 4)),
                      ("pt-perorangan", ("PT perorangan", 4)), ("bumdes", ("BUM Desa", 4))])

# category: (label, side it applies to, legal basis)
CAT = OrderedDict([
    ("normal", ("Biasa", "any", "")),
    ("final", ("Penghasilan yang dikenai PPh final", "rev", "UU PPh Pasal 4 ayat (2)")),
    ("dividen", ("Dividen dari dalam negeri", "rev", "UU PPh Pasal 4 ayat (3) huruf f")),
    ("bukan_objek", ("Bukan objek pajak", "rev", "UU PPh Pasal 4 ayat (3)")),
    ("sumbangan", ("Sumbangan", "exp", "UU PPh Pasal 9 ayat (1) huruf g")),
    ("sumbangan_pp93", ("Sumbangan Pasal 6 ayat (1) huruf i-m", "exp", "PP 93/2010: maks. 5% neto fiskal tahun lalu")),
    ("zakat", ("Zakat/sumbangan keagamaan wajib", "exp", "UU PPh Pasal 9 ayat (1) huruf g; PP 60/2010")),
    ("entertainment", ("Entertainment/jamuan", "exp", "SE-27/PJ.22/1986: perlu daftar nominatif")),
    ("promosi", ("Biaya promosi", "exp", "PMK 02/PMK.03/2010: perlu daftar nominatif")),
    ("sanksi", ("Sanksi pajak/denda pidana", "exp", "UU PPh Pasal 9 ayat (1) huruf k")),
    ("pph", ("Pajak Penghasilan", "any", "UU PPh Pasal 9 ayat (1) huruf h")),
    ("pribadi", ("Kepentingan pribadi pemegang saham/sekutu", "exp", "UU PPh Pasal 9 ayat (1) huruf b")),
    ("cadangan", ("Pembentukan cadangan/penyisihan", "exp", "UU PPh Pasal 9 ayat (1) huruf c")),
    ("imbalan_kerja", ("Cadangan imbalan kerja", "exp", "UU PPh Pasal 9 ayat (1) huruf c: dibebankan saat dibayar")),
    ("biaya_final", ("Biaya untuk penghasilan final/bukan objek", "exp", "UU PPh Pasal 6 ayat (1); PP 94/2010")),
    ("natura", ("Natura dan kenikmatan", "exp", "UU PPh Pasal 9 ayat (1) huruf e")),
    ("gaji_sekutu", ("Gaji sekutu CV/firma", "exp", "UU PPh Pasal 9 ayat (1) huruf i")),
    ("kendaraan_dinas", ("Sedan/jeep dinas (50%)", "exp", "KEP-220/PJ/2002: 50% boleh dikurangkan")),
    ("ponsel", ("Telepon seluler (50%)", "exp", "KEP-220/PJ/2002: 50% boleh dikurangkan")),
    ("penyusutan", ("Penyusutan/amortisasi komersial", "exp", "UU PPh Pasal 11 dan 11A")),
    ("tidak_boleh", ("Biaya yang tidak boleh dikurangkan", "exp", "UU PPh Pasal 9 ayat (1)")),
    ("abaikan", ("Diabaikan", "any", "")),
])
ALIASES = {
    "biasa": "normal", "usaha": "normal", "pendapatan": "normal", "beban": "normal", "biaya": "normal",
    "hpp": "normal", "boleh": "normal", "deductible": "normal",
    "pph final": "final", "4 2": "final", "4(2)": "final", "pasal 4 ayat 2": "final",
    "bukan objek": "bukan_objek", "non objek": "bukan_objek", "nonobjek": "bukan_objek",
    "pp93": "sumbangan_pp93", "pp 93": "sumbangan_pp93", "sumbangan pp93": "sumbangan_pp93",
    "sumbangan pp 93": "sumbangan_pp93", "sumbangan bencana": "sumbangan_pp93",
    "jamuan": "entertainment", "representasi": "entertainment", "entertain": "entertainment",
    "denda pajak": "sanksi", "pajak penghasilan": "pph", "imbalan kerja": "imbalan_kerja",
    "psak 24": "imbalan_kerja", "kendaraan": "kendaraan_dinas", "sedan": "kendaraan_dinas",
    "telepon seluler": "ponsel", "pulsa": "ponsel", "hp": "ponsel", "handphone": "ponsel",
    "depresiasi": "penyusutan", "amortisasi": "penyusutan", "tidak boleh": "tidak_boleh",
    "non deductible": "tidak_boleh", "nondeductible": "tidak_boleh", "koreksi positif": "tidak_boleh",
    "lewati": "abaikan", "skip": "abaikan", "total": "abaikan",
}
REV_NEG = ("final", "dividen", "bukan_objek")
FULL = ("sumbangan", "sanksi", "pribadi", "cadangan", "imbalan_kerja", "biaya_final", "tidak_boleh")
BELOW_RE = re.compile(r"beban pajak (penghasilan|kini|tangguhan)|pajak penghasilan badan|manfaat pajak|pajak tangguhan|"
                      r"(beban|manfaat) pph badan")

# keyword -> category, first match wins; side limits where the rule applies
KEYWORDS = [
    (r"tunjangan (pph|pajak)", "normal", "exp"),
    (BELOW_RE.pattern, "pph", "any"),
    (r"pajak penghasilan|\bpph\b", "pph", "exp"),
    (r"sanksi|denda pajak|bunga pajak|\bstp\b|bunga penagihan|denda (keterlambatan )?(lapor|setor|spt)|"
     r"kenaikan pajak|denda pidana", "sanksi", "exp"),
    (r"zakat", "zakat", "exp"),
    (r"sumbangan|donasi|derma", "sumbangan", "exp"),
    (r"entertain|jamuan|representasi", "entertainment", "exp"),
    (r"promosi", "promosi", "exp"),
    (r"natura|kenikmatan|\bcatu\b", "natura", "exp"),
    (r"pribadi|\bprive\b", "pribadi", "exp"),
    (r"imbalan (pasca ?kerja|kerja)|psak 24|liabilitas imbalan", "imbalan_kerja", "exp"),
    (r"cadangan|penyisihan|penurunan nilai (piutang|persediaan)|\bckpn\b", "cadangan", "exp"),
    (r"gaji (sekutu|pesero|persekutuan|pemilik)|honor(arium)? sekutu", "gaji_sekutu", "exp"),
    (r"\bsedan\b|\bjeep\b|mobil dinas|kendaraan dinas", "kendaraan_dinas", "exp"),
    (r"telepon seluler|telepon genggam|ponsel|handphone|pulsa", "ponsel", "exp"),
    (r"penyusutan|depresiasi|amortisasi", "penyusutan", "exp"),
    (r"bunga (deposito|tabungan|obligasi|sbn|sukuk|surat berharga negara)|jasa giro|bunga (rekening )?bank",
     "final", "rev"),
    (r"sewa (tanah|bangunan|gedung|ruko|rukan|kantor|gudang|rumah|ruang|kios|apartemen|lahan)", "final", "rev"),
    (r"(penjualan|pengalihan) (hak atas )?(tanah|bangunan)", "final", "rev"),
    (r"dividen", "dividen", "rev"),
]
KEYWORDS = [(re.compile(rx), cat, side) for rx, cat, side in KEYWORDS]

# rows left as normal that deserve a second look
DOUBTS = [
    (r"\bsewa\b", "rev", "Pendapatan sewa: sewa tanah atau bangunan kena PPh final 10% (petakan ke final); sewa "
                         "kendaraan atau alat tetap dihitung biasa."),
    (r"\bbunga\b", "rev", "Pendapatan bunga: bunga deposito, tabungan, jasa giro dan obligasi kena PPh final "
                          "(petakan ke final); bunga pinjaman ke pihak lain tetap dihitung biasa."),
    (r"hibah|bantuan", "rev", "Hibah atau bantuan yang diterima perusahaan umumnya objek pajak; bukan objek hanya "
                              "untuk pemberi dan penerima tertentu (Pasal 4 ayat (3) huruf a). Petakan ke bukan_objek "
                              "kalau syaratnya terpenuhi."),
    (r"konstruksi", "rev", "Penghasilan jasa konstruksi kena PPh final (PP 9/2022). Kalau itu usaha utama, penghasilan "
                           "itu tidak masuk perhitungan PPh Badan biasa: petakan ke final."),
    (r"\bdenda\b", "exp", "Denda: hanya sanksi pajak dan denda pidana yang tidak boleh dikurangkan; denda kontrak "
                          "umumnya boleh. Petakan ke sanksi kalau ini denda pajak."),
    (r"piutang (tak|tidak) (tertagih|dapat ditagih)|penghapusan piutang|kerugian piutang",
     "exp", "Piutang yang dihapus boleh dikurangkan hanya kalau syarat Pasal 6 ayat (1) huruf h dipenuhi "
            "(dibebankan di laba rugi komersial, daftar piutang diserahkan ke DJP, dan ada gugatan, pengakuan "
            "tertulis atau publikasi). Kalau ini penyisihan, petakan ke cadangan."),
    (r"\bcsr\b|tanggung jawab sosial|bantuan|santunan", "exp",
     "Bantuan atau CSR tidak boleh dikurangkan kecuali biaya usaha (3M) atau sumbangan Pasal 6 ayat (1) huruf "
     "i-m (PP 93/2010). Petakan ke sumbangan atau sumbangan_pp93 kalau begitu."),
    (r"hadiah|bingkisan|parsel|souvenir|cinderamata", "exp",
     "Hadiah atau bingkisan: untuk relasi hanya boleh dikurangkan sebagai promosi dengan daftar nominatif; untuk "
     "karyawan termasuk natura."),
]
DOUBTS = [(re.compile(rx), side, msg) for rx, side, msg in DOUBTS]

EXP_WORDS = re.compile(r"\b(beban|biaya|harga pokok|hpp|rugi|kerugian|ongkos)\b")
REV_WORDS = re.compile(r"\b(pendapatan|penghasilan|penjualan|laba|keuntungan|omzet|omset|revenue|income|sales)\b")
CONTRA_RE = re.compile(r"\b(retur|potongan|diskon|pengembalian)\b.*\bpenjualan\b|\bsales (returns?|discounts?)\b")
TOTAL_RE = re.compile(r"^(jumlah|total|sub ?total|subjumlah)\b|^(laba|rugi|keuntungan|kerugian)( ?\(?(rugi|laba)\)?)?"
                      r"( ?/ ?\(?(rugi|laba)\)?)? (kotor|bruto|usaha|operasi|operasional|sebelum|bersih|setelah|neto|"
                      r"tahun berjalan|periode berjalan|komprehensif)")
LSP_RE = re.compile(r"sebelum pajak|penghasilan neto komersial")
NET_RE = re.compile(r"^(laba|rugi|keuntungan|kerugian).*(bersih|setelah pajak|tahun berjalan|periode berjalan)")

HEADERS = [
    ("code", re.compile(r"^(kode( akun| perkiraan| rekening)?|no(mor)? (akun|perkiraan|rek|rekening)|akun no|"
                        r"account (code|no|number)|code|coa)$")),
    ("name", re.compile(r"^(nama( akun| perkiraan| rekening| pos)?|akun|perkiraan|rekening|keterangan|uraian|"
                        r"deskripsi|account( name)?|description|pos|pola|pattern)$")),
    ("amount", re.compile(r"^(jumlah|saldo( akhir)?|nilai|total|amount|balance|nominal|tahun ini|saldo \d{4}|"
                          r"(tahun )?\d{4}|rupiah|rp|idr)$")),
    ("debit", re.compile(r"^((saldo |mutasi )?(debit|debet)|dr)$")),
    ("credit", re.compile(r"^((saldo |mutasi )?(kredit|credit)|cr)$")),
    ("jenis", re.compile(r"^(jenis|tipe|type|kelompok|golongan|klasifikasi|sisi)$")),
    ("kategori", re.compile(r"^(kategori( fiskal)?|koreksi( fiskal)?|fiskal|category|perlakuan( fiskal)?)$")),
]


class InputError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[_]", " ", (s or "").strip().lower()))


def fmt(n):
    s = "{:,}".format(abs(int(n))).replace(",", ".")
    return "(%s)" % s if n < 0 else s


def rp(n):
    return ("-Rp %s" if n < 0 else "Rp %s") % "{:,}".format(abs(int(n))).replace(",", ".")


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


def cli_amount(s, what, allow_negative=False):
    try:
        v = parse_amount(s)
    except ValueError:
        raise InputError("%s: '%s' is not an amount in Rupiah." % (what, s))
    if v is None:
        raise InputError("%s: no amount given." % what)
    if v < 0 and not allow_negative:
        raise InputError("%s: the amount cannot be negative." % what)
    return v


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


def header_key(cell):
    n = re.sub(r"[^a-z0-9()]+", " ", (cell or "").lower()).replace("(", "").replace(")", "")
    n = re.sub(r"\s+", " ", n).strip()
    n = re.sub(r"\s*\b(rp|idr)\b\s*", " ", n).strip() or n
    for key, rx in HEADERS:
        if rx.match(n):
            return key, n
    return None, n


def detect_table(text, path, need_kategori=False, tahun=None):
    best = None
    for delim in (",", ";", "\t", "|"):
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        except csv.Error:
            continue
        for i, row in enumerate(rows[:15]):
            found = [(idx,) + header_key(c) for idx, c in enumerate(row)]
            keys = set(k for _, k, _ in found if k)
            has_label = "name" in keys or "code" in keys
            if need_kategori:
                ok = has_label and "kategori" in keys
            else:
                ok = has_label and ("amount" in keys or ("debit" in keys and "credit" in keys))
            if ok and (best is None or len(keys) > best[0]):
                best = (len(keys), i, found, rows)
    if not best:
        if need_kategori:
            raise InputError("%s: not a mapping file. Expected columns Kode or Nama (an account code, name or a "
                             "pattern with *) and Kategori." % path)
        raise InputError("%s: not an income statement or trial balance. Expected a header row with an account "
                         "column (Kode, Nama Akun, Keterangan) and Jumlah/Saldo, or Debit and Kredit." % path)
    _, i, found, rows = best
    cols, names, amounts = {}, [], []
    for idx, k, n in found:
        if k == "name":
            names.append((idx, n))
        elif k == "amount":
            amounts.append((idx, n))
        elif k and k not in cols:
            cols[k] = idx
    if names:
        named = [x for x in names if re.match(r"^(nama|keterangan|uraian|deskripsi|description|account name|pola|"
                                              r"pattern)", x[1])]
        cols["name"] = (named or names)[0][0]
        for idx, n in names:
            if idx != cols["name"] and "code" not in cols and n in ("akun", "perkiraan", "rekening"):
                cols["code"] = idx
    if amounts:
        pick = [x for x in amounts if tahun and re.search(r"\b%d\b" % tahun, x[1])] or \
            [x for x in amounts if not re.search(r"\d{4}", x[1])] or amounts
        cols["amount"] = pick[0][0]
    return cols, rows, i


def to_category(value, where):
    n = re.sub(r"[-\s]+", " ", norm(value)).strip()
    if not n:
        return None
    if n.replace(" ", "_") in CAT:
        return n.replace(" ", "_")
    if n in ALIASES:
        return ALIASES[n]
    raise InputError("%s: unknown category '%s'. Use one of: %s." % (where, value, ", ".join(CAT)))


def read_map(path):
    text = open_text(path)
    cols, rows, hdr = detect_table(text, path, need_kategori=True)
    out = []
    for ln, row in enumerate(rows[hdr + 1:], hdr + 2):
        def cell(k):
            return row[cols[k]].strip() if k in cols and cols[k] < len(row) else ""
        key = cell("code") or cell("name")
        if not key:
            continue
        out.append((key, to_category(cell("kategori"), "%s line %d" % (os.path.basename(path), ln))))
    if not out:
        raise InputError("%s: the mapping file has no rows." % path)
    return out


def map_lookup(mapping, code, name):
    nn, cc = norm(name), norm(code)
    for key, cat in mapping:
        k = norm(key)
        if cc and k == cc or k == nn:
            return cat, key
    for key, cat in mapping:
        k = norm(key)
        if ("*" in k or "?" in k) and (fnmatch.fnmatchcase(nn, k) or (cc and fnmatch.fnmatchcase(cc, k))):
            return cat, key
    return None, None


def name_side(n):
    if CONTRA_RE.search(n):
        return "contra"
    if re.match(r"^(laba|keuntungan)\b", n):
        return "rev"
    if re.match(r"^(rugi|kerugian)\b", n):
        return "exp"
    if EXP_WORDS.search(n):
        return "exp"
    if REV_WORDS.search(n):
        return "rev"
    return None


def section_side(n):
    if re.search(r"harga pokok|\bhpp\b", n):
        return "exp"
    e, r = bool(EXP_WORDS.search(n)), bool(REV_WORDS.search(n))
    if e and not r:
        return "exp"
    if r and not e:
        return "rev"
    return None


def code_digit(code):
    if not code or not code[0].isdigit():
        return ""
    return re.sub(r"[^0-9]", "", code).lstrip("0")[:1]


def jenis_value(v):
    n = norm(v)
    if re.match(r"^(pendapatan|penghasilan|penjualan|revenue|income|pd|r|k)\b", n):
        return "rev"
    if re.match(r"^(beban|biaya|expense|cost|hpp|b|e|d)\b", n):
        return "exp"
    if re.match(r"^(neraca|aset|aktiva|harta|kewajiban|utang|liabilitas|modal|ekuitas|pasiva)\b", n):
        return "neraca"
    return None


# ---------------------------------------------------------------- reading the statement

def read_statement(path, tahun, mapping, findings):
    text = open_text(path)
    cols, rows, hdr = detect_table(text, path, tahun=tahun)
    base = os.path.basename(path)
    dk = "amount" not in cols
    out, totals, skipped_bs, section = [], [], 0, None
    after_lsp = after_net = False
    ignored_after_net = 0
    for ln, row in enumerate(rows[hdr + 1:], hdr + 2):
        def cell(k):
            return row[cols[k]].strip() if k in cols and cols[k] < len(row) else ""
        code, name = cell("code"), cell("name")
        if not code:
            m = re.match(r"^\s*\[?([0-9][0-9.\-/]+)\]?\s*[-:]?\s+(\S.*)$", name)
            if m:
                code, name = m.group(1), m.group(2).strip()
        if not code and not name:
            continue
        name = name or code
        n = norm(name)
        try:
            if dk:
                d, k = parse_amount(cell("debit")), parse_amount(cell("credit"))
                vals = (d, k)
            else:
                v = parse_amount(cell("amount"))
                vals = (v,)
        except ValueError:
            bad = cell("amount") if not dk else "%s / %s" % (cell("debit"), cell("credit"))
            findings.append(("error", "Baris %d (%s): jumlah '%s' tidak terbaca, baris dilewati." % (ln, name, bad)))
            continue
        if all(x is None for x in vals):
            if TOTAL_RE.search(n):
                continue
            if section_side(n) or EXP_WORDS.search(n) or REV_WORDS.search(n) or name.isupper():
                section = section_side(n)
            continue
        if TOTAL_RE.search(n):
            val = (vals[0] if not dk else (vals[1] or 0) - (vals[0] or 0)) or 0
            if re.match(r"^(rugi|kerugian)\b(?! ?/)(?!.*laba)", n) and val > 0:
                val = -val
            kind = "lsp" if LSP_RE.search(n) else ("net" if NET_RE.search(n) else "other")
            totals.append({"line": ln, "name": name, "kind": kind, "value": val})
            if kind == "lsp":
                after_lsp = True
            elif kind == "net":
                after_net = True
            continue
        if after_net:
            ignored_after_net += 1
            continue
        digit = code_digit(code)
        jv = jenis_value(cell("jenis")) if "jenis" in cols else None
        if jv == "neraca" or (jv is None and digit in ("1", "2", "3")):
            skipped_bs += 1
            continue
        cat, src = None, ""
        if "kategori" in cols and cell("kategori"):
            cat, src = to_category(cell("kategori"), "%s line %d" % (base, ln)), "kolom kategori"
        if cat is None and mapping:
            cat, key = map_lookup(mapping, code, name)
            if cat:
                src = "peta (%s)" % key
        side = jv
        contra = False
        if side is None:
            ns = name_side(n)
            if ns == "contra":
                side, contra = "rev", True
            else:
                side = ns
        elif side == "rev" and CONTRA_RE.search(n):
            contra = True
        if side is None and digit in ("4", "7"):
            side = "rev"
        elif side is None and digit in ("5", "6", "8", "9"):
            side = "exp"
        if side is None and section:
            side = section
        if side is None and cat:
            side = "rev" if CAT[cat][1] == "rev" else ("exp" if CAT[cat][1] == "exp" else None)
        if side is None and cat is None:
            for rx, kcat, kside in KEYWORDS:
                if kside != "any" and rx.search(n):
                    side = kside
                    break
        if side is None and dk:
            side = "rev" if (vals[1] or 0) > (vals[0] or 0) else "exp"
        if side is None:
            findings.append(("error", "Baris %d (%s): tidak jelas pendapatan atau beban. Tambahkan kode akun, kolom "
                                      "Jenis, atau judul bagian (PENDAPATAN/BEBAN) di atasnya." % (ln, name)))
            continue
        if cat is None:
            for rx, kcat, kside in KEYWORDS:
                if (kside == "any" or kside == side) and rx.search(n):
                    cat, src = kcat, "kata kunci"
                    break
        if cat is None:
            cat, src = "normal", "bawaan"
        if dk:
            amount = ((vals[1] or 0) - (vals[0] or 0)) if side == "rev" else ((vals[0] or 0) - (vals[1] or 0))
        else:
            amount = vals[0]
        below = cat == "pph" and (after_lsp or bool(BELOW_RE.search(n)))
        r = OrderedDict([("line", ln), ("code", code), ("name", name), ("side", side), ("contra", contra),
                         ("amount", amount), ("category", cat), ("source", src), ("below", below)])
        if after_lsp and not below:
            findings.append(("warning", "Baris %d (%s) ada di bawah Laba sebelum pajak tetapi bukan beban pajak; tetap "
                                        "dihitung. Periksa urutan laporan." % (ln, name)))
        if cat == "normal" and src == "bawaan":
            for rx, dside, msg in DOUBTS:
                if dside == side and rx.search(n):
                    findings.append(("warning", "%s (%s): %s" % (label(r), rp(amount), msg)))
                    break
        out.append(r)
    if not out:
        raise InputError("%s: no income or expense rows found (balance sheet rows skipped: %d)." % (base, skipped_bs))
    if not dk:
        for side in ("rev", "exp"):
            vals = [r["amount"] for r in out if r["side"] == side and not r["contra"] and not r["below"]]
            if vals and sum(1 for v in vals if v < 0) > len(vals) / 2.0:
                for r in out:
                    if r["side"] == side and not r["contra"]:
                        r["amount"] = -r["amount"]
                findings.append(("info", "Jumlah %s di file bertanda minus; dibaca sebagai angka positif." % (
                    "pendapatan" if side == "rev" else "beban")))
        for r in out:
            if r["contra"]:
                r["amount"] = -abs(r["amount"])
    if skipped_bs:
        findings.append(("info", "%d akun neraca (kode 1-3) dilewati." % skipped_bs))
    if ignored_after_net:
        findings.append(("info", "%d baris setelah Laba bersih (misalnya penghasilan komprehensif lain) tidak "
                                 "dihitung." % ignored_after_net))
    return out, totals


def label(r):
    return ("%s %s" % (r["code"], r["name"])).strip() if r["code"] and r["code"] != r["name"] else r["name"]


# ---------------------------------------------------------------- calculation

def tarif(tahun):
    if tahun >= 2020:
        return 22
    if tahun >= 2010:
        return 25
    if tahun == 2009:
        return 28
    raise InputError("Tax years before 2009 used progressive rates for companies; this script covers 2009 onward.")


def calculate(path, opts):
    tahun = opts.tahun
    rate = tarif(tahun)
    bentuk = opts.bentuk
    findings = []
    mapping = read_map(opts.map) if opts.map else []
    rows, totals = read_statement(path, tahun, mapping, findings)
    nominatif = opts.daftar_nominatif

    rev = sum(r["amount"] for r in rows if r["side"] == "rev" and not r["below"] and r["category"] != "abaikan")
    exp = sum(r["amount"] for r in rows if r["side"] == "exp" and not r["below"] and r["category"] != "abaikan")
    lsp = rev - exp
    below_tax = sum((r["amount"] if r["side"] == "exp" else -r["amount"]) for r in rows if r["below"])

    for t in totals:
        want = lsp if t["kind"] == "lsp" else (lsp - below_tax if t["kind"] == "net" else None)
        if want is not None and abs(t["value"] - want) > 1:
            findings.append(("warning", "Baris %d '%s' di file %s, tetapi baris-baris akun menghasilkan %s (selisih %s): "
                                        "ada akun yang hilang, terhitung dua kali, atau salah pendapatan/beban." % (
                                            t["line"], t["name"], rp(t["value"]), rp(want), rp(t["value"] - want))))

    corr = []

    def add(r, lbl, cat, books, c, note=""):
        corr.append(OrderedDict([("line", r["line"] if r else None), ("akun", lbl), ("kategori", cat),
                                 ("di_laba_rugi", books), ("koreksi", c), ("dasar", CAT[cat][2] if cat in CAT else ""),
                                 ("catatan", note)]))

    peny_rows, pp93_rows = [], []
    for r in rows:
        cat, a = r["category"], r["amount"]
        if cat in ("normal", "abaikan") or r["below"]:
            continue
        side_ok = CAT[cat][1] in ("any", r["side"])
        if not side_ok:
            findings.append(("warning", "%s: kategori %s hanya untuk %s, tetapi baris ini %s; tidak dikoreksi." % (
                label(r), cat, "pendapatan" if CAT[cat][1] == "rev" else "beban",
                "pendapatan" if r["side"] == "rev" else "beban")))
            continue
        if cat == "penyusutan":
            peny_rows.append(r)
        elif cat == "sumbangan_pp93":
            pp93_rows.append(r)
        elif cat in REV_NEG:
            note = ""
            if cat == "dividen" and tahun <= 2020:
                note = "sebelum UU Cipta Kerja: bukan objek hanya jika kepemilikan >= 25% dan dari laba ditahan"
                findings.append(("warning", "%s: dividen tahun %d bukan objek pajak hanya kalau kepemilikan saham "
                                            "minimal 25%% dan dibayar dari laba ditahan (UU PPh sebelum UU Cipta "
                                            "Kerja). Kalau tidak, petakan ke normal." % (label(r), tahun)))
            add(r, label(r), cat, a, -a, note)
        elif cat == "pph":
            add(r, label(r), cat, a, a if r["side"] == "exp" else -a)
            if r["side"] == "exp" and a > 0 and not (opts.pph22 or opts.pph23 or opts.pph25):
                findings.append(("info", "%s: PPh yang dibiayakan dikoreksi positif. Kalau ini angsuran PPh 25 atau PPh "
                                         "22/23 yang dipotong pihak lain, masukkan juga sebagai kredit (--pph25, --pph22, "
                                         "--pph23)." % label(r)))
        elif cat in FULL:
            add(r, label(r), cat, a, a)
        elif cat in ("entertainment", "promosi"):
            if nominatif:
                add(r, label(r), cat, a, 0, "ada daftar nominatif")
            else:
                add(r, label(r), cat, a, a, "tanpa daftar nominatif")
                findings.append(("warning", "%s: %s dikoreksi karena tidak ada daftar nominatif. Kalau daftar "
                                            "nominatifnya ada dan dilampirkan di SPT, jalankan lagi dengan "
                                            "--daftar-nominatif." % (label(r), rp(a))))
        elif cat == "natura":
            if tahun <= 2021:
                add(r, label(r), cat, a, a, "sebelum UU HPP tidak boleh dikurangkan")
            else:
                add(r, label(r), cat, a, 0, "boleh dikurangkan sejak 2022 (UU HPP)")
                findings.append(("info", "%s: natura dan kenikmatan boleh dibiayakan sejak tahun pajak 2022 (UU HPP); "
                                         "bagi karyawan itu penghasilan, dan sejak Juli 2023 dipotong PPh 21 (PMK "
                                         "66/2023). Makanan untuk semua karyawan dan natura tertentu dikecualikan."
                                 % label(r)))
        elif cat == "gaji_sekutu":
            if bentuk in ("cv", "firma"):
                add(r, label(r), cat, a, a)
            else:
                add(r, label(r), cat, a, 0, "%s: gaji pengurus boleh dikurangkan" % BENTUK[bentuk][0])
                findings.append(("warning", "%s: untuk %s, gaji direksi atau pemegang saham yang bekerja boleh "
                                            "dikurangkan; tidak dikoreksi. Bagian yang melebihi kewajaran tidak boleh "
                                            "(Pasal 9 ayat (1) huruf f)." % (label(r), BENTUK[bentuk][0])))
        elif cat in ("kendaraan_dinas", "ponsel"):
            add(r, label(r), cat, a, a - a // 2 if a < 0 else a // 2, "50% tidak boleh dikurangkan")
        elif cat == "zakat":
            add(r, label(r), cat, a, 0, "boleh jika dibayar ke BAZNAS/LAZ resmi")
            findings.append(("info", "%s: zakat boleh dikurangkan hanya kalau dibayar ke BAZNAS atau LAZ yang disahkan "
                                     "dan ada bukti setor (PP 60/2010); kalau tidak, petakan ke sumbangan." % label(r)))

    komersial = sum(r["amount"] for r in peny_rows)
    fiskal = opts.penyusutan_fiskal
    if fiskal is not None:
        names = ", ".join(label(r) for r in peny_rows) or "tidak ada akun penyusutan di laba rugi"
        add(None, "Selisih penyusutan/amortisasi komersial %s dan fiskal %s" % (rp(komersial), rp(fiskal)),
            "penyusutan", komersial, komersial - fiskal, names)
        if not peny_rows:
            findings.append(("warning", "Penyusutan fiskal %s diberikan tetapi tidak ada akun penyusutan di laba rugi; "
                                        "seluruhnya jadi koreksi negatif. Kalau penyusutannya ada di HPP atau akun "
                                        "lain, petakan akun itu ke penyusutan." % rp(fiskal)))
    elif peny_rows and komersial:
        findings.append(("warning", "Penyusutan komersial %s (%s) tidak dibandingkan dengan penyusutan fiskal: koreksi "
                                    "penyusutan dianggap nol. Berikan --penyusutan-fiskal dari daftar penyusutan "
                                    "fiskal (Pasal 11 dan 11A)." % (rp(komersial), ", ".join(label(r) for r in
                                                                                             peny_rows))))
    for lbl, amt in opts.koreksi_lain:
        add(None, lbl, "koreksi_lain", None, amt, "koreksi manual")

    if pp93_rows:
        total93 = sum(r["amount"] for r in pp93_rows)
        neto_pre = lsp + sum(c["koreksi"] for c in corr) + total93
        allowed, notes = total93, []
        if opts.neto_tahun_lalu is not None:
            cap = max(0, opts.neto_tahun_lalu) * 5 // 100
            if cap < allowed:
                notes.append("batas 5%% x %s = %s" % (rp(opts.neto_tahun_lalu), rp(cap)))
            allowed = min(allowed, cap)
        else:
            findings.append(("warning", "Batas 5%% sumbangan PP 93/2010 (%s) tidak diperiksa: berikan "
                                        "--neto-tahun-lalu (penghasilan neto fiskal tahun %d)." % (
                                            rp(total93), tahun - 1)))
        if allowed > max(0, neto_pre):
            notes.append("tidak boleh menimbulkan rugi")
            allowed = max(0, neto_pre)
        add(None, ", ".join(label(r) for r in pp93_rows), "sumbangan_pp93", total93, total93 - allowed,
            "; ".join(notes) or "dalam batas")

    pos = sum(c["koreksi"] for c in corr if c["koreksi"] > 0)
    neg = -sum(c["koreksi"] for c in corr if c["koreksi"] < 0)
    neto = lsp + pos - neg

    # loss carryforward
    losses, comp, used_total = [], [], 0
    for y, amt in sorted(opts.rugi):
        if y >= tahun:
            findings.append(("error", "--rugi %d: kerugian tahun %d tidak bisa dikompensasi ke tahun %d." % (y, y, tahun)))
            continue
        if tahun - y > 5:
            comp.append(OrderedDict([("tahun", y), ("sisa_awal", amt), ("dipakai", 0), ("sisa", 0), ("batas", y + 5),
                                     ("keterangan", "hangus (lewat 5 tahun)")]))
            findings.append(("warning", "Kerugian tahun %d (%s) sudah lewat 5 tahun (batas %d) dan tidak bisa "
                                        "dikompensasi lagi." % (y, rp(amt), y + 5)))
            continue
        losses.append([y, amt])
    left = max(0, neto)
    for item in losses:
        y, amt = item
        use = min(left, amt)
        left -= use
        used_total += use
        rest = amt - use
        note = ""
        if rest and y + 5 == tahun:
            note = "sisa hangus setelah tahun ini"
            findings.append(("warning", "Sisa kerugian tahun %d sebesar %s hangus setelah tahun %d." % (y, rp(rest),
                                                                                                    tahun)))
        comp.append(OrderedDict([("tahun", y), ("sisa_awal", amt), ("dipakai", use), ("sisa", rest), ("batas", y + 5),
                                 ("keterangan", note)]))
    comp.sort(key=lambda c: c["tahun"])
    carry = [OrderedDict([("tahun", c["tahun"]), ("sisa", c["sisa"]), ("sampai_tahun", c["batas"])])
             for c in comp if c["sisa"] > 0 and c["batas"] > tahun]
    if neto < 0:
        carry.append(OrderedDict([("tahun", tahun), ("sisa", -neto), ("sampai_tahun", tahun + 5)]))

    after = neto - used_total
    pkp = max(0, after) // 1000 * 1000

    pb_calc = sum(r["amount"] for r in rows if r["side"] == "rev" and not r["below"] and
                  r["category"] not in REV_NEG + ("abaikan", "pph"))
    pb = opts.peredaran_bruto if opts.peredaran_bruto is not None else pb_calc
    fas = 0
    if opts.tanpa_31e:
        mode = "tidak dipakai (--tanpa-31e)"
    elif tahun < 2009:
        mode = "tidak berlaku"
    elif pb <= 0:
        mode = "tidak dihitung (peredaran bruto nol)"
    elif pb > PB_MAKS_31E:
        mode = "tidak berlaku (peredaran bruto di atas Rp50 miliar)"
    elif pb <= PB_FASILITAS:
        mode = "seluruh PKP (peredaran bruto sampai Rp4,8 miliar)"
        fas = pkp
    else:
        mode = "sebagian PKP"
        fas = pkp * PB_FASILITAS // pb
    tax_fas = fas * rate // 200
    tax_non = (pkp - fas) * rate // 100
    terutang = tax_fas + tax_non

    kredit = OrderedDict([("pph22", opts.pph22), ("pph23", opts.pph23), ("pph24", opts.pph24), ("pph25", opts.pph25)])
    kredit_total = sum(kredit.values())
    pph29 = terutang - kredit_total
    dasar25 = terutang - kredit["pph22"] - kredit["pph23"] - kredit["pph24"]
    pph25_next = max(0, dasar25) // 12
    due = datetime.date(tahun + 1, 4, 30)
    if pph29 > 0:
        status = "kurang bayar"
        verdict = ("PPh Pasal 29 kurang bayar %s. Setor paling lambat %d April %d, sebelum SPT Tahunan PPh Badan "
                   "dilaporkan." % (rp(pph29), due.day, due.year))
    elif pph29 < 0:
        status = "lebih bayar"
        verdict = "PPh Pasal 28A lebih bayar %s. Laporkan SPT paling lambat %d April %d." % (
            rp(-pph29), due.day, due.year)
        findings.append(("info", "Lebih bayar %s: pilih di SPT apakah diminta kembali (restitusi) atau "
                                 "diperhitungkan dengan utang pajak lain. Permintaan restitusi dapat diikuti "
                                 "pemeriksaan." % rp(-pph29)))
    else:
        status = "nihil"
        verdict = "PPh Pasal 29 nihil. Laporkan SPT paling lambat %d April %d." % (due.day, due.year)
    if neto < 0:
        verdict = "Rugi fiskal %s (bisa dikompensasi sampai tahun %d). %s" % (rp(-neto), tahun + 5, verdict)
    if kredit["pph24"]:
        findings.append(("info", "Kredit PPh 24 %s dipakai apa adanya: batasnya PPh Indonesia atas penghasilan luar "
                                 "negeri itu (per negara), tidak diperiksa di sini." % rp(kredit["pph24"])))
    if opts.peredaran_bruto is not None and abs(opts.peredaran_bruto - pb_calc) > 0:
        findings.append(("info", "Peredaran bruto memakai --peredaran-bruto %s; dari laba rugi terhitung %s." % (
            rp(opts.peredaran_bruto), rp(pb_calc))))

    pp55 = None
    if 0 < pb <= BATAS_PP55:
        nama_b, years = BENTUK[bentuk]
        est = pb * 5 // 1000
        pp55 = OrderedDict([("peredaran_bruto", pb), ("pph_final_0_5_persen", est), ("jangka_tahun", years)])
        if opts.terdaftar:
            start = max(opts.terdaftar, 2018)
            end = start + years - 1
            pp55.update([("mulai", start), ("sampai", end), ("dalam_masa", start <= tahun <= end)])
            if start <= tahun <= end:
                findings.append(("warning", "Tahun %d masih dalam masa PP 55/2022 untuk %s (%d-%d): kecuali perusahaan "
                                            "sudah menyampaikan pemberitahuan memilih tarif umum, pajaknya PPh final "
                                            "0,5%% dari peredaran bruto (perkiraan %s), bukan perhitungan ini."
                                            % (tahun, nama_b, start, end, rp(est))))
            else:
                findings.append(("info", "Masa PP 55/2022 untuk %s yang terdaftar %d adalah %d-%d dan sudah lewat; "
                                         "tarif umum dan Pasal 31E berlaku." % (nama_b, opts.terdaftar, start, end)))
        else:
            findings.append(("info", "Peredaran bruto sampai Rp4,8 miliar: kalau perusahaan terdaftar tahun %d atau "
                                     "sesudahnya (%s: %d tahun pajak), PPh final 0,5%% PP 55/2022 mungkin masih "
                                     "berlaku (perkiraan %s). Tambahkan --terdaftar TAHUN untuk memeriksa." % (
                                         tahun - years + 1, nama_b, years, rp(est))))
    if pb > PB_MAKS_31E and not opts.tanpa_31e:
        findings.append(("info", "Peredaran bruto %s di atas Rp50 miliar: fasilitas Pasal 31E tidak berlaku." % rp(pb)))

    return OrderedDict([
        ("tahun", tahun), ("nama", opts.nama or ""), ("bentuk", BENTUK[bentuk][0]), ("verdict", verdict),
        ("status", status),
        ("laba_rugi", OrderedDict([("pendapatan", rev), ("beban", exp), ("laba_sebelum_pajak", lsp),
                                   ("beban_pajak_di_bawah_laba", below_tax)])),
        ("koreksi", corr), ("koreksi_positif", pos), ("koreksi_negatif", neg), ("penghasilan_neto_fiskal", neto),
        ("kompensasi", comp), ("kompensasi_dipakai", used_total), ("pkp", pkp),
        ("peredaran_bruto", pb), ("tarif_persen", rate),
        ("pasal_31e", OrderedDict([("perlakuan", mode), ("pkp_fasilitas", fas), ("pph_fasilitas", tax_fas),
                                   ("pkp_tanpa_fasilitas", pkp - fas), ("pph_tanpa_fasilitas", tax_non)])),
        ("pph_terutang", terutang), ("kredit", kredit), ("kredit_total", kredit_total), ("pph_29", pph29),
        ("pph_25_bulanan", pph25_next), ("dasar_pph_25", dasar25), ("batas_lapor", due.isoformat()),
        ("rugi_dapat_dikompensasi", carry), ("pp55", pp55),
        ("akun", [OrderedDict([("baris", r["line"]), ("akun", label(r)), ("jenis", "pendapatan" if r["side"] == "rev"
                                                                          else "beban"),
                               ("jumlah", r["amount"]), ("kategori", r["category"]), ("sumber", r["source"]),
                               ("di_bawah_laba", r["below"])]) for r in rows]),
        ("findings", [OrderedDict([("severity", s), ("message", m)]) for s, m in
                      sorted(findings, key=lambda f: {"error": 0, "warning": 1, "info": 2}[f[0]])]),
    ])


# ---------------------------------------------------------------- output

def to_markdown(res):
    t = res["tahun"]
    title = "# Rekonsiliasi fiskal PPh Badan %d" % t + (" - %s" % res["nama"] if res["nama"] else "")
    lr = res["laba_rugi"]
    out = [title, "", "**Hasil:** " + res["verdict"], "", "| Uraian | Rupiah |", "|---|---:|",
           "| Pendapatan | %s |" % fmt(lr["pendapatan"]), "| Beban | %s |" % paren(lr["beban"]),
           "| **Laba (rugi) sebelum pajak, komersial** | **%s** |" % fmt(lr["laba_sebelum_pajak"]),
           "| Koreksi fiskal positif | %s |" % fmt(res["koreksi_positif"]),
           "| Koreksi fiskal negatif | %s |" % paren(res["koreksi_negatif"]),
           "| **Penghasilan neto fiskal** | **%s** |" % fmt(res["penghasilan_neto_fiskal"])]
    if res["kompensasi_dipakai"]:
        out.append("| Kompensasi kerugian | %s |" % paren(res["kompensasi_dipakai"]))
    out += ["| **Penghasilan Kena Pajak** (dibulatkan ke bawah ke ribuan) | **%s** |" % fmt(res["pkp"]),
            "| PPh Badan terutang | %s |" % fmt(res["pph_terutang"]),
            "| Kredit pajak (PPh 22, 23, 24, 25) | %s |" % paren(res["kredit_total"]),
            "| **PPh Pasal %s** | **%s** |" % ("28A lebih bayar" if res["pph_29"] < 0 else "29 " + res["status"],
                                              fmt(abs(res["pph_29"]))),
            "| Angsuran PPh Pasal 25 tahun %d per bulan | %s |" % (t + 1, fmt(res["pph_25_bulanan"])), ""]
    if lr["beban_pajak_di_bawah_laba"]:
        out += ["Beban pajak penghasilan di bawah laba sebelum pajak (%s) tidak ikut dihitung." %
                rp(lr["beban_pajak_di_bawah_laba"]), ""]

    out += ["## Koreksi fiskal", ""]
    if res["koreksi"]:
        out += ["| No | Akun | Di laba rugi | Positif | Negatif | Dasar dan catatan |", "|---|---|---:|---:|---:|---|"]
        for i, c in enumerate(res["koreksi"], 1):
            k = c["koreksi"]
            note = "; ".join(x for x in (c["dasar"], c["catatan"]) if x)
            out.append("| %d | %s | %s | %s | %s | %s |" % (
                i, c["akun"].replace("|", "/"), fmt(c["di_laba_rugi"]) if c["di_laba_rugi"] is not None else "",
                fmt(k) if k > 0 else ("-" if k == 0 else ""), fmt(-k) if k < 0 else "", note.replace("|", "/")))
        out += ["| | **Jumlah** | | **%s** | **%s** | |" % (fmt(res["koreksi_positif"]), fmt(res["koreksi_negatif"])), ""]
    else:
        out += ["Tidak ada koreksi fiskal.", ""]

    if res["kompensasi"]:
        out += ["## Kompensasi kerugian (Pasal 6 ayat (2), 5 tahun, yang terlama dulu)", "",
                "| Tahun rugi | Sisa awal | Dipakai | Sisa | Batas tahun | Keterangan |", "|---|---:|---:|---:|---|---|"]
        for c in res["kompensasi"]:
            out.append("| %d | %s | %s | %s | %d | %s |" % (c["tahun"], fmt(c["sisa_awal"]), fmt(c["dipakai"]),
                                                          fmt(c["sisa"]), c["batas"], c["keterangan"]))
        out.append("")

    e = res["pasal_31e"]
    out += ["## PPh Badan terutang", "",
            "- Tarif Pasal 17 ayat (1) huruf b untuk tahun %d: %d%%." % (t, res["tarif_persen"]),
            "- Peredaran bruto: %s. Fasilitas Pasal 31E (pengurangan tarif 50%%): %s." % (
                rp(res["peredaran_bruto"]), e["perlakuan"])]
    if e["pkp_fasilitas"] and e["pkp_tanpa_fasilitas"]:
        out.append("- PKP dengan fasilitas = Rp4.800.000.000 / %s x %s = %s; x %s%% = %s." % (
            fmt(res["peredaran_bruto"]), fmt(res["pkp"]), rp(e["pkp_fasilitas"]), half(res["tarif_persen"]),
            rp(e["pph_fasilitas"])))
        out.append("- PKP tanpa fasilitas = %s; x %d%% = %s." % (rp(e["pkp_tanpa_fasilitas"]), res["tarif_persen"],
                                                                rp(e["pph_tanpa_fasilitas"])))
    elif e["pkp_fasilitas"]:
        out.append("- Seluruh PKP %s x %s%% = %s." % (rp(res["pkp"]), half(res["tarif_persen"]), rp(e["pph_fasilitas"])))
    else:
        out.append("- PKP %s x %d%% = %s." % (rp(res["pkp"]), res["tarif_persen"], rp(e["pph_tanpa_fasilitas"])))
    out += ["- **PPh terutang: %s.**" % rp(res["pph_terutang"]), ""]

    k = res["kredit"]
    out += ["## Kredit pajak dan PPh Pasal 25", "", "| Kredit | Rupiah |", "|---|---:|"]
    for key, lbl in (("pph22", "PPh Pasal 22"), ("pph23", "PPh Pasal 23"), ("pph24", "PPh Pasal 24"),
                     ("pph25", "PPh Pasal 25 yang disetor")):
        out.append("| %s | %s |" % (lbl, fmt(k[key])))
    out += ["| **Jumlah** | **%s** |" % fmt(res["kredit_total"]), ""]
    if res["dasar_pph_25"] > 0:
        out += ["Angsuran PPh Pasal 25 tahun %d = (PPh terutang %s - PPh 22, 23, 24 %s) / 12 = %s per bulan. "
                "Berlaku mulai masa setelah SPT %d dilaporkan; masa sebelum batas waktu SPT memakai angsuran bulan "
                "terakhir %d." % (t + 1, rp(res["pph_terutang"]), rp(k["pph22"] + k["pph23"] + k["pph24"]),
                                  rp(res["pph_25_bulanan"]), t, t), ""]
    else:
        out += ["Angsuran PPh Pasal 25 tahun %d: nihil, karena PPh terutang tidak lebih dari kredit PPh 22, 23 "
                "dan 24." % (t + 1), ""]

    if res["rugi_dapat_dikompensasi"]:
        out += ["## Kerugian yang masih bisa dikompensasi", "", "| Tahun rugi | Sisa | Sampai tahun |", "|---|---:|---|"]
        out += ["| %d | %s | %d |" % (c["tahun"], fmt(c["sisa"]), c["sampai_tahun"]) for c in
                res["rugi_dapat_dikompensasi"]]
        out.append("")

    if res["pp55"]:
        p = res["pp55"]
        line = ("Peredaran bruto %s tidak lebih dari Rp4,8 miliar. Dengan PPh final 0,5%% PP 55/2022 pajaknya "
                "sekitar %s. " % (rp(p["peredaran_bruto"]), rp(p["pph_final_0_5_persen"])))
        line += ("Masa PP 55 perusahaan ini: %d-%d." % (p["mulai"], p["sampai"]) if "mulai" in p else
                 "PP 55 hanya boleh dipakai paling lama %d tahun pajak untuk %s." % (p["jangka_tahun"], res["bentuk"]))
        out += ["## PP 55/2022", "", line, ""]

    if res["findings"]:
        out += ["## Temuan", ""]
        names = {"error": "Kesalahan", "warning": "Peringatan", "info": "Info"}
        out += ["- **%s:** %s" % (names[f["severity"]], f["message"]) for f in res["findings"]]
        out.append("")

    out += ["## Klasifikasi akun", "", "| Baris | Akun | Jenis | Jumlah | Kategori | Dari |", "|---|---|---|---:|---|---|"]
    for a in res["akun"]:
        out.append("| %d | %s | %s | %s | %s | %s |" % (
            a["baris"], a["akun"].replace("|", "/"), a["jenis"], fmt(a["jumlah"]),
            a["kategori"] + (" (di bawah laba)" if a["di_bawah_laba"] else ""), a["sumber"]))
    out += ["", "Hitungan bantu, bukan nasihat pajak: periksa peraturan terbaru sebelum melapor."]
    return "\n".join(out) + "\n"


def paren(n):
    return "(%s)" % fmt(n) if n > 0 else fmt(-n)


def half(rate):
    return ("%d" % (rate // 2)) if rate % 2 == 0 else ("%d,5" % (rate // 2))


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Rekonsiliasi fiskal dan PPh Badan dari laporan laba rugi (CSV).")
    ap.add_argument("file", help="laporan laba rugi or neraca saldo as CSV")
    ap.add_argument("--tahun", type=int, required=True, help="tax year, e.g. 2025")
    ap.add_argument("--bentuk", default="pt", choices=list(BENTUK), help="legal form (default pt)")
    ap.add_argument("--nama", help="company name for the report title")
    ap.add_argument("--map", help="CSV mapping accounts (Kode or Nama, wildcards allowed) to a Kategori")
    ap.add_argument("--penyusutan-fiskal", help="fiscal depreciation and amortisation for the year")
    ap.add_argument("--rugi", action="append", default=[], help="unused fiscal loss: YEAR=AMOUNT, repeatable")
    ap.add_argument("--pph22", default="0")
    ap.add_argument("--pph23", default="0")
    ap.add_argument("--pph24", default="0")
    ap.add_argument("--pph25", default="0", help="PPh 25 installments paid for the year")
    ap.add_argument("--daftar-nominatif", action="store_true",
                    help="a daftar nominatif exists for entertainment and promotion costs")
    ap.add_argument("--koreksi-lain", action="append", default=[],
                    help="other correction: LABEL=AMOUNT (positive adds to income, negative reduces), repeatable")
    ap.add_argument("--neto-tahun-lalu", help="last year's penghasilan neto fiskal, for the PP 93/2010 5%% limit")
    ap.add_argument("--peredaran-bruto", help="override the gross turnover used for Pasal 31E and PP 55")
    ap.add_argument("--terdaftar", type=int, help="year the company got its NPWP, for the PP 55/2022 period")
    ap.add_argument("--tanpa-31e", action="store_true", help="do not apply the Pasal 31E facility")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    opts = ap.parse_args(argv)
    for k in ("pph22", "pph23", "pph24", "pph25"):
        setattr(opts, k, cli_amount(getattr(opts, k), "--" + k))
    for k in ("penyusutan_fiskal", "neto_tahun_lalu", "peredaran_bruto"):
        v = getattr(opts, k)
        if v is not None:
            setattr(opts, k, cli_amount(v, "--" + k.replace("_", "-"), allow_negative=(k == "neto_tahun_lalu")))
    losses = []
    for item in opts.rugi:
        m = re.match(r"^\s*(\d{4})\s*[=:]\s*(.+)$", item)
        if not m:
            raise InputError("--rugi %s: use YEAR=AMOUNT, e.g. --rugi 2022=150.000.000" % item)
        losses.append((int(m.group(1)), cli_amount(m.group(2), "--rugi %s" % m.group(1))))
    opts.rugi = losses
    extra = []
    for item in opts.koreksi_lain:
        if "=" not in item:
            raise InputError("--koreksi-lain %s: use LABEL=AMOUNT, e.g. \"Selisih laba penjualan aset=-4.500.000\""
                             % item)
        lbl, amt = item.rsplit("=", 1)
        extra.append((lbl.strip() or "Koreksi lain", cli_amount(amt, "--koreksi-lain", allow_negative=True)))
    opts.koreksi_lain = extra
    if opts.terdaftar and opts.terdaftar > opts.tahun:
        raise InputError("--terdaftar %d is after the tax year %d." % (opts.terdaftar, opts.tahun))
    return opts


def main(argv=None):
    try:
        opts = parse_args(argv)
        res = calculate(opts.file, opts)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    if opts.json:
        print(json.dumps(res, indent=2))
    else:
        sys.stdout.write(to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
