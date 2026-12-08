#!/usr/bin/env python3
"""Hitung PPh Final UMKM 0,5% (PP 55 Tahun 2022) per masa dari data omzet, dan periksa setorannya.

Input: CSV omzet bulanan (kolom bulan, omzet, opsional dipotong, disetor, tanggal_setor) atau CSV
transaksi (kolom tanggal, jumlah, opsional kategori, pph_dipotong, pemotong). Pemisah koma, titik koma
atau tab; angka boleh ditulis "Rp12.500.000" atau "12500000".

Usage:
  pph_final_umkm.py omzet.csv --wp op --terdaftar 2021 [--tahun 2026] [--setoran setoran.csv]
  pph_final_umkm.py transaksi.csv --wp badan --jenis cv --terdaftar 2023 [--per 2026-12-09] [--json]
Exit codes: 0 tidak ada masalah, 1 ada kurang setor / terlambat / tidak berhak / perlu tindakan,
2 input tidak bisa dibaca.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
from collections import OrderedDict
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

TARIF_PERMIL = 5                      # 0,5% = 5 per seribu
BEBAS_OP = 500000000                  # omzet bebas pajak WP orang pribadi per tahun (UU HPP)
BATAS_OMZET = 4800000000              # batas peredaran bruto setahun
BATAS_TAHUN = {"op": 7, "koperasi": 4, "cv": 4, "firma": 4, "bumdes": 4, "perseroan_perorangan": 4, "pt": 3}
NAMA_JENIS = {"op": "orang pribadi", "koperasi": "koperasi", "cv": "CV", "firma": "firma",
              "bumdes": "BUMDes/BUMDesma", "perseroan_perorangan": "perseroan perorangan", "pt": "PT"}
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]
BULAN_KEY = {"jan": 1, "feb": 2, "peb": 2, "mar": 3, "apr": 4, "mei": 5, "may": 5, "jun": 6, "jul": 7,
             "agu": 8, "agt": 8, "aug": 8, "sep": 9, "okt": 10, "oct": 10, "nov": 11, "nop": 11, "des": 12,
             "dec": 12}
DIKECUALIKAN = OrderedDict([
    ("pekerjaan_bebas", ("jasa pekerjaan bebas (dokter, notaris, konsultan, desainer lepas, dsb.)",
                         "tarif umum Pasal 17 (norma penghitungan atau pembukuan)", "op")),
    ("sewa", ("sewa tanah dan/atau bangunan", "PPh final Pasal 4 ayat (2) sewa 10%", None)),
    ("konstruksi", ("jasa konstruksi", "PPh final jasa konstruksi (PP 9/2022)", None)),
    ("properti", ("pengalihan hak atas tanah dan/atau bangunan", "PPh final pengalihan hak 2,5%", None)),
    ("bunga", ("bunga deposito/tabungan", "PPh final bunga 20%", None)),
    ("dividen", ("dividen", "aturan dividen tersendiri", None)),
    ("luar_negeri", ("penghasilan dari luar negeri", "tarif umum (bukan PP 55)", None)),
])
KATEGORI_ALIAS = {
    "pekerjaan_bebas": "pekerjaan_bebas", "jasa_profesi": "pekerjaan_bebas", "freelance": "pekerjaan_bebas",
    "profesi": "pekerjaan_bebas", "sewa": "sewa", "sewa_bangunan": "sewa", "sewa_tanah": "sewa",
    "sewa_tanah_bangunan": "sewa", "sewa_ruko": "sewa", "sewa_kios": "sewa", "konstruksi": "konstruksi",
    "jasa_konstruksi": "konstruksi", "properti": "properti", "jual_tanah": "properti", "jual_bangunan": "properti",
    "tanah_bangunan": "properti", "bunga": "bunga", "deposito": "bunga", "dividen": "dividen",
    "luar_negeri": "luar_negeri", "ekspor_jasa_luar_negeri": "luar_negeri",
}
HEADER_ALIAS = {
    "bulan": ["bulan", "masa", "masa_pajak", "periode", "month"],
    "tanggal": ["tanggal", "tgl", "date", "tanggal_transaksi", "tgl_transaksi"],
    "omzet": ["omzet", "omset", "peredaran_bruto", "penjualan", "pendapatan", "jumlah", "nilai", "nominal",
              "total", "amount"],
    "kategori": ["kategori", "jenis", "jenis_penghasilan", "category"],
    "dipotong": ["dipotong", "pph_dipotong", "potongan_pph", "pph_final_dipotong", "dipotong_pihak_lain",
                 "withheld"],
    "pemotong": ["pemotong", "pelanggan", "customer", "pembeli", "pemungut"],
    "disetor": ["disetor", "setor", "dibayar", "pph_disetor", "setoran", "jumlah_setor"],
    "tanggal_setor": ["tanggal_setor", "tgl_setor", "tanggal_bayar", "tgl_bayar", "tanggal_pembayaran"],
}
SEV = {"error": 0, "warning": 1, "info": 2}


class InputError(Exception):
    pass


# ------------------------------------------------------------------ formatting and parsing

def rp(n):
    s = "{:,}".format(abs(int(n))).replace(",", ".")
    return ("-Rp" if n < 0 else "Rp") + s


def tgl(d):
    return "%d %s %d" % (d.day, BULAN[d.month - 1], d.year)


def tgl_pendek(d):
    return "%02d/%02d/%d" % (d.day, d.month, d.year)


def parse_amount(text):
    s = (text or "").strip()
    if s in ("", "-", "0"):
        return 0
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = re.sub(r"(?i)\b(rp|idr)\.?", "", s).replace(chr(0xA0), "").replace(" ", "").strip("()").lstrip("-")
    if not re.match(r"^[\d.,]+$", s):
        raise ValueError(text)
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        parts = s.split(",")
        s = parts[0] + "." + parts[1] if len(parts) == 2 and len(parts[1]) in (1, 2) else s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        if not (len(parts) == 2 and len(parts[1]) in (1, 2)):
            s = s.replace(".", "")
    try:
        v = int(Decimal(s).to_integral_value(rounding=ROUND_FLOOR))
    except InvalidOperation:
        raise ValueError(text)
    return -v if neg else v


def parse_month(text, default_year):
    s = (text or "").strip().lower()
    if not s:
        raise ValueError(text)
    m = re.match(r"^(\d{4})[-/](\d{1,2})$", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"^(\d{1,2})[-/](\d{4})$", s)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.match(r"^(\d{1,2})$", s)
    if m:
        return default_year, int(m.group(1))
    m = re.match(r"^([a-z]+)\.?\s*[-/ ]?\s*(\d{4})?$", s)
    if m and m.group(1)[:3] in BULAN_KEY:
        return (int(m.group(2)) if m.group(2) else default_year), BULAN_KEY[m.group(1)[:3]]
    raise ValueError(text)


def parse_date(text):
    s = (text or "").strip()
    for rx, order in ((r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", "ymd"), (r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", "dmy")):
        m = re.match(rx, s)
        if m:
            a, b, c = (int(x) for x in m.groups())
            y, mo, d = (a, b, c) if order == "ymd" else (c, b, a)
            return datetime.date(y, mo, d)
    m = re.match(r"^(\d{1,2})\s+([A-Za-z]+)\.?\s+(\d{4})$", s)
    if m and m.group(2).lower()[:3] in BULAN_KEY:
        return datetime.date(int(m.group(3)), BULAN_KEY[m.group(2).lower()[:3]], int(m.group(1)))
    raise ValueError(text)


def norm_header(h):
    return re.sub(r"[^a-z0-9]+", "_", (h or "").strip().lower().lstrip(chr(0xFEFF))).strip("_")


def read_table(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (IOError, OSError) as e:
        raise InputError("Tidak bisa membaca %s: %s" % (path, e))
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        raise InputError("%s kosong." % os.path.basename(path))
    head = lines[0]
    delim = max([";", ",", "\t"], key=lambda d: head.count(d))
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    header = [norm_header(h) for h in rows[0]]
    cols = {}
    for key, names in HEADER_ALIAS.items():
        for n in names:
            if n in header and n not in cols.values():
                cols[key] = n
                break
    return header, rows[1:], cols


# ------------------------------------------------------------------ loading data

def load(path, tahun_arg, notes):
    header, rows, cols = read_table(path)
    name = os.path.basename(path)
    idx = {k: header.index(v) for k, v in cols.items()}

    def cell(r, key):
        i = idx.get(key)
        return r[i].strip() if i is not None and i < len(r) else ""

    if "tanggal" in idx and "omzet" in idx:
        mode = "transaksi"
    elif "bulan" in idx and "omzet" in idx:
        mode = "bulanan"
    else:
        raise InputError("Kolom omzet tidak dikenali di %s. Pakai kolom 'bulan' dan 'omzet' (per bulan) atau "
                         "'tanggal' dan 'jumlah' (per transaksi). Kolom yang ada: %s." % (
                             name, ", ".join(header) or "-"))
    records = []
    bad = []
    for n, r in enumerate(rows, 2):
        if not any(x.strip() for x in r):
            continue
        try:
            if mode == "transaksi":
                d = parse_date(cell(r, "tanggal"))
                y, m = d.year, d.month
            else:
                d = None
                y, m = parse_month(cell(r, "bulan"), tahun_arg)
            amount = parse_amount(cell(r, "omzet"))
            dip = parse_amount(cell(r, "dipotong")) if "dipotong" in idx else 0
            setor = parse_amount(cell(r, "disetor")) if "disetor" in idx else None
            ts = parse_date(cell(r, "tanggal_setor")) if cell(r, "tanggal_setor") else None
        except ValueError as e:
            bad.append("baris %d (%s)" % (n, str(e) or "kosong"))
            continue
        if m < 1 or m > 12:
            bad.append("baris %d (bulan %s)" % (n, m))
            continue
        kat_raw = norm_header(cell(r, "kategori"))
        records.append({"line": n, "year": y, "month": m, "date": d, "amount": amount, "dipotong": dip,
                        "pemotong": cell(r, "pemotong"), "kategori": KATEGORI_ALIAS.get(kat_raw),
                        "kategori_raw": cell(r, "kategori"), "disetor": setor, "tanggal_setor": ts})
    if bad:
        notes.append("Baris yang dilewati karena tidak terbaca di %s: %s." % (name, "; ".join(bad[:8]) + (
            " dan %d lagi" % (len(bad) - 8) if len(bad) > 8 else "")))
    if not records:
        raise InputError("Tidak ada baris omzet yang terbaca di %s." % name)
    return mode, records, "disetor" in idx


def load_setoran(path, tahun_arg):
    header, rows, cols = read_table(path)
    idx = {k: header.index(v) for k, v in cols.items()}
    amount_key = "disetor" if "disetor" in idx else ("omzet" if "omzet" in idx else None)
    date_key = "tanggal_setor" if "tanggal_setor" in idx else ("tanggal" if "tanggal" in idx else None)
    if "bulan" not in idx or not amount_key or not date_key:
        raise InputError("File setoran %s perlu kolom 'masa' (atau 'bulan'), 'jumlah' (atau 'disetor') dan "
                         "'tanggal_setor' (atau 'tanggal')." % os.path.basename(path))
    out = []
    for n, r in enumerate(rows, 2):
        if not any(x.strip() for x in r):
            continue
        try:
            y, m = parse_month(r[idx["bulan"]], tahun_arg)
            out.append({"year": y, "month": m, "amount": parse_amount(r[idx[amount_key]]),
                        "date": parse_date(r[idx[date_key]])})
        except (ValueError, IndexError):
            raise InputError("Baris %d di %s tidak terbaca." % (n, os.path.basename(path)))
    return out


# ------------------------------------------------------------------ rules

def jatuh_tempo(year, month):
    y, m = (year + 1, 1) if month == 12 else (year, month + 1)
    d = datetime.date(y, m, 15)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


def bulan_telat(due, paid):
    if paid <= due:
        return 0
    months = (paid.year * 12 + paid.month) - (due.year * 12 + due.month)
    if paid.day > due.day:
        months += 1
    return max(1, min(months, 24))


def eligibility(wp, jenis, terdaftar, tahun, batas_override, omzet_tahun_lalu):
    key = "op" if wp == "op" else jenis
    limit = BATAS_TAHUN[key]
    awal_hitung = 2022 if key in ("bumdes", "perseroan_perorangan") else 2018
    mulai = max(terdaftar, awal_hitung)
    akhir = batas_override if batas_override else mulai + limit - 1
    e = {"jenis": key, "nama_jenis": NAMA_JENIS[key], "batas_tahun": limit, "mulai": mulai, "akhir": akhir,
         "override": bool(batas_override), "berhak": True, "alasan": []}
    if tahun < terdaftar:
        e["berhak"] = False
        e["alasan"].append("tahun %d sebelum tahun terdaftar %d" % (tahun, terdaftar))
    if tahun > akhir:
        e["berhak"] = False
        e["alasan"].append("jangka waktu %d tahun pajak (%d-%d) sudah habis" % (limit, mulai, mulai + limit - 1)
                           if not batas_override else "batas tahun %d sudah lewat" % akhir)
    if omzet_tahun_lalu is not None and omzet_tahun_lalu > BATAS_OMZET:
        e["berhak"] = False
        e["alasan"].append("omzet tahun lalu %s melebihi Rp4,8 miliar" % rp(omzet_tahun_lalu))
    return e


class Findings(object):
    def __init__(self):
        self.items = []

    def add(self, sev, kind, title, detail, fix=None):
        self.items.append({"severity": sev, "kind": kind, "title": title, "detail": detail, "fix": list(fix or [])})


def hitung(records, setoran, has_setor_col, args, notes):
    rep = Findings()
    years = sorted(set(r["year"] for r in records if r["year"]))
    if None in [r["year"] for r in records] and not args.tahun:
        raise InputError("Kolom bulan tidak menyebut tahun. Tambahkan --tahun, misalnya --tahun 2026.")
    tahun = args.tahun or (years[-1] if years else None)
    if len(years) > 1 and not args.tahun:
        notes.append("Data berisi tahun %s; laporan ini untuk %d. Pakai --tahun untuk tahun lain." % (
            ", ".join(str(y) for y in years), tahun))
    recs = [r for r in records if (r["year"] or tahun) == tahun]
    if not recs:
        raise InputError("Tidak ada data untuk tahun %d (ada: %s)." % (tahun, ", ".join(str(y) for y in years)))
    el = eligibility(args.wp, args.jenis, args.terdaftar, tahun, args.batas_tahun, args.omzet_tahun_lalu)

    # split excluded categories
    excluded = OrderedDict()
    for r in recs:
        k = r["kategori"]
        if k and not (DIKECUALIKAN[k][2] == "op" and args.wp != "op"):
            excluded.setdefault(k, 0)
            excluded[k] += r["amount"]
    months = OrderedDict()
    last_month = max(r["month"] for r in recs)
    for m in range(1, last_month + 1):
        months[m] = {"bulan": m, "omzet": 0, "dikecualikan": 0, "dipotong": 0, "dipotong_lain": 0,
                     "disetor": None, "pembayaran": [], "ada_data": False, "potong_salah": []}
    for r in recs:
        mo = months[r["month"]]
        mo["ada_data"] = True
        k = r["kategori"]
        if k and not (DIKECUALIKAN[k][2] == "op" and args.wp != "op"):
            mo["dikecualikan"] += r["amount"]
            continue
        mo["omzet"] += r["amount"]
        if r["dipotong"]:
            if r["date"] and r["amount"] > 0 and abs(Decimal(r["dipotong"]) / Decimal(r["amount"]) -
                                                       Decimal("0.005")) > Decimal("0.001"):
                mo["dipotong_lain"] += r["dipotong"]
                mo["potong_salah"].append(r)
            else:
                mo["dipotong"] += r["dipotong"]
        if r["disetor"] is not None:
            mo["disetor"] = (mo["disetor"] or 0) + r["disetor"]
            if r["disetor"]:
                mo["pembayaran"].append({"amount": r["disetor"], "date": r["tanggal_setor"]})
    has_payments = has_setor_col or setoran is not None
    if setoran is not None:
        for mo in months.values():
            mo["disetor"], mo["pembayaran"] = 0, []
        for s in setoran:
            if s["year"] == tahun and s["month"] in months:
                months[s["month"]]["disetor"] += s["amount"]
                months[s["month"]]["pembayaran"].append({"amount": s["amount"], "date": s["date"]})
    per = args.per_date
    rate = Decimal(str(args.tarif_bunga)) / 100 if args.tarif_bunga else None

    cum = args.omzet_awal
    lewat_bebas = lewat_batas = None
    tot = OrderedDict((k, 0) for k in ("omzet", "dpp", "pph", "dipotong", "harus_setor", "disetor", "kurang",
                                       "lebih", "bunga"))
    for m, mo in months.items():
        prev = cum
        cum += mo["omzet"]
        if args.wp == "op":
            dpp = max(0, cum - BEBAS_OP) - max(0, prev - BEBAS_OP)
            if prev <= BEBAS_OP < cum:
                lewat_bebas = m
        else:
            dpp = max(0, mo["omzet"])
        if prev <= BATAS_OMZET < cum:
            lewat_batas = m
        pph = dpp * TARIF_PERMIL // 1000 if el["berhak"] else 0
        harus = max(0, pph - mo["dipotong"])
        mo.update({"kumulatif": cum, "dpp": dpp, "pph": pph, "harus_setor": harus,
                   "lebih_potong": max(0, mo["dipotong"] - pph) if el["berhak"] else 0,
                   "jatuh_tempo": jatuh_tempo(tahun, m), "status": "-", "kurang": 0, "lebih": 0, "telat": [],
                   "bunga": 0})
        if el["berhak"] and has_payments:
            paid = mo["disetor"] or 0
            sisa = harus
            for p in sorted(mo["pembayaran"], key=lambda x: x["date"] or datetime.date.max):
                use = min(sisa, p["amount"])
                if p["date"] and p["date"] > mo["jatuh_tempo"] and use > 0:
                    n = bulan_telat(mo["jatuh_tempo"], p["date"])
                    b = int((Decimal(use) * rate * n).to_integral_value(rounding=ROUND_FLOOR)) if rate else 0
                    mo["telat"].append({"amount": use, "date": p["date"], "bulan": n, "bunga": b})
                    mo["bunga"] += b
                sisa -= use
            mo["kurang"] = max(0, harus - paid)
            mo["lebih"] = max(0, paid - harus)
            due_passed = per > mo["jatuh_tempo"]
            if mo["kurang"] and due_passed:
                n = bulan_telat(mo["jatuh_tempo"], per)
                b = int((Decimal(mo["kurang"]) * rate * n).to_integral_value(rounding=ROUND_FLOOR)) if rate else 0
                mo["telat"].append({"amount": mo["kurang"], "date": None, "bulan": n, "bunga": b})
                mo["bunga"] += b
                mo["status"] = "kurang %s" % rp(mo["kurang"])
            elif mo["kurang"]:
                mo["status"] = "belum jatuh tempo"
            elif [t for t in mo["telat"] if t["date"]]:
                mo["status"] = "terlambat"
            elif mo["lebih"]:
                mo["status"] = "lebih %s" % rp(mo["lebih"])
            else:
                mo["status"] = "tidak terutang" if harus == 0 else "lunas"
        tot["omzet"] += mo["omzet"]
        tot["dpp"] += dpp
        tot["pph"] += pph
        tot["dipotong"] += mo["dipotong"]
        tot["harus_setor"] += harus
        tot["disetor"] += mo["disetor"] or 0
        tot["kurang"] += mo["kurang"] if per > mo["jatuh_tempo"] else 0
        tot["lebih"] += mo["lebih"]
        tot["bunga"] += mo["bunga"]

    # ---- findings
    nama = "WP %s" % el["nama_jenis"] if args.wp == "op" else "WP badan (%s)" % el["nama_jenis"]
    if not el["berhak"]:
        if args.wp == "op":
            fix = ["Hitung PPh tahun %d dengan tarif umum Pasal 17: dengan pembukuan, atau dengan norma penghitungan "
                   "penghasilan neto bila omzet di bawah Rp4,8 miliar dan pemberitahuannya disampaikan dalam 3 bulan "
                   "pertama tahun pajak." % tahun]
        else:
            fix = ["Hitung PPh tahun %d dengan tarif umum badan dan pembukuan; badan dengan omzet sampai Rp50 miliar "
                   "mendapat pengurangan tarif 50%% (Pasal 31E) atas penghasilan dari bagian omzet sampai Rp4,8 "
                   "miliar." % tahun]
        if args.wp == "op" and not el["override"]:
            fix.append("Pemerintah pernah mengumumkan perpanjangan PPh final 0,5% bagi WP orang pribadi yang "
                       "masa 7 tahunnya habis. Jika aturan perpanjangan yang berlaku mencakup Anda, jalankan lagi "
                       "dengan --batas-tahun <tahun terakhir yang diizinkan>.")
        rep.add("error", "tidak_berhak", "%s tidak bisa memakai PPh final 0,5%% untuk tahun %d" % (nama, tahun),
                "Alasan: %s." % "; ".join(el["alasan"]), fix)
    elif tahun == el["akhir"]:
        rep.add("info", "tahun_terakhir", "Tahun %d adalah tahun terakhir PPh final 0,5%% untuk %s" % (tahun, nama),
                "Jangka waktu %d tahun pajak dihitung dari %d%s." % (
                    el["batas_tahun"], el["mulai"], " (batas diubah dengan --batas-tahun)" if el["override"] else ""),
                ["Mulai Januari %d pakai tarif umum. %s" % (
                    tahun + 1, "Siapkan pembukuan, atau pencatatan dengan norma penghitungan (pemberitahuan paling lambat "
                    "akhir Maret %d) bila omzet di bawah Rp4,8 miliar." % (tahun + 1) if args.wp == "op" else
                    "Siapkan pembukuan sejak awal tahun.")])
    if el["berhak"]:
        for m, mo in months.items():
            if mo["kurang"] and per > mo["jatuh_tempo"]:
                n = mo["telat"][-1]["bulan"]
                rep.add("error", "kurang_setor", "Masa %s %d: kurang setor %s" % (BULAN[m - 1], tahun, rp(mo["kurang"])),
                        "Harus disetor %s (PPh %s dikurangi dipotong pihak lain %s), tercatat disetor %s. Jatuh tempo "
                        "%s, sudah lewat %d bulan per %s." % (
                            rp(mo["harus_setor"]), rp(mo["pph"]), rp(mo["dipotong"]), rp(mo["disetor"] or 0),
                            tgl(mo["jatuh_tempo"]), n, tgl(per)),
                        ["Buat kode billing PPh final UMKM (KAP 411128, KJS 420) masa %s %d sebesar %s dan setor "
                         "secepatnya." % (BULAN[m - 1], tahun, rp(mo["kurang"])),
                         sanksi_text(mo["telat"][-1], rate)])
            for t in [t for t in mo["telat"] if t["date"]]:
                rep.add("warning", "terlambat", "Masa %s %d disetor terlambat %d bulan" % (BULAN[m - 1], tahun, t["bulan"]),
                        "%s disetor %s; jatuh tempo %s." % (rp(t["amount"]), tgl(t["date"]), tgl(mo["jatuh_tempo"])),
                        [sanksi_text(t, rate)])
            if mo["lebih_potong"]:
                rep.add("warning", "lebih_potong", "Masa %s %d: dipotong pihak lain %s, padahal PPh terutang hanya %s" % (
                    BULAN[m - 1], tahun, rp(mo["dipotong"]), rp(mo["pph"])),
                    "Kelebihan %s.%s" % (rp(mo["lebih_potong"]),
                                         " Omzet kumulatif masih di bawah Rp500 juta, jadi bagian ini belum "
                                         "terutang." if args.wp == "op" and mo["kumulatif"] - mo["omzet"] < BEBAS_OP
                                         else ""),
                    ["Kelebihan potong bisa diminta kembali lewat permohonan pengembalian pajak yang seharusnya "
                     "tidak terutang atau pemindahbukuan.",
                     "Untuk WP orang pribadi: serahkan surat pernyataan bahwa omzet belum melebihi Rp500 juta ke "
                     "pemotong sebelum transaksi berikutnya." if args.wp == "op" else
                     "Periksa bukti potong dari pemotong; minta pembetulan bila dasarnya salah."])
            if mo["potong_salah"]:
                desc = "; ".join("%s %s: %s dipotong %s (%s)" % (
                    tgl_pendek(r["date"]), r["pemotong"] or "pemotong", rp(r["amount"]), rp(r["dipotong"]),
                    pct(r["dipotong"], r["amount"])) for r in mo["potong_salah"][:4])
                rep.add("warning", "potong_bukan_final", "Masa %s %d: potongan bukan PPh final 0,5%%" % (
                    BULAN[m - 1], tahun), desc + ". Potongan ini tidak dikurangkan dari PPh final yang harus disetor.",
                        ["Pemotong memakai tarif lain (2% biasanya PPh 23, 1,5% PPh 22), biasanya karena Surat "
                         "Keterangan PP 55 belum diserahkan. Serahkan Surat Keterangan dan minta pembetulan bukti "
                         "potong, atau ajukan pengembalian pajak yang seharusnya tidak terutang."])
            if mo["lebih"] and not mo["kurang"]:
                rep.add("info", "lebih_setor", "Masa %s %d: setoran lebih %s" % (BULAN[m - 1], tahun, rp(mo["lebih"])),
                        "Disetor %s, seharusnya %s." % (rp(mo["disetor"] or 0), rp(mo["harus_setor"])),
                        ["Ajukan pemindahbukuan ke masa berikutnya, atau biarkan sebagai kelebihan di SPT Tahunan."])
        if args.wp == "op":
            if lewat_bebas:
                rep.add("info", "lewat_500", "Omzet kumulatif melewati Rp500 juta pada %s %d" % (
                    BULAN[lewat_bebas - 1], tahun),
                    "Untuk WP orang pribadi, omzet sampai Rp500 juta setahun tidak dikenai PPh final; pajak dihitung "
                    "dari bagian di atasnya mulai %s." % BULAN[lewat_bebas - 1])
            elif cum <= BEBAS_OP:
                rep.add("info", "di_bawah_500", "Omzet kumulatif %s belum melewati Rp500 juta" % rp(cum),
                        "WP orang pribadi belum terutang PPh final tahun ini.")
        if lewat_batas:
            rep.add("warning", "lewat_48", "Omzet melewati Rp4,8 miliar pada %s %d" % (BULAN[lewat_batas - 1], tahun),
                    "PPh final 0,5%% tetap dipakai sampai Desember %d; mulai %d wajib tarif umum." % (tahun, tahun + 1),
                    ["Siapkan pembukuan untuk tahun %d." % (tahun + 1),
                     "Pengusaha dengan omzet di atas Rp4,8 miliar setahun wajib dikukuhkan sebagai PKP (PPN): "
                     "laporkan usaha paling lambat akhir bulan berikutnya, yaitu %s %d." % (
                         BULAN[lewat_batas % 12], tahun + (1 if lewat_batas == 12 else 0))])
    for k, amt in excluded.items():
        desc, regime, _ = DIKECUALIKAN[k]
        rep.add("info", "dikecualikan", "%s dari %s tidak masuk PPh final 0,5%%" % (rp(amt), desc),
                "Penghasilan ini dikenai %s, bukan PP 55. Tidak dihitung dalam omzet laporan ini." % regime)
    kosong = [m for m, mo in months.items() if not mo["ada_data"]]
    if kosong:
        rep.add("info", "bulan_kosong", "Tidak ada data untuk %s" % ", ".join(BULAN[m - 1] for m in kosong),
                "Dianggap omzet nol. Jika ada penjualan di bulan itu, lengkapi datanya: omzet nol tetap tidak "
                "perlu disetor, tetapi omzet yang terlewat menggeser kumulatif.")
    if el["berhak"] and not has_payments:
        rep.add("info", "setoran_tidak_dicek", "Status setoran tidak dicek",
                "Tambahkan kolom disetor dan tanggal_setor, atau --setoran setoran.csv, untuk memeriksa kurang "
                "setor dan keterlambatan.")
    if args.omzet_awal:
        notes.append("Omzet sebelum data ini (--omzet-awal): %s, ikut dihitung dalam kumulatif." % rp(args.omzet_awal))
    rep.items.sort(key=lambda f: SEV[f["severity"]])
    return {"tahun": tahun, "wp": args.wp, "kelayakan": el, "bulan": list(months.values()), "total": tot,
            "temuan": rep.items, "catatan": notes, "cek_setoran": has_payments, "per": per,
            "tarif_bunga": args.tarif_bunga}


def pct(a, b):
    v = Decimal(a) * 100 / Decimal(b)
    return ("%s%%" % v.quantize(Decimal("0.01")).normalize()).replace(".", ",")


def sanksi_text(t, rate):
    if rate:
        return ("Perkiraan sanksi bunga: %s x %s%% x %d bulan = %s (bunga per bulan dari KMK yang berlaku saat "
                "jatuh tempo; ditagih lewat STP)." % (rp(t["amount"]), str(rate * 100).rstrip("0").rstrip(".")
                                                       .replace(".", ","), t["bulan"], rp(t["bunga"])))
    return ("Sanksi bunga = jumlah terlambat x tarif bunga per bulan (KMK yang berlaku) x %d bulan (bagian bulan "
            "dihitung penuh, paling lama 24 bulan). Tambahkan --tarif-bunga untuk menghitungnya." % t["bulan"])


# ------------------------------------------------------------------ output

def kesimpulan(res):
    t = res["total"]
    err = [f for f in res["temuan"] if f["severity"] == "error"]
    warn = [f for f in res["temuan"] if f["severity"] == "warning"]
    if any(f["kind"] == "tidak_berhak" for f in err):
        return err[0]["title"]
    parts = []
    if t["kurang"]:
        n = len([f for f in err if f["kind"] == "kurang_setor"])
        parts.append("kurang setor %s untuk %d masa" % (rp(t["kurang"]), n))
    telat = [f for f in warn if f["kind"] == "terlambat"]
    if telat:
        parts.append("%d setoran terlambat" % len(telat))
    if not parts:
        if res["cek_setoran"]:
            parts.append("semua masa yang sudah jatuh tempo lunas")
        else:
            parts.append("PPh final terutang %s, harus disetor sendiri %s" % (rp(t["pph"]), rp(t["harus_setor"])))
    other = len(err) + len(warn) - len([f for f in err if f["kind"] == "kurang_setor"]) - len(telat)
    s = "; ".join(parts)
    s = s[0].upper() + s[1:]
    if other > 0:
        s += " (dan %d hal lain yang perlu ditindaklanjuti)" % other
    return s


def to_markdown(res):
    el = res["kelayakan"]
    t = res["total"]
    months = res["bulan"]
    awal, akhir = months[0]["bulan"], months[-1]["bulan"]
    out = ["# PPh Final UMKM 0,5%% (PP 55/2022) - Tahun %d" % res["tahun"], "",
           "**Kesimpulan:** %s" % kesimpulan(res), ""]
    who = "WP orang pribadi" if res["wp"] == "op" else "WP badan berbentuk %s" % el["nama_jenis"]
    if el["berhak"]:
        out.append("%s, jangka waktu %d tahun pajak dihitung dari %d: boleh memakai PPh final 0,5%% sampai tahun "
                   "pajak %d%s." % (who, el["batas_tahun"], el["mulai"], el["akhir"],
                                    " (diubah dengan --batas-tahun)" if el["override"] else ""))
    else:
        out.append("%s: tidak berhak tahun %d (%s)." % (who, res["tahun"], "; ".join(el["alasan"])))
    line = "Omzet %s-%s %d: %s" % (BULAN[awal - 1], BULAN[akhir - 1], res["tahun"], rp(t["omzet"]))
    if res["wp"] == "op" and el["berhak"]:
        line += "; omzet sampai Rp500 juta setahun tidak dikenai pajak (WP orang pribadi)"
    out += [line + ".", ""]
    if el["berhak"]:
        cek = res["cek_setoran"]
        head = "| Masa | Omzet | Kumulatif | Omzet kena pajak | PPh 0,5% | Dipotong pihak lain | Harus disetor |"
        sep = "|---|---:|---:|---:|---:|---:|---:|"
        if cek:
            head += " Disetor | Jatuh tempo | Status |"
            sep += "---:|---|---|"
        else:
            head += " Jatuh tempo |"
            sep += "---|"
        out += [head, sep]
        for mo in months:
            row = "| %s | %s | %s | %s | %s | %s | %s |" % (
                BULAN[mo["bulan"] - 1], rp(mo["omzet"]), rp(mo["kumulatif"]), rp(mo["dpp"]), rp(mo["pph"]),
                rp(mo["dipotong"]), rp(mo["harus_setor"]))
            if cek:
                row += " %s | %s | %s |" % (rp(mo["disetor"] or 0), tgl_pendek(mo["jatuh_tempo"]), mo["status"])
            else:
                row += " %s |" % tgl_pendek(mo["jatuh_tempo"])
            out.append(row)
        total = "| **Total** | **%s** | | **%s** | **%s** | **%s** | **%s** |" % (
            rp(t["omzet"]), rp(t["dpp"]), rp(t["pph"]), rp(t["dipotong"]), rp(t["harus_setor"]))
        if cek:
            total += " **%s** | | |" % rp(t["disetor"])
        else:
            total += " |"
        out += [total, "",
                "Jatuh tempo: tanggal 15 bulan berikutnya, digeser ke Senin bila jatuh pada Sabtu/Minggu (libur "
                "nasional tidak diperhitungkan). Status dihitung per %s." % tgl(res["per"]), ""]
    if res["temuan"]:
        out += ["## Temuan", ""]
        for n, f in enumerate(res["temuan"], 1):
            out += ["### %d. %s (%s)" % (n, f["title"], {"error": "harus ditindaklanjuti", "warning": "perhatian",
                                                          "info": "info"}[f["severity"]]), "", f["detail"], ""]
            if f["fix"]:
                out += ["**Langkah:**", ""] + ["%d. %s" % (i, x) for i, x in enumerate(f["fix"], 1)] + [""]
    if res["catatan"]:
        out += ["## Catatan", ""] + ["- %s" % c for c in res["catatan"]] + [""]
    return "\n".join(out)


def to_json(res):
    def conv(o):
        if isinstance(o, (datetime.date,)):
            return o.isoformat()
        raise TypeError(o)
    data = dict(res)
    data["bulan"] = [{k: v for k, v in mo.items() if k not in ("potong_salah", "ada_data")} for mo in res["bulan"]]
    return json.dumps(data, indent=2, default=conv, ensure_ascii=False)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Hitung PPh Final UMKM 0,5% (PP 55/2022) dan periksa setorannya.")
    ap.add_argument("file", help="CSV omzet bulanan atau transaksi")
    ap.add_argument("--wp", choices=["op", "badan"], required=True, help="op = orang pribadi, badan = badan usaha")
    ap.add_argument("--jenis", choices=sorted(k for k in BATAS_TAHUN if k != "op"),
                    help="bentuk badan (wajib untuk --wp badan)")
    ap.add_argument("--terdaftar", type=int, required=True, help="tahun NPWP terdaftar")
    ap.add_argument("--tahun", type=int, help="tahun pajak (default: dari data)")
    ap.add_argument("--setoran", help="CSV setoran: masa, jumlah, tanggal_setor")
    ap.add_argument("--per", help="tanggal status, YYYY-MM-DD (default: hari ini, WIB)")
    ap.add_argument("--omzet-awal", type=parse_amount, default=0,
                    help="omzet tahun ini sebelum data dalam file (untuk kumulatif)")
    ap.add_argument("--omzet-tahun-lalu", type=parse_amount, help="omzet setahun penuh tahun sebelumnya")
    ap.add_argument("--batas-tahun", type=int, help="tahun terakhir boleh memakai PP 55 bila aturan berubah")
    ap.add_argument("--tarif-bunga", type=float, help="tarif bunga sanksi per bulan dalam persen, mis. 0.61")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.wp == "badan" and not args.jenis:
        print("Untuk --wp badan, sebutkan --jenis: %s." % ", ".join(sorted(k for k in BATAS_TAHUN if k != "op")))
        return 2
    try:
        args.per_date = parse_date(args.per) if args.per else \
            datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
    except ValueError:
        print("Tanggal --per tidak terbaca: %s (pakai YYYY-MM-DD)." % args.per)
        return 2
    notes = []
    try:
        mode, records, has_setor = load(args.file, args.tahun, notes)
        setoran = load_setoran(args.setoran, args.tahun) if args.setoran else None
        res = hitung(records, setoran, has_setor, args, notes)
    except InputError as e:
        print(str(e))
        return 2
    res["mode"] = mode
    print(to_json(res) if args.json else to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["temuan"]) else 0


if __name__ == "__main__":
    sys.exit(main())
