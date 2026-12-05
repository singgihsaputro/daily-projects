#!/usr/bin/env python3
"""Check PPN and withholding tax on Indonesian invoices (faktur) from a CSV.

For each invoice it recomputes the DPP, the PPN in force on the invoice date
(10%, 11%, or from 2025 12% of DPP nilai lain for ordinary goods and services
and 12% of the price for luxury goods), the withholding the buyer owes (PPh 23,
final PPh 4(2) for land and building rent and construction, or the 0,5% final
rate for a vendor with an SK PP 55), the invoice total and the amount to
transfer, and explains every difference. Standard library only; it only reads
the file.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
from fractions import Fraction as F

D = datetime.date

ALIASES = {
    "invoice": ["no_faktur", "nomor_faktur", "no_invoice", "nomor_invoice", "invoice_no", "invoice_number",
                "invoice", "faktur", "no_tagihan", "nomor_tagihan", "document_no"],
    "date": ["tanggal", "tgl", "tanggal_faktur", "tgl_faktur", "date", "invoice_date"],
    "seller": ["penjual", "vendor", "pemasok", "supplier", "seller", "nama_penjual", "nama_vendor"],
    "buyer": ["pembeli", "pelanggan", "customer", "buyer", "nama_pembeli"],
    "item": ["uraian", "keterangan", "nama_barang", "barang_jasa", "item", "description", "deskripsi"],
    "type": ["jenis", "jenis_transaksi", "kategori", "type", "category"],
    "qualification": ["kualifikasi", "kualifikasi_usaha", "qualification"],
    "qty": ["qty", "kuantitas", "kuantum", "banyaknya", "quantity"],
    "unit_price": ["harga_satuan", "unit_price"],
    "discount": ["diskon", "potongan_harga", "discount"],
    "amount": ["harga_jual", "dpp", "subtotal", "jumlah_harga", "nilai", "amount", "line_total"],
    "inclusive": ["termasuk_ppn", "harga_termasuk_ppn", "incl_ppn", "price_includes_vat", "inclusive"],
    "luxury": ["mewah", "barang_mewah", "kena_ppnbm", "luxury"],
    "exempt": ["bebas_ppn", "dibebaskan", "tidak_dipungut", "vat_exempt", "exempt"],
    "ppn": ["ppn", "vat", "ppn_dipungut"],
    "pph": ["pph", "pph_dipotong", "pph23", "pph_23", "withholding", "wht"],
    "total": ["total", "grand_total", "total_tagihan", "jumlah_tagihan"],
    "paid": ["dibayar", "ditransfer", "jumlah_dibayar", "paid", "net_paid"],
    "seller_npwp": ["npwp_penjual", "npwp_vendor", "npwp_pemasok", "seller_npwp", "vendor_npwp", "npwp"],
    "buyer_npwp": ["npwp_pembeli", "buyer_npwp"],
    "seller_pkp": ["penjual_pkp", "vendor_pkp", "pkp", "seller_pkp"],
    "pp55": ["sk_pp55", "sk_pp_55", "pp55", "pp_55", "sk_umkm"],
    "withholder": ["pemotong_pph", "pembeli_pemotong", "buyer_withholds", "withholding_agent"],
    "collector": ["pemungut_ppn", "pembeli_pemungut", "vat_collector"],
}
LINE_FIELDS = ("item", "type", "qualification", "qty", "unit_price", "discount", "amount", "inclusive",
               "luxury", "exempt")

TYPES = {
    "barang": "goods", "goods": "goods", "bkp": "goods",
    "jasa": "service", "service": "service", "services": "service", "jkp": "service",
    "jasa_konsultan": "service", "jasa_teknik": "service", "jasa_manajemen": "service",
    "sewa": "rent", "rent": "rent", "rental": "rent", "sewa_alat": "rent", "sewa_peralatan": "rent",
    "sewa_kendaraan": "rent", "sewa_mesin": "rent",
    "sewa_bangunan": "building_rent", "sewa_tanah": "building_rent", "sewa_tanah_bangunan": "building_rent",
    "sewa_gedung": "building_rent", "sewa_ruko": "building_rent", "sewa_kantor": "building_rent",
    "sewa_gudang": "building_rent", "building_rent": "building_rent",
    "konstruksi": "construction", "jasa_konstruksi": "construction", "pekerjaan_konstruksi": "construction",
    "construction": "construction",
    "konstruksi_terintegrasi": "integrated_construction", "integrated_construction": "integrated_construction",
    "konsultansi_konstruksi": "construction_consulting", "construction_consulting": "construction_consulting",
    "royalti": "royalty", "royalty": "royalty",
}
TYPE_LABEL = {
    "goods": "barang", "service": "jasa", "rent": "sewa", "building_rent": "sewa tanah/bangunan",
    "construction": "konstruksi", "integrated_construction": "konstruksi terintegrasi",
    "construction_consulting": "konsultansi konstruksi", "royalty": "royalti",
}
CONSTRUCTION_KINDS = ("construction", "integrated_construction", "construction_consulting")
CONSTRUCTION_RATES = [
    ("pekerjaan konstruksi, kecil or perseorangan", F(175, 10000)),
    ("pekerjaan konstruksi, menengah or besar, and konstruksi terintegrasi", F(265, 10000)),
    ("konsultansi konstruksi", F(35, 1000)),
    ("work without a certificate", F(4, 100)),
    ("konsultansi konstruksi without a certificate", F(6, 100)),
]
UNCERTIFIED = {"tanpa_sertifikat", "tidak_bersertifikat", "tanpa_sbu", "tidak_ada", "tidak", "uncertified", "none"}
SMALL = {"kecil", "perseorangan", "kecil_perseorangan", "small", "individual"}
LARGE = {"menengah", "besar", "menengah_besar", "medium", "large"}

MONTHS = {}
for _i, _names in enumerate([
        ("jan", "januari", "january"), ("feb", "februari", "pebruari", "february"), ("mar", "maret", "march"),
        ("apr", "april"), ("mei", "may"), ("jun", "juni", "june"), ("jul", "juli", "july"),
        ("agu", "agt", "agus", "agustus", "aug", "august"), ("sep", "sept", "september"),
        ("okt", "oct", "oktober", "october"), ("nov", "nop", "november", "nopember"),
        ("des", "dec", "desember", "december")]):
    for _n in _names:
        MONTHS[_n] = _i + 1
YES = {"ya", "y", "yes", "true", "1", "iya", "v", "x"}


# ------------------------------------------------------------------ parsing

def norm(text):
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")


def parse_amount(text):
    """'Rp 1.250.000', '1,250,000', '1.250.000,50', '12,5 jt', '750rb' -> Fraction; '' -> None."""
    s = (text or "").strip().lower().replace("\xa0", "").replace(" ", "")
    s = s.replace("rp.", "").replace("rp", "").replace("idr", "")
    if s in ("", "-"):
        return None
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = s.strip("-()")
    mult = 1
    for suffix, m in (("juta", 10 ** 6), ("jt", 10 ** 6), ("ribu", 1000), ("rb", 1000), ("k", 1000)):
        if s.endswith(suffix):
            s, mult = s[:-len(suffix)], m
            break
    if "." in s and "," in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        s = s.replace("," if dec == "." else ".", "").replace(dec, ".")
    elif "." in s:
        if re.match(r"^\d{1,3}(\.\d{3})+$", s) and mult == 1:
            s = s.replace(".", "")
    elif "," in s:
        if re.match(r"^\d{1,3}(,\d{3})+$", s) and mult == 1:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    if not re.match(r"^\d+(\.\d+)?$", s):
        raise ValueError("not an amount: %r" % text)
    value = F(s) * mult
    return -value if neg else value


def parse_date(text):
    s = (text or "").strip()
    if not s:
        return None
    try:
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
        if m:
            return D(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$", s)
        if m:
            return D(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        m = re.match(r"^(\d{1,2})[ -]([A-Za-z]+)[ -](\d{4})$", s)
        if m and m.group(2).lower() in MONTHS:
            return D(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
    except ValueError:
        pass
    raise ValueError("not a date: %r" % text)


def yes(value):
    return (value or "").strip().lower() in YES


def round_rp(value):
    """Nearest Rupiah, halves away from zero."""
    v = F(value)
    return int((v + F(1, 2)) // 1) if v >= 0 else -int((-v + F(1, 2)) // 1)


def rp(value):
    v = round_rp(value)
    return ("-Rp" if v < 0 else "Rp") + "{:,}".format(abs(v)).replace(",", ".")


def pct(rate):
    s = ("%.2f" % (float(rate) * 100)).rstrip("0").rstrip(".")
    return s.replace(".", ",") + "%"


def read_table(text):
    """(columns, [(sheet row number, cells)]) after the first row that looks like an invoice header."""
    sample = [l for l in text.splitlines() if l.strip()][:10]
    delim = max([",", ";", "\t", "|"], key=lambda d: sum(l.count(d) for l in sample)) if sample else ","
    rows = [(i, r) for i, r in enumerate(csv.reader(io.StringIO(text), delimiter=delim), 1)
            if any(c.strip() for c in r)]
    for pos, (_, row) in enumerate(rows[:10]):
        names = [norm(c) for c in row]
        cols = {}
        for key, options in ALIASES.items():
            for option in options:
                if option in names:
                    cols[key] = names.index(option)
                    break
        if ("amount" in cols or "unit_price" in cols) and len(cols) >= 2:
            return cols, rows[pos + 1:]
    return {}, []


def cell(cols, row, key):
    i = cols.get(key)
    return row[i].strip() if i is not None and i < len(row) else ""


def group_invoices(cols, rows):
    """Rows with the same invoice number are lines of one invoice; a blank number continues the one above."""
    invoices, by_no = [], {}
    for lineno, row in rows:
        no = cell(cols, row, "invoice")
        if "invoice" in cols and not no and invoices:
            inv = invoices[-1]
        else:
            key = no or "row %d" % lineno
            inv = by_no.get(key)
            if inv is None:
                inv = {"no": key, "row": lineno, "lines": [], "fields": {}}
                by_no[key] = inv
                invoices.append(inv)
        line = dict((k, cell(cols, row, k)) for k in LINE_FIELDS)
        line["row"] = lineno
        inv["lines"].append(line)
        for key in cols:
            if key not in LINE_FIELDS and key not in inv["fields"] and cell(cols, row, key):
                inv["fields"][key] = cell(cols, row, key)
    return invoices


# ------------------------------------------------------------------ rules

def ppn_rule(day, luxury):
    """(rate, DPP factor, label) of the PPN in force on that day."""
    if day < D(2022, 4, 1):
        return F(10, 100), F(1), "10% x DPP"
    if day < D(2025, 1, 1):
        return F(11, 100), F(1), "11% x DPP"
    if luxury and day >= D(2025, 2, 1):
        return F(12, 100), F(1), "12% x harga jual (barang mewah)"
    return F(12, 100), F(11, 12), "12% x DPP nilai lain (11/12 x harga jual)"


def pph_rule(kind, qualification, has_npwp, pp55):
    """(short name, full name, rate) of the withholding on this kind of payment; rate None if unknown."""
    q = norm(qualification)
    if kind in ("service", "rent") and pp55:
        return "PP 55", "PPh final UMKM (SK PP 55/2022)", F(5, 1000)
    if kind in ("service", "rent", "royalty"):
        rate = F(15, 100) if kind == "royalty" else F(2, 100)
        if not has_npwp:
            return "PPh 23", "PPh 23, no NPWP (+100%)", rate * 2
        return "PPh 23", "PPh 23", rate
    if kind == "building_rent":
        return "PPh 4(2)", "PPh 4(2) final, sewa tanah/bangunan", F(10, 100)
    uncertified = q in UNCERTIFIED
    if kind == "construction":
        if uncertified:
            return "PPh 4(2)", "PPh 4(2) final, konstruksi tanpa sertifikat", F(4, 100)
        if q in SMALL:
            return "PPh 4(2)", "PPh 4(2) final, konstruksi kecil/perseorangan", F(175, 10000)
        if q in LARGE:
            return "PPh 4(2)", "PPh 4(2) final, konstruksi menengah/besar", F(265, 10000)
        return "PPh 4(2)", "PPh 4(2) final, konstruksi", None
    if kind in ("integrated_construction", "construction_consulting"):
        name = "PPh 4(2) final, " + TYPE_LABEL[kind]
        if not q:
            return "PPh 4(2)", name, None
        if kind == "integrated_construction":
            return "PPh 4(2)", name, F(4, 100) if uncertified else F(265, 10000)
        return "PPh 4(2)", name, F(6, 100) if uncertified else F(35, 1000)
    return None, None, None


def npwp_state(raw):
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return "missing", ""
    if len(digits) in (16, 22):
        return "ok", digits
    if len(digits) == 15:
        return "old15", digits
    return "invalid", digits


def diagnose_ppn(charged, dpp, exempt, day, luxury, inclusive, eff, label, tol):
    def close(v):
        return abs(charged - v) <= max(tol, abs(v) / 10000)
    if day >= D(2025, 1, 1) and not luxury and close(dpp * F(12, 100)):
        return ("That is 12% of the full price. Since 2025 goods and services that are not luxury goods pay "
                "12% of DPP nilai lain (11/12 of the price), which comes to 11% (PMK 131/2024); 12% of the full "
                "price is only for luxury goods. Ask the seller for a replacement faktur (faktur pengganti).")
    if day < D(2025, 1, 1) and close(dpp * F(12, 100)):
        return "That is 12%, which applies only from 1 January 2025. Ask for a replacement faktur."
    if luxury and day >= D(2025, 2, 1) and close(dpp * F(11, 100)):
        return ("That is 11% (12% of 11/12). Luxury goods (subject to PPnBM) pay 12% of the full price from "
                "1 February 2025. Ask for a replacement faktur.")
    if day >= D(2022, 4, 1) and close(dpp * F(10, 100)):
        return "That is 10%, the rate that ended on 31 March 2022. Ask for a replacement faktur."
    if day < D(2022, 4, 1) and close(dpp * F(11, 100)):
        return "That is 11%, which applies from 1 April 2022; before that the rate was 10%."
    if inclusive and close(dpp * (1 + eff) * eff):
        return ("PPN was added on top of a price that already includes it. With PPN-inclusive prices, "
                "DPP = price / %s and PPN = price - DPP." % ("%.2f" % float(1 + eff)).replace(".", ","))
    if exempt and close((dpp + exempt) * eff):
        return "PPN was charged on the exempt lines too; leave them out of the DPP."
    return "Recompute: %s on %s for the invoice date, and ask for a replacement faktur." % (label, rp(dpp))


def diagnose_pph(withheld, parts, eff_ppn, has_npwp, pp55, tol):
    due = sum((p["due"] for p in parts), F(0))

    def close(v):
        return abs(withheld - v) <= max(tol, abs(v) / 10000)
    if eff_ppn and close(due * (1 + eff_ppn)):
        return "It was computed on the amount including PPN; the base is the amount before PPN."
    if withheld == 0:
        return ("Nothing was withheld. As withholding agent the buyer must withhold it, pay it to the state "
                "by the 15th of the next month and give the vendor a bukti potong.")
    if len(parts) == 1:
        p = parts[0]
        kind, base, rate = p["kind"], p["base"], p["rate"]
        if kind == "building_rent" and close(base * F(2, 100)):
            return "Rent of land or buildings is final PPh 4(2) at 10% (PP 34/2017), not PPh 23 at 2%."
        if kind in CONSTRUCTION_KINDS:
            if close(base * F(2, 100)):
                return ("Construction services are final PPh 4(2) at the PP 9/2022 rates, not PPh 23 at 2%: "
                        "1,75% for a certified kecil or perseorangan contractor, 2,65% for menengah or besar, "
                        "4% without a certificate.")
            for label, other in CONSTRUCTION_RATES:
                if other != rate and close(base * other):
                    return "That is the %s rate for %s; for this work and qualification it is %s." % (
                        pct(other), label, pct(rate))
        if kind in ("service", "rent", "royalty") and not has_npwp and close(due / 2):
            return "The vendor has no NPWP, so the PPh 23 rate is 100%% higher: %s instead of %s." % (
                pct(rate), pct(rate / 2))
        if pp55 and kind in ("service", "rent") and (close(base * F(2, 100)) or close(base * F(4, 100))):
            return ("The vendor has an SK PP 55/2022 (UMKM final tax): withhold 0,5% final instead of PPh 23, "
                    "and keep a copy of the SK with the payment.")
        if kind == "royalty" and close(base * F(2, 100)):
            return "Royalties are PPh 23 at 15%, not 2%."
        if kind in ("service", "rent") and close(base * F(15, 100)):
            return "Services and rent are PPh 23 at 2%; 15% is for royalties, interest and dividends."
    return "Withhold %s on the amount before PPN." % "; ".join(
        "%s %s of %s" % (p["long"], pct(p["rate"]), rp(p["base"])) for p in parts)


# ------------------------------------------------------------------ checks

def check_invoice(inv, present):
    f = inv["fields"]
    issues = []

    def add(severity, kind, message, fix=""):
        issues.append({"severity": severity, "kind": kind, "message": message, "fix": fix})

    def money(key, what):
        text = f.get(key, "")
        if not text:
            return None
        try:
            return parse_amount(text)
        except ValueError:
            add("problem", "bad_amount", "The %s '%s' is not an amount." % (what, text),
                "Write Rupiah like 1.250.000 or 1250000.")
            return None

    out = {"invoice": inv["no"], "row": inv["row"], "date": None, "seller": f.get("seller", ""), "type": "",
           "dpp": None, "dpp_nilai_lain": None, "exempt": 0, "ppn_rule": "", "ppn_expected": None,
           "ppn_charged": None, "withholding": [], "pph_expected": None, "pph_withheld": None,
           "total_expected": None, "total_stated": None, "pay_expected": None, "issues": issues}

    try:
        day = parse_date(f.get("date", ""))
    except ValueError as e:
        add("problem", "bad_date", "%s." % e, "Write the date as YYYY-MM-DD or DD/MM/YYYY.")
        return out
    if day is None:
        day = D(2025, 1, 1)
        add("warning", "no_date", "No invoice date; checked with the rules in force from 1 January 2025.",
            "Add the date: the PPN rate depends on it.")
    else:
        out["date"] = day.isoformat()

    # ---- lines
    lines = []
    for ln in inv["lines"]:
        try:
            qty = parse_amount(ln["qty"])
            unit = parse_amount(ln["unit_price"])
            disc = parse_amount(ln["discount"]) or F(0)
            amount = parse_amount(ln["amount"])
        except ValueError as e:
            add("problem", "bad_amount", "Row %d: %s." % (ln["row"], e))
            continue
        qty = F(1) if qty is None else qty
        if unit is not None:
            calc = qty * unit - disc
            if amount is None:
                amount = calc
            elif abs(calc - amount) >= 1:
                add("problem", "line_math", "Row %d: %s x %s%s = %s, but the line says %s." % (
                    ln["row"], fmt_qty(qty), rp(unit), " - %s" % rp(disc) if disc else "", rp(calc), rp(amount)),
                    "Correct the line before the tax is computed on it; the checks below use the amount as written.")
        if amount is None:
            add("problem", "no_amount", "Row %d has no amount (harga_jual or harga_satuan)." % ln["row"])
            continue
        kind = TYPES.get(norm(ln["type"])) if ln["type"] else "goods"
        if kind is None:
            add("warning", "unknown_type", "Row %d: jenis '%s' not recognised; treated as barang." % (
                ln["row"], ln["type"]),
                "Use barang, jasa, sewa, sewa_bangunan, konstruksi, konstruksi_terintegrasi, "
                "konsultansi_konstruksi or royalti.")
            kind = "goods"
        lines.append({"row": ln["row"], "amount": amount, "kind": kind, "luxury": yes(ln["luxury"]),
                      "exempt": yes(ln["exempt"]), "inclusive": yes(ln["inclusive"]),
                      "qualification": ln["qualification"]})
    if not lines:
        return out

    taxable = [l for l in lines if not l["exempt"]]
    luxury = any(l["luxury"] for l in taxable)
    if luxury and not all(l["luxury"] for l in taxable):
        add("warning", "mixed_luxury", "The invoice mixes luxury and other goods; PPN was checked at the luxury rate.",
            "Check each line's PPN by hand.")
    rate, factor, label = ppn_rule(day, luxury)
    eff = rate * factor
    for l in lines:
        l["net"] = l["amount"] / (1 + eff) if l["inclusive"] and not l["exempt"] else l["amount"]
    written = sum((l["amount"] for l in lines), F(0))
    dpp = sum((l["net"] for l in taxable), F(0))
    exempt = sum((l["net"] for l in lines if l["exempt"]), F(0))
    net_total = dpp + exempt
    inclusive = any(l["inclusive"] for l in taxable)
    tol = F(len(lines) + (1 if factor != 1 else 0))
    out["type"] = ", ".join(TYPE_LABEL[k] for k in sorted({l["kind"] for l in lines}))
    out["dpp"] = round_rp(dpp)
    out["exempt"] = round_rp(exempt)
    out["ppn_rule"] = label
    if factor != 1 and dpp:
        out["dpp_nilai_lain"] = round_rp(dpp * factor)

    # ---- PPN
    pkp = f.get("seller_pkp", "")
    not_pkp = bool(pkp) and not yes(pkp)
    ppn_due = F(0) if not_pkp else dpp * eff
    out["ppn_expected"] = round_rp(ppn_due)
    charged = money("ppn", "PPN")
    out["ppn_charged"] = round_rp(charged) if charged is not None else None
    if not_pkp:
        if charged:
            add("problem", "ppn_not_pkp", "PPN %s charged by a seller that is not a PKP." % rp(charged),
                "Only a PKP (Pengusaha Kena Pajak) may charge PPN, and the buyer can't credit it. Ask for an "
                "invoice without PPN, or for proof that the seller is a PKP and a faktur from Coretax.")
    elif charged is None:
        if "ppn" in present and dpp:
            add("info", "ppn_not_stated", "No PPN amount on this invoice; %s is due (%s)." % (rp(ppn_due), label))
    elif charged == 0 and dpp:
        add("warning", "ppn_zero", "No PPN charged on %s of taxable sales." % rp(dpp),
            "Correct if the seller is not a PKP (mark penjual_pkp = tidak) or the items are exempt (mark "
            "bebas_ppn = ya: rice, fresh produce, medical or education services). Otherwise PPN %s is due."
            % rp(ppn_due))
    elif abs(charged - ppn_due) > tol:
        add("problem", "ppn_wrong", "PPN %s, expected %s: %s." % (rp(charged), rp(ppn_due), label),
            diagnose_ppn(charged, dpp, exempt, day, luxury, inclusive, eff, label, tol))

    # ---- withholding
    wh = f.get("withholder", "")
    buyer_withholds = not wh or yes(wh)
    has_npwp = "seller_npwp" not in present or npwp_state(f.get("seller_npwp", ""))[0] in ("ok", "old15")
    pp55 = yes(f.get("pp55", ""))
    withheld = money("pph", "PPh")
    out["pph_withheld"] = round_rp(withheld) if withheld is not None else None
    pph_lines = [l for l in lines if l["kind"] != "goods"]
    parts, unknown = [], False
    if pph_lines and buyer_withholds:
        fallback_q = next((l["qualification"] for l in lines if l["qualification"]), "")
        for kind in sorted({l["kind"] for l in pph_lines}):
            mine = [l for l in pph_lines if l["kind"] == kind]
            q = next((l["qualification"] for l in mine if l["qualification"]), fallback_q)
            short, long_name, prate = pph_rule(kind, q, has_npwp, pp55)
            if prate is None:
                unknown = True
                add("warning", "no_qualification", "%s without a qualification: the PPh 4(2) rate can't be chosen."
                    % TYPE_LABEL[kind].capitalize(),
                    "Add kualifikasi: kecil or perseorangan (1,75%), menengah or besar (2,65%), tanpa_sertifikat (4%)."
                    if kind == "construction" else "Add kualifikasi: bersertifikat or tanpa_sertifikat.")
                continue
            base = sum((l["net"] for l in mine), F(0))
            parts.append({"kind": kind, "short": short, "long": long_name, "rate": prate, "base": base,
                          "due": base * prate})
    pph_due = sum((p["due"] for p in parts), F(0))
    out["withholding"] = [{"tax": p["long"], "short": p["short"], "rate": pct(p["rate"]),
                           "base": round_rp(p["base"]), "amount": round_rp(p["due"])} for p in parts]
    if parts:
        out["pph_expected"] = round_rp(pph_due)
    if withheld and not pph_lines:
        add("problem", "pph_on_goods", "PPh %s withheld on an invoice for goods." % rp(withheld),
            "PPh 23 is for services, rent and royalties, not goods. Withholding on goods (PPh 22) applies only "
            "to specific buyers such as government treasurers and BUMN, and to imports.")
    elif withheld and pph_lines and not buyer_withholds:
        add("warning", "pph_not_agent", "PPh %s withheld, but the buyer is marked as not a withholding agent."
            % rp(withheld), "Only a withholding agent (a company, or an appointed individual) withholds PPh 23.")
    elif parts and not unknown:
        how = "; ".join("%s %s of %s" % (p["long"], pct(p["rate"]), rp(p["base"])) for p in parts)
        if withheld is None:
            add("info", "pph_not_stated", "Withhold %s: %s." % (rp(pph_due), how),
                "The buyer withholds it, pays it to the state and gives the vendor a bukti potong.")
        elif abs(withheld - pph_due) > tol:
            add("problem", "pph_wrong", "Withheld %s, expected %s: %s." % (rp(withheld), rp(pph_due), how),
                diagnose_pph(withheld, parts, 0 if not_pkp else eff, has_npwp, pp55, tol))

    # ---- total and transfer
    billed_ppn = charged if charged is not None else ppn_due
    total_due = net_total + ppn_due
    out["total_expected"] = round_rp(total_due)
    total = money("total", "total")
    out["total_stated"] = round_rp(total) if total is not None else None
    if total is not None and all(abs(total - v) > tol for v in (net_total + billed_ppn, total_due,
                                                                    written + billed_ppn)):
        add("problem", "total_wrong", "Total %s, but the lines (%s) plus PPN %s make %s." % (
            rp(total), rp(net_total), rp(billed_ppn), rp(net_total + billed_ppn)),
            "Check for a missing line, a discount or a typo before paying.")
    collector = yes(f.get("collector", ""))
    pay = (net_total if collector else total_due) - pph_due
    out["pay_expected"] = round_rp(pay)
    paid = money("paid", "transferred amount")
    if paid is not None and abs(paid - pay) > tol:
        billed_total = total if total is not None else net_total + billed_ppn
        as_billed = billed_total - (billed_ppn if collector else 0) - (withheld or 0)
        wrong = any(i["kind"] in ("ppn_wrong", "ppn_not_pkp", "pph_wrong", "total_wrong") for i in issues)
        gap = paid - pay
        if wrong and abs(paid - as_billed) <= tol:
            add("info", "paid_as_billed", "Transferred %s as billed; with the corrections above it is %s, so the "
                "vendor was %s by %s." % (rp(paid), rp(pay), "overpaid" if gap > 0 else "underpaid", rp(abs(gap))),
                "Settle the difference with the vendor once the corrected documents are in.")
        else:
            add("problem", "paid_wrong", "Transferred %s, expected %s: %s by %s." % (
                rp(paid), rp(pay), "overpaid" if gap > 0 else "underpaid", rp(abs(gap))),
                "Expected = %s%s." % ("DPP %s (the buyer pays the PPN itself)" % rp(net_total) if collector
                                      else "total %s" % rp(total_due),
                                      " - withholding %s" % rp(pph_due) if pph_due else ""))
    if collector and ppn_due:
        add("info", "collector", "The buyer is a VAT collector (pemungut PPN): it pays the PPN %s to the state "
            "itself, so the vendor receives %s." % (rp(ppn_due), rp(pay)))

    # ---- NPWP
    for key, who in (("seller_npwp", "seller"), ("buyer_npwp", "buyer")):
        state, digits = npwp_state(f.get(key, ""))
        if state == "old15":
            add("warning", "npwp_15", "The %s's NPWP %s has the old 15 digits." % (who, f[key]),
                "Coretax uses the 16-digit NPWP: 0%s for a company, the NIK for a resident individual. "
                "Update the master data." % digits)
        elif state == "invalid":
            add("problem", "npwp_invalid", "The %s's NPWP '%s' has %d digits." % (who, f[key], len(digits)),
                "An NPWP has 16 digits (22 with the NITKU branch code).")
    if "seller_npwp" in present and not has_npwp and any(p["short"] == "PPh 23" for p in parts):
        add("info", "no_npwp", "No NPWP on file for the seller, so PPh 23 is withheld at double the rate.",
            "Ask the vendor for its NPWP (or NIK) before paying.")
    return out


def fmt_qty(q):
    return str(int(q)) if q == int(q) else ("%g" % float(q)).replace(".", ",")


# ------------------------------------------------------------------ report

def analyze_text(text):
    cols, rows = read_table(text)
    res = {"verdict": "", "invoices": [], "totals": {}}
    if not cols or not rows:
        res["verdict"] = "not an invoice CSV"
        return res
    present = set(cols)
    res["invoices"] = [check_invoice(inv, present) for inv in group_invoices(cols, rows)]
    n = len(res["invoices"])
    bad = [i for i in res["invoices"] if any(x["severity"] == "problem" for x in i["issues"])]
    check = [i for i in res["invoices"]
             if i not in bad and any(x["severity"] == "warning" for x in i["issues"])]
    t = res["totals"]
    for key in ("dpp", "ppn_expected", "pph_expected", "pay_expected"):
        t[key] = sum(i[key] or 0 for i in res["invoices"])
    t.update({"invoices": n, "with_errors": len(bad), "to_check": len(check)})
    if bad:
        res["verdict"] = "%d of %d invoices %s errors" % (len(bad), n, "has" if len(bad) == 1 else "have")
    elif check:
        res["verdict"] = "No errors; %d of %d invoices to check" % (len(check), n)
    elif n == 1:
        res["verdict"] = "The invoice checks out"
    else:
        res["verdict"] = "All %d invoices check out" % n
    return res


def money_cell(v):
    return rp(v) if v is not None else "-"


def to_markdown(res, name):
    out = ["# Invoice tax check: %s" % name, ""]
    if res["verdict"] == "not an invoice CSV":
        out.append("No invoice columns found. The CSV needs a header row with at least harga_jual (or "
                   "harga_satuan) and, per invoice, no_faktur, tanggal, jenis, ppn and pph; SKILL.md lists "
                   "every column it reads.")
        return "\n".join(out) + "\n"
    out += ["**Verdict:** %s." % res["verdict"], "",
            "| Invoice | Date | Type | DPP | PPN due | PPN charged | Withholding due | Withheld | To transfer | Status |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for i in res["invoices"]:
        sev = {x["severity"] for x in i["issues"]}
        status = "error" if "problem" in sev else ("check" if "warning" in sev else "ok")
        due = "-"
        if i["withholding"]:
            due = "%s (%s)" % (rp(i["pph_expected"]), ", ".join(
                "%s %s" % (w["short"], w["rate"]) for w in i["withholding"]))
        cells = [i["invoice"], i["date"] or "-", i["type"] or "-", money_cell(i["dpp"]),
                 money_cell(i["ppn_expected"]), money_cell(i["ppn_charged"]), due, money_cell(i["pph_withheld"]),
                 money_cell(i["pay_expected"]), status]
        out.append("| " + " | ".join(cells) + " |")
    t = res["totals"]
    out += ["", "Totals: DPP %s, PPN %s, withholding %s, to transfer %s." % (
        rp(t["dpp"]), rp(t["ppn_expected"]), rp(t["pph_expected"]), rp(t["pay_expected"]))]
    if any(i["dpp_nilai_lain"] for i in res["invoices"]):
        out.append("From 2025 the PPN on goods and services that are not luxury goods is 12% of DPP nilai lain "
                   "(11/12 of the DPP); the PPN due column uses it.")
    out.append("")
    flagged = [i for i in res["invoices"] if i["issues"]]
    if flagged:
        out += ["## Findings", ""]
        order = {"problem": 0, "warning": 1, "info": 2}
        word = {"problem": "Error", "warning": "Check", "info": "Note"}
        for i in flagged:
            out += ["### %s%s" % (i["invoice"], " - %s" % i["seller"] if i["seller"] else ""), ""]
            for x in sorted(i["issues"], key=lambda x: order[x["severity"]]):
                out.append("- **%s:** %s%s" % (word[x["severity"]], x["message"], " " + x["fix"] if x["fix"] else ""))
            out.append("")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check PPN and withholding tax on Indonesian invoices from a CSV.")
    ap.add_argument("csv", help="invoice lines as CSV (comma, semicolon or tab separated)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    if not os.path.isfile(args.csv):
        sys.stderr.write("faktur_check: %s: no such file\n" % args.csv)
        return 2
    with open(args.csv, encoding="utf-8-sig", errors="replace") as fh:
        res = analyze_text(fh.read())
    if args.json:
        sys.stdout.write(json.dumps(res, indent=2) + "\n")
    else:
        sys.stdout.write(to_markdown(res, os.path.basename(args.csv)))
    if res["verdict"] == "not an invoice CSV":
        return 2
    return 1 if any(x["severity"] in ("problem", "warning") for i in res["invoices"] for x in i["issues"]) else 0


if __name__ == "__main__":
    sys.exit(main())
