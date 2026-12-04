#!/usr/bin/env python3
"""Indonesian payroll arithmetic: THR, BPJS contributions and the year-end PPh 21.

    python3 payroll_id.py thr employees.csv --holiday 2026-12-25 [--paid-on 2026-12-20]
    python3 payroll_id.py bpjs employees.csv [--umk 5,4jt] [--jkk-rate 0.24]
    python3 payroll_id.py pph21 employees.csv --year 2026 [--umk 5,4jt]

One employee without a file: --name Budi --join 2024-03-01 --basic 7,5jt
--allowance 1jt --ptkp K/1. Amounts accept 7,5jt, 850rb, Rp7.500.000. Standard
library only, offline; reads only the CSV you name. Rates and caps are flags
because the government changes them: check the current figures (see the skill's
references/rules.md).
"""
import argparse
import calendar
import csv
import datetime as dt
import io
import json
import re
import sys

MULT = {"rb": 10 ** 3, "ribu": 10 ** 3, "k": 10 ** 3, "jt": 10 ** 6, "juta": 10 ** 6,
        "m": 10 ** 9, "miliar": 10 ** 9, "milyar": 10 ** 9}

# Pasal 17 UU PPh as amended by UU HPP (from 2022): (upper bound of layer, rate %)
PASAL17 = [(60000000, 5), (250000000, 15), (500000000, 25), (5000000000, 30), (None, 35)]
PTKP_SELF = 54000000
PTKP_STEP = 4500000          # married, and each dependent (at most 3)
BIAYA_JABATAN_PCT = 5
BIAYA_JABATAN_MONTH = 500000

DEFAULTS = {
    "kes_cap": 12000000,      # BPJS Kesehatan wage ceiling (Perpres 64/2020)
    "jp_cap": 10547400,       # Jaminan Pensiun wage ceiling from March 2025; BPJS revises it yearly
    "jkk_rate": 0.24,         # 0.24 / 0.54 / 0.89 / 1.27 / 1.74 by workplace risk group
    "jkm_rate": 0.30,
}
RATES = {  # percent: (employer, employee)
    "kes": (4.0, 1.0),
    "jht": (3.7, 2.0),
    "jp": (2.0, 1.0),
}

COLUMNS = {
    "name": ("name", "nama", "employee", "karyawan"),
    "join": ("join_date", "join", "tanggal_masuk", "tgl_masuk", "start_date"),
    "end": ("end_date", "tanggal_keluar", "tgl_keluar", "resign_date"),
    "basic": ("basic", "gaji_pokok", "basic_salary", "upah_pokok"),
    "allowance": ("fixed_allowance", "allowance", "tunjangan_tetap"),
    "variable": ("variable_pay", "tunjangan_tidak_tetap", "other_pay"),
    "ptkp": ("ptkp", "status", "status_ptkp"),
    "type": ("type", "jenis", "worker_type"),
    "avg_wage": ("avg_wage", "avg_monthly_wage", "rata_rata_upah"),
    "contract": ("contract", "kontrak", "pkwt"),
    "extra_family": ("extra_family", "anggota_tambahan"),
    "jp": ("jp", "jaminan_pensiun"),
    "thr": ("thr",),
    "bonus": ("bonus",),
    "withheld": ("withheld", "pph21_dipotong", "pph21_withheld"),
    "months": ("months", "bulan_kerja"),
}


class InputError(Exception):
    pass


# ---------------------------------------------------------------- parsing

def parse_money(text):
    s = str(text).strip().lower().replace("rp", "").replace("idr", "").replace(" ", "")
    if s in ("", "-"):
        return 0
    m = re.match(r"^([\d.,]+)([a-z]*)$", s)
    if not m:
        raise InputError("not an amount: %r" % text)
    num, unit = m.group(1), m.group(2)
    if unit and unit not in MULT:
        raise InputError("unknown unit %r in %r (use rb, jt, M)" % (unit, text))
    if unit:
        return int(round(float(num.replace(",", ".")) * MULT[unit]))
    if "," in num and "." in num:
        num = num.replace(".", "").replace(",", ".") if num.rfind(",") > num.rfind(".") else num.replace(",", "")
    elif "." in num and len(num.split(".")[-1]) == 3:
        num = num.replace(".", "")
    elif "," in num and len(num.split(",")[-1]) == 3:
        num = num.replace(",", "")
    else:
        num = num.replace(",", ".")
    return int(round(float(num)))


def parse_date(text, field="date"):
    s = str(text or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise InputError("%s %r: use YYYY-MM-DD or DD/MM/YYYY" % (field, text))


def parse_ptkp(text):
    s = str(text or "").strip().upper().replace(" ", "")
    m = re.match(r"^(TK|K)/?([0-3])$", s)
    if not m:
        raise InputError("PTKP status %r: use TK/0..TK/3 or K/0..K/3" % text)
    married = m.group(1) == "K"
    deps = int(m.group(2))
    amount = PTKP_SELF + (PTKP_STEP if married else 0) + PTKP_STEP * deps
    return "%s/%d" % (m.group(1), deps), amount


def pct(base, rate):
    """Round half up to whole Rupiah; rate in percent with up to 2 decimals."""
    bp = int(round(rate * 100))
    return (base * bp + 5000) // 10000


def rupiah(n):
    neg = n < 0
    s = "{:,}".format(int(abs(n))).replace(",", ".")
    return ("-Rp" if neg else "Rp") + s


def read_rows(path):
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    first = text.splitlines()[0] if text.strip() else ""
    delim = max(";,\t", key=first.count)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    if not reader.fieldnames:
        raise InputError("%s is empty" % path)
    lookup = {}
    for f in reader.fieldnames:
        key = re.sub(r"[^a-z0-9]+", "_", (f or "").strip().lower()).strip("_")
        for canon, names in COLUMNS.items():
            if key in names:
                lookup[canon] = f
    missing = [c for c in ("name", "basic") if c not in lookup]
    if missing:
        raise InputError("%s needs columns %s (found: %s)" % (path, ", ".join(missing), ", ".join(reader.fieldnames)))
    rows = []
    for raw in reader:
        if not any((v or "").strip() for v in raw.values()):
            continue
        rows.append({canon: (raw.get(col) or "").strip() for canon, col in lookup.items()})
    return rows


def row_from_args(a):
    if not a.basic and not a.avg_wage:
        raise InputError("give a CSV file, or --basic (and --join, --ptkp as needed) for one employee")
    return {"name": a.name or "Employee", "join": a.join or "", "end": a.end or "", "basic": a.basic or "0",
            "allowance": a.allowance or "0", "variable": a.variable or "0", "ptkp": a.ptkp or "",
            "type": a.type or "", "avg_wage": a.avg_wage or "", "contract": a.contract or "",
            "extra_family": str(a.extra_family or 0), "jp": "no" if a.no_jp else "yes",
            "thr": a.thr or "0", "bonus": a.bonus or "0", "withheld": a.withheld or "0",
            "months": str(a.months or "")}


def employee(row):
    e = {
        "name": row.get("name") or "?",
        "join": parse_date(row.get("join"), "join_date"),
        "end": parse_date(row.get("end"), "end_date"),
        "basic": parse_money(row.get("basic") or 0),
        "allowance": parse_money(row.get("allowance") or 0),
        "variable": parse_money(row.get("variable") or 0),
        "avg_wage": parse_money(row.get("avg_wage") or 0),
        "type": (row.get("type") or "monthly").strip().lower(),
        "contract": (row.get("contract") or "PKWTT").strip().upper(),
        "extra_family": int(row.get("extra_family") or 0),
        "jp": (row.get("jp") or "yes").strip().lower() not in ("no", "n", "0", "tidak", "false"),
        "thr": parse_money(row.get("thr") or 0),
        "bonus": parse_money(row.get("bonus") or 0),
        "withheld": parse_money(row.get("withheld") or 0),
        "months": int(row["months"]) if str(row.get("months") or "").strip() else None,
        "ptkp_raw": row.get("ptkp") or "",
    }
    if e["type"] in ("bulanan", "monthly", "tetap", ""):
        e["type"] = "monthly"
    elif e["type"] in ("harian", "daily", "harian lepas", "phl"):
        e["type"] = "daily"
    elif e["type"] in ("borongan", "piece", "satuan hasil"):
        e["type"] = "piece"
    e["wage"] = e["basic"] + e["allowance"]
    return e


# ---------------------------------------------------------------- dates

def completed_months(start, ref):
    m = (ref.year - start.year) * 12 + ref.month - start.month
    last_day = calendar.monthrange(ref.year, ref.month)[1]
    if ref.day < start.day and ref.day != last_day:
        m -= 1
    return max(m, 0)


def months_in_year(join, end, year):
    start = max(join or dt.date(year, 1, 1), dt.date(year, 1, 1))
    stop = min(end or dt.date(year, 12, 31), dt.date(year, 12, 31))
    if stop < start:
        return 0
    return (stop.year - start.year) * 12 + stop.month - start.month + 1


# ---------------------------------------------------------------- THR

def calc_thr(rows, holiday, paid_on=None, holiday_name=""):
    deadline = holiday - dt.timedelta(days=7)
    out, warnings = [], []
    for row in rows:
        e = employee(row)
        r = {"name": e["name"], "join": e["join"].isoformat() if e["join"] else "", "type": e["type"],
             "months": 0, "basis": 0, "thr": 0, "note": ""}
        if e["join"] is None:
            warnings.append("%s: no join date; THR not calculated." % e["name"])
            r["note"] = "no join date"
            out.append(r)
            continue
        ref = holiday
        if e["end"] and e["end"] < holiday:
            gap = (holiday - e["end"]).days
            if e["contract"] == "PKWTT" and gap <= 30:
                ref = e["end"]
                r["note"] = "left %d days before the holiday (PKWTT, within 30 days): still entitled" % gap
            else:
                r["note"] = ("contract ended before the holiday: not entitled" if e["contract"] == "PKWT"
                             else "left more than 30 days before the holiday: not entitled")
                out.append(r)
                continue
        months = completed_months(e["join"], ref)
        r["months"] = months
        if e["type"] == "monthly":
            basis = e["wage"]
        else:
            basis = e["avg_wage"]
            if not basis:
                warnings.append("%s: %s worker needs avg_wage (average monthly wage over the last 12 months, "
                                "or over the months worked if less)." % (e["name"], e["type"]))
                r["note"] = "avg_wage missing"
                out.append(r)
                continue
        r["basis"] = basis
        if months < 1:
            r["note"] = r["note"] or "less than 1 month of service: not entitled"
        elif months >= 12:
            r["thr"] = basis
        else:
            r["thr"] = (basis * months * 2 + 12) // 24
            r["note"] = r["note"] or "%d/12 of a month's wage" % months
        out.append(r)
    total = sum(r["thr"] for r in out)
    res = {"holiday": holiday.isoformat(), "holiday_name": holiday_name, "deadline": deadline.isoformat(),
           "employees": out, "total": total, "warnings": warnings, "late_fine": 0, "paid_on": ""}
    if paid_on:
        res["paid_on"] = paid_on.isoformat()
        if paid_on > deadline:
            res["late_fine"] = pct(total, 5)
            warnings.append("Paid on %s, after the %s deadline: the employer owes a fine of 5%% of the total THR "
                            "(%s) on top of the THR itself." % (paid_on.isoformat(), deadline.isoformat(), rupiah(res["late_fine"])))
    return res


# ---------------------------------------------------------------- BPJS

def contributions(e, opts):
    wage = e["wage"] if e["type"] == "monthly" else (e["avg_wage"] or e["wage"])
    base = max(wage, opts["umk"]) if opts["umk"] and e["type"] == "monthly" else wage
    kes_base = min(base, opts["kes_cap"])
    jp_base = min(base, opts["jp_cap"]) if e["jp"] else 0
    c = {
        "wage": wage, "base": base,
        "kes_er": pct(kes_base, RATES["kes"][0]),
        "kes_ee": pct(kes_base, RATES["kes"][1]) + pct(kes_base, 1.0) * e["extra_family"],
        "jht_er": pct(base, RATES["jht"][0]), "jht_ee": pct(base, RATES["jht"][1]),
        "jp_er": pct(jp_base, RATES["jp"][0]), "jp_ee": pct(jp_base, RATES["jp"][1]),
        "jkk": pct(base, opts["jkk_rate"]), "jkm": pct(base, opts["jkm_rate"]),
    }
    c["employer"] = c["kes_er"] + c["jht_er"] + c["jp_er"] + c["jkk"] + c["jkm"]
    c["employee"] = c["kes_ee"] + c["jht_ee"] + c["jp_ee"]
    return c


def calc_bpjs(rows, opts):
    out, warnings = [], []
    for row in rows:
        e = employee(row)
        c = contributions(e, opts)
        c["name"] = e["name"]
        if opts["umk"] and e["type"] == "monthly" and c["wage"] < opts["umk"]:
            warnings.append("%s: wage %s is below the UMK %s; contributions use the UMK, and paying below the "
                            "minimum wage is itself a violation." % (e["name"], rupiah(c["wage"]), rupiah(opts["umk"])))
        out.append(c)
    keys = ("wage", "kes_er", "kes_ee", "jht_er", "jht_ee", "jp_er", "jp_ee", "jkk", "jkm", "employer", "employee")
    totals = {k: sum(c[k] for c in out) for k in keys}
    return {"employees": out, "totals": totals, "options": opts, "warnings": warnings}


# ---------------------------------------------------------------- PPh 21

def pasal17(pkp):
    tax, lower = 0, 0
    layers = []
    for upper, rate in PASAL17:
        if pkp <= lower:
            break
        part = (pkp if upper is None else min(pkp, upper)) - lower
        t = part * rate // 100
        layers.append({"rate": rate, "amount": part, "tax": t})
        tax += t
        if upper is None:
            break
        lower = upper
    return tax, layers


def calc_pph21(rows, year, opts):
    out, warnings = [], []
    for row in rows:
        e = employee(row)
        try:
            status, ptkp = parse_ptkp(e["ptkp_raw"])
        except InputError as err:
            warnings.append("%s: %s" % (e["name"], err))
            continue
        if e["type"] != "monthly":
            warnings.append("%s: %s worker; PPh 21 for non-permanent workers uses the daily TER, not this annual "
                            "calculation." % (e["name"], e["type"]))
            continue
        months = e["months"] if e["months"] is not None else months_in_year(e["join"], e["end"], year)
        if months <= 0:
            warnings.append("%s: not employed in %d." % (e["name"], year))
            continue
        c = contributions(e, opts)
        regular = e["wage"] + e["variable"]
        premiums = c["jkk"] + c["jkm"] + c["kes_er"]
        gross = months * (regular + premiums) + e["thr"] + e["bonus"]
        biaya_jabatan = min(pct(gross, BIAYA_JABATAN_PCT), BIAYA_JABATAN_MONTH * months)
        pension = months * (c["jht_ee"] + c["jp_ee"])
        neto = gross - biaya_jabatan - pension
        pkp = max(neto - ptkp, 0) // 1000 * 1000
        tax, layers = pasal17(pkp)
        last = tax - e["withheld"]
        out.append({
            "name": e["name"], "status": status, "months": months, "regular_monthly": regular,
            "premiums_monthly": premiums, "thr": e["thr"], "bonus": e["bonus"], "gross": gross,
            "biaya_jabatan": biaya_jabatan, "pension": pension, "neto": neto, "ptkp": ptkp, "pkp": pkp,
            "tax": tax, "layers": layers, "withheld": e["withheld"], "last_month": last,
            "effective_pct": round(100.0 * tax / gross, 2) if gross else 0.0,
        })
    return {"year": year, "employees": out, "warnings": warnings, "options": opts}


# ---------------------------------------------------------------- output

def md_thr(r):
    name = r["holiday_name"] or r["holiday"]
    lines = ["# THR for %s" % name, "",
             "Pay by **%s** (7 days before %s)." % (r["deadline"], r["holiday"]), "",
             "| Employee | Joined | Months of service | Wage basis | THR | Note |", "|---|---|---|---|---|---|"]
    for e in r["employees"]:
        lines.append("| %s | %s | %d | %s | %s | %s |" % (e["name"], e["join"], e["months"], rupiah(e["basis"]),
                                                         rupiah(e["thr"]), e["note"]))
    lines += ["", "**Total THR: %s**" % rupiah(r["total"])]
    if r["late_fine"]:
        lines.append("**Late-payment fine (5%%): %s**" % rupiah(r["late_fine"]))
    lines += ["", "THR is taxable in the month it is paid: that month's PPh 21 under TER is much higher, and the "
              "year is settled in December (`pph21`)."]
    return "\n".join(lines + warn(r)) + "\n"


def md_bpjs(r):
    o = r["options"]
    lines = ["# BPJS contributions per month", "",
             "Employer / employee shares. Kesehatan 4%%/1%% (wage capped at %s), JHT 3.7%%/2%%, "
             "JP 2%%/1%% (wage capped at %s), JKK %s%% and JKM %s%% employer only%s." % (
                 rupiah(o["kes_cap"]), rupiah(o["jp_cap"]), fmt_rate(o["jkk_rate"]), fmt_rate(o["jkm_rate"]),
                 ", wages below UMK %s raised to it" % rupiah(o["umk"]) if o["umk"] else ""), "",
             "| Employee | Wage | Kesehatan | JHT | JP | JKK + JKM | Employer pays | Deducted from pay |",
             "|---|---|---|---|---|---|---|---|"]
    rows = r["employees"] + [dict(r["totals"], name="**Total**")]
    for c in rows:
        lines.append("| %s | %s | %s / %s | %s / %s | %s / %s | %s | %s | %s |" % (
            c["name"], rupiah(c["wage"]), rupiah(c["kes_er"]), rupiah(c["kes_ee"]), rupiah(c["jht_er"]),
            rupiah(c["jht_ee"]), rupiah(c["jp_er"]), rupiah(c["jp_ee"]), rupiah(c["jkk"] + c["jkm"]),
            rupiah(c["employer"]), rupiah(c["employee"])))
    t = r["totals"]
    lines += ["", "Cost to the company: wages %s + employer contributions %s = **%s** per month." % (
        rupiah(t["wage"]), rupiah(t["employer"]), rupiah(t["wage"] + t["employer"]))]
    return "\n".join(lines + warn(r)) + "\n"


def md_pph21(r):
    lines = ["# PPh 21 for %d (annual, Pasal 17)" % r["year"], "",
             "| Employee | Status | Months | Gross | Biaya jabatan | JHT + JP | PTKP | PKP | PPh 21 year | "
             "Withheld so far | Last month | Effective |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for e in r["employees"]:
        lines.append("| %s | %s | %d | %s | %s | %s | %s | %s | %s | %s | %s | %.2f%% |" % (
            e["name"], e["status"], e["months"], rupiah(e["gross"]), rupiah(e["biaya_jabatan"]), rupiah(e["pension"]),
            rupiah(e["ptkp"]), rupiah(e["pkp"]), rupiah(e["tax"]), rupiah(e["withheld"]),
            rupiah(e["last_month"]) + (" (refund)" if e["last_month"] < 0 else ""), e["effective_pct"]))
    if len(r["employees"]) == 1:
        e = r["employees"][0]
        lines += ["", "## %s" % e["name"], "",
                  "- Gross: %d \u00d7 (salary %s + employer-paid JKK, JKM and BPJS Kesehatan %s) + THR %s + bonus %s = %s"
                  % (e["months"], rupiah(e["regular_monthly"]), rupiah(e["premiums_monthly"]), rupiah(e["thr"]),
                     rupiah(e["bonus"]), rupiah(e["gross"])),
                  "- Minus biaya jabatan %s (5%%, at most Rp500.000 a month) and employee JHT + JP %s = neto %s"
                  % (rupiah(e["biaya_jabatan"]), rupiah(e["pension"]), rupiah(e["neto"])),
                  "- Minus PTKP %s (%s) = PKP %s (rounded down to thousands)" % (rupiah(e["ptkp"]), e["status"], rupiah(e["pkp"]))]
        for layer in e["layers"]:
            lines.append("  - %d%% \u00d7 %s = %s" % (layer["rate"], rupiah(layer["amount"]), rupiah(layer["tax"])))
        lines.append("- PPh 21 for the year %s; withheld so far %s; last month %s" % (
            rupiah(e["tax"]), rupiah(e["withheld"]), rupiah(e["last_month"])))
    lines += ["", "The last month (December, or the month the employee leaves) withholds the year's tax minus what "
              "TER withheld in the earlier months; a negative figure is refunded to the employee."]
    return "\n".join(lines + warn(r)) + "\n"


def fmt_rate(x):
    return ("%.2f" % x).rstrip("0").rstrip(".").replace(".", ",")


def warn(r):
    if not r["warnings"]:
        return []
    return ["", "## Check these", ""] + ["- " + w for w in r["warnings"]]


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Indonesian payroll: THR, BPJS, year-end PPh 21.")
    ap.add_argument("command", choices=("thr", "bpjs", "pph21"))
    ap.add_argument("csv", nargs="?", help="employees CSV (name, join_date, basic, fixed_allowance, ptkp, ...)")
    for flag in ("name", "join", "end", "basic", "allowance", "variable", "ptkp", "type", "avg-wage", "contract",
                 "thr", "bonus", "withheld"):
        ap.add_argument("--" + flag)
    ap.add_argument("--extra-family", type=int, default=0)
    ap.add_argument("--months", type=int)
    ap.add_argument("--no-jp", action="store_true", help="employee no longer pays Jaminan Pensiun (past pension age)")
    ap.add_argument("--holiday", help="the religious holiday date, YYYY-MM-DD (thr)")
    ap.add_argument("--holiday-name", default="")
    ap.add_argument("--paid-on", help="date THR was or will be paid, to check the deadline")
    ap.add_argument("--year", type=int, help="tax year (pph21), default this year")
    ap.add_argument("--umk", default="0", help="regional minimum wage, the lowest BPJS wage base")
    ap.add_argument("--jkk-rate", type=float, default=DEFAULTS["jkk_rate"])
    ap.add_argument("--jkm-rate", type=float, default=DEFAULTS["jkm_rate"])
    ap.add_argument("--jp-cap", default=str(DEFAULTS["jp_cap"]))
    ap.add_argument("--kes-cap", default=str(DEFAULTS["kes_cap"]))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        rows = read_rows(a.csv) if a.csv else [row_from_args(a)]
        opts = {"umk": parse_money(a.umk), "jkk_rate": a.jkk_rate, "jkm_rate": a.jkm_rate,
                "jp_cap": parse_money(a.jp_cap), "kes_cap": parse_money(a.kes_cap)}
        if a.command == "thr":
            if not a.holiday:
                raise InputError("thr needs --holiday YYYY-MM-DD")
            r = calc_thr(rows, parse_date(a.holiday, "--holiday"), parse_date(a.paid_on, "--paid-on"), a.holiday_name)
            text = md_thr(r)
        elif a.command == "bpjs":
            r = calc_bpjs(rows, opts)
            text = md_bpjs(r)
        else:
            r = calc_pph21(rows, a.year or dt.date.today().year, opts)
            text = md_pph21(r)
    except (InputError, OSError, ValueError) as err:
        sys.stderr.write("error: %s\n" % err)
        return 2
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if a.json else text)
    return 1 if r["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main())
