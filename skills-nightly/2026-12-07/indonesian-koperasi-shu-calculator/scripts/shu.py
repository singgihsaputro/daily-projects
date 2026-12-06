#!/usr/bin/env python3
"""Compute the SHU (Sisa Hasil Usaha) distribution of an Indonesian koperasi.

Reads a small INI file (SHU, allocation percentages from the AD/ART, how to
divide) and the member list as CSV, then splits the jasa modal and jasa usaha
pools over the members and checks the numbers. The report is in Indonesian,
because it goes to the RAT.

Usage:
  shu.py koperasi.ini anggota.csv [--csv hasil_shu.csv] [--rows 100] [--json]
Exit codes: 0 computed without errors, 1 errors in the numbers or data,
2 input unreadable or incomplete.
"""
import argparse
import configparser
import csv
import datetime as dt
import io
import json
import math
import os
import re
import sys
from collections import OrderedDict
from fractions import Fraction

HUNDRED = Fraction(100)

ALIASES = OrderedDict([
    ("no", ["no_anggota", "nomor_anggota", "no_induk", "kode_anggota", "nia", "no", "nomor", "id", "kode"]),
    ("nama", ["nama", "nama_anggota", "name"]),
    ("pokok", ["simpanan_pokok", "pokok", "sp"]),
    ("wajib", ["simpanan_wajib", "wajib", "sw"]),
    ("sukarela", ["simpanan_sukarela", "sukarela", "ss"]),
    ("status", ["status", "status_anggota", "keanggotaan"]),
    ("masuk", ["tanggal_masuk", "tgl_masuk", "masuk", "tanggal_bergabung", "tgl_gabung"]),
    ("saldo_rata_rata", ["saldo_rata_rata", "saldo_rata_rata_simpanan", "rata_rata_simpanan", "saldo_rata2"]),
])
TRANSAKSI_NAMES = ["transaksi", "total_transaksi", "pembelian", "belanja", "penjualan", "jasa_pinjaman",
                   "bunga_pinjaman", "partisipasi", "partisipasi_bruto", "volume_usaha"]
STATUS = [
    ("aktif", r"^(aktif|active|a|ya|anggota)?$"),
    ("pasif", r"^(pasif|tidak aktif|non ?aktif|tdk aktif)$"),
    ("keluar", r"^(keluar|berhenti|mengundurkan diri|undur diri|diberhentikan|out)$"),
    ("meninggal", r"^(meninggal|meninggal dunia|wafat|almarhum|alm\.?)$"),
    ("calon", r"^(calon|calon anggota)$"),
    ("non_anggota", r"^(non anggota|bukan anggota|umum|non-anggota)$"),
]
STATUS_LABEL = {"aktif": "aktif", "pasif": "pasif", "keluar": "keluar", "meninggal": "meninggal",
                "calon": "calon anggota", "non_anggota": "bukan anggota"}
JASA_MODAL = "jasa_modal"
JASA_USAHA = "jasa_usaha"
POS_LABEL = {"cadangan": "Dana cadangan", "jasa_modal": "Jasa modal anggota", "jasa_usaha": "Jasa usaha anggota",
             "pengurus": "Dana pengurus", "pengawas": "Dana pengawas", "karyawan": "Dana karyawan",
             "pendidikan": "Dana pendidikan", "sosial": "Dana sosial",
             "pembangunan_daerah_kerja": "Dana pembangunan daerah kerja"}
CONCENTRATION = Fraction(20, 100)
CONCENTRATION_MIN_MEMBERS = 20
SUKARELA_SHARE = Fraction(50, 100)


class InputError(Exception):
    pass


# ------------------------------------------------------------------ numbers

def parse_amount(raw):
    """'Rp 1.250.000', '1.250.000,50', '1,250,000.50', '1250000', '(5.000)' -> Fraction."""
    s = (raw or "").strip()
    if s in ("", "-"):
        return Fraction(0)
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    s = s.replace("\xa0", "").replace(" ", "")
    if s.startswith("-"):
        neg, s = not neg, s[1:]
    s = re.sub(r"^(?i:rp)\.?", "", s)
    if s.startswith("-"):
        neg, s = not neg, s[1:]
    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "." in s:
        if re.match(r"^\d{1,3}(\.\d{3})+$", s):
            s = s.replace(".", "")
    elif "," in s:
        if re.match(r"^\d{1,3}(,\d{3})+$", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    if not re.match(r"^\d+(\.\d+)?$", s):
        raise ValueError(raw)
    v = Fraction(s)
    return -v if neg else v


def to_int(x):
    return int(math.floor(Fraction(x) + Fraction(1, 2)))


def group(n):
    return "{:,}".format(n).replace(",", ".")


def rp(x):
    n = to_int(x)
    return ("-Rp" if n < 0 else "Rp") + group(abs(n))


def dec(x, places=2):
    x = Fraction(x)
    scaled = to_int(abs(x) * 10 ** places)
    whole, frac = divmod(scaled, 10 ** places)
    out = group(whole) + ("," + str(frac).zfill(places) if places else "")
    return ("-" if x < 0 else "") + out


def pct(x):
    s = dec(x, 2)
    return (s.rstrip("0").rstrip(",") if "," in s else s) + "%"


def norm(h):
    return re.sub(r"[^a-z0-9]+", "_", (h or "").strip().lower()).strip("_")


# ------------------------------------------------------------------ config

def read_config(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
    except (IOError, OSError, UnicodeDecodeError) as e:
        raise InputError("Tidak bisa membaca %s: %s" % (path, e))
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
    try:
        cp.read_string(text)
    except configparser.Error as e:
        raise InputError("%s bukan file konfigurasi INI yang valid: %s" % (os.path.basename(path),
                                                                            str(e).splitlines()[0]))
    for sec in ("shu", "alokasi"):
        if not cp.has_section(sec):
            raise InputError("%s tidak punya bagian [%s]. Lihat contoh di SKILL.md." % (os.path.basename(path), sec))
    return cp


def get(cp, sec, key, default=None):
    if cp.has_section(sec) and cp.has_option(sec, key):
        v = cp.get(sec, key).strip()
        return v if v != "" else default
    return default


def amount_opt(cp, sec, key):
    v = get(cp, sec, key)
    if v is None:
        return None
    try:
        return parse_amount(v)
    except ValueError:
        raise InputError("[%s] %s = %s bukan angka." % (sec, key, v))


# ------------------------------------------------------------------ members

def parse_date(s):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def norm_status(s):
    t = re.sub(r"\s+", " ", (s or "").strip().lower())
    for key, pat in STATUS:
        if re.match(pat, t):
            return key
    return None


def find_col(header, names):
    for n in names:
        if n in header:
            return header.index(n)
    return None


def read_members(path, simpanan_keys, transaksi_key):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (IOError, OSError) as e:
        raise InputError("Tidak bisa membaca %s: %s" % (path, e))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise InputError("%s kosong." % os.path.basename(path))
    sample = "\n".join(lines[:20])
    delim = max(";,\t|", key=lambda c: sample.count(c))
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    start = None
    for i, r in enumerate(rows[:15]):
        h = [norm(c) for c in r]
        if find_col(h, ALIASES["nama"]) is not None and (
                any(find_col(h, ALIASES[k]) is not None for k in ("pokok", "wajib", "sukarela"))
                or find_col(h, TRANSAKSI_NAMES) is not None):
            start = i
            break
    if start is None:
        raise InputError("%s tidak terlihat seperti daftar anggota: perlu kolom nama, kolom simpanan "
                         "(simpanan_pokok, simpanan_wajib) dan kolom transaksi." % os.path.basename(path))
    header = [norm(c) for c in rows[start]]
    cols = {k: find_col(header, v) for k, v in ALIASES.items()}
    simp_cols = []
    for key in simpanan_keys:
        idx = find_col(header, ALIASES[key]) if key in ("pokok", "wajib", "sukarela") else find_col(header, [norm(key)])
        if idx is None:
            raise InputError("Kolom simpanan '%s' tidak ada di %s (kolom yang ada: %s)." % (
                key, os.path.basename(path), ", ".join(h for h in header if h)))
        simp_cols.append((key, idx))
    if transaksi_key:
        tcol = find_col(header, [norm(transaksi_key)])
        if tcol is None:
            raise InputError("Kolom transaksi '%s' tidak ada di %s." % (transaksi_key, os.path.basename(path)))
    else:
        tcol = find_col(header, TRANSAKSI_NAMES)
        if tcol is None:
            raise InputError("Tidak ada kolom transaksi di %s. Tulis nama kolomnya di [pembagian] transaksi = ..."
                             % os.path.basename(path))
    members, problems, skipped, total_row = [], [], 0, None
    for n, r in enumerate(rows[start + 1:], start + 2):
        cell = lambda i: r[i].strip() if i is not None and i < len(r) else ""  # noqa: E731
        nama, no = cell(cols["nama"]), cell(cols["no"])
        if norm(nama) in ("jumlah", "total", "grand_total", "sub_total", "subtotal") or \
                norm(no) in ("jumlah", "total"):
            skipped += 1
            if total_row is None:
                total_row = {"row": n, "cols": OrderedDict()}
                for key, idx in simp_cols + [("transaksi", tcol)]:
                    try:
                        total_row["cols"][key] = parse_amount(cell(idx))
                    except ValueError:
                        pass
            continue
        m = {"row": n, "no": no, "nama": nama, "simpanan": OrderedDict(), "status_raw": cell(cols["status"]),
             "masuk": None, "saldo_rata_rata": None}
        for key, idx in simp_cols:
            m["simpanan"][key] = amount_cell(cell(idx), n, key, problems)
        m["transaksi"] = amount_cell(cell(tcol), n, header[tcol], problems)
        if cols["saldo_rata_rata"] is not None:
            m["saldo_rata_rata"] = amount_cell(cell(cols["saldo_rata_rata"]), n, "saldo_rata_rata", problems)
        if cols["masuk"] is not None and cell(cols["masuk"]):
            m["masuk"] = parse_date(cell(cols["masuk"]))
            if m["masuk"] is None:
                problems.append(("bad_date", n, "tanggal_masuk", cell(cols["masuk"])))
        m["status"] = norm_status(m["status_raw"])
        members.append(m)
    if not members:
        raise InputError("%s tidak berisi baris anggota." % os.path.basename(path))
    info = {"delimiter": delim, "header_row": start + 1, "transaksi_col": header[tcol],
            "simpanan_cols": [header[i] for _, i in simp_cols], "has_status": cols["status"] is not None,
            "has_masuk": cols["masuk"] is not None, "has_saldo": cols["saldo_rata_rata"] is not None,
            "skipped_total_rows": skipped, "total_row": total_row}
    return members, problems, info


def amount_cell(value, row, col, problems):
    try:
        v = parse_amount(value)
    except ValueError:
        problems.append(("bad_amount", row, col, value))
        return Fraction(0)
    if v < 0:
        problems.append(("negative", row, col, value))
        return Fraction(0)
    return v


# ------------------------------------------------------------------ computation

class Findings(object):
    def __init__(self):
        self.items = []

    def add(self, kind, severity, title, detail, fix=""):
        self.items.append({"kind": kind, "severity": severity, "title": title, "detail": detail, "fix": fix})

    def sorted(self):
        order = {"error": 0, "warning": 1, "info": 2}
        return sorted(self.items, key=lambda f: order[f["severity"]])


def floor_unit(x, unit):
    return int(math.floor(Fraction(x) / unit)) * unit


def who(m):
    return "%s %s" % (m["no"], m["nama"]) if m["no"] else m["nama"]


def compute(cp, members, problems, info):
    fd = Findings()
    kop = get(cp, "koperasi", "nama", "Koperasi")
    year_s = get(cp, "koperasi", "tahun_buku")
    year = int(year_s) if year_s and year_s.isdigit() else None

    # ---- SHU
    pendapatan = amount_opt(cp, "shu", "pendapatan")
    biaya = amount_opt(cp, "shu", "biaya")
    pajak = amount_opt(cp, "shu", "pajak") or Fraction(0)
    stated = amount_opt(cp, "shu", "shu_bersih")
    calc = pendapatan - biaya - pajak if pendapatan is not None and biaya is not None else None
    if stated is None and calc is None:
        raise InputError("[shu] perlu shu_bersih, atau pendapatan dan biaya (dan pajak bila ada).")
    shu = stated if stated is not None else calc
    if stated is not None and calc is not None and abs(stated - calc) >= 1:
        fd.add("shu_mismatch", "error", "SHU bersih tidak cocok dengan pendapatan dikurangi biaya dan pajak",
               "Tertulis shu_bersih %s, sedangkan %s - %s - %s = %s (selisih %s)." % (
                   rp(stated), rp(pendapatan), rp(biaya), rp(pajak), rp(calc), rp(stated - calc)),
               "Cocokkan dengan laporan perhitungan hasil usaha yang diaudit; pembagian di bawah memakai "
               "shu_bersih yang tertulis.")

    # ---- allocation
    alloc = OrderedDict()
    for key, val in cp.items("alokasi"):
        try:
            alloc[key] = parse_amount(val)
        except ValueError:
            raise InputError("[alokasi] %s = %s bukan persen." % (key, val))
    split_note = None
    if "jasa_anggota" in alloc:
        pm = amount_opt(cp, "pembagian", "porsi_jasa_modal")
        pu = amount_opt(cp, "pembagian", "porsi_jasa_usaha")
        if pm is None and pu is None:
            raise InputError("[alokasi] jasa_anggota perlu [pembagian] porsi_jasa_modal dan porsi_jasa_usaha "
                             "(persen dari jasa anggota, jumlahnya 100).")
        pm = pm if pm is not None else HUNDRED - pu
        pu = pu if pu is not None else HUNDRED - pm
        if pm + pu != HUNDRED:
            fd.add("porsi_total", "error", "Porsi jasa modal dan jasa usaha tidak berjumlah 100%",
                   "porsi_jasa_modal %s + porsi_jasa_usaha %s = %s." % (pct(pm), pct(pu), pct(pm + pu)),
                   "Perbaiki porsi sesuai AD/ART atau keputusan RAT.")
        ja = alloc["jasa_anggota"]
        new = OrderedDict()
        for k, v in alloc.items():
            if k == "jasa_anggota":
                new[JASA_MODAL] = ja * pm / HUNDRED
                new[JASA_USAHA] = ja * pu / HUNDRED
            else:
                new[k] = v
        alloc = new
        split_note = "Jasa anggota %s dibagi %s untuk jasa modal dan %s untuk jasa usaha." % (pct(ja), pct(pm),
                                                                                              pct(pu))
    if JASA_MODAL not in alloc and JASA_USAHA not in alloc:
        raise InputError("[alokasi] perlu jasa_modal dan jasa_usaha, atau jasa_anggota.")
    for k in (JASA_MODAL, JASA_USAHA):
        alloc.setdefault(k, Fraction(0))
    total_pct = sum(alloc.values(), Fraction(0))
    if total_pct != HUNDRED:
        fd.add("alokasi_total", "error", "Persentase alokasi berjumlah %s, bukan 100%%" % pct(total_pct),
               "Semua pos di [alokasi] harus berjumlah 100%% dari SHU; selisihnya %s." % pct(total_pct - HUNDRED),
               "Salin persentase dari AD/ART atau keputusan RAT; pastikan tidak ada pos yang terlewat atau ganda.")
    if any(v < 0 for v in alloc.values()):
        fd.add("alokasi_negatif", "error", "Ada persentase alokasi yang negatif",
               ", ".join("%s = %s" % (k, pct(v)) for k, v in alloc.items() if v < 0), "Perbaiki [alokasi].")
    if alloc.get("cadangan", Fraction(0)) == 0:
        fd.add("tanpa_cadangan", "warning", "Tidak ada alokasi dana cadangan",
               "UU No. 25 Tahun 1992 Pasal 45 menyebut SHU dibagikan setelah dikurangi dana cadangan, dan "
               "cadangan menjadi bagian modal sendiri koperasi.",
               "Tambahkan cadangan = ... sesuai AD/ART.")

    result = {"koperasi": kop, "tahun_buku": year, "shu": {"pendapatan": pendapatan, "biaya": biaya,
                                                           "pajak": pajak if calc is not None else None,
                                                           "shu_bersih": shu},
              "split_note": split_note}
    if shu <= 0:
        fd.add("rugi", "error", "Tidak ada SHU untuk dibagi: hasil usaha %s" % rp(shu),
               "Tahun buku ini %s, jadi tidak ada jasa modal maupun jasa usaha yang dibagikan." % (
                   "rugi" if shu < 0 else "impas"),
               "Kerugian ditanggung sesuai AD/ART (umumnya ditutup dari dana cadangan) dan dilaporkan di RAT.")
        result.update({"alokasi": [], "members": [], "totals": None, "indeks": None})
        return finish(result, fd, problems, members, info)
    if total_pct != HUNDRED or any(v < 0 for v in alloc.values()):
        result.update({"alokasi": [{"pos": k, "persen": v, "jumlah": None} for k, v in alloc.items()],
                       "members": [], "totals": None, "indeks": None})
        return finish(result, fd, problems, members, info)

    amounts = OrderedDict((k, int(math.floor(shu * v / HUNDRED))) for k, v in alloc.items())
    shu_int = int(math.floor(shu))
    leftover = shu_int - sum(amounts.values())
    sink = "cadangan" if "cadangan" in amounts else list(amounts)[0]
    amounts[sink] += leftover
    alokasi = [{"pos": k, "persen": alloc[k], "jumlah": amounts[k]} for k in amounts]

    # ---- options
    unit_s = get(cp, "pembagian", "pembulatan", "1")
    try:
        unit = int(parse_amount(unit_s))
        if unit < 1:
            raise ValueError
    except ValueError:
        raise InputError("[pembagian] pembulatan = %s harus bilangan bulat rupiah (1, 100, 1000)." % unit_s)
    prorata = (get(cp, "pembagian", "prorata", "tidak") or "tidak").lower()
    if prorata not in ("tidak", "bulan", "saldo_rata_rata"):
        raise InputError("[pembagian] prorata harus tidak, bulan atau saldo_rata_rata.")
    if prorata == "saldo_rata_rata" and not info["has_saldo"]:
        raise InputError("prorata = saldo_rata_rata perlu kolom saldo_rata_rata di daftar anggota.")
    if prorata == "bulan" and not info["has_masuk"]:
        raise InputError("prorata = bulan perlu kolom tanggal_masuk di daftar anggota.")
    if prorata == "bulan" and not year:
        raise InputError("prorata = bulan perlu [koperasi] tahun_buku.")
    keluar_ikut = (get(cp, "pembagian", "anggota_keluar", "tidak") or "").lower() in ("ikut", "ya")
    meninggal_ikut = (get(cp, "pembagian", "anggota_meninggal", "ikut") or "").lower() in ("ikut", "ya")

    # ---- data problems
    seen = {}
    for m in members:
        if m["no"]:
            seen.setdefault(m["no"], []).append(m)
    dups = [(k, v) for k, v in seen.items() if len(v) > 1]
    if dups:
        fd.add("duplikat", "error", "Nomor anggota ganda: %s" % ", ".join(k for k, _ in dups[:5]),
               "; ".join("%s di baris %s" % (k, ", ".join(str(x["row"]) for x in v)) for k, v in dups[:5]),
               "Gabungkan atau perbaiki baris ganda; anggota itu sekarang dihitung dua kali.")
    bad = [p for p in problems if p[0] in ("bad_amount", "negative")]
    if bad:
        fd.add("angka_salah", "error", "%d nilai tidak terbaca atau negatif" % len(bad),
               "; ".join("baris %d kolom %s: '%s'" % (p[1], p[2], p[3]) for p in bad[:8]) +
               (" (dan %d lagi)" % (len(bad) - 8) if len(bad) > 8 else "") + ". Nilai itu dihitung 0.",
               "Perbaiki angkanya di daftar anggota lalu hitung ulang.")
    bad_dates = [p for p in problems if p[0] == "bad_date"]
    if bad_dates:
        fd.add("tanggal_salah", "warning", "%d tanggal masuk tidak terbaca" % len(bad_dates),
               "; ".join("baris %d: '%s'" % (p[1], p[3]) for p in bad_dates[:5]) + ". Format yang dibaca: "
               "2026-03-15, 15/03/2026, 15-03-2026.", "Perbaiki tanggalnya.")
    unknown = [m for m in members if m["status"] is None]
    if unknown:
        fd.add("status_asing", "warning", "%d status anggota tidak dikenal" % len(unknown),
               "; ".join("%s: '%s'" % (who(m), m["status_raw"]) for m in unknown[:5]) +
               ". Mereka dihitung sebagai anggota aktif.",
               "Pakai aktif, pasif, keluar, meninggal, calon atau non anggota.")

    # ---- eligibility and bases
    mid_year, after_year = [], []
    for m in members:
        st = m["status"] or "aktif"
        m["ikut"] = True
        m["keterangan"] = []
        if st in ("calon", "non_anggota"):
            m["ikut"] = False
            m["keterangan"].append(STATUS_LABEL[st] + ", tidak berhak SHU")
        elif st == "keluar" and not keluar_ikut:
            m["ikut"] = False
            m["keterangan"].append("keluar, tidak ikut (anggota_keluar = tidak)")
        elif st == "meninggal":
            if meninggal_ikut:
                m["keterangan"].append("meninggal, dibayarkan ke ahli waris")
            else:
                m["ikut"] = False
                m["keterangan"].append("meninggal, tidak ikut (anggota_meninggal = tidak)")
        simp = sum(m["simpanan"].values(), Fraction(0))
        base = simp
        if prorata == "saldo_rata_rata":
            base = m["saldo_rata_rata"] or Fraction(0)
        joined = m["masuk"]
        if joined and year:
            if joined.year > year:
                after_year.append(m)
                if m["ikut"]:
                    m["ikut"] = False
                    m["keterangan"].append("masuk setelah tahun buku %d" % year)
            elif joined.year == year and joined.month > 1:
                mid_year.append(m)
                if prorata == "bulan":
                    months = 13 - joined.month
                    base = simp * months / 12
                    m["keterangan"].append("prorata %d/12 bulan" % months)
        m["simpanan_total"] = simp
        m["dasar_modal"] = base if m["ikut"] else Fraction(0)
        m["dasar_usaha"] = m["transaksi"] if m["ikut"] else Fraction(0)

    if mid_year and prorata == "tidak":
        fd.add("tengah_tahun", "warning", "%d anggota masuk di tengah tahun buku, simpanannya dihitung penuh" %
               len(mid_year),
               "Contoh: %s. Dengan prorata = tidak, simpanan mereka mendapat jasa modal setahun penuh." % "; ".join(
                   "%s (masuk %s)" % (who(m), m["masuk"].isoformat()) for m in mid_year[:3]),
               "Bila AD/ART memakai saldo rata-rata atau bulan keanggotaan, set prorata = bulan atau "
               "saldo_rata_rata.")
    if after_year:
        fd.add("masuk_setelah", "warning", "%d anggota masuk setelah tahun buku" % len(after_year),
               "; ".join(who(m) for m in after_year[:5]) + ". Mereka tidak ikut pembagian tahun ini.",
               "Periksa tanggal masuk atau tahun_buku.")

    total_modal = sum((m["dasar_modal"] for m in members), Fraction(0))
    total_usaha = sum((m["dasar_usaha"] for m in members), Fraction(0))
    pool_modal, pool_usaha = amounts[JASA_MODAL], amounts[JASA_USAHA]
    for m in members:
        m["jasa_modal"] = floor_unit(m["dasar_modal"] * pool_modal / total_modal, unit) if total_modal else 0
        m["jasa_usaha"] = floor_unit(m["dasar_usaha"] * pool_usaha / total_usaha, unit) if total_usaha else 0
        m["total_shu"] = m["jasa_modal"] + m["jasa_usaha"]
    if pool_modal and not total_modal:
        fd.add("tanpa_simpanan", "error", "Tidak ada simpanan anggota sebagai dasar jasa modal",
               "Jumlah simpanan anggota yang ikut pembagian 0, jadi jasa modal %s tidak bisa dibagi." % rp(pool_modal),
               "Periksa kolom simpanan dan status anggota.")
    if pool_usaha and not total_usaha:
        fd.add("tanpa_transaksi", "error", "Tidak ada transaksi anggota sebagai dasar jasa usaha",
               "Jumlah transaksi anggota yang ikut pembagian 0, jadi jasa usaha %s tidak bisa dibagi." % rp(pool_usaha),
               "Periksa kolom transaksi (%s)." % info["transaksi_col"])

    # ---- checks on the result
    eligible = [m for m in members if m["ikut"]]
    if members and "sukarela" in members[0]["simpanan"] and total_modal:
        suk = sum((m["simpanan"]["sukarela"] for m in eligible), Fraction(0))
        tot = sum((m["simpanan_total"] for m in eligible), Fraction(0))
        if tot and suk / tot > SUKARELA_SHARE:
            fd.add("sukarela_dominan", "warning", "Simpanan sukarela %s dari dasar jasa modal" % pct(suk / tot * 100),
                   "Simpanan sukarela biasanya sudah mendapat jasa simpanan (bunga) sendiri; bila ikut dasar jasa "
                   "modal, penabung besar mendapat bagian dua kali.",
                   "Periksa AD/ART: banyak koperasi hanya memakai simpanan pokok dan wajib "
                   "(simpanan = pokok, wajib).")
    for label, key, pool in (("jasa modal", "jasa_modal", pool_modal), ("jasa usaha", "jasa_usaha", pool_usaha)):
        if not pool or len(eligible) < CONCENTRATION_MIN_MEMBERS:
            continue
        big = [m for m in eligible if Fraction(m[key], pool) > CONCENTRATION]
        if big:
            fd.add("konsentrasi_" + key, "warning", "%s menerima lebih dari 20%% %s" % (who(big[0]), label),
                   "; ".join("%s: %s (%s)" % (who(m), rp(m[key]), pct(Fraction(m[key], pool) * 100)) for m in big) +
                   ". Bisa benar, tetapi sering karena salah ketik (kelebihan nol) atau transaksi bukan anggota "
                   "yang tercatat atas nama anggota.", "Cocokkan angkanya dengan buku simpanan dan transaksi.")
    excluded = [m for m in members if not m["ikut"]]
    if excluded:
        counts = OrderedDict()
        for m in excluded:
            k = m["keterangan"][0].split(",")[0] if m["keterangan"] else "tidak ikut"
            counts[k] = counts.get(k, 0) + 1
        fd.add("tidak_ikut", "info", "%d baris tidak ikut pembagian" % len(excluded),
               ", ".join("%s: %d" % (k, v) for k, v in counts.items()) + ".",
               "Pembaginya hanya anggota yang ikut, jadi bagian mereka terbagi ke anggota lain. Bila AD/ART "
               "atau RAT menetapkan lain, ubah anggota_keluar atau status di daftar.")
    zero = [m for m in eligible if not m["dasar_modal"] and not m["dasar_usaha"]]
    if zero:
        fd.add("nol", "info", "%d anggota tanpa simpanan dan tanpa transaksi" % len(zero),
               "; ".join(who(m) for m in zero[:5]) + ". Mereka mendapat Rp0.", "")

    tr = info["total_row"]
    if tr:
        diffs = []
        for key, val in tr["cols"].items():
            got = sum(((m["simpanan"].get(key, Fraction(0)) if key != "transaksi" else m["transaksi"])
                       for m in members), Fraction(0))
            if abs(got - val) >= 1:
                diffs.append("%s: baris Jumlah %s, jumlah baris anggota %s" % (
                    "simpanan " + key if key in ("pokok", "wajib", "sukarela") else key, rp(val), rp(got)))
        if diffs:
            fd.add("baris_jumlah", "warning", "Baris Jumlah di daftar anggota tidak cocok dengan isinya",
                   "Baris %d. %s." % (tr["row"], "; ".join(diffs)),
                   "Ada baris anggota yang terlewat, ganda atau salah ketik; atau rumus Jumlah di spreadsheet "
                   "tidak mencakup semua baris.")

    neraca_s = amount_opt(cp, "pembagian", "total_simpanan_neraca")
    if neraca_s is not None:
        in_list = sum((m["simpanan_total"] for m in members if (m["status"] or "aktif") not in
                       ("calon", "non_anggota", "keluar")), Fraction(0))
        if abs(in_list - neraca_s) >= 1:
            fd.add("neraca_simpanan", "warning", "Jumlah simpanan di daftar anggota berbeda dengan neraca",
                   "Daftar anggota (tanpa calon, bukan anggota dan yang keluar): %s; neraca: %s; selisih %s." % (
                       rp(in_list), rp(neraca_s), rp(in_list - neraca_s)),
                   "Cocokkan dengan buku simpanan: anggota yang belum masuk daftar, simpanan yang sudah "
                   "dikembalikan, atau jenis simpanan yang berbeda dengan [pembagian] simpanan.")
    neraca_t = amount_opt(cp, "pembagian", "total_transaksi_anggota")
    if neraca_t is not None:
        in_list = sum((m["transaksi"] for m in members if (m["status"] or "aktif") not in ("calon", "non_anggota")),
                      Fraction(0))
        if abs(in_list - neraca_t) >= 1:
            fd.add("neraca_transaksi", "warning", "Jumlah transaksi di daftar anggota berbeda dengan pembukuan",
                   "Daftar anggota: %s; total_transaksi_anggota: %s; selisih %s." % (
                       rp(in_list), rp(neraca_t), rp(in_list - neraca_t)),
                   "Periksa transaksi yang belum diposting ke nama anggota.")

    paid_modal = sum(m["jasa_modal"] for m in members)
    paid_usaha = sum(m["jasa_usaha"] for m in members)
    result.update({
        "alokasi": alokasi,
        "pembulatan_alokasi": leftover,
        "options": {"simpanan": info["simpanan_cols"], "transaksi": info["transaksi_col"], "pembulatan": unit,
                    "prorata": prorata, "anggota_keluar": "ikut" if keluar_ikut else "tidak",
                    "anggota_meninggal": "ikut" if meninggal_ikut else "tidak"},
        "indeks": {"jasa_modal_per_1000": (Fraction(pool_modal) * 1000 / total_modal) if total_modal else None,
                   "jasa_usaha_per_1000": (Fraction(pool_usaha) * 1000 / total_usaha) if total_usaha else None,
                   "dasar_modal": total_modal, "dasar_usaha": total_usaha},
        "totals": {"anggota_ikut": len(eligible), "baris": len(members), "jasa_modal": paid_modal,
                   "jasa_usaha": paid_usaha, "dibagikan": paid_modal + paid_usaha,
                   "sisa_jasa_modal": pool_modal - paid_modal, "sisa_jasa_usaha": pool_usaha - paid_usaha},
        "members": members,
    })
    return finish(result, fd, problems, members, info)


def finish(result, fd, problems, members, info):
    if info["skipped_total_rows"]:
        fd.add("baris_total", "info", "%d baris jumlah/total dilewati" % info["skipped_total_rows"],
               "Baris dengan nama Jumlah atau Total tidak dihitung sebagai anggota.", "")
    findings = fd.sorted()
    errors = [f for f in findings if f["severity"] == "error"]
    if errors:
        verdict = errors[0]["title"]
        if len(errors) > 1:
            verdict += " (dan %d kesalahan lain)" % (len(errors) - 1)
    elif result.get("totals"):
        t = result["totals"]
        verdict = "SHU %s: %s dibagikan ke %d anggota (jasa modal %s, jasa usaha %s)" % (
            rp(result["shu"]["shu_bersih"]), rp(t["dibagikan"]), t["anggota_ikut"], rp(t["jasa_modal"]),
            rp(t["jasa_usaha"]))
    else:
        verdict = "Tidak ada pembagian"
    result["verdict"] = verdict
    result["findings"] = findings
    return result


# ------------------------------------------------------------------ output

def to_markdown(res, rows):
    title = "Pembagian SHU %s" % res["koperasi"]
    if res["tahun_buku"]:
        title += " tahun buku %d" % res["tahun_buku"]
    out = ["# " + title, "", "**Kesimpulan:** %s" % res["verdict"], ""]
    s = res["shu"]
    out += ["## Sisa hasil usaha", "", "| | Jumlah |", "|---|---:|"]
    if s["pendapatan"] is not None:
        out.append("| Pendapatan | %s |" % rp(s["pendapatan"]))
        out.append("| Biaya | %s |" % rp(s["biaya"]))
        if s["pajak"]:
            out.append("| Pajak | %s |" % rp(s["pajak"]))
    out.append("| **SHU bersih** | **%s** |" % rp(s["shu_bersih"]))
    out.append("")
    if res["alokasi"]:
        out += ["## Alokasi SHU", "", "| Pos | Persen | Jumlah |", "|---|---:|---:|"]
        for a in res["alokasi"]:
            out.append("| %s | %s | %s |" % (POS_LABEL.get(a["pos"], a["pos"].replace("_", " ").capitalize()),
                                             pct(a["persen"]), rp(a["jumlah"]) if a["jumlah"] is not None else "-"))
        out.append("")
        if res.get("split_note"):
            out += [res["split_note"], ""]
        if res.get("pembulatan_alokasi"):
            out += ["Sisa pembulatan alokasi %s ditambahkan ke dana cadangan." % rp(res["pembulatan_alokasi"]), ""]
    if res.get("indeks"):
        ix, o = res["indeks"], res["options"]
        out += ["## Dasar pembagian", ""]
        out.append("- Jasa modal dibagi menurut %s: total %s%s, indeks Rp%s per Rp1.000 simpanan." % (
            " + ".join("simpanan " + c.replace("simpanan_", "") for c in o["simpanan"]) if o["prorata"] !=
            "saldo_rata_rata" else "saldo rata-rata simpanan", rp(ix["dasar_modal"]),
            " setelah prorata bulan" if o["prorata"] == "bulan" else "",
            dec(ix["jasa_modal_per_1000"]) if ix["jasa_modal_per_1000"] is not None else "-"))
        out.append("- Jasa usaha dibagi menurut %s: total %s, indeks Rp%s per Rp1.000 %s." % (
            o["transaksi"].replace("_", " "), rp(ix["dasar_usaha"]),
            dec(ix["jasa_usaha_per_1000"]) if ix["jasa_usaha_per_1000"] is not None else "-",
            o["transaksi"].replace("_", " ")))
        out.append("- Prorata: %s. Pembulatan per anggota ke bawah ke Rp%s. Anggota keluar: %s; anggota "
                   "meninggal: %s." % (o["prorata"], group(o["pembulatan"]), o["anggota_keluar"],
                                       o["anggota_meninggal"]))
        out.append("")
    t = res.get("totals")
    if t:
        out += ["## Rekap", "", "| | Jumlah |", "|---|---:|"]
        out.append("| Jasa modal dibagikan | %s |" % rp(t["jasa_modal"]))
        out.append("| Jasa usaha dibagikan | %s |" % rp(t["jasa_usaha"]))
        out.append("| **Total SHU ke %d anggota** | **%s** |" % (t["anggota_ikut"], rp(t["dibagikan"])))
        sisa = t["sisa_jasa_modal"] + t["sisa_jasa_usaha"]
        out.append("| Sisa pembulatan | %s |" % rp(sisa))
        out.append("")
        if sisa:
            out += ["Sisa pembulatan %s tidak dibayarkan; catat sesuai keputusan RAT (umumnya ke dana cadangan)."
                    % rp(sisa), ""]
    if res["findings"]:
        out += ["## Temuan", ""]
        for n, f in enumerate(res["findings"], 1):
            out.append("### %d. %s (%s)" % (n, f["title"], {"error": "kesalahan", "warning": "periksa",
                                                             "info": "info"}[f["severity"]]))
            out.append("")
            out.append(f["detail"])
            if f["fix"]:
                out += ["", "**Tindakan:** " + f["fix"]]
            out.append("")
    members = res.get("members") or []
    if members and t and rows:
        out += ["## SHU per anggota", "",
                "| No | Nama | Simpanan | Transaksi | Jasa modal | Jasa usaha | Total SHU | Keterangan |",
                "|---|---|---:|---:|---:|---:|---:|---|"]
        for m in members[:rows]:
            out.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
                m["no"], m["nama"], rp(m["simpanan_total"]), rp(m["transaksi"]), rp(m["jasa_modal"]),
                rp(m["jasa_usaha"]), rp(m["total_shu"]), "; ".join(m["keterangan"])))
        if len(members) > rows:
            out.append("")
            out.append("... dan %d baris lagi. Pakai --csv untuk daftar lengkap." % (len(members) - rows))
        out.append("")
    return "\n".join(out)


def write_csv(res, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["no_anggota", "nama", "status", "ikut", "simpanan", "dasar_jasa_modal", "transaksi",
                    "jasa_modal", "jasa_usaha", "total_shu", "keterangan"])
        for m in res["members"]:
            w.writerow([m["no"], m["nama"], m["status"] or "aktif", "ya" if m["ikut"] else "tidak",
                        to_int(m["simpanan_total"]), to_int(m["dasar_modal"]), to_int(m["transaksi"]),
                        m["jasa_modal"], m["jasa_usaha"], m["total_shu"], "; ".join(m["keterangan"])])


def jsonable(x):
    if isinstance(x, Fraction):
        return int(x) if x.denominator == 1 else float(x)
    if isinstance(x, (dt.date,)):
        return x.isoformat()
    if isinstance(x, dict):
        return OrderedDict((k, jsonable(v)) for k, v in x.items())
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    return x


def main(argv=None):
    ap = argparse.ArgumentParser(description="Hitung pembagian SHU koperasi per anggota.")
    ap.add_argument("config", help="file INI: [koperasi], [shu], [alokasi], [pembagian]")
    ap.add_argument("anggota", help="daftar anggota (CSV, pemisah ; , atau tab)")
    ap.add_argument("--csv", dest="csv_out", help="tulis SHU per anggota ke file CSV (pemisah ;)")
    ap.add_argument("--rows", type=int, default=100, help="baris anggota di laporan (default 100)")
    ap.add_argument("--json", action="store_true", help="cetak JSON")
    args = ap.parse_args(argv)
    try:
        cp = read_config(args.config)
        simp = [s.strip().lower() for s in (get(cp, "pembagian", "simpanan", "pokok, wajib")).split(",") if s.strip()]
        members, problems, info = read_members(args.anggota, simp, get(cp, "pembagian", "transaksi"))
        res = compute(cp, members, problems, info)
    except InputError as e:
        print(str(e))
        return 2
    if args.csv_out and res.get("totals"):
        write_csv(res, args.csv_out)
    if args.json:
        data = jsonable(res)
        for m in data.get("members", []):
            m.pop("row", None)
        print(json.dumps(data, indent=2))
    else:
        text = to_markdown(res, max(args.rows, 0))
        if args.csv_out and res.get("totals"):
            text += "\nSHU per anggota ditulis ke %s.\n" % args.csv_out
        print(text)
    return 1 if any(f["severity"] == "error" for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
