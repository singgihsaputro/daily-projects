#!/usr/bin/env python3
"""Salary negotiation simulator for Indonesian job offers.

    python3 nego_gaji.py compare offers.csv --ptkp TK/0 [--current 12jt] [--umk 5,4jt]
    python3 nego_gaji.py target --takehome 15jt --ptkp K/1
    python3 nego_gaji.py plan offers.csv --offer "PT Awan" --target 19jt --walk-away 17jt
    python3 nego_gaji.py score transcript.md --offer 16jt --target 19jt --walk-away 17jt

compare: offers side by side on take-home pay (BPJS and PPh 21 deducted, THR and
bonus after tax) with contract red flags. target: the gross to ask for a given
take-home. plan: notes for the agent playing HRD. score: rates the candidate's
side of a negotiation transcript. Amounts accept 15jt, 15,5 juta, 850rb,
Rp15.000.000. Standard library only, offline; reads only the files you name.
Exit codes: 0 fine, 1 problems found (red flags, weak negotiation), 2 bad input.
"""
import argparse
import csv
import io
import json
import re
import sys

MULT = {"rb": 10 ** 3, "ribu": 10 ** 3, "k": 10 ** 3, "jt": 10 ** 6, "juta": 10 ** 6,
        "mio": 10 ** 6, "million": 10 ** 6}

# Pasal 17 UU PPh as amended by UU HPP: (upper bound of layer, rate %)
PASAL17 = [(60000000, 5), (250000000, 15), (500000000, 25), (5000000000, 30), (None, 35)]
PTKP_SELF = 54000000
PTKP_STEP = 4500000
BIAYA_JABATAN_YEAR = 6000000
DEFAULTS = {"kes_cap": 12000000, "jp_cap": 10547400, "jkk_rate": 0.24, "jkm_rate": 0.30}

COLUMNS = {
    "name": ("name", "nama", "offer", "perusahaan", "company"),
    "basic": ("gaji_pokok", "basic", "basic_salary", "upah_pokok", "pokok"),
    "fixed": ("tunjangan_tetap", "fixed_allowance", "fixed"),
    "variable": ("tunjangan_tidak_tetap", "variable_allowance", "variable", "transport_makan"),
    "thr": ("thr_bulan", "thr_months", "thr"),
    "bonus": ("bonus", "bonus_tahunan", "annual_bonus"),
    "bonus_guaranteed": ("bonus_dijamin", "bonus_guaranteed", "guaranteed_bonus"),
    "tax": ("pph21", "tax", "pajak"),
    "bpjs": ("bpjs",),
    "contract": ("kontrak", "contract", "status_kerja"),
    "probation": ("probation_bulan", "probation", "masa_percobaan"),
    "commute": ("biaya_transport", "commute", "commute_cost"),
    "sign_on": ("sign_on", "sign_on_bonus", "bonus_join"),
}
YES = ("ya", "y", "yes", "true", "1", "dijamin", "guaranteed")
NO = ("tidak", "no", "n", "false", "0", "tanpa", "none")


class InputError(Exception):
    pass


# ---------------------------------------------------------------- parsing

def parse_money(text):
    s = str(text).strip().lower().replace("rp", "").replace("idr", "").replace(" ", "")
    if s in ("", "-"):
        return 0
    m = re.match(r"^([\d.,]+)([a-z]*)$", s)
    if not m:
        raise InputError("not an amount: %r (use 15jt, 15,5 juta, 850rb or Rp15.000.000)" % text)
    num, unit = m.group(1), m.group(2)
    if unit and unit not in MULT:
        raise InputError("unknown unit %r in %r (use rb or jt)" % (unit, text))
    if unit:
        return int(round(float(num.replace(",", ".")) * MULT[unit]))
    if "," in num and "." in num:
        num = num.replace(".", "").replace(",", ".") if num.rfind(",") > num.rfind(".") else num.replace(",", "")
    elif re.match(r"^\d{1,3}(\.\d{3})+$", num):
        num = num.replace(".", "")
    elif re.match(r"^\d{1,3}(,\d{3})+$", num):
        num = num.replace(",", "")
    else:
        num = num.replace(",", ".")
    return int(round(float(num)))


def parse_ptkp(text):
    s = str(text or "").strip().upper().replace(" ", "")
    m = re.match(r"^(TK|K)/?([0-3])$", s)
    if not m:
        raise InputError("PTKP status %r: use TK/0..TK/3 or K/0..K/3" % text)
    married = m.group(1) == "K"
    deps = int(m.group(2))
    return "%s/%d" % (m.group(1), deps), PTKP_SELF + (PTKP_STEP if married else 0) + PTKP_STEP * deps


def pct(base, rate):
    bp = int(round(rate * 100))
    return (base * bp + 5000) // 10000


def rupiah(n):
    s = "{:,}".format(int(abs(n))).replace(",", ".")
    return ("-Rp" if n < 0 else "Rp") + s


def juta(n):
    v = n / 1e6
    return ("%.2f" % v).rstrip("0").rstrip(".").replace(".", ",") + " jt"


def flag(value, default):
    v = str(value or "").strip().lower()
    if not v:
        return default
    if v in YES:
        return True
    if v in NO:
        return False
    raise InputError("expected ya/tidak, got %r" % value)


def read_offers(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        raise InputError("cannot read %s: %s" % (path, e.strerror))
    if not text.strip():
        raise InputError("%s is empty" % path)
    first = text.splitlines()[0]
    delim = max(";,\t", key=first.count)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    lookup = {}
    for f in reader.fieldnames or []:
        key = re.sub(r"[^a-z0-9]+", "_", (f or "").strip().lower()).strip("_")
        for canon, names in COLUMNS.items():
            if key in names and canon not in lookup:
                lookup[canon] = f
    if "basic" not in lookup:
        raise InputError("%s has no gaji_pokok column. Expected a CSV with columns like: "
                         "nama,gaji_pokok,tunjangan_tetap,tunjangan_tidak_tetap,thr_bulan,bonus,bonus_dijamin,"
                         "pph21,bpjs,kontrak,probation_bulan,biaya_transport" % path)
    offers = []
    for i, row in enumerate(reader, start=2):
        get = lambda k: (row.get(lookup[k]) or "").strip() if k in lookup else ""
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        try:
            tax = get("tax").lower() or "potong"
            if tax in ("potong", "dipotong", "gross", "deducted"):
                tax = "potong"
            elif tax in ("ditanggung", "nett", "net", "gross-up", "grossup", "gross_up", "tunjangan_pajak"):
                tax = "ditanggung"
            else:
                raise InputError("pph21 %r: use potong (deducted from you) or ditanggung (employer pays)" % tax)
            contract = get("contract").upper() or "PKWTT"
            if contract in ("TETAP", "PERMANENT"):
                contract = "PKWTT"
            if contract in ("KONTRAK", "FIXED-TERM", "FIXED_TERM"):
                contract = "PKWT"
            if contract not in ("PKWT", "PKWTT"):
                raise InputError("kontrak %r: use PKWT (fixed-term) or PKWTT (permanent)" % contract)
            o = {
                "name": get("name") or "Offer %d" % (i - 1),
                "basic": parse_money(get("basic")),
                "fixed": parse_money(get("fixed")),
                "variable": parse_money(get("variable")),
                "thr_months": float(get("thr").replace(",", ".") or 1),
                "bonus": parse_money(get("bonus")),
                "bonus_guaranteed": flag(get("bonus_guaranteed"), False),
                "tax": tax,
                "bpjs": flag(get("bpjs"), True),
                "contract": contract,
                "probation": float(get("probation").replace(",", ".") or 0),
                "commute": parse_money(get("commute")),
                "sign_on": parse_money(get("sign_on")),
            }
        except (InputError, ValueError) as e:
            raise InputError("%s line %d: %s" % (path, i, e))
        if o["basic"] <= 0:
            raise InputError("%s line %d: gaji_pokok must be more than 0" % (path, i))
        offers.append(o)
    if not offers:
        raise InputError("%s has a header but no offers" % path)
    return offers


# ---------------------------------------------------------------- arithmetic

def pasal17(pkp):
    tax, lower = 0, 0
    for upper, rate in PASAL17:
        if pkp <= lower:
            break
        part = (pkp if upper is None else min(pkp, upper)) - lower
        tax += part * rate // 100
        if upper is None:
            break
        lower = upper
    return tax


def annual_tax(gross, pension, ptkp):
    neto = gross - min(pct(gross, 5), BIAYA_JABATAN_YEAR) - pension
    return pasal17(max(neto - ptkp, 0) // 1000 * 1000)


def evaluate(o, ptkp, opts):
    wage = o["basic"] + o["fixed"]                       # upah: THR and BPJS base
    base = max(wage, opts["umk"]) if opts.get("umk") else wage
    if o["bpjs"]:
        kes_base = min(base, opts["kes_cap"])
        jp_base = min(base, opts["jp_cap"])
        ee = {"kes": pct(kes_base, 1.0), "jht": pct(base, 2.0), "jp": pct(jp_base, 1.0)}
        er = {"kes": pct(kes_base, 4.0), "jht": pct(base, 3.7), "jp": pct(jp_base, 2.0),
              "jkk": pct(base, opts["jkk_rate"]), "jkm": pct(base, opts["jkm_rate"])}
    else:
        ee = {"kes": 0, "jht": 0, "jp": 0}
        er = {"kes": 0, "jht": 0, "jp": 0, "jkk": 0, "jkm": 0}
    monthly_gross = wage + o["variable"]
    premiums = er["kes"] + er["jkk"] + er["jkm"]          # taxable benefits
    thr = int(round(wage * o["thr_months"]))
    bonus = o["bonus"]
    pension = 12 * (ee["jht"] + ee["jp"])
    reg_gross = 12 * (monthly_gross + premiums)
    tax_reg = annual_tax(reg_gross, pension, ptkp)
    tax_thr = annual_tax(reg_gross + thr, pension, ptkp) - tax_reg
    tax_all = annual_tax(reg_gross + thr + bonus, pension, ptkp)
    tax_bonus = tax_all - tax_reg - tax_thr
    payer = 1 if o["tax"] == "potong" else 0
    ee_month = ee["kes"] + ee["jht"] + ee["jp"]
    tax_month = int(round(tax_reg / 12.0))
    takehome = monthly_gross - ee_month - payer * tax_month
    thr_net = thr - payer * tax_thr
    bonus_net = bonus - payer * tax_bonus
    guaranteed_year = 12 * takehome + thr_net + (bonus_net if o["bonus_guaranteed"] else 0)
    saved = 12 * (ee["jht"] + ee["jp"] + er["jht"] + er["jp"])
    after_commute = guaranteed_year - 12 * o["commute"]
    return {
        "name": o["name"], "wage": wage, "monthly_gross": monthly_gross, "bpjs_employee": ee_month,
        "pph21_month": tax_month if payer else 0, "pph21_paid_by": "you" if payer else "employer",
        "takehome_month": takehome, "thr_gross": thr, "thr_net": thr_net, "bonus_gross": bonus,
        "bonus_net": bonus_net, "bonus_guaranteed": o["bonus_guaranteed"], "sign_on": o["sign_on"],
        "guaranteed_year": guaranteed_year, "after_commute_year": after_commute,
        "jht_jp_saved_year": saved, "annual_tax": tax_all if payer else 0,
        "employer_tax": 0 if payer else tax_all,
        "effective_tax_pct": round(100.0 * tax_all / (reg_gross + thr + bonus), 2),
    }


def red_flags(o, r, opts):
    out = []
    wage = o["basic"] + o["fixed"]
    if o["fixed"] and o["basic"] * 100 < 75 * wage:
        out.append(("high", "Gaji pokok %s is %d%% of gaji pokok + tunjangan tetap; the law (PP 36/2021 Pasal 7) "
                    "requires at least 75%%. Ask for the split to be corrected in the offering letter."
                    % (rupiah(o["basic"]), 100 * o["basic"] // wage)))
    if o["variable"] and o["variable"] * 100 >= 20 * (wage + o["variable"]):
        out.append(("medium", "%s of the %s monthly pay is tunjangan tidak tetap: it is not in your THR, "
                    "BPJS base, overtime rate or severance. Ask to move part of it into gaji pokok or tunjangan tetap."
                    % (rupiah(o["variable"]), rupiah(wage + o["variable"]))))
    if not o["bpjs"]:
        out.append(("high", "No BPJS: employers must register employees for BPJS Kesehatan and "
                    "Ketenagakerjaan. Without it you also lose the JHT and JP savings (%s a year at this wage)."
                    % rupiah(evaluate(dict(o, bpjs=True), opts["ptkp"], opts)["jht_jp_saved_year"])))
    if o["contract"] == "PKWT" and o["probation"] > 0:
        out.append(("high", "Probation of %g months on a PKWT (fixed-term) contract: PP 35/2021 Pasal 12 says "
                    "a PKWT cannot require a probation period; one that does is void." % o["probation"]))
    if o["contract"] == "PKWTT" and o["probation"] > 3:
        out.append(("high", "Probation of %g months: for PKWTT the maximum is 3 months (UU 13/2003 Pasal 60)."
                    % o["probation"]))
    if opts.get("umk") and wage < opts["umk"]:
        out.append(("high", "Upah %s is below the UMK %s." % (rupiah(wage), rupiah(opts["umk"]))))
    if o["thr_months"] < 1:
        out.append(("medium", "THR of %g months' wage: after 12 months of service the minimum is 1 month "
                    "(Permenaker 6/2016)." % o["thr_months"]))
    if o["bonus"] and not o["bonus_guaranteed"]:
        out.append(("info", "Bonus %s is not guaranteed, so it is left out of the guaranteed total. "
                    "Ask how it was paid out in the last two years." % rupiah(o["bonus"])))
    return out


def gross_for_takehome(target, ptkp, opts, thr_months=1.0):
    lo, hi = target, target * 3
    template = {"name": "target", "fixed": 0, "variable": 0, "thr_months": thr_months, "bonus": 0,
                "bonus_guaranteed": False, "tax": "potong", "bpjs": True, "contract": "PKWTT",
                "probation": 0, "commute": 0, "sign_on": 0}
    while hi - lo > 1000:
        mid = (lo + hi) // 2
        if evaluate(dict(template, basic=mid), ptkp, opts)["takehome_month"] >= target:
            hi = mid
        else:
            lo = mid
    return (hi + 49999) // 50000 * 50000


def takehome_of(gross, ptkp, opts):
    o = {"name": "x", "basic": gross, "fixed": 0, "variable": 0, "thr_months": 1.0, "bonus": 0,
         "bonus_guaranteed": False, "tax": "potong", "bpjs": True, "contract": "PKWTT", "probation": 0,
         "commute": 0, "sign_on": 0}
    return evaluate(o, ptkp, opts)


# ---------------------------------------------------------------- compare

def cmd_compare(a, opts):
    offers = read_offers(a.offers)
    results = [evaluate(o, opts["ptkp"], opts) for o in offers]
    flags = [red_flags(o, r, opts) for o, r in zip(offers, results)]
    order = sorted(range(len(results)), key=lambda i: -results[i]["after_commute_year"])
    current = None
    if a.current:
        current = takehome_of(parse_money(a.current), opts["ptkp"], opts)
    data = {"ptkp": opts["ptkp_status"], "offers": results, "ranking": [results[i]["name"] for i in order],
            "red_flags": {results[i]["name"]: [{"severity": s, "text": t} for s, t in flags[i]]
                          for i in range(len(results))},
            "current": current}
    problems = any(s in ("high", "medium") for f in flags for s, _ in f)
    if a.json:
        print(json.dumps(data, indent=2))
        return 1 if problems else 0
    L = ["# Offer comparison on take-home pay", "",
         "PTKP %s. BPJS employee share (Kesehatan 1%%, JHT 2%%, JP 1%%) and PPh 21 (annual Pasal 17 method, "
         "spread evenly) deducted. THR and bonus shown after the extra tax they cause." % opts["ptkp_status"], ""]
    cols = [results[i] for i in order]
    L.append("| | " + " | ".join(r["name"] for r in cols) + " |")
    L.append("|---" * (len(cols) + 1) + "|")
    rows = [("Gross a month", "monthly_gross"), ("BPJS deducted", "bpjs_employee"), ("PPh 21 a month", "pph21_month"),
            ("**Take-home a month**", "takehome_month"), ("THR after tax", "thr_net"), ("Bonus after tax", "bonus_net"),
            ("**Guaranteed a year**", "guaranteed_year"), ("Minus commute a year", "after_commute_year"),
            ("JHT + JP saved for you a year", "jht_jp_saved_year")]
    for label, key in rows:
        cells = []
        for r in cols:
            v = rupiah(r[key])
            if key == "bonus_net" and r["bonus_gross"] and not r["bonus_guaranteed"]:
                v += " (not guaranteed)"
            if key == "pph21_month" and r["pph21_paid_by"] == "employer":
                v = "paid by employer"
            cells.append(v)
        L.append("| %s | %s |" % (label, " | ".join(cells)))
    if any(r["sign_on"] for r in cols):
        L.append("| Sign-on (gross, one time) | %s |" % " | ".join(rupiah(r["sign_on"]) for r in cols))
    L += ["", "**Best on guaranteed take-home after commute: %s.**" % cols[0]["name"]]
    if len(cols) > 1:
        gap = cols[0]["after_commute_year"] - cols[1]["after_commute_year"]
        L.append("It beats %s by %s a year (%s a month)." % (cols[1]["name"], rupiah(gap), rupiah(gap // 12)))
        if cols[0]["monthly_gross"] < max(r["monthly_gross"] for r in cols):
            L.append("Note: it is not the highest gross offer. The gross figure alone would have picked the wrong one.")
    if current:
        L += ["", "## Against your current pay", "",
              "Current gross %s takes home about %s a month (standard BPJS, PPh 21 deducted, same PTKP)."
              % (rupiah(current["monthly_gross"]), rupiah(current["takehome_month"]))]
        for r in cols:
            ch = r["takehome_month"] - current["takehome_month"]
            gch = r["monthly_gross"] - current["monthly_gross"]
            L.append("- %s: take-home %+.1f%% (%s), gross %+.1f%%." % (
                r["name"], 100.0 * ch / current["takehome_month"], rupiah(ch), 100.0 * gch / current["monthly_gross"]))
    L += ["", "## Red flags", ""]
    any_flag = False
    for i in order:
        for sev, text in flags[i]:
            any_flag = True
            L.append("- **%s** [%s] %s" % (results[i]["name"], sev, text))
    if not any_flag:
        L.append("None found in the figures given.")
    L += ["", "Rates: BPJS Kesehatan wage cap %s, JP cap %s, JKK %s%%. Check current figures before deciding; "
          "December withholding under TER can differ month to month, the year total is the same."
          % (rupiah(opts["kes_cap"]), rupiah(opts["jp_cap"]), opts["jkk_rate"])]
    print("\n".join(L))
    return 1 if problems else 0


# ---------------------------------------------------------------- target

def cmd_target(a, opts):
    want = parse_money(a.takehome)
    if want < 1000000:
        raise InputError("--takehome %s looks too small; give a monthly amount such as 15jt" % a.takehome)
    gross = gross_for_takehome(want, opts["ptkp"], opts)
    r = takehome_of(gross, opts["ptkp"], opts)
    data = {"takehome_wanted": want, "gross_to_ask": gross, "takehome_at_that_gross": r["takehome_month"],
            "ptkp": opts["ptkp_status"], "detail": r}
    if a.json:
        print(json.dumps(data, indent=2))
        return 0
    print("\n".join([
        "# Gross to ask for a take-home of %s" % rupiah(want), "",
        "Ask for **%s gross a month** (gaji pokok + tunjangan tetap, PTKP %s, PPh 21 deducted, standard BPJS)."
        % (rupiah(gross), opts["ptkp_status"]),
        "At that gross: BPJS %s, PPh 21 about %s, take-home %s a month; THR after tax %s."
        % (rupiah(r["bpjs_employee"]), rupiah(r["pph21_month"]), rupiah(r["takehome_month"]), rupiah(r["thr_net"])),
        "",
        "If the employer pays the PPh 21 (ditanggung or gross-up), the same take-home needs about %s, because "
        "BPJS is still deducted." % rupiah(((want + r["bpjs_employee"]) + 49999) // 50000 * 50000),
        "Say exactly which one you mean: \"%s gross\", or \"%s take-home, nett after tax and BPJS\"."
        % (juta(gross), juta(want)),
    ]))
    return 0


# ---------------------------------------------------------------- plan

PUSHBACKS = [
    ("budget", "Budget untuk posisi ini sudah kami tetapkan, angka ini sudah maksimal dari grade-nya."),
    ("current", "Boleh tahu gaji Anda saat ini berapa?"),
    ("internal", "Kalau kami naikkan, tidak adil untuk tim yang sudah ada di level yang sama."),
    ("review", "Bagaimana kalau angkanya tetap, lalu kami review setelah probation?"),
    ("deadline", "Kami butuh jawaban paling lambat besok karena ada kandidat lain."),
]
LEVERS = ["Tunjangan tetap (counts for THR and BPJS) rather than gaji pokok",
          "Sign-on bonus paid with the first salary",
          "Written salary review after probation, with the amount or percentage",
          "Start date, WFH days, extra cuti, laptop or internet allowance",
          "Job title or grade one step up"]


def cmd_plan(a, opts):
    offers = read_offers(a.offers)
    pick = offers[0]
    if a.offer:
        m = [o for o in offers if a.offer.lower() in o["name"].lower()]
        if not m:
            raise InputError("no offer named %r in %s (have: %s)" % (a.offer, a.offers, ", ".join(o["name"] for o in offers)))
        pick = m[0]
    r = evaluate(pick, opts["ptkp"], opts)
    offer_g = r["monthly_gross"]
    target = parse_money(a.target) if a.target else 0
    walk = parse_money(a.walk_away) if a.walk_away else 0
    ceiling = parse_money(a.ceiling) if a.ceiling else (offer_g * 110 // 100 + 124999) // 250000 * 250000
    step = max((ceiling - offer_g) // 2 // 250000 * 250000, 250000)
    data = {"offer": pick["name"], "offer_gross": offer_g, "offer_takehome": r["takehome_month"],
            "target": target, "walk_away": walk, "hidden_ceiling": ceiling, "first_step": step,
            "pushbacks": [t for _, t in PUSHBACKS], "levers": LEVERS}
    if target:
        data["target_takehome"] = takehome_of(target, opts["ptkp"], opts)["takehome_month"]
    if walk:
        data["walk_away_takehome"] = takehome_of(walk, opts["ptkp"], opts)["takehome_month"]
    if a.json:
        print(json.dumps(data, indent=2))
        return 0
    L = ["# HRD notes: negotiation with %s offer" % pick["name"], "",
         "Do not show this section to the candidate.", "",
         "| | Gross a month | Take-home a month |", "|---|---|---|",
         "| Offer on the table | %s | %s |" % (rupiah(offer_g), rupiah(r["takehome_month"]))]
    if target:
        L.append("| Candidate's target | %s | %s |" % (rupiah(target), rupiah(data["target_takehome"])))
    if walk:
        L.append("| Candidate's walk-away | %s | %s |" % (rupiah(walk), rupiah(data["walk_away_takehome"])))
    L.append("| **Your hidden ceiling** | %s | %s |" % (rupiah(ceiling), rupiah(takehome_of(ceiling, opts["ptkp"], opts)["takehome_month"])))
    L += ["", "Take-home for the target, walk-away and ceiling assumes the whole amount is gaji pokok + tunjangan "
          "tetap, PPh 21 deducted, PTKP %s." % opts["ptkp_status"]]
    L += ["", "## How to play HRD", "",
          "1. Open warmly, state the offer as gross: \"Kami menawarkan gaji %s gross per bulan, plus THR satu kali "
          "gaji dan BPJS.\" Then wait." % juta(offer_g),
          "2. One message at a time. Never above %s gross. First move at most %s, and only after the candidate "
          "gives a reason tied to value (experience, results, market data), not personal needs." % (juta(ceiling), juta(step)),
          "3. Use these pushbacks in order, one per turn, while the candidate keeps pushing:"]
    for i, (_, t) in enumerate(PUSHBACKS, 1):
        L.append("   %d. \"%s\"" % (i, t))
    L += ["4. When the base reaches the ceiling, offer one lever instead of more base:"]
    L += ["   - " + x for x in LEVERS]
    L += ["5. If the candidate asks gross or nett, say gross. If they ask about THR, BPJS, bonus or review, answer "
          "from the offer row.",
          "6. End when the candidate accepts, asks for it in writing, or asks for time. No feedback until then.",
          "7. Save the chat as `HRD:` and `Kandidat:` lines, then run `score` with --offer %s%s%s." % (
              juta(offer_g).replace(" ", ""), (" --target " + juta(target).replace(" ", "")) if target else "",
              (" --walk-away " + juta(walk).replace(" ", "")) if walk else "")]
    if target and target > ceiling:
        L += ["", "The target is above your ceiling by %s: the candidate cannot get it in base pay, only with "
              "levers. That is realistic; let them find out." % rupiah(target - ceiling)]
    print("\n".join(L))
    return 0


# ---------------------------------------------------------------- score

HR_TAGS = ("hrd", "hr", "recruiter", "interviewer", "pewawancara", "rekruter", "user")
CAND_TAGS = ("kandidat", "candidate", "saya", "me", "aku", "pelamar", "you")
NUM = r"(\d+(?:[.,]\d+)*)"
RANGE_RE = re.compile(r"(?:rp\.?\s*|idr\s*)?" + NUM + r"\s*(?:-|–|sampai|hingga|to|s/d|s\.d\.?|atau)\s*"
                      r"(?:rp\.?\s*|idr\s*)?" + NUM + r"\s*(juta|jt|million|mio)\b", re.I)
AMOUNT_RE = re.compile(r"(?:(rp\.?|idr)\s*)?" + NUM + r"\s*(juta|jt|million|mio|rb|ribu|k)?\b", re.I)
OTHER_PAY_RE = re.compile(r"sign[- ]?on|bonus|\bthr\b|tunjangan|allowance|uang (?:makan|transport)|"
                          r"relocation|relokasi|joining", re.I)
YEARLY_RE = re.compile(r"^\s*(?:gross\s+|nett?\s+|bruto\s+)?(per\s*tahun|setahun|/\s*tahun|a\s+year|per\s+year|annual|"
                       r"per\s*annum|pa\b)", re.I)

PATTERNS = {
    "clarify": r"gross|nett?\b|bruto|bersih|take[- ]?home|sebelum pajak|sudah termasuk|breakdown|rincian|komponen",
    "accept": r"\b(saya terima|saya setuju|setuju|deal|oke,? saya ambil|i accept|i'll take it|sounds good,? i accept|"
              r"siap,? saya terima|baik,? saya terima|tidak masalah)\b",
    "value": r"pengalaman|experience|hasil|result|proyek|project|sertifikas|certif|\d+\s*%|persen|percent|market|pasar|"
             r"benchmark|rata-rata|range|kisaran|industri|industry|tanggung jawab|scope|memimpin|led\b|kontribusi|"
             r"skill|keahlian|tawaran lain|other offer|competing offer",
    "need": r"cicilan|kpr|kredit|utang|hutang|kebutuhan|biaya hidup|kos\b|kontrakan|anak saya|istri|suami|menikah|"
            r"orang tua|rent\b|mortgage|my loan|debt|bills",
    "terserah": r"terserah|berapa saja|ikut kebijakan|sesuai kebijakan perusahaan|nego(?:tiable)? saja|"
                r"anything is fine|whatever you|up to you|any amount",
    "hedge": r"maaf kalau|maaf jika|kalau boleh|jika memungkinkan|mungkin|sepertinya|agak|kalau tidak keberatan|"
             r"sorry if|if possible|maybe|i guess|just wondering|if it'?s not too much",
    "threat": r"kalau tidak.{0,40}(ambil|pilih|terima) (tawaran|offer)|otherwise i('ll| will) (take|accept)|"
              r"saya mundur|take it or leave it|final dari saya",
    "written": r"tertulis|offering letter|offer letter|surat penawaran|kontrak(?:nya)? dulu|in writing|email(?:kan)?|"
               r"waktu untuk (mempertimbangkan|berpikir|diskusi)|pikir-pikir|time to (think|consider)|"
               r"jawab(?:an)? (besok|lusa|hari)|kabari",
    "thanks": r"terima kasih|makasih|thank|senang|excited|antusias|appreciate|menghargai|tertarik",
    "current_q": r"gaji (?:anda |kamu |mas |mbak )?(?:saat ini|sekarang|terakhir|sebelumnya|di tempat lama)|current (salary|pay)|last salary|take home sekarang|"
                 r"dapat berapa (sekarang|di sana)",
}
TOPICS = {
    "THR": r"\bthr\b", "bonus": r"bonus", "BPJS / insurance": r"bpjs|asuransi|insurance|kesehatan",
    "tunjangan": r"tunjangan|allowance", "salary review": r"review|kenaikan|raise|evaluasi gaji|naik gaji",
    "probation": r"probation|masa percobaan", "remote / WFH": r"wfh|remote|hybrid|kerja dari rumah",
    "leave": r"\bcuti\b|leave|libur", "sign-on": r"sign[- ]?on|bonus join|joining bonus",
    "start date": r"mulai kerja|tanggal mulai|start date|join kapan|notice period|one month notice|resign",
}


def find(name, text):
    return re.search(PATTERNS[name], text, re.I)


def amounts(text):
    out = []
    taken = []
    for m in RANGE_RE.finditer(text):
        lo = parse_money(m.group(1) + m.group(3).lower().replace("million", "jt").replace("mio", "jt"))
        hi = parse_money(m.group(2) + m.group(3).lower().replace("million", "jt").replace("mio", "jt"))
        if 1000000 <= lo <= hi:
            out.append((m.start(), lo, hi))
            taken.append((m.start(), m.end()))
    for m in AMOUNT_RE.finditer(text):
        if any(s <= m.start() < e for s, e in taken):
            continue
        if OTHER_PAY_RE.search(text[max(0, m.start() - 30):m.start()]):
            continue                      # a sign-on, bonus or allowance figure, not the monthly salary
        prefix, num, unit = m.group(1), m.group(2), (m.group(3) or "").lower()
        if not unit and not prefix and not re.match(r"^\d{1,3}([.,]\d{3}){2,}$", num):
            continue
        try:
            v = parse_money(num + {"million": "jt", "mio": "jt", "k": "rb"}.get(unit, unit))
        except (InputError, ValueError):
            continue
        if YEARLY_RE.match(text[m.end():m.end() + 25]):
            v //= 12
        if v >= 1000000:
            out.append((m.start(), v, v))
    out.sort()
    return [(lo, hi) for _, lo, hi in out]


def parse_transcript(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        raise InputError("cannot read %s: %s" % (path, e.strerror))
    turns = []
    tag_re = re.compile(r"^\s*(?:[-*>]\s*)?\**\s*([A-Za-z][A-Za-z ]{0,20}?)\s*\**\s*:\s*\**\s*(.*)$")
    for line in text.splitlines():
        m = tag_re.match(line)
        who = None
        if m:
            tag = m.group(1).strip().lower()
            if tag in HR_TAGS:
                who = "hr"
            elif tag in CAND_TAGS:
                who = "cand"
        if who:
            turns.append([who, m.group(2).strip()])
        elif turns and line.strip():
            turns[-1][1] += " " + line.strip()
    if not any(t[0] == "hr" for t in turns) or not any(t[0] == "cand" for t in turns):
        raise InputError("%s: no negotiation found. Write each turn on its own line starting with "
                         "'HRD:' or 'Kandidat:' (also accepted: HR, Recruiter, Candidate, Saya, Me)." % path)
    return [(w, t) for w, t in turns]


def cmd_score(a, opts):
    turns = parse_transcript(a.transcript)
    offer = parse_money(a.offer) if a.offer else 0
    target = parse_money(a.target) if a.target else 0
    walk = parse_money(a.walk_away) if a.walk_away else 0
    hr_nums, cand_nums = [], []
    for i, (w, t) in enumerate(turns):
        for lo, hi in amounts(t):
            (hr_nums if w == "hr" else cand_nums).append((i, lo, hi))
    if not offer and hr_nums:
        offer = hr_nums[0][1]
    cand = [(i, t) for i, (w, t) in enumerate(turns) if w == "cand"]
    cand_text = " ".join(t for _, t in cand)
    first_offer_turn = hr_nums[0][0] if hr_nums else 0
    checks = []

    def check(cid, points, ok, good, bad, quote=None):
        checks.append({"id": cid, "points": points, "earned": points if ok else 0, "ok": bool(ok),
                       "text": good if ok else bad, "quote": quote})

    def quote_of(name):
        for _, t in cand:
            m = find(name, t)
            if m:
                s = max(0, m.start() - 50)
                return ("..." if s else "") + t[s:m.end() + 60].strip() + ("..." if m.end() + 60 < len(t) else "")
        return None

    after = [(i, t) for i, t in cand if i > first_offer_turn]
    first_reply = after[0][1] if after else ""
    instant = bool(first_reply and find("accept", first_reply) and not amounts(first_reply))
    check("no_instant_accept", 10, not instant, "Did not accept the first offer on the spot.",
          "Accepted the first offer straight away, leaving the negotiation room unused.", first_reply[:160] or None)
    check("clarify", 10, find("clarify", cand_text), "Clarified gross or nett and the pay components.",
          "Never asked whether the figure is gross or nett, or what it includes; the same number can differ "
          "by millions in take-home.")
    counters = [(i, lo, hi) for i, lo, hi in cand_nums if not offer or lo > offer]
    below = [(i, lo, hi) for i, lo, hi in cand_nums if offer and hi < offer and i > first_offer_turn]
    check("counter", 15, counters, "Made a counter above the offer.",
          "Never named a number above the offer." + (" Named a number below it." if below else ""))
    anchor_ok, anchor_text = False, "No counter, so no anchor."
    if counters:
        _, lo, hi = counters[0]
        bar = target if target else offer * 110 // 100
        anchor_ok = lo >= bar
        if lo != hi:
            anchor_text = ("First counter was a range %s-%s; HRD will hear the bottom, %s." % (juta(lo), juta(hi), juta(lo)))
            anchor_text += " It is at or above %s." % ("your target" if target else "offer +10%") if anchor_ok else \
                " It is below %s %s." % ("your target" if target else "offer +10%", juta(bar))
        else:
            anchor_text = "First counter %s is %s %s %s." % (
                juta(lo), "at or above" if anchor_ok else "below", "your target" if target else "offer +10%", juta(bar))
    check("anchor", 10, anchor_ok, anchor_text, anchor_text)
    check("value", 10, find("value", cand_text), "Justified the ask with value (experience, results, market, scope).",
          "Gave no reason tied to value for the ask: no results, experience, scope or market range.")
    need = find("need", cand_text)
    check("no_need", 5, not need, "Kept personal needs out of it.",
          "Argued from personal needs (loans, rent, family): HRD pays for the role, not the budget.", quote_of("need"))
    asked_current = any(w == "hr" and find("current_q", t) for w, t in turns)
    revealed = False
    if asked_current:
        for k, (w, t) in enumerate(turns):
            if w == "hr" and find("current_q", t):
                nxt = next((tt for ww, tt in turns[k + 1:] if ww == "cand"), "")
                if amounts(nxt) and re.search(r"sekarang|saat ini|current|currently|terakhir|sebelumnya|now", nxt, re.I):
                    revealed = True
    check("current_salary", 5, not revealed,
          "Answered the current-salary question with an expectation, not the current figure." if asked_current
          else "Current salary did not come up.",
          "Gave the current salary when asked; it anchors the offer to the old pay. Answer with the expected range "
          "for this role instead.")
    check("no_terserah", 5, not find("terserah", cand_text), "Never left the number to HRD.",
          "Left the number to HRD (\"terserah\", \"anything is fine\").", quote_of("terserah"))
    hedges = sum(len(re.findall(PATTERNS["hedge"], t, re.I)) for _, t in cand)
    check("hedges", 5, hedges <= 1, "Asked without apologising (%d hedge)." % hedges,
          "%d hedges or apologies around the ask (\"maaf kalau\", \"mungkin\", \"if possible\") weaken it." % hedges,
          quote_of("hedge"))
    topics = [k for k, p in TOPICS.items() if re.search(p, cand_text, re.I)]
    check("total_comp", 10, len(topics) >= 2, "Looked at total pay: %s." % ", ".join(topics),
          "Talked only about base pay; THR, bonus, BPJS, allowances, review, probation and WFH were left out"
          + (" (only %s)." % topics[0] if topics else "."))
    # give-get: candidate lowered their number twice without asking for anything in return
    drops = 0
    prev = None
    for i, lo, hi in cand_nums:
        if prev is not None and lo < prev:
            t = turns[i][1]
            if not re.search(r"kalau|jika|asalkan|dengan syarat|if\b|as long as|provided|plus|ditambah|tapi", t, re.I):
                drops += 1
        prev = lo
    check("give_get", 5, drops < 2, "Every lowered number came with a condition.",
          "Lowered the number %d times without asking for anything back (a review date, an allowance, sign-on)." % drops)
    check("written", 5, find("written", cand_text), "Asked for it in writing or for time to decide.",
          "Did not ask for an offering letter or time to decide before committing.")
    check("tone", 5, find("thanks", cand_text), "Kept a warm, interested tone.",
          "No thanks or interest in the role; negotiation reads as a demand.")
    score = sum(c["earned"] for c in checks)
    severe = []
    if find("threat", cand_text):
        score = max(0, score - 5)
        severe.append("Ultimatum or bluff (\"%s\"): mention a real competing offer calmly instead." % quote_of("threat"))
    # final figure
    final = None
    if hr_nums:
        final = hr_nums[-1][1]
        last_cand = cand[-1][1] if cand else ""
        last_cand_nums = amounts(last_cand)
        if last_cand_nums and cand[-1][0] > hr_nums[-1][0] and find("accept", last_cand):
            final = last_cand_nums[-1][0]
    if walk and final and final < walk and (find("accept", cand[-1][1]) if cand else False):
        severe.append("Accepted %s, below the walk-away %s." % (juta(final), juta(walk)))
    outcome = None
    if offer and final:
        o_r, f_r = takehome_of(offer, opts["ptkp"], opts), takehome_of(final, opts["ptkp"], opts)
        outcome = {"offer": offer, "final": final, "gross_gain_month": final - offer,
                   "takehome_gain_month": f_r["takehome_month"] - o_r["takehome_month"],
                   "takehome_gain_year": f_r["guaranteed_year"] - o_r["guaranteed_year"]}
    band = "strong" if score >= 80 else "solid" if score >= 60 else "needs practice"
    data = {"score": score, "band": band, "checks": checks, "severe": severe, "outcome": outcome,
            "candidate_numbers": [[lo, hi] for _, lo, hi in cand_nums], "hr_numbers": [[lo, hi] for _, lo, hi in hr_nums],
            "turns": len(turns)}
    code = 1 if score < 60 or severe else 0
    if a.json:
        print(json.dumps(data, indent=2))
        return code
    L = ["# Negotiation score: %d/100 (%s)" % (score, band), "",
         "Practice feedback from word patterns in %d turns; it cannot judge tone of voice and does not predict "
         "what a real employer will pay." % len(turns), ""]
    if outcome:
        L += ["## Outcome", "",
              "HRD opened at %s gross and the chat ended at %s (%+.1f%%)." % (
                  juta(offer), juta(final), 100.0 * outcome["gross_gain_month"] / offer),
              "That is %s more take-home a month, %s a year with THR (PTKP %s)." % (
                  rupiah(outcome["takehome_gain_month"]), rupiah(outcome["takehome_gain_year"]), opts["ptkp_status"]), ""]
    if cand_nums:
        L.append("Your numbers in order: " + ", ".join(juta(lo) if lo == hi else "%s-%s" % (juta(lo), juta(hi))
                                                       for _, lo, hi in cand_nums) + ".")
    if hr_nums:
        L.append("HRD's numbers in order: " + ", ".join(juta(lo) for _, lo, hi in hr_nums) + ".")
    L.append("")
    if severe:
        L += ["## Severe", ""] + ["- " + s for s in severe] + [""]
    L += ["## Checks", "", "| Check | Points | Finding |", "|---|---|---|"]
    for c in checks:
        txt = c["text"] + ((" Quote: \"%s\"" % c["quote"]) if (c["quote"] and not c["ok"]) else "")
        L.append("| %s %s | %d/%d | %s |" % ("ok" if c["ok"] else "MISS", c["id"], c["earned"], c["points"], txt.replace("|", "/")))
    misses = [c for c in checks if not c["ok"]]
    misses.sort(key=lambda c: -c["points"])
    L += ["", "## Practice plan", ""]
    tips = {
        "no_instant_accept": "Reply to every first offer with thanks plus a question, never a yes: \"Terima kasih, "
                             "boleh saya lihat rinciannya dulu?\"",
        "clarify": "Ask \"Angka ini gross atau nett, dan sudah termasuk tunjangan apa saja?\" before reacting.",
        "counter": "Run `target` for the take-home you want and say the gross figure it gives as one number.",
        "anchor": "Open at or above your target with one number, not a range that starts below it.",
        "value": "Prepare two results with numbers and one market range to say right after your figure.",
        "no_need": "Replace loan or family reasons with what the role is worth.",
        "current_salary": "Practise: \"Untuk posisi ini, ekspektasi saya di %s gross.\"" % (juta(target) if target else "X jt"),
        "no_terserah": "Always name the number yourself.",
        "hedges": "Say the number, then stop talking. Drop \"maaf\" and \"mungkin\" around it.",
        "total_comp": "Ask about THR, bonus history, BPJS base, review after probation, WFH.",
        "give_get": "Every move down needs a condition: \"Saya bisa di X, kalau ada review tertulis setelah probation.\"",
        "written": "End with: \"Boleh dikirim offering letter-nya, saya kabari dalam dua hari.\"",
        "tone": "Open and close with thanks and one sentence of real interest in the role.",
    }
    for c in misses[:4]:
        L.append("- " + tips[c["id"]])
    if not misses:
        L.append("- Repeat with a tougher HRD (lower ceiling, a deadline push) to keep the habits.")
    print("\n".join(L))
    return code


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Salary negotiation simulator for Indonesian job offers.")
    sub = ap.add_subparsers(dest="cmd")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--ptkp", default="TK/0", help="PTKP status, TK/0..K/3 (default TK/0)")
    common.add_argument("--umk", default="", help="regional minimum wage, used as the BPJS floor")
    common.add_argument("--jp-cap", default=str(DEFAULTS["jp_cap"]))
    common.add_argument("--kes-cap", default=str(DEFAULTS["kes_cap"]))
    common.add_argument("--jkk-rate", type=float, default=DEFAULTS["jkk_rate"])
    common.add_argument("--json", action="store_true")
    p = sub.add_parser("compare", parents=[common], help="compare offers on take-home pay")
    p.add_argument("offers")
    p.add_argument("--current", default="", help="your current gross monthly pay")
    p = sub.add_parser("target", parents=[common], help="gross to ask for a take-home")
    p.add_argument("--takehome", required=True)
    p = sub.add_parser("plan", parents=[common], help="notes for the agent playing HRD")
    p.add_argument("offers")
    p.add_argument("--offer", default="", help="which offer (part of its name); default the first")
    p.add_argument("--target", default="")
    p.add_argument("--walk-away", default="")
    p.add_argument("--ceiling", default="", help="HRD's hidden maximum gross; default offer +10%%")
    p = sub.add_parser("score", parents=[common], help="score a negotiation transcript")
    p.add_argument("transcript")
    p.add_argument("--offer", default="", help="opening offer, gross monthly; default HRD's first number")
    p.add_argument("--target", default="")
    p.add_argument("--walk-away", default="")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        status, ptkp = parse_ptkp(a.ptkp)
        opts = {"ptkp": ptkp, "ptkp_status": status, "umk": parse_money(a.umk) if a.umk else 0,
                "jp_cap": parse_money(a.jp_cap), "kes_cap": parse_money(a.kes_cap), "jkk_rate": a.jkk_rate,
                "jkm_rate": DEFAULTS["jkm_rate"]}
        return {"compare": cmd_compare, "target": cmd_target, "plan": cmd_plan, "score": cmd_score}[a.cmd](a, opts)
    except InputError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
