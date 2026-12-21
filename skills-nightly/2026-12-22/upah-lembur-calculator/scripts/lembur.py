#!/usr/bin/env python3
"""Upah lembur (overtime pay) calculator and checker for Indonesia, PP 35/2021.

Reads an attendance CSV (clock-in / clock-out per employee per day) and an
employee CSV (wages, 5- or 6-day week, overtime already paid), works out the
overtime hours per day with the legal multipliers, the pay due, and flags
breaches of the daily and weekly limits, missing written orders and underpaid
overtime.

Standard library only. No network. Writes only to stdout.
Exit codes: 0 = no problems, 1 = problems to fix, 2 = input not readable.
"""
import argparse
import csv
import datetime as dt
import io
import json
import re
import sys
from fractions import Fraction

MULT = {"rb": 1000, "ribu": 1000, "k": 1000, "jt": 1000000, "juta": 1000000, "m": 1000000000}

EMP_COLUMNS = {
    "name": ("nama", "name", "karyawan", "employee", "nama_karyawan"),
    "basic": ("gaji_pokok", "upah_pokok", "basic", "basic_salary", "pokok"),
    "fixed": ("tunjangan_tetap", "fixed_allowance", "tunj_tetap"),
    "variable": ("tunjangan_tidak_tetap", "variable_allowance", "tunj_tidak_tetap"),
    "daily": ("upah_harian", "daily_wage", "gaji_harian"),
    "workdays": ("hari_kerja", "workdays", "pola_kerja", "days_per_week"),
    "short_day": ("hari_terpendek", "short_day", "shortest_day"),
    "paid": ("lembur_dibayar", "ot_paid", "overtime_paid", "lembur_dibayarkan"),
}
ATT_COLUMNS = {
    "name": EMP_COLUMNS["name"],
    "date": ("tanggal", "date", "tgl"),
    "in": ("masuk", "jam_masuk", "clock_in", "in", "check_in", "checkin"),
    "out": ("pulang", "keluar", "jam_pulang", "jam_keluar", "clock_out", "out", "check_out", "checkout"),
    "break": ("istirahat", "istirahat_menit", "break", "break_minutes", "break_min"),
    "day_type": ("jenis_hari", "day_type", "jenis"),
    "order": ("spl", "perintah_lembur", "surat_perintah_lembur", "overtime_order", "order", "persetujuan"),
}

DAYS_ID = ["senin", "selasa", "rabu", "kamis", "jumat", "sabtu", "minggu"]
DAYS_EN = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_LABEL = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]

# Overtime tiers: list of (cumulative minutes upper bound, multiplier). The last
# tier is open-ended; minutes past `table_end` are paid at the last multiplier
# and flagged because the regulation's table stops there.
TIERS = {
    "workday": ([(60, Fraction(3, 2)), (None, Fraction(2))], None),
    "rest6": ([(420, Fraction(2)), (480, Fraction(3)), (None, Fraction(4))], 660),
    "rest6_short": ([(300, Fraction(2)), (360, Fraction(3)), (None, Fraction(4))], 540),
    "rest5": ([(480, Fraction(2)), (540, Fraction(3)), (None, Fraction(4))], 720),
}
DAILY_CAP_MIN = 4 * 60
WEEKLY_CAP_MIN = 18 * 60
MEAL_MIN = 4 * 60


class InputError(Exception):
    pass


# ---------------------------------------------------------------- parsing

def parse_money(text):
    s = str(text).strip().lower().replace("rp", "").replace("idr", "").replace(" ", "")
    if s in ("", "-"):
        return 0
    m = re.match(r"^([\d.,]+)([a-z]*)$", s)
    if not m:
        raise InputError("bukan nominal rupiah: %r" % text)
    num, unit = m.group(1), m.group(2)
    if unit and unit not in MULT:
        raise InputError("satuan %r tidak dikenal di %r (pakai rb, jt)" % (unit, text))
    if unit:
        return int(round(float(num.replace(",", ".")) * MULT[unit]))
    if "," in num and "." in num:
        num = num.replace(".", "").replace(",", ".") if num.rfind(",") > num.rfind(".") else num.replace(",", "")
    elif num.count(".") > 1 or ("." in num and len(num.split(".")[-1]) == 3):
        num = num.replace(".", "")
    elif num.count(",") > 1 or ("," in num and len(num.split(",")[-1]) == 3):
        num = num.replace(",", "")
    else:
        num = num.replace(",", ".")
    return int(round(float(num)))


def parse_date(text):
    s = str(text or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise InputError("tanggal %r: pakai YYYY-MM-DD atau DD/MM/YYYY" % text)


def parse_time(text):
    """Return minutes after midnight, or None when empty. Accepts 08:00, 8.00,
    0800, 17:30:00 and a full timestamp '2027-01-04 17:30'."""
    s = str(text or "").strip()
    if not s or s in ("-", "--", "--:--"):
        return None
    if " " in s or "T" in s:
        s = re.split(r"[ T]", s)[-1]
    m = re.match(r"^(\d{1,2})[:.](\d{2})(?:[:.]\d{2})?$", s) or re.match(r"^(\d{2})(\d{2})$", s)
    if not m:
        raise InputError("jam %r: pakai HH:MM" % text)
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 24 or mi > 59 or (h == 24 and mi):
        raise InputError("jam %r tidak valid" % text)
    return h * 60 + mi


def parse_weekday(text, default):
    s = str(text or "").strip().lower().replace("'", "")
    if not s:
        return default
    for i, (a, b) in enumerate(zip(DAYS_ID, DAYS_EN)):
        if s in (a, b, a[:3], b[:3]):
            return i
    raise InputError("hari %r tidak dikenal (pakai senin..minggu)" % text)


def norm_key(f):
    return re.sub(r"[^a-z0-9]+", "_", (f or "").strip().lower()).strip("_")


def read_csv(path, columns, required, label):
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        raise InputError("tidak bisa membaca %s: %s" % (path, e.strerror or e))
    if not text.strip():
        raise InputError("%s kosong" % path)
    first = text.splitlines()[0]
    delim = max(";,\t", key=first.count)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    lookup = {}
    for f in reader.fieldnames or []:
        key = norm_key(f)
        for canon, names in columns.items():
            if key in names and canon not in lookup:
                lookup[canon] = f
    missing = [c for c in required if c not in lookup]
    if missing:
        raise InputError("%s (%s) butuh kolom %s; kolom yang ada: %s" % (
            path, label, ", ".join(columns[c][0] for c in missing), ", ".join(reader.fieldnames or [])))
    rows = []
    for n, raw in enumerate(reader, start=2):
        if not any((v or "").strip() for v in raw.values() if isinstance(v, str)):
            continue
        row = {canon: (raw.get(col) or "").strip() for canon, col in lookup.items()}
        row["_line"] = n
        rows.append(row)
    return rows


def read_holidays(path):
    out = {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise InputError("tidak bisa membaca %s: %s" % (path, e.strerror or e))
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[;,\t]", line, maxsplit=1)
        try:
            d = parse_date(parts[0])
        except InputError:
            if norm_key(parts[0]) in ("tanggal", "date", "tgl"):
                continue
            raise
        out[d] = parts[1].strip() if len(parts) > 1 else "libur resmi"
    return out


def name_key(s):
    return re.sub(r"\s+", " ", s.strip().lower())


# ---------------------------------------------------------------- rules

def employee(row):
    name = row.get("name", "")
    if not name:
        raise InputError("baris %d file karyawan: nama kosong" % row["_line"])
    wd = (row.get("workdays") or "5").strip().lower()
    wd = re.sub(r"[^0-9]", "", wd) or "5"
    if wd not in ("5", "6"):
        raise InputError("%s: hari_kerja %r, isi 5 atau 6" % (name, row.get("workdays")))
    workdays = int(wd)
    basic = parse_money(row.get("basic", ""))
    fixed = parse_money(row.get("fixed", ""))
    variable = parse_money(row.get("variable", ""))
    daily = parse_money(row.get("daily", ""))
    notes = []
    if daily and not basic:
        factor = 25 if workdays == 6 else 21
        monthly = daily * factor
        base = monthly
        basis = "upah harian %s x %d" % (rupiah(daily), factor)
        total = monthly
    else:
        total = basic + fixed + variable
        base = basic + fixed
        basis = "gaji pokok + tunjangan tetap"
        if variable and Fraction(base) < Fraction(3, 4) * total:
            base = round_half_up(Fraction(3, 4) * total)
            basis = "75% dari seluruh upah (pokok + tetap di bawah 75%)"
            notes.append("Gaji pokok + tunjangan tetap (%s) kurang dari 75%% dari seluruh upah (%s), "
                         "jadi dasar lembur = 75%% x %s = %s." % (
                             rupiah(basic + fixed), rupiah(total), rupiah(total), rupiah(base)))
    if base <= 0:
        raise InputError("%s: isi gaji_pokok (atau upah_harian)" % name)
    short = parse_weekday(row.get("short_day"), 5) if workdays == 6 else None
    paid_raw = row.get("paid", "")
    return {
        "name": name,
        "workdays": workdays,
        "short_day": short,
        "total_wage": total,
        "base": base,
        "basis": basis,
        "hourly": Fraction(base, 173),
        "paid": parse_money(paid_raw) if paid_raw.strip() else None,
        "notes": notes,
    }


def normal_minutes(emp, weekday):
    if emp["workdays"] == 5:
        return 480
    return 300 if weekday == emp["short_day"] else 420


def classify(emp, date, holidays, override):
    """Return (kind, label) where kind is 'workday', 'rest', 'holiday' or
    'holiday_short'."""
    wd = date.weekday()
    rest_days = (5, 6) if emp["workdays"] == 5 else (6,)
    o = norm_key(override)
    if o:
        if o in ("kerja", "hari_kerja", "workday", "biasa"):
            return "workday", "hari kerja"
        if o in ("libur_nasional", "libur_resmi", "tanggal_merah", "merah", "holiday", "public_holiday", "nasional"):
            if emp["workdays"] == 6 and wd == emp["short_day"]:
                return "holiday_short", "libur resmi di hari kerja terpendek"
            return "holiday", "libur resmi"
        if o in ("libur", "istirahat", "istirahat_mingguan", "off", "rest", "rest_day", "minggu"):
            return "rest", "istirahat mingguan"
        if o in ("cuti_bersama", "cuti"):
            return "workday", "cuti bersama (dihitung hari kerja)"
        raise InputError("jenis_hari %r tidak dikenal (kerja, libur, libur_nasional)" % override)
    if date in holidays:
        if emp["workdays"] == 6 and wd == emp["short_day"]:
            return "holiday_short", "libur resmi (%s), hari kerja terpendek" % holidays[date]
        return "holiday", "libur resmi (%s)" % holidays[date]
    if wd in rest_days:
        return "rest", "istirahat mingguan"
    return "workday", "hari kerja"


def tier_key(emp, kind):
    if kind == "workday":
        return "workday"
    if emp["workdays"] == 5:
        return "rest5"
    return "rest6_short" if kind == "holiday_short" else "rest6"


def split_tiers(minutes, key):
    tiers, table_end = TIERS[key]
    parts = []
    prev = 0
    for upper, mult in tiers:
        hi = minutes if upper is None else min(minutes, upper)
        if hi > prev:
            parts.append((hi - prev, mult))
        if upper is None or minutes <= upper:
            break
        prev = upper
    beyond = max(0, minutes - table_end) if table_end else 0
    return parts, beyond


def round_down(minutes, block):
    if not block:
        return minutes
    return minutes - minutes % block


def is_no(text):
    return norm_key(text) in ("tidak", "no", "n", "t", "tdk", "belum", "0", "false", "tanpa", "none", "tidak_ada")


# ---------------------------------------------------------------- engine

def compute(att_rows, emp_rows, holidays, opts):
    emps = {}
    for r in emp_rows:
        e = employee(r)
        k = name_key(e["name"])
        if k in emps:
            raise InputError("karyawan %r muncul dua kali di file karyawan" % e["name"])
        emps[k] = e
    problems = []      # (severity, employee, text) severity: error | warning | info
    unknown = {}
    days = {}          # (name_key, date) -> dict
    seen_pairs = set()
    for r in att_rows:
        line = r["_line"]
        nk = name_key(r.get("name", ""))
        if not nk:
            problems.append(("warning", "-", "Baris %d absensi: nama kosong, dilewati." % line))
            continue
        if nk not in emps:
            unknown.setdefault(r.get("name"), 0)
            unknown[r.get("name")] += 1
            continue
        emp = emps[nk]
        try:
            date = parse_date(r.get("date"))
            t_in = parse_time(r.get("in"))
            t_out = parse_time(r.get("out"))
        except InputError as e:
            problems.append(("warning", emp["name"], "Baris %d absensi: %s; dilewati." % (line, e)))
            continue
        if t_in is None or t_out is None:
            problems.append(("warning", emp["name"], "%s: jam %s kosong, hari ini tidak dihitung. "
                             "Lengkapi dari data mesin absen." % (date.isoformat(), "pulang" if t_out is None and t_in is not None else "masuk/pulang")))
            continue
        key = (nk, date, t_in, t_out)
        if key in seen_pairs:
            problems.append(("warning", emp["name"], "%s: baris %d duplikat (jam sama), diabaikan." % (date.isoformat(), line)))
            continue
        seen_pairs.add(key)
        span = t_out - t_in
        overnight = False
        if span <= 0:
            span += 24 * 60
            overnight = True
        brk_raw = r.get("break", "")
        if brk_raw.strip():
            try:
                brk = int(float(brk_raw.replace(",", ".")))
            except ValueError:
                problems.append(("warning", emp["name"], "Baris %d: istirahat %r bukan angka menit; dipakai default." % (line, brk_raw)))
                brk = opts["break_default"] if span > 240 else 0
        else:
            brk = opts["break_default"] if span > 240 else 0
        worked = max(0, span - brk)
        d = days.setdefault((nk, date), {"emp": emp, "date": date, "worked": 0, "segments": [], "overnight": False,
                                         "override": "", "no_order": False, "lines": []})
        d["worked"] += worked
        d["segments"].append("%s-%s" % (fmt_hm(t_in), fmt_hm(t_out)))
        d["overnight"] = d["overnight"] or overnight
        d["lines"].append(line)
        if r.get("day_type"):
            d["override"] = r.get("day_type")
        if r.get("order") and is_no(r.get("order")):
            d["no_order"] = True

    for name, n in sorted(unknown.items()):
        problems.append(("error", name, "Ada di absensi (%d baris) tapi tidak ada di file karyawan; lemburnya tidak dihitung." % n))

    results = {}
    for (nk, date), d in sorted(days.items(), key=lambda kv: (kv[1]["emp"]["name"], kv[0][1])):
        emp = d["emp"]
        kind, label = classify(emp, date, holidays, d["override"])
        if len(d["segments"]) > 1:
            label += ", %d shift digabung" % len(d["segments"])
        if kind == "workday":
            ot_raw = max(0, d["worked"] - normal_minutes(emp, date.weekday()))
        else:
            ot_raw = d["worked"]
        ot = round_down(ot_raw, opts["block"])
        parts, beyond = split_tiers(ot, tier_key(emp, kind))
        mult_hours = sum((Fraction(m, 60) * k for m, k in parts), Fraction(0))
        amount = round_half_up(emp["hourly"] * mult_hours)
        rec = {
            "date": date.isoformat(),
            "weekday": DAY_LABEL[date.weekday()],
            "kind": kind,
            "label": label,
            "times": ", ".join(d["segments"]),
            "worked_min": d["worked"],
            "normal_min": normal_minutes(emp, date.weekday()) if kind == "workday" else 0,
            "ot_min": ot,
            "ot_raw_min": ot_raw,
            "tiers": [{"minutes": m, "multiplier": float(k)} for m, k in parts],
            "multiplied_hours": float(mult_hours),
            "amount": amount,
            "flags": [],
            "_mult": mult_hours,
        }
        if kind == "workday" and ot > DAILY_CAP_MIN:
            rec["flags"].append("lebih dari 4 jam lembur di hari kerja")
            problems.append(("error", emp["name"], "%s: lembur %s di hari kerja, batasnya 4 jam per hari." % (date.isoformat(), fmt_dur(ot))))
        if beyond:
            rec["flags"].append("melewati tabel jam lembur hari libur")
            problems.append(("error", emp["name"], "%s: kerja %s di %s; tabel PP 35/2021 berhenti di jam ke-%d, "
                             "%s sisanya dihitung 4x tapi jam kerjanya perlu dicek." % (
                                 date.isoformat(), fmt_dur(ot), label, TIERS[tier_key(emp, kind)][1] // 60, fmt_dur(beyond))))
        if ot >= MEAL_MIN:
            rec["flags"].append("wajib makan/minum min. 1.400 kkal")
        if ot and d["no_order"]:
            rec["flags"].append("tanpa surat perintah lembur")
            problems.append(("warning", emp["name"], "%s: lembur %s tercatat tanpa perintah tertulis/persetujuan (kolom spl)." % (
                date.isoformat(), fmt_dur(ot))))
        if d["worked"] > 16 * 60:
            problems.append(("warning", emp["name"], "%s: %s kerja dalam sehari (%s). Cek jam masuk/pulang." % (
                date.isoformat(), fmt_dur(d["worked"]), rec["times"])))
        res = results.setdefault(nk, {"emp": emp, "days": []})
        res["days"].append(rec)

    out_emps = []
    for nk, emp in sorted(emps.items(), key=lambda kv: kv[1]["name"]):
        res = results.get(nk, {"emp": emp, "days": []})
        ot_days = [r for r in res["days"] if r["ot_min"]]
        weeks = {}
        for r in res["days"]:
            if r["kind"] != "workday":
                continue
            y, w, _ = dt.date.fromisoformat(r["date"]).isocalendar()
            weeks.setdefault((y, w), 0)
            weeks[(y, w)] += r["ot_min"]
        week_flags = []
        for (y, w), m in sorted(weeks.items()):
            if m > WEEKLY_CAP_MIN:
                monday = dt.date.fromisocalendar(y, w, 1)
                week_flags.append({"week": "%d-W%02d" % (y, w), "from": monday.isoformat(), "minutes": m})
                problems.append(("error", emp["name"], "Minggu %s (mulai %s): lembur hari kerja %s, batasnya 18 jam per minggu." % (
                    "%d-W%02d" % (y, w), monday.isoformat(), fmt_dur(m))))
        total = sum(r["amount"] for r in res["days"])
        total_mult = sum((r["_mult"] for r in res["days"]), Fraction(0))
        diff = None
        if emp["paid"] is not None:
            diff = emp["paid"] - total
            if diff < -opts["tolerance"]:
                problems.append(("error", emp["name"], "Lembur dibayar %s, seharusnya %s: kurang bayar %s." % (
                    rupiah(emp["paid"]), rupiah(total), rupiah(-diff))))
            elif diff > opts["tolerance"]:
                problems.append(("info", emp["name"], "Lembur dibayar %s, hitungan PP 35/2021 %s: lebih %s "
                                 "(boleh, kalau aturan perusahaan memang lebih baik)." % (rupiah(emp["paid"]), rupiah(total), rupiah(diff))))
        if opts["umk"] and emp["total_wage"] < opts["umk"]:
            problems.append(("warning", emp["name"], "Upah sebulan %s di bawah UMK %s." % (rupiah(emp["total_wage"]), rupiah(opts["umk"]))))
        for n in emp["notes"]:
            problems.append(("info", emp["name"], n))
        meal_days = [r["date"] for r in ot_days if r["ot_min"] >= MEAL_MIN]
        out_emps.append({
            "name": emp["name"],
            "workdays": emp["workdays"],
            "short_day": DAYS_ID[emp["short_day"]] if emp["short_day"] is not None else None,
            "base": emp["base"],
            "basis": emp["basis"],
            "hourly": round_half_up(emp["hourly"]),
            "hourly_exact": float(emp["hourly"]),
            "days_counted": len(res["days"]),
            "ot_days": len(ot_days),
            "ot_minutes": sum(r["ot_min"] for r in res["days"]),
            "multiplied_hours": float(total_mult),
            "due": total,
            "paid": emp["paid"],
            "difference": diff,
            "weeks_over_limit": week_flags,
            "meal_days": meal_days,
            "days": [{k: v for k, v in r.items() if not k.startswith("_")} for r in ot_days],
        })
    order = {"error": 0, "warning": 1, "info": 2}
    problems.sort(key=lambda p: (order[p[0]], p[1]))
    return {
        "employees": out_emps,
        "total_due": sum(e["due"] for e in out_emps),
        "problems": [{"severity": s, "employee": n, "text": t} for s, n, t in problems],
        "assumptions": {
            "rounding_block_minutes": opts["block"],
            "default_break_minutes": opts["break_default"],
            "holidays": {d.isoformat(): n for d, n in sorted(holidays.items())},
            "tolerance": opts["tolerance"],
        },
    }


def round_half_up(fr):
    fr = Fraction(fr)
    return int((fr * 2 + 1) // 2) if fr >= 0 else -int((-fr * 2 + 1) // 2)


# ---------------------------------------------------------------- output

def rupiah(n):
    neg = n < 0
    s = "{:,}".format(int(abs(n))).replace(",", ".")
    return ("-Rp" if neg else "Rp") + s


def fmt_hm(m):
    return "%02d:%02d" % ((m // 60) % 24, m % 60)


def fmt_dur(m):
    h, mi = divmod(int(m), 60)
    if not mi:
        return "%d jam" % h
    if not h:
        return "%d menit" % mi
    return "%d jam %d menit" % (h, mi)


def fmt_mult(x):
    s = ("%.3f" % x).rstrip("0").rstrip(".")
    return s.replace(".", ",")


def tier_text(tiers):
    return " + ".join("%s x %sx" % (fmt_dur(t["minutes"]), fmt_mult(t["multiplier"])) for t in tiers)


def markdown(r):
    out = ["# Hitungan upah lembur (PP 35/2021)", ""]
    errors = [p for p in r["problems"] if p["severity"] == "error"]
    warns = [p for p in r["problems"] if p["severity"] == "warning"]
    if errors:
        out.append("**Hasil: %d masalah harus dibereskan**, %d hal perlu dicek." % (len(errors), len(warns)))
    elif warns:
        out.append("**Hasil: tidak ada pelanggaran**, %d hal perlu dicek." % len(warns))
    else:
        out.append("**Hasil: tidak ada masalah.**")
    out += ["", "Total upah lembur seharusnya: **%s**" % rupiah(r["total_due"]), ""]
    out += ["| Karyawan | Pola | Dasar upah lembur | Upah sejam (1/173) | Hari lembur | Jam lembur | Jam x pengali | Seharusnya | Dibayar | Selisih |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for e in r["employees"]:
        pola = "5 hari" if e["workdays"] == 5 else "6 hari (terpendek %s)" % e["short_day"]
        paid = rupiah(e["paid"]) if e["paid"] is not None else "-"
        diff = "-"
        if e["difference"] is not None:
            diff = "kurang %s" % rupiah(-e["difference"]) if e["difference"] < -r["assumptions"]["tolerance"] else (
                "lebih %s" % rupiah(e["difference"]) if e["difference"] > r["assumptions"]["tolerance"] else "sesuai")
        out.append("| %s | %s | %s | %s | %d | %s | %s | %s | %s | %s |" % (
            e["name"], pola, rupiah(e["base"]), rupiah(e["hourly"]), e["ot_days"], fmt_dur(e["ot_minutes"]),
            fmt_mult(e["multiplied_hours"]), rupiah(e["due"]), paid, diff))
    out.append("")
    if errors or warns:
        out.append("## Perlu dibereskan")
        out.append("")
        for p in errors:
            out.append("- **%s**: %s" % (p["employee"], p["text"]))
        for p in warns:
            out.append("- %s: %s" % (p["employee"], p["text"]))
        out.append("")
    infos = [p for p in r["problems"] if p["severity"] == "info"]
    if infos:
        out.append("## Catatan")
        out.append("")
        for p in infos:
            out.append("- %s: %s" % (p["employee"], p["text"]))
        out.append("")
    for e in r["employees"]:
        if not e["days"]:
            continue
        out.append("## %s" % e["name"])
        out.append("")
        out.append("Dasar: %s = %s; upah sejam %s / 173 = %s." % (
            e["basis"], rupiah(e["base"]), rupiah(e["base"]), rupiah(e["hourly"])))
        out.append("")
        out.append("| Tanggal | Hari | Jenis | Jam | Kerja | Lembur | Pengali | Upah lembur | Catatan |")
        out.append("|---|---|---|---|---|---|---|---|---|")
        for d in e["days"]:
            out.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                d["date"], d["weekday"], d["label"], d["times"], fmt_dur(d["worked_min"]), fmt_dur(d["ot_min"]),
                tier_text(d["tiers"]), rupiah(d["amount"]), "; ".join(d["flags"]) or ""))
        out.append("")
    a = r["assumptions"]
    out.append("## Asumsi")
    out.append("")
    out.append("- Jam kerja normal: 8 jam/hari untuk pola 5 hari; 7 jam (5 jam di hari terpendek) untuk pola 6 hari.")
    out.append("- Istirahat tanpa kolom istirahat: %d menit bila rentang kerja lebih dari 4 jam." % a["default_break_minutes"])
    out.append("- Pembulatan menit lembur per hari: %s." % (
        "tidak dibulatkan (dihitung per menit)" if not a["rounding_block_minutes"] else "ke bawah per %d menit" % a["rounding_block_minutes"]))
    if a["holidays"]:
        out.append("- Libur resmi: %s." % ", ".join("%s (%s)" % (d, n) for d, n in a["holidays"].items()))
    else:
        out.append("- Tidak ada daftar libur resmi (`--libur`): tanggal merah di hari kerja dihitung sebagai hari kerja biasa.")
    out.append("- Hitungan ini mengikuti PP 35/2021; aturan perusahaan atau PKB yang lebih baik untuk pekerja tetap berlaku.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Hitung dan cek upah lembur sesuai PP 35/2021 dari data absensi.")
    ap.add_argument("absensi", help="CSV absensi: nama, tanggal, masuk, pulang (opsional: istirahat, jenis_hari, spl)")
    ap.add_argument("--karyawan", required=True, help="CSV karyawan: nama, gaji_pokok, tunjangan_tetap, tunjangan_tidak_tetap, upah_harian, hari_kerja, hari_terpendek, lembur_dibayar")
    ap.add_argument("--libur", action="append", default=[], help="file daftar libur resmi (satu tanggal per baris, boleh 'tanggal,nama')")
    ap.add_argument("--libur-tanggal", action="append", default=[], help="satu tanggal libur resmi; boleh diulang")
    ap.add_argument("--pembulatan", type=int, default=0, choices=(0, 15, 30, 60), help="bulatkan menit lembur per hari ke bawah (0 = per menit)")
    ap.add_argument("--istirahat", type=int, default=60, help="menit istirahat bila kolom istirahat kosong dan kerja > 4 jam (default 60)")
    ap.add_argument("--umk", default="", help="UMK/UMP untuk cek upah minimum, mis. 5.400.000")
    ap.add_argument("--toleransi", default="1000", help="selisih bayar yang diabaikan (default Rp1.000)")
    ap.add_argument("--json", action="store_true", help="keluaran JSON")
    a = ap.parse_args(argv)
    try:
        holidays = {}
        for p in a.libur:
            holidays.update(read_holidays(p))
        for s in a.libur_tanggal:
            holidays[parse_date(s)] = "libur resmi"
        emp_rows = read_csv(a.karyawan, EMP_COLUMNS, ("name",), "karyawan")
        att_rows = read_csv(a.absensi, ATT_COLUMNS, ("name", "date", "in", "out"), "absensi")
        if not emp_rows:
            raise InputError("%s tidak berisi karyawan" % a.karyawan)
        opts = {"block": a.pembulatan, "break_default": a.istirahat,
                "umk": parse_money(a.umk) if a.umk else 0, "tolerance": parse_money(a.toleransi)}
        result = compute(att_rows, emp_rows, holidays, opts)
    except InputError as e:
        sys.stderr.write("lembur.py: %s\n" % e)
        return 2
    if a.json:
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(markdown(result))
    return 1 if any(p["severity"] == "error" for p in result["problems"]) else 0


if __name__ == "__main__":
    sys.exit(main())
