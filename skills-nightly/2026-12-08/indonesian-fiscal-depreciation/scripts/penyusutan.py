#!/usr/bin/env python3
"""Penyusutan dan amortisasi fiskal (UU PPh Pasal 11 dan 11A) dari daftar aset CSV.

Kolom (nama kolom boleh bahasa Indonesia atau Inggris, pemisah koma atau titik koma):
  kode, nama, jenis (bukan_bangunan | bangunan | tak_berwujud | tanah), kelompok (1-4, permanen,
  tidak_permanen), tanggal_perolehan, harga_perolehan, metode (GL | SM), mulai (opsional, bulan mulai
  penyusutan), masa_manfaat (opsional, hanya bangunan permanen > 20 tahun), tanggal_jual, harga_jual,
  komersial (opsional, penyusutan komersial tahun pajak ini).

Pemakaian:
  penyusutan.py aset.csv --tahun 2025 [--jadwal KODE] [--csv lampiran.csv] [--json]
Kode keluar: 0 tidak ada masalah, 1 ada kesalahan atau peringatan, 2 berkas tidak terbaca.
"""
import argparse
import csv
import io
import json
import os
import re
import sys
from collections import OrderedDict
from fractions import Fraction

# (masa manfaat tahun, tarif garis lurus, tarif saldo menurun)
KELOMPOK = OrderedDict([
    (("bukan_bangunan", "1"), (4, Fraction(1, 4), Fraction(1, 2))),
    (("bukan_bangunan", "2"), (8, Fraction(1, 8), Fraction(1, 4))),
    (("bukan_bangunan", "3"), (16, Fraction(1, 16), Fraction(1, 8))),
    (("bukan_bangunan", "4"), (20, Fraction(1, 20), Fraction(1, 10))),
    (("bangunan", "permanen"), (20, Fraction(1, 20), None)),
    (("bangunan", "tidak_permanen"), (10, Fraction(1, 10), None)),
    (("tak_berwujud", "1"), (4, Fraction(1, 4), Fraction(1, 2))),
    (("tak_berwujud", "2"), (8, Fraction(1, 8), Fraction(1, 4))),
    (("tak_berwujud", "3"), (16, Fraction(1, 16), Fraction(1, 8))),
    (("tak_berwujud", "4"), (20, Fraction(1, 20), Fraction(1, 10))),
])
GROUP_LABEL = OrderedDict([
    (("bukan_bangunan", "1"), "Harta berwujud bukan bangunan - Kelompok 1"),
    (("bukan_bangunan", "2"), "Harta berwujud bukan bangunan - Kelompok 2"),
    (("bukan_bangunan", "3"), "Harta berwujud bukan bangunan - Kelompok 3"),
    (("bukan_bangunan", "4"), "Harta berwujud bukan bangunan - Kelompok 4"),
    (("bangunan", "permanen"), "Bangunan permanen"),
    (("bangunan", "tidak_permanen"), "Bangunan tidak permanen"),
    (("tak_berwujud", "1"), "Harta tak berwujud - Kelompok 1"),
    (("tak_berwujud", "2"), "Harta tak berwujud - Kelompok 2"),
    (("tak_berwujud", "3"), "Harta tak berwujud - Kelompok 3"),
    (("tak_berwujud", "4"), "Harta tak berwujud - Kelompok 4"),
])
HEADERS = OrderedDict([
    ("kode", ("kode", "kode_aset", "kode_harta", "no_aset", "id", "code", "asset_id")),
    ("nama", ("nama", "nama_aset", "nama_harta", "keterangan", "uraian", "name", "asset", "description")),
    ("jenis", ("jenis", "jenis_harta", "tipe", "type", "category")),
    ("kelompok", ("kelompok", "kelompok_harta", "golongan", "group", "class")),
    ("tanggal_perolehan", ("tanggal_perolehan", "tgl_perolehan", "bulan_perolehan", "perolehan", "tanggal_beli",
                           "tanggal", "acquired", "acquisition_date", "date")),
    ("harga_perolehan", ("harga_perolehan", "nilai_perolehan", "harga", "biaya_perolehan", "cost",
                         "acquisition_cost")),
    ("metode", ("metode", "metode_fiskal", "metode_penyusutan", "method")),
    ("mulai", ("mulai", "mulai_penyusutan", "bulan_mulai", "start")),
    ("masa_manfaat", ("masa_manfaat", "umur", "useful_life")),
    ("tanggal_jual", ("tanggal_jual", "tgl_jual", "tanggal_pengalihan", "tanggal_dijual", "disposed", "sold")),
    ("harga_jual", ("harga_jual", "nilai_jual", "penggantian", "proceeds", "sale_price")),
    ("komersial", ("komersial", "penyusutan_komersial", "susut_komersial", "commercial", "book_depreciation")),
])
BOM = chr(0xFEFF)
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "mei": 5, "may": 5, "jun": 6, "jul": 7, "agu": 8, "agt": 8,
          "aug": 8, "sep": 9, "okt": 10, "oct": 10, "nov": 11, "des": 12, "dec": 12}
HINTS = [
    (re.compile(r"\b(mobil|truk|truck|bus|minibus|pick ?up|pikap|container|kontainer)\b", re.I), "2",
     "mobil, truk, bus dan kontainer"),
    (re.compile(r"\b(ac|air conditioner|pendingin ruangan)\b", re.I), "2", "alat pengatur udara (AC)"),
    (re.compile(r"\b(sepeda motor|motor|sepeda|laptop|notebook|komputer|pc|printer|scanner|telepon|"
                r"ponsel|handphone|hp|fotokopi|mesin hitung)\b", re.I), "1",
     "sepeda motor, mesin kantor, komputer dan alat komunikasi"),
]


# ------------------------------------------------------------------ parsing helpers

def norm_header(h):
    return re.sub(r"[^a-z0-9]+", "_", (h or "").strip().lower().lstrip(BOM)).strip("_")


def parse_rupiah(text):
    s = (text or "").strip()
    if not s:
        return None
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = re.sub(r"(?i)rp\.?|idr|[\s()\-]", "", s)
    if not s:
        return None
    if re.match(r"^\d{1,3}(\.\d{3})+(,\d{1,2})?$", s) or re.match(r"^\d+,\d{1,2}$", s):
        whole, _, frac = s.replace(".", "").partition(",")
    elif re.match(r"^\d{1,3}(,\d{3})+(\.\d{1,2})?$", s):
        whole, _, frac = s.replace(",", "").partition(".")
    elif re.match(r"^\d+(\.\d{1,2})?$", s):
        whole, _, frac = s.partition(".")
    else:
        raise ValueError(text)
    if frac and int(frac):
        raise ValueError(text)
    v = int(whole)
    return -v if neg else v


def parse_month(text):
    """Return (year, month) from 2023-07, 2023-07-15, 15/07/2023, 07/2023, Jul 2023 or Juli 2023."""
    s = (text or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})(?:-(\d{1,2}))?$", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        m = re.match(r"^(?:(\d{1,2})[/.-])?(\d{1,2})[/.-](\d{4})$", s)
        if m:
            y, mo = int(m.group(3)), int(m.group(2))
        else:
            m = re.match(r"^(?:\d{1,2}\s+)?([A-Za-z]+)\s+(\d{4})$", s)
            if not m or m.group(1)[:3].lower() not in MONTHS:
                raise ValueError(text)
            y, mo = int(m.group(2)), MONTHS[m.group(1)[:3].lower()]
    if not 1 <= mo <= 12 or not 1900 <= y <= 2200:
        raise ValueError(text)
    return (y, mo)


def mtext(ym):
    return "%02d/%d" % (ym[1], ym[0])


def midx(ym):
    return ym[0] * 12 + ym[1] - 1


def parse_jenis_kelompok(jenis, kelompok):
    j = re.sub(r"[^a-z]+", "_", (jenis or "").lower()).strip("_")
    k = re.sub(r"[^a-z0-9]+", "_", (kelompok or "").lower()).strip("_")
    k = re.sub(r"^(kelompok|kel|k|golongan|gol)_?", "", k)
    k = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}.get(k, k)
    if k in ("non_permanen", "nonpermanen", "semi_permanen", "tidakpermanen"):
        k = "tidak_permanen"
    if j in ("", "harta", "berwujud", "harta_berwujud", "bukan_bangunan", "harta_berwujud_bukan_bangunan",
             "tangible", "aset_tetap"):
        j = ""
    elif j.startswith("bangunan") or j in ("gedung", "building"):
        j = "bangunan"
    elif j in ("tak_berwujud", "tidak_berwujud", "harta_tak_berwujud", "intangible", "amortisasi"):
        j = "tak_berwujud"
    elif j in ("tanah", "land", "hak_atas_tanah"):
        j = "tanah"
    else:
        return None, None
    if k == "tanah":
        return "tanah", ""
    if not j:
        j = "bangunan" if k in ("permanen", "tidak_permanen") else "bukan_bangunan"
    return j, k


def parse_metode(text):
    s = re.sub(r"[^a-z]", "", (text or "").lower())
    if s in ("", "gl", "garislurus", "sl", "straightline", "lurus"):
        return "GL"
    if s in ("sm", "saldomenurun", "db", "decliningbalance", "menurun", "ddb"):
        return "SM"
    return None


# ------------------------------------------------------------------ calculation

def rround(fr):
    """Round a Fraction of Rupiah half up to an integer."""
    return int((fr * 2 + 1) // 2) if fr >= 0 else -int((-fr * 2 + 1) // 2)


def schedule(cost, start, years, rate, method, last_year, dispose=None):
    """Yearly rows from the start month until last_year (or the end of the useful life / disposal)."""
    end = midx(start) + years * 12 - 1
    stop = midx(dispose) - 1 if dispose else None
    rows = []
    bv = cost
    y = start[0]
    while y <= last_year and bv > 0:
        first = max(midx(start), y * 12)
        last = min(end, y * 12 + 11)
        if stop is not None:
            last = min(last, stop)
        months = max(0, last - first + 1)
        ends_here = end <= y * 12 + 11 and (stop is None or stop >= end)
        if months == 0:
            dep = 0
        elif ends_here:
            dep = bv
        elif method == "GL":
            dep = min(bv, rround(Fraction(cost) * rate * months / 12))
        else:
            dep = min(bv, rround(Fraction(bv) * rate * months / 12))
        rows.append({"tahun": y, "bulan": months, "awal": bv, "penyusutan": dep, "akhir": bv - dep})
        bv -= dep
        if dispose and y >= dispose[0]:
            break
        y += 1
    return rows


class Report(object):
    def __init__(self):
        self.items = []

    def add(self, kind, severity, kode, title, detail=""):
        self.items.append({"kind": kind, "severity": severity, "kode": kode, "title": title, "detail": detail})


def read_rows(text):
    sample = "\n".join(text.splitlines()[:5])
    delim = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        return None, None
    head = [norm_header(h) for h in rows[0]]
    cols = {}
    for key, names in HEADERS.items():
        for i, h in enumerate(head):
            if h in names and key not in cols:
                cols[key] = i
    if not all(k in cols for k in ("kelompok", "tanggal_perolehan", "harga_perolehan")):
        return None, head
    out = []
    for n, r in enumerate(rows[1:], 2):
        rec = {"baris": n}
        for key, i in cols.items():
            rec[key] = r[i].strip() if i < len(r) else ""
        if (rec.get("nama", "").strip().lower() in ("jumlah", "total", "subtotal")
                or rec.get("kode", "").strip().lower() in ("jumlah", "total")):
            rec["jumlah"] = True
        out.append(rec)
    return out, head


def analyze(records, tahun):
    rep = Report()
    assets = []
    seen = {}
    for rec in [r for r in records if r.get("jumlah")]:
        for col, label in (("harga_perolehan", "harga perolehan"), ("komersial", "penyusutan komersial")):
            try:
                stated = parse_rupiah(rec.get(col))
                parts = [parse_rupiah(r.get(col)) for r in records if not r.get("jumlah")]
            except ValueError:
                continue
            total = sum(x for x in parts if x)
            if stated is not None and stated != total:
                rep.add("baris_jumlah", "warning", "baris %d" % rec["baris"],
                        "Baris jumlah %s Rp %s, jumlah baris-baris di atasnya Rp %s" % (label, rp(stated), rp(total)),
                        "Ada baris yang hilang, ganda, atau salah ketik.")
    records = [r for r in records if not r.get("jumlah")]
    for rec in records:
        kode = rec.get("kode") or "baris %d" % rec["baris"]
        nama = rec.get("nama") or kode
        a = {"kode": kode, "nama": nama, "baris": rec["baris"]}
        if kode in seen:
            rep.add("kode_ganda", "error", kode, "Kode %s dipakai dua kali (baris %d dan %d)" % (
                kode, seen[kode], rec["baris"]), "Beri setiap harta kode sendiri; baris kedua tetap dihitung.")
        seen.setdefault(kode, rec["baris"])
        jenis, kel = parse_jenis_kelompok(rec.get("jenis"), rec.get("kelompok"))
        if jenis is None or (jenis != "tanah" and (jenis, kel) not in KELOMPOK):
            rep.add("kelompok", "error", kode, "%s: jenis/kelompok tidak dikenal (%s / %s)" % (
                nama, rec.get("jenis") or "-", rec.get("kelompok") or "-"),
                    "Kelompok harta bukan bangunan 1-4, bangunan permanen atau tidak permanen, harta tak "
                    "berwujud 1-4, atau tanah.")
            continue
        try:
            cost = parse_rupiah(rec.get("harga_perolehan"))
        except ValueError:
            cost = None
        if not cost or cost <= 0:
            rep.add("harga", "error", kode, "%s: harga perolehan tidak terbaca atau tidak positif (%s)" % (
                nama, rec.get("harga_perolehan") or "kosong"), "Tulis dalam Rupiah tanpa sen, misalnya 150000000.")
            continue
        try:
            acq = parse_month(rec.get("tanggal_perolehan"))
            start = parse_month(rec.get("mulai")) if rec.get("mulai") else acq
            sold = parse_month(rec.get("tanggal_jual")) if rec.get("tanggal_jual") else None
        except ValueError as e:
            rep.add("tanggal", "error", kode, "%s: tanggal tidak terbaca (%s)" % (nama, e.args[0]),
                    "Pakai 2023-07, 2023-07-15, 15/07/2023 atau Juli 2023.")
            continue
        if acq is None:
            rep.add("tanggal", "error", kode, "%s: tanggal perolehan kosong" % nama, "")
            continue
        a.update({"jenis": jenis, "kelompok": kel, "harga": cost, "perolehan": acq, "mulai": start,
                  "jual": sold, "harga_jual": None, "komersial": None})
        if rec.get("harga_jual"):
            try:
                a["harga_jual"] = parse_rupiah(rec["harga_jual"])
            except ValueError:
                rep.add("harga_jual", "error", kode, "%s: harga jual tidak terbaca (%s)" % (nama, rec["harga_jual"]),
                        "")
        if rec.get("komersial"):
            try:
                a["komersial"] = parse_rupiah(rec["komersial"])
            except ValueError:
                rep.add("komersial", "warning", kode, "%s: penyusutan komersial tidak terbaca (%s)" % (
                    nama, rec["komersial"]), "Koreksi fiskal untuk harta ini tidak dihitung.")
        if acq[0] > tahun:
            rep.add("belum_diperoleh", "info", kode, "%s diperoleh %s, setelah tahun pajak %d; tidak dihitung" % (
                nama, mtext(acq), tahun))
            continue
        if sold and midx(sold) < midx(acq):
            rep.add("jual_sebelum_beli", "error", kode, "%s: tanggal jual %s sebelum tanggal perolehan %s" % (
                nama, mtext(sold), mtext(acq)), "")
            continue
        if sold and sold[0] < tahun:
            rep.add("sudah_dijual", "info", kode, "%s sudah dialihkan %s; tidak masuk daftar %d" % (
                nama, mtext(sold), tahun))
            continue
        if sold and a["harga_jual"] is None:
            rep.add("harga_jual_kosong", "warning", kode, "%s dialihkan %s tanpa harga jual" % (nama, mtext(sold)),
                    "Laba/rugi pengalihan dihitung dengan harga jual 0. Isi harga jual atau penggantian asuransi.")
            a["harga_jual"] = 0
        if jenis == "tanah":
            a.update({"metode": "-", "rows": [], "awal": cost, "susut": 0, "akhir": cost, "masa": None})
            if a["komersial"]:
                rep.add("tanah_disusutkan", "warning", kode, "%s: tanah disusutkan secara komersial (Rp %s)" % (
                    nama, rp(a["komersial"])), "Tanah tidak disusutkan secara fiskal; seluruhnya koreksi positif.")
            assets.append(a)
            continue
        metode = parse_metode(rec.get("metode"))
        if metode is None:
            rep.add("metode", "error", kode, "%s: metode tidak dikenal (%s)" % (nama, rec.get("metode")),
                    "Pakai GL (garis lurus) atau SM (saldo menurun). Dihitung dengan garis lurus.")
            metode = "GL"
        years, gl, sm = KELOMPOK[(jenis, kel)]
        if jenis == "bangunan" and metode == "SM":
            rep.add("bangunan_sm", "error", kode, "%s: bangunan hanya boleh disusutkan dengan garis lurus" % nama,
                    "Pasal 11 ayat (1) UU PPh. Dihitung dengan garis lurus.")
            metode = "GL"
        rate = gl if metode == "GL" else sm
        if rec.get("masa_manfaat"):
            try:
                mm = int(re.sub(r"[^0-9]", "", rec["masa_manfaat"]))
            except ValueError:
                mm = 0
            if (jenis, kel) == ("bangunan", "permanen") and mm > 20:
                years, rate = mm, Fraction(1, mm)
                rep.add("masa_manfaat", "info", kode, "%s: bangunan permanen dengan masa manfaat %d tahun" % (
                    nama, mm), "Dipakai masa manfaat sebenarnya (lebih dari 20 tahun) sesuai pembukuan; pastikan "
                               "pilihan ini dipakai taat asas.")
            elif mm and mm != years:
                rep.add("masa_manfaat", "warning", kode, "%s: masa manfaat %d tahun diabaikan" % (nama, mm),
                        "Untuk kelompok ini masa manfaat fiskal %d tahun." % years)
        if start != acq and midx(start) < midx(acq):
            rep.add("mulai", "error", kode, "%s: bulan mulai %s sebelum perolehan %s" % (nama, mtext(start),
                                                                                       mtext(acq)), "")
            start = acq
        rows = schedule(cost, start, years, rate, metode, tahun, sold)
        this = [r for r in rows if r["tahun"] == tahun]
        prev = [r for r in rows if r["tahun"] < tahun]
        awal = prev[-1]["akhir"] if prev else cost
        if start[0] > tahun:
            rep.add("belum_mulai", "info", kode, "%s: penyusutan baru mulai %s" % (nama, mtext(start)))
        a.update({"metode": metode, "masa": years, "tarif": str(rate), "rows": rows, "awal": awal,
                  "susut": this[0]["penyusutan"] if this else 0, "bulan": this[0]["bulan"] if this else 0})
        a["akhir"] = a["awal"] - a["susut"]
        if not this and awal == 0:
            a["habis"] = True
        if jenis == "bukan_bangunan":
            for rx, want, what in HINTS:
                if rx.search(nama) and kel != want:
                    rep.add("kelompok_hint", "info", kode, "%s ada di Kelompok %s; %s biasanya Kelompok %s" % (
                        nama, kel, what, want), "Periksa lampiran PMK 72/2023 untuk jenis harta ini.")
                    break
        assets.append(a)
    for a in assets:
        if a.get("jual") and a["jual"][0] == tahun:
            a["sisa_saat_jual"] = a["akhir"]
            a["laba_rugi"] = (a["harga_jual"] or 0) - a["akhir"]
            a["akhir"] = 0
        if a.get("komersial") is not None:
            a["koreksi"] = a["komersial"] - a["susut"]
    return assets, rep


def rp(n):
    s = "{:,}".format(abs(int(n))).replace(",", ".")
    return ("-" if n < 0 else "") + s


def summarize(assets, tahun):
    groups = OrderedDict()
    for key in list(GROUP_LABEL) + [("tanah", "")]:
        members = [a for a in assets if (a["jenis"], a["kelompok"]) == key]
        if members:
            label = GROUP_LABEL.get(key, "Tanah (tidak disusutkan)")
            groups[label] = members
    tot = {"harga": 0, "awal": 0, "penyusutan": 0, "amortisasi": 0, "akhir": 0, "laba": 0, "rugi": 0,
           "komersial": 0, "fiskal_dibanding": 0}
    for a in assets:
        if a["jenis"] == "tanah":
            continue
        tot["harga"] += a["harga"]
        tot["awal"] += a["awal"]
        tot["akhir"] += a["akhir"]
        tot["amortisasi" if a["jenis"] == "tak_berwujud" else "penyusutan"] += a["susut"]
        if "laba_rugi" in a:
            tot["laba" if a["laba_rugi"] >= 0 else "rugi"] += abs(a["laba_rugi"])
        if a.get("komersial") is not None:
            tot["komersial"] += a["komersial"]
            tot["fiskal_dibanding"] += a["susut"]
    for a in assets:
        if a["jenis"] == "tanah" and "laba_rugi" in a:
            tot["laba" if a["laba_rugi"] >= 0 else "rugi"] += abs(a["laba_rugi"])
        if a["jenis"] == "tanah" and a.get("komersial"):
            tot["komersial"] += a["komersial"]
    tot["koreksi"] = tot["komersial"] - tot["fiskal_dibanding"]
    return groups, tot


def to_markdown(assets, rep, tahun, jadwal=None):
    groups, tot = summarize(assets, tahun)
    errs = [f for f in rep.items if f["severity"] == "error"]
    warns = [f for f in rep.items if f["severity"] == "warning"]
    out = ["# Penyusutan dan amortisasi fiskal tahun pajak %d" % tahun, ""]
    line = "**Ringkasan:** %d harta; penyusutan fiskal Rp %s, amortisasi fiskal Rp %s" % (
        len(assets), rp(tot["penyusutan"]), rp(tot["amortisasi"]))
    if tot["laba"]:
        line += "; laba pengalihan Rp %s" % rp(tot["laba"])
    if tot["rugi"]:
        line += "; rugi pengalihan Rp %s" % rp(tot["rugi"])
    if tot["komersial"]:
        line += "; koreksi fiskal %s Rp %s" % ("positif" if tot["koreksi"] >= 0 else "negatif", rp(abs(tot["koreksi"])))
    out += [line + ".", ""]
    if errs or warns:
        out.append("**Perlu diperbaiki:** %d kesalahan, %d peringatan." % (len(errs), len(warns)))
        out.append("")
    if rep.items:
        out += ["## Temuan", ""]
        order = {"error": 0, "warning": 1, "info": 2}
        label = {"error": "kesalahan", "warning": "peringatan", "info": "info"}
        for f in sorted(rep.items, key=lambda f: order[f["severity"]]):
            out.append("- **%s** - %s%s" % (label[f["severity"]], f["title"], (". " + f["detail"]) if f["detail"]
                                            else ""))
        out.append("")
    out += ["## Daftar penyusutan dan amortisasi fiskal", "",
            "| Kode | Nama harta | Bulan/tahun perolehan | Harga perolehan | Metode | Sisa buku awal | "
            "Penyusutan fiskal %d | Sisa buku akhir | Komersial | Koreksi |" % tahun,
            "|---|---|---|---:|---|---:|---:|---:|---:|---:|"]
    for label, members in groups.items():
        out.append("| | **%s** | | | | | | | | |" % label)
        sub = [0, 0, 0, 0]
        for a in members:
            note = ""
            if a.get("habis"):
                note = " (sudah habis disusutkan)"
            elif a.get("bulan") and a["bulan"] < 12 and a["jenis"] != "tanah":
                note = " (%d bulan)" % a["bulan"]
            if "laba_rugi" in a:
                note += " (dialihkan %s)" % mtext(a["jual"])
            out.append("| %s | %s%s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                a["kode"], a["nama"].replace("|", "/"), note, mtext(a["perolehan"]), rp(a["harga"]), a["metode"],
                rp(a["awal"]), rp(a["susut"]), rp(a["akhir"]),
                rp(a["komersial"]) if a.get("komersial") is not None else "-",
                rp(a["koreksi"]) if "koreksi" in a else "-"))
            sub[0] += a["harga"]
            sub[1] += a["awal"]
            sub[2] += a["susut"]
            sub[3] += a["akhir"]
        out.append("| | Jumlah | | %s | | %s | %s | %s | | |" % tuple(rp(x) for x in sub))
    out.append("")
    sold = [a for a in assets if "laba_rugi" in a]
    if sold:
        out += ["## Pengalihan harta tahun %d" % tahun, "",
                "| Kode | Nama harta | Dialihkan | Harga jual | Sisa buku saat dialihkan | Laba (rugi) |",
                "|---|---|---|---:|---:|---:|"]
        for a in sold:
            out.append("| %s | %s | %s | %s | %s | %s |" % (a["kode"], a["nama"], mtext(a["jual"]),
                                                          rp(a["harga_jual"] or 0), rp(a["sisa_saat_jual"]),
                                                          rp(a["laba_rugi"])))
        out += ["", "Laba dicatat sebagai penghasilan dan rugi sebagai biaya pada tahun pengalihan (Pasal 11 ayat "
                    "(7) UU PPh).", ""]
    if tot["komersial"]:
        out += ["## Koreksi fiskal", "",
                "| | Rupiah |", "|---|---:|",
                "| Penyusutan/amortisasi komersial | %s |" % rp(tot["komersial"]),
                "| Penyusutan/amortisasi fiskal (harta yang sama) | %s |" % rp(tot["fiskal_dibanding"]),
                "| Koreksi fiskal %s | %s |" % ("positif" if tot["koreksi"] >= 0 else "negatif",
                                               rp(abs(tot["koreksi"]))), ""]
    if jadwal:
        for a in assets:
            if a["kode"] == jadwal and a.get("rows"):
                out += ["## Jadwal %s - %s" % (a["kode"], a["nama"]), "",
                        "%s, harga perolehan Rp %s, %s, masa manfaat %d tahun, tarif %s, mulai %s." % (
                            GROUP_LABEL[(a["jenis"], a["kelompok"])], rp(a["harga"]),
                            "garis lurus" if a["metode"] == "GL" else "saldo menurun", a["masa"],
                            pct(a["tarif"]), mtext(a["mulai"])), "",
                        "| Tahun | Bulan | Sisa buku awal | Penyusutan | Sisa buku akhir |", "|---|---:|---:|---:|---:|"]
                for r in a["rows"]:
                    out.append("| %d | %d | %s | %s | %s |" % (r["tahun"], r["bulan"], rp(r["awal"]),
                                                             rp(r["penyusutan"]), rp(r["akhir"])))
                out.append("")
    return "\n".join(out)


def pct(fr):
    f = Fraction(fr) * 100
    return ("%g%%" % float(f)).replace(".", ",")


def write_csv(path, assets, tahun):
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Kelompok", "Kode", "Nama harta", "Bulan/tahun perolehan", "Harga perolehan",
                    "Sisa buku awal tahun", "Metode fiskal", "Penyusutan/amortisasi fiskal %d" % tahun,
                    "Sisa buku akhir tahun", "Penyusutan komersial", "Koreksi fiskal", "Keterangan"])
        groups, _ = summarize(assets, tahun)
        for label, members in groups.items():
            for a in members:
                ket = "dialihkan %s, laba(rugi) %d" % (mtext(a["jual"]), a["laba_rugi"]) if "laba_rugi" in a else ""
                w.writerow([label, a["kode"], a["nama"], mtext(a["perolehan"]), a["harga"], a["awal"], a["metode"],
                            a["susut"], a["akhir"], "" if a.get("komersial") is None else a["komersial"],
                            a.get("koreksi", ""), ket])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Penyusutan dan amortisasi fiskal (UU PPh Pasal 11 dan 11A).")
    ap.add_argument("csv_file")
    ap.add_argument("--tahun", type=int, required=True, help="tahun pajak, misalnya 2025")
    ap.add_argument("--jadwal", help="tampilkan jadwal lengkap untuk kode harta ini")
    ap.add_argument("--csv", dest="csv_out", help="tulis daftar penyusutan ke berkas CSV (titik koma)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        with open(args.csv_file, "rb") as fh:
            text = fh.read().decode("utf-8-sig", "replace").replace("\r", "")
    except (IOError, OSError) as e:
        print("Tidak bisa membaca %s: %s" % (args.csv_file, e))
        return 2
    records, head = read_rows(text)
    if records is None:
        print("%s bukan daftar aset yang dikenali. Perlu kolom kelompok, tanggal_perolehan dan harga_perolehan "
              "(kolom yang ditemukan: %s)." % (os.path.basename(args.csv_file), ", ".join(head or []) or "tidak ada"))
        return 2
    assets, rep = analyze(records, args.tahun)
    if args.jadwal and not any(a["kode"] == args.jadwal for a in assets):
        rep.add("jadwal", "warning", args.jadwal, "Kode %s tidak ada di daftar yang dihitung" % args.jadwal)
    if args.csv_out:
        write_csv(args.csv_out, assets, args.tahun)
    if args.json:
        groups, tot = summarize(assets, args.tahun)
        clean = []
        for a in assets:
            b = dict(a)
            for k in ("perolehan", "mulai", "jual"):
                if b.get(k):
                    b[k] = "%d-%02d" % b[k]
            clean.append(b)
        print(json.dumps({"tahun": args.tahun, "total": tot, "harta": clean, "temuan": rep.items}, indent=2))
    else:
        print(to_markdown(assets, rep, args.tahun, args.jadwal))
        if args.csv_out:
            print("\nDaftar ditulis ke %s." % args.csv_out)
    return 1 if any(f["severity"] in ("error", "warning") for f in rep.items) else 0


if __name__ == "__main__":
    sys.exit(main())
