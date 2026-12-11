#!/usr/bin/env python3
"""Hitung pembagian waris Islam (faraid) dan, bila diminta, menurut Kompilasi Hukum Islam (KHI).

Computes Islamic inheritance shares with exact fractions:
  - the estate first: personal property, half of the joint marital property (KHI Pasal 96), funeral costs,
    debts and bequests (at most 1/3 unless the heirs agree);
  - fixed shares (ashabul furud), residuaries (asabah) in their order, exclusion (hajb), 'aul and radd;
  - the special cases: gharrawain, musytarakah, the grandfather with siblings (Zaid bin Tsabit, with
    mu'addah) and akdariyah;
  - KHI mode: grandchildren replace a child who died before the deceased (ahli waris pengganti, Pasal 185).
Each heir gets a fraction, the shares (saham) of the corrected base (asal masalah), a percentage and the
Rupiah amount, rounded so the total matches the estate exactly.

Usage:
  faraid.py kasus.txt [--json]
  faraid.py --istri 1 --anak-laki 2 --anak-perempuan 1 --ibu 1 --harta "1,2 miliar"
Exit codes: 0 computed with nothing to check, 1 computed with warnings, 2 input not usable.
"""
import argparse
import io
import json
import re
import sys
from collections import OrderedDict
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction as F

HEIRS = OrderedDict([
    ("suami", ("Suami", "L", 1)),
    ("istri", ("Istri", "P", 4)),
    ("anak_laki", ("Anak laki-laki", "L", None)),
    ("anak_perempuan", ("Anak perempuan", "P", None)),
    ("cucu_laki", ("Cucu laki-laki dari anak laki-laki", "L", None)),
    ("cucu_perempuan", ("Cucu perempuan dari anak laki-laki", "P", None)),
    ("ayah", ("Ayah", "L", 1)),
    ("ibu", ("Ibu", "P", 1)),
    ("kakek", ("Kakek (ayah dari ayah)", "L", 1)),
    ("nenek_ibu", ("Nenek (ibu dari ibu)", "P", 1)),
    ("nenek_ayah", ("Nenek (ibu dari ayah)", "P", 1)),
    ("saudara_laki_kandung", ("Saudara laki-laki kandung", "L", None)),
    ("saudara_perempuan_kandung", ("Saudara perempuan kandung", "P", None)),
    ("saudara_laki_seayah", ("Saudara laki-laki seayah", "L", None)),
    ("saudara_perempuan_seayah", ("Saudara perempuan seayah", "P", None)),
    ("saudara_laki_seibu", ("Saudara laki-laki seibu", "L", None)),
    ("saudara_perempuan_seibu", ("Saudara perempuan seibu", "P", None)),
    ("keponakan_laki_kandung", ("Keponakan laki-laki (anak saudara laki-laki kandung)", "L", None)),
    ("keponakan_laki_seayah", ("Keponakan laki-laki (anak saudara laki-laki seayah)", "L", None)),
    ("paman_kandung", ("Paman (saudara laki-laki kandung ayah)", "L", None)),
    ("paman_seayah", ("Paman (saudara laki-laki seayah ayah)", "L", None)),
    ("sepupu_laki_kandung", ("Sepupu laki-laki (anak paman kandung)", "L", None)),
    ("sepupu_laki_seayah", ("Sepupu laki-laki (anak paman seayah)", "L", None)),
])
ALIASES = {
    "isteri": "istri", "janda": "istri", "duda": "suami", "bapak": "ayah", "anak_lk": "anak_laki",
    "anak_pr": "anak_perempuan", "anak_laki_laki": "anak_laki", "cucu_laki_laki": "cucu_laki",
    "saudara_kandung_laki": "saudara_laki_kandung",
    "saudara_kandung_perempuan": "saudara_perempuan_kandung", "saudara_seayah_laki": "saudara_laki_seayah",
    "saudara_seayah_perempuan": "saudara_perempuan_seayah", "saudara_seibu_laki": "saudara_laki_seibu",
    "saudara_seibu_perempuan": "saudara_perempuan_seibu", "kakak_laki": "saudara_laki_kandung",
    "adik_laki": "saudara_laki_kandung", "kakak_perempuan": "saudara_perempuan_kandung",
    "adik_perempuan": "saudara_perempuan_kandung",
}
ESTATE = ("harta", "harta_bersama", "biaya_jenazah", "utang", "wasiat")
OTHER_KEYS = ("pewaris", "hukum", "wasiat_disetujui", "radd_pasangan", "anak_menghijab_saudara", "anak_wafat",
              "anak_angkat")
SIBLINGS = ("saudara_laki_kandung", "saudara_perempuan_kandung", "saudara_laki_seayah",
            "saudara_perempuan_seayah", "saudara_laki_seibu", "saudara_perempuan_seibu")
COLLATERAL = ("keponakan_laki_kandung", "keponakan_laki_seayah", "paman_kandung", "paman_seayah",
              "sepupu_laki_kandung", "sepupu_laki_seayah")
SEV_LABEL = {"error": "kesalahan", "warning": "peringatan", "info": "info"}
UNITS = {"triliun": 10 ** 12, "miliar": 10 ** 9, "milyar": 10 ** 9, "m": 10 ** 9, "juta": 10 ** 6,
         "jt": 10 ** 6, "ribu": 10 ** 3, "rb": 10 ** 3}


class InputError(Exception):
    pass


def rp(n):
    s = "{:,}".format(int(n)).replace(",", ".")
    return ("-Rp" + s[1:]) if n < 0 else "Rp" + s


def frac(x):
    return "%d/%d" % (x.numerator, x.denominator) if x.denominator != 1 else str(x.numerator)


def pct(x):
    d = (Decimal(x.numerator) / Decimal(x.denominator) * 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return str(d).replace(".", ",") + "%"


def lcm(a, b):
    from math import gcd
    return a * b // gcd(a, b)


def parse_amount(value, field):
    """'1.200.000.000', 'Rp 1,2 miliar', '850 juta' -> int Rupiah."""
    if value is None:
        return 0
    s = str(value).strip().lower().replace("rp.", "").replace("rp", "").replace("idr", "").strip()
    if s in ("", "-"):
        return 0
    m = re.match(r"^([\d.,]+)\s*([a-z]+)?$", s)
    if not m:
        raise InputError("%s: '%s' is not an amount (use 1200000000, 1.200.000.000 or 1,2 miliar)" % (field, value))
    num, unit = m.group(1), m.group(2)
    if unit:
        if unit not in UNITS:
            raise InputError("%s: unknown unit '%s' (use juta or miliar)" % (field, unit))
        if re.match(r"^\d{1,3}(\.\d{3})+$", num):
            num = num.replace(".", "")
        try:
            return int((Decimal(num.replace(",", ".")) * UNITS[unit]).to_integral_value(ROUND_HALF_UP))
        except Exception:
            raise InputError("%s: '%s' is not an amount" % (field, value))
    if re.match(r"^\d+$", num):
        return int(num)
    if re.match(r"^\d{1,3}(\.\d{3})+$", num) or re.match(r"^\d{1,3}(,\d{3})+$", num):
        return int(re.sub(r"[.,]", "", num))
    raise InputError("%s: '%s' is ambiguous; write whole Rupiah like 1200000000" % (field, value))


def parse_bool(value, field):
    s = str(value or "").strip().lower()
    if s in ("", "tidak", "t", "no", "n", "false", "0", "bukan"):
        return False
    if s in ("ya", "y", "yes", "true", "1", "iya"):
        return True
    raise InputError("%s: '%s' should be ya or tidak" % (field, value))


def parse_people(value, key):
    """'2' -> two unnamed people, 'Ahmad, Budi' -> two named people, '0' or '-' -> none."""
    s = str(value or "").strip()
    if s in ("", "-", "0", "tidak", "tidak ada"):
        return []
    if re.match(r"^\d+$", s):
        return [""] * int(s)
    names = [x.strip() for x in s.split(",") if x.strip()]
    for x in names:
        if re.match(r"^\d+$", x):
            raise InputError("%s: mix of names and numbers in '%s'; give a number or a list of names" % (key, value))
    return names


def parse_deceased_child(text):
    """'Dedi (L) -> Rafi (L), Laila (P)' -> dict(name, sex, children=[(name, sex)])."""
    m = re.match(r"^\s*(.*?)\s*\(\s*([LP])\s*\)\s*(?:->|:)\s*(.*)$", text, re.I)
    if not m:
        raise InputError("anak_wafat: '%s' should look like 'Dedi (L) -> Rafi (L), Laila (P)'" % text.strip())
    kids = []
    for part in [p.strip() for p in m.group(3).split(",") if p.strip()]:
        km = re.match(r"^(.*?)\s*\(\s*([LP])\s*\)$", part, re.I)
        if not km:
            raise InputError("anak_wafat: child '%s' needs (L) or (P) after the name" % part)
        kids.append((km.group(1).strip() or "cucu", km.group(2).upper()))
    if not kids:
        raise InputError("anak_wafat: '%s' lists no children" % text.strip())
    return {"nama": m.group(1).strip() or "anak", "jenis": m.group(2).upper(), "anak": kids}


def norm_key(k):
    k = re.sub(r"[\s-]+", "_", k.strip().lower())
    return ALIASES.get(k, k)


def read_case(path):
    try:
        with io.open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
    except (IOError, OSError, UnicodeDecodeError) as e:
        raise InputError("Cannot read %s: %s" % (path, e))
    data, deceased = {}, []
    for no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_\- ]+?)\s*[:=]\s*(.*)$", line)
        if not m:
            raise InputError("%s line %d: expected 'key: value' (one per line, e.g. 'istri: 1' or "
                             "'anak_laki: Ahmad, Budi'), found '%s'" % (path, no, line[:60]))
        key = norm_key(m.group(1))
        if key not in HEIRS and key not in ESTATE and key not in OTHER_KEYS:
            raise InputError("%s line %d: unknown key '%s'. Heirs: %s. Estate: %s." % (
                path, no, m.group(1).strip(), ", ".join(HEIRS), ", ".join(ESTATE)))
        if key == "anak_wafat":
            deceased.extend(x for x in m.group(2).split(";") if x.strip())
        else:
            data[key] = m.group(2).strip()
    if not data and not deceased:
        raise InputError("%s has no 'key: value' lines (example: 'istri: 1', 'anak_laki: Ahmad, Budi')" % path)
    data["anak_wafat"] = deceased
    return data


class Case(object):
    def __init__(self, data):
        self.notes = []
        self.people = OrderedDict((k, parse_people(data.get(k), k)) for k in HEIRS)
        for k, (label, _, mx) in HEIRS.items():
            if mx is not None and len(self.people[k]) > mx:
                raise InputError("%s: at most %d (found %d)" % (label, mx, len(self.people[k])))
        if self.people["suami"] and self.people["istri"]:
            raise InputError("suami and istri cannot both be heirs: the deceased is either a man or a woman")
        hukum = (data.get("hukum") or "faraid").strip().lower()
        if hukum not in ("faraid", "khi"):
            raise InputError("hukum: use faraid (jumhur ulama, mazhab Syafi'i) or khi (Kompilasi Hukum Islam)")
        self.hukum = hukum
        self.pewaris = (data.get("pewaris") or "").strip()
        self.radd_pasangan = parse_bool(data.get("radd_pasangan"), "radd_pasangan")
        self.anak_menghijab = parse_bool(data.get("anak_menghijab_saudara"), "anak_menghijab_saudara")
        self.wasiat_ok = parse_bool(data.get("wasiat_disetujui"), "wasiat_disetujui")
        self.anak_angkat = parse_people(data.get("anak_angkat"), "anak_angkat")
        self.amounts = {k: parse_amount(data.get(k), k) for k in ESTATE}
        self.deceased = [parse_deceased_child(x) for x in data.get("anak_wafat") or []]
        self.units = {}           # unit id -> list of (name, sex) replacing a predeceased child (KHI)
        self.arham = []           # people who are not heirs here, with the reason
        self.apply_deceased_children()

    def note(self, sev, code, text):
        self.notes.append({"severity": sev, "kode": code, "teks": text})

    def apply_deceased_children(self):
        for d in self.deceased:
            if self.hukum == "khi":
                key = "anak_laki" if d["jenis"] == "L" else "anak_perempuan"
                uid = "pengganti:%s" % d["nama"]
                self.people[key].append(uid)
                self.units[uid] = d["anak"]
                self.note("info", "ahli_waris_pengganti", "%s (%s) wafat sebelum pewaris: anak-anaknya (%s) menggantikan "
                          "kedudukannya sebagai ahli waris pengganti (KHI Pasal 185 ayat 1) dan membagi bagiannya "
                          "2:1 laki-laki dan perempuan." % (d["nama"], "anak laki-laki" if d["jenis"] == "L" else
                                                             "anak perempuan", ", ".join(n for n, _ in d["anak"])))
            elif d["jenis"] == "L":
                for name, sex in d["anak"]:
                    self.people["cucu_laki" if sex == "L" else "cucu_perempuan"].append(name)
                self.note("info", "cucu_dari_anak_laki", "Anak %s (wafat lebih dulu) dihitung sebagai cucu dari anak "
                          "laki-laki; mereka terhalang bila ada anak laki-laki yang hidup." % d["nama"])
            else:
                for name, sex in d["anak"]:
                    self.arham.append(("Cucu dari anak perempuan %s%s" % (d["nama"], (" (%s)" % name) if name else ""),
                                       "dzawil arham, bukan ahli waris faraid; menurut KHI Pasal 185 menjadi ahli "
                                       "waris pengganti (hitung ulang dengan hukum: khi)"))

    def n(self, key):
        return len(self.people[key])


def solve(case):
    """Return (groups, info). Each group: key, share of the whole estate (Fraction), basis, status, oleh."""
    n = case.n
    son, dau, gson, gdau = n("anak_laki"), n("anak_perempuan"), n("cucu_laki"), n("cucu_perempuan")
    male_desc = son + gson > 0
    desc = son + dau + gson + gdau > 0
    female_desc = desc and not male_desc
    present = [k for k in HEIRS if n(k)]
    blocked = OrderedDict()

    def block(key, by):
        if n(key) and key not in blocked:
            blocked[key] = "terhalang (mahjub) oleh " + by

    # ---- exclusion (hajb hirman) by closer heirs
    if son:
        block("cucu_laki", "anak laki-laki")
        block("cucu_perempuan", "anak laki-laki")
    elif dau >= 2 and not gson:
        block("cucu_perempuan", "dua anak perempuan atau lebih (tanpa cucu laki-laki yang menariknya)")
    if n("ayah"):
        block("kakek", "ayah")
        block("nenek_ayah", "ayah")
    if n("ibu"):
        block("nenek_ibu", "ibu")
        block("nenek_ayah", "ibu")
    for k in ("saudara_laki_seibu", "saudara_perempuan_seibu"):
        if desc:
            block(k, "anak atau cucu pewaris")
        elif n("ayah"):
            block(k, "ayah")
        elif n("kakek"):
            block(k, "kakek")
    for k in SIBLINGS[:4]:
        if male_desc:
            block(k, "anak laki-laki" if son else "cucu laki-laki")
        elif n("ayah"):
            block(k, "ayah")
    if case.anak_menghijab and desc:
        for k in SIBLINGS + COLLATERAL:
            block(k, "anak pewaris (Putusan MA No. 86 K/AG/1994: anak perempuan juga menghijab saudara)")

    kakek_on = n("kakek") and "kakek" not in blocked
    zaid = kakek_on and any(n(k) and k not in blocked for k in SIBLINGS[:4])

    if not zaid:
        if n("saudara_laki_kandung") and "saudara_laki_kandung" not in blocked:
            block("saudara_laki_seayah", "saudara laki-laki kandung")
            block("saudara_perempuan_seayah", "saudara laki-laki kandung")
        elif n("saudara_perempuan_kandung") and "saudara_perempuan_kandung" not in blocked and female_desc:
            block("saudara_laki_seayah", "saudara perempuan kandung yang menjadi asabah bersama anak perempuan")
            block("saudara_perempuan_seayah", "saudara perempuan kandung yang menjadi asabah bersama anak perempuan")
        elif n("saudara_perempuan_kandung") >= 2 and not n("saudara_laki_seayah"):
            block("saudara_perempuan_seayah", "dua saudara perempuan kandung atau lebih")

    live = lambda k: n(k) and k not in blocked
    fard, basis = OrderedDict(), {}

    def give(key, share, why):
        fard[key] = share
        basis[key] = why

    if live("suami"):
        give("suami", F(1, 4) if desc else F(1, 2), "1/4 karena ada anak/cucu" if desc else "1/2 karena tidak ada anak")
    if live("istri"):
        give("istri", F(1, 8) if desc else F(1, 4), ("1/8" if desc else "1/4") + (" dibagi rata" if n("istri") > 1 else "")
             + (" karena ada anak/cucu" if desc else " karena tidak ada anak"))
    if dau and not son:
        give("anak_perempuan", F(1, 2) if dau == 1 else F(2, 3), "1/2 (seorang diri)" if dau == 1 else "2/3 (dua orang atau lebih)")
    if live("cucu_perempuan") and not gson:
        if dau == 1:
            give("cucu_perempuan", F(1, 6), "1/6 penyempurna 2/3 bersama seorang anak perempuan")
        elif dau == 0:
            give("cucu_perempuan", F(1, 2) if gdau == 1 else F(2, 3),
                 "1/2 (seorang diri)" if gdau == 1 else "2/3 (dua orang atau lebih)")
    if n("ayah") and desc:
        give("ayah", F(1, 6), "1/6 karena ada anak/cucu laki-laki" if male_desc else "1/6 karena ada anak/cucu perempuan")
    if kakek_on and desc and not zaid:
        give("kakek", F(1, 6), "1/6 karena ada anak/cucu laki-laki" if male_desc else "1/6 karena ada anak/cucu perempuan")
    sib_total = sum(n(k) for k in SIBLINGS)
    gharrawain = False
    if n("ibu"):
        if desc:
            give("ibu", F(1, 6), "1/6 karena ada anak/cucu")
        elif sib_total >= 2:
            all_out = all(k in blocked for k in SIBLINGS if n(k))
            give("ibu", F(1, 6), "1/6 karena ada dua saudara atau lebih" +
                 (" (saudara tetap mengurangi bagian ibu walaupun mereka sendiri terhalang)" if all_out else ""))
        elif n("ayah") and (n("suami") or n("istri")):
            spouse = fard.get("suami") or fard.get("istri")
            give("ibu", (1 - spouse) / 3, "1/3 dari sisa setelah bagian %s (gharrawain)" % ("suami" if n("suami") else "istri"))
            gharrawain = True
        else:
            give("ibu", F(1, 3), "1/3")
    grandmothers = [k for k in ("nenek_ibu", "nenek_ayah") if live(k)]
    if grandmothers:
        for k in grandmothers:
            give(k, F(1, 6) / len(grandmothers), "1/6" + (" dibagi dua nenek" if len(grandmothers) > 1 else ""))
    pk = n("saudara_perempuan_kandung")
    if live("saudara_perempuan_kandung") and not n("saudara_laki_kandung") and not female_desc:
        give("saudara_perempuan_kandung", F(1, 2) if pk == 1 else F(2, 3),
             "1/2 (seorang diri)" if pk == 1 else "2/3 (dua orang atau lebih)")
    ps = n("saudara_perempuan_seayah")
    if live("saudara_perempuan_seayah") and not n("saudara_laki_seayah") and not female_desc:
        if pk == 1 and "saudara_perempuan_kandung" in fard:
            give("saudara_perempuan_seayah", F(1, 6), "1/6 penyempurna 2/3 bersama seorang saudara perempuan kandung")
        elif not pk:
            give("saudara_perempuan_seayah", F(1, 2) if ps == 1 else F(2, 3),
                 "1/2 (seorang diri)" if ps == 1 else "2/3 (dua orang atau lebih)")
    mat = [k for k in ("saudara_laki_seibu", "saudara_perempuan_seibu") if live(k)]
    mat_n = sum(n(k) for k in mat)
    if mat_n:
        total = F(1, 6) if mat_n == 1 else F(1, 3)
        for k in mat:
            give(k, total * n(k) / mat_n, ("1/6" if mat_n == 1 else "1/3 dibagi rata %d saudara seibu (laki-laki sama "
                                                                    "dengan perempuan)" % mat_n))

    groups = OrderedDict()
    info = OrderedDict(aul=None, radd=None, khusus=[], sisa_tidak_terbagi=F(0), gharrawain=gharrawain)
    info["asal"] = asal(fard.values())

    # ---- grandfather with siblings (Zaid bin Tsabit) or akdariyah
    if zaid:
        return solve_zaid(case, fard, basis, blocked, female_desc, info)

    # ---- musytarakah (himariyah), Syafi'i view
    musy = (live("suami") and (n("ibu") or grandmothers) and mat_n >= 2 and live("saudara_laki_kandung")
            and not desc and not n("ayah") and not n("kakek"))

    # ---- residuaries in order
    asabah = None
    chain = [("anak", ["anak_laki", "anak_perempuan"] if son else []),
             ("cucu", ["cucu_laki", "cucu_perempuan"] if live("cucu_laki") else []),
             ("ayah", ["ayah"] if n("ayah") else []),
             ("kakek", ["kakek"] if kakek_on else []),
             ("kandung", ["saudara_laki_kandung", "saudara_perempuan_kandung"] if live("saudara_laki_kandung") else
              (["saudara_perempuan_kandung"] if live("saudara_perempuan_kandung") and female_desc else [])),
             ("seayah", ["saudara_laki_seayah", "saudara_perempuan_seayah"] if live("saudara_laki_seayah") else
              (["saudara_perempuan_seayah"] if live("saudara_perempuan_seayah") and female_desc else []))]
    chain += [(k, [k] if live(k) else []) for k in COLLATERAL]
    for name, keys in chain:
        keys = [k for k in keys if n(k)]
        if keys and asabah is None:
            asabah = keys
        elif keys:
            for k in keys:
                if k not in fard:
                    block(k, HEIRS[asabah[0]][0].lower())
    for k in list(fard):
        if k in blocked:
            del fard[k]

    total = sum(fard.values(), F(0))
    if musy:
        third = F(1, 3)
        heads = mat_n + n("saudara_laki_kandung") + n("saudara_perempuan_kandung")
        for k in mat + [k for k in ("saudara_laki_kandung", "saudara_perempuan_kandung") if n(k)]:
            fard[k] = third * n(k) / heads
            basis[k] = "berserikat dalam 1/3 dengan saudara seibu, dibagi rata per orang (musytarakah)"
        info["khusus"].append("musytarakah")
        case.note("info", "musytarakah", "Kasus musytarakah (himariyah): saudara kandung tidak mendapat sisa, lalu "
                  "berserikat dengan saudara seibu dalam 1/3 menurut mazhab Syafi'i dan Maliki. Menurut mazhab "
                  "Hanafi dan Hanbali saudara kandung tidak mendapat apa-apa.")
        asabah = None
        total = sum(fard.values(), F(0))
        info["asal"] = asal(fard.values())
    rest = 1 - total
    if total > 1:
        info["aul"] = (info["asal"], int(total * info["asal"]))
        for k in fard:
            fard[k] = fard[k] / total
        rest = F(0)
    for k, v in fard.items():
        groups[k] = {"share": v, "basis": basis[k]}
    if asabah:
        weights = {k: n(k) * (2 if HEIRS[k][1] == "L" else 1) for k in asabah}
        if asabah[0] == "saudara_perempuan_kandung" or asabah[0] == "saudara_perempuan_seayah":
            weights = {k: n(k) for k in asabah}
        wsum = sum(weights.values())
        for k in asabah:
            part = rest * weights[k] / wsum
            why = "asabah: sisa harta"
            if len(asabah) > 1:
                why = "asabah bersama, laki-laki 2 bagian dan perempuan 1 bagian"
            elif k in ("saudara_perempuan_kandung", "saudara_perempuan_seayah"):
                why = "asabah bersama anak perempuan (ma'al ghair): sisa harta"
            if k in groups:
                groups[k]["share"] += part
                groups[k]["basis"] = basis[k] + (", ditambah sisa %s sebagai asabah" % frac(part) if part else
                                                 "; tidak ada sisa untuk asabah")
            else:
                groups[k] = {"share": part, "basis": why if part else why + " (sisa habis)"}
        rest = F(0)
    elif rest > 0:
        apply_radd(case, groups, rest, info)
    return finish(case, groups, blocked, info)


def apply_radd(case, groups, rest, info):
    spouse = [k for k in ("suami", "istri") if k in groups]
    radd_keys = [k for k in groups if k not in spouse or case.radd_pasangan]
    if not radd_keys:
        info["sisa_tidak_terbagi"] = rest
        return
    base = sum(groups[k]["share"] for k in radd_keys)
    for k in radd_keys:
        extra = rest * groups[k]["share"] / base
        groups[k]["share"] += extra
        groups[k]["basis"] += ", ditambah radd %s" % frac(extra)
    info["radd"] = {"sisa": rest, "kepada": radd_keys}


def solve_zaid(case, fard, basis, blocked, female_desc, info):
    n = case.n
    lk_k, pr_k = n("saudara_laki_kandung"), n("saudara_perempuan_kandung")
    lk_s, pr_s = n("saudara_laki_seayah"), n("saudara_perempuan_seayah")
    for k in COLLATERAL:
        if n(k):
            blocked[k] = "terhalang (mahjub) oleh kakek dan saudara"
    others = [k for k in HEIRS if n(k) and k not in blocked and k not in SIBLINGS and k != "kakek"]
    groups = OrderedDict()
    akdariyah = (set(others) == {"suami", "ibu"} and fard.get("ibu") == F(1, 3) and not lk_k and not lk_s
                 and pr_k + pr_s == 1)
    if akdariyah:
        sister = "saudara_perempuan_kandung" if pr_k else "saudara_perempuan_seayah"
        shares = OrderedDict([("suami", F(9, 27)), ("ibu", F(6, 27)), ("kakek", F(8, 27)), (sister, F(4, 27))])
        why = {"suami": "1/2, di-'aul", "ibu": "1/3, di-'aul", "kakek": "1/6, digabung dengan saudara perempuan lalu "
               "dibagi 2:1 (akdariyah)", sister: "1/2, digabung dengan kakek lalu dibagi 2:1 (akdariyah)"}
        for k, v in shares.items():
            groups[k] = {"share": v, "basis": why[k]}
        info["aul"] = (6, 9)
        info["khusus"].append("akdariyah")
        case.note("info", "akdariyah", "Kasus akdariyah: suami 1/2, ibu 1/3, kakek 1/6 dan saudara perempuan 1/2 "
                  "(asal masalah 6 di-'aul menjadi 9), lalu bagian kakek dan saudara perempuan (4/9) dibagi 2:1. "
                  "Pendapat Zaid bin Tsabit, diikuti mazhab Syafi'i.")
        return finish(case, groups, blocked, info)
    s = sum((fard[k] for k in others if k in fard), F(0))
    r = 1 - s
    units = 2 + 2 * lk_k + pr_k + 2 * lk_s + pr_s
    muq = r * 2 / units
    options = [("muqasamah (dihitung seperti saudara laki-laki)", muq)]
    if s:
        options += [("1/3 dari sisa setelah ashabul furud", r / 3), ("1/6 dari seluruh harta", F(1, 6))]
    else:
        options += [("1/3 dari seluruh harta", F(1, 3))]
    label, kakek = max(options, key=lambda o: o[1])
    for k in others:
        if k in fard:
            groups[k] = {"share": fard[k], "basis": basis[k]}
    groups["kakek"] = {"share": kakek, "basis": "pilihan terbaik untuk kakek bersama saudara: " + label}
    rest = r - kakek
    total = s + kakek
    if total > 1:
        info["aul"] = (asal([g["share"] for g in groups.values()]),
                       int(total * asal([g["share"] for g in groups.values()])))
        for k in groups:
            groups[k]["share"] /= total
        rest = F(0)
    rest = max(rest, F(0))
    sib = OrderedDict()
    if (lk_k or pr_k) and (lk_s or pr_s):
        case.note("info", "muaddah", "Mu'addah: saudara seayah ikut dihitung saat menentukan bagian kakek, lalu "
                  "bagiannya diberikan kepada saudara kandung%s." % (
                      "" if lk_k else " sampai bagian penuh saudara perempuan kandung (1/2 atau 2/3); kelebihannya "
                      "untuk saudara seayah"))
        if lk_k:
            sib["saudara_laki_kandung"], sib["saudara_perempuan_kandung"] = 2 * lk_k, pr_k
            for k in ("saudara_laki_seayah", "saudara_perempuan_seayah"):
                if n(k):
                    blocked[k] = "terhalang (mahjub) oleh saudara laki-laki kandung setelah dihitung dalam mu'addah"
        else:
            cap = F(1, 2) if pr_k == 1 else F(2, 3)
            full = min(rest, cap)
            groups["saudara_perempuan_kandung"] = {"share": full, "basis": "sisa sampai %s (mu'addah)" % frac(cap)}
            rest -= full
            sib["saudara_laki_seayah"], sib["saudara_perempuan_seayah"] = 2 * lk_s, pr_s
    elif lk_k or pr_k:
        sib["saudara_laki_kandung"], sib["saudara_perempuan_kandung"] = 2 * lk_k, pr_k
    else:
        sib["saudara_laki_seayah"], sib["saudara_perempuan_seayah"] = 2 * lk_s, pr_s
    wsum = sum(sib.values())
    for k, w in sib.items():
        if not w:
            continue
        part = rest * w / wsum if wsum else F(0)
        if part:
            groups[k] = {"share": part, "basis": "sisa setelah bagian kakek, laki-laki 2 bagian dan perempuan 1 bagian"}
        else:
            blocked[k] = "tidak mendapat bagian: harta habis setelah bagian kakek dan ashabul furud"
    for k in ("saudara_laki_seayah", "saudara_perempuan_seayah"):
        if n(k) and k not in groups and k not in blocked:
            blocked[k] = "tidak mendapat bagian: sisa untuk saudara diambil saudara kandung (mu'addah)"
    info["khusus"].append("kakek_bersama_saudara")
    case.note("info", "kakek_bersama_saudara", "Kakek bersama saudara dihitung menurut Zaid bin Tsabit (mazhab "
              "Syafi'i, Maliki, Hanbali): kakek mendapat %s = %s. Menurut Abu Hanifah kakek menghalangi saudara "
              "seperti ayah." % (label, frac(groups["kakek"]["share"])))
    return finish(case, groups, blocked, info)


def asal(shares):
    base = 1
    for x in shares:
        base = lcm(base, x.denominator)
    return base


def finish(case, groups, blocked, info):
    for k in list(groups):
        if k in blocked:
            del groups[k]
        elif not groups[k]["share"]:
            blocked[k] = "tidak mendapat bagian: asabah, tetapi harta habis dibagi kepada ashabul furud"
            del groups[k]
    total = sum(g["share"] for g in groups.values())
    if total < 1 and not info["sisa_tidak_terbagi"]:
        info["sisa_tidak_terbagi"] = 1 - total
    return groups, blocked, info


def persons(case, groups):
    """Split each group's share over its people; KHI replacement units split again 2:1."""
    out = []
    for k, g in groups.items():
        label = HEIRS[k][0]
        people = case.people[k]
        if not people:
            continue
        for name in people:
            share = g["share"] / len(people)
            if name.startswith("pengganti:"):
                kids = case.units[name]
                w = sum(2 if s == "L" else 1 for _, s in kids)
                for kid, sex in kids:
                    out.append({"ahli_waris": "Cucu %s, pengganti %s" % ("laki-laki" if sex == "L" else "perempuan",
                                                                         name.split(":", 1)[1]),
                                "nama": kid, "kelompok": k, "bagian": share * (2 if sex == "L" else 1) / w,
                                "dasar": "ahli waris pengganti (KHI Pasal 185): bagian %s dibagi 2:1" % label.lower()})
            else:
                out.append({"ahli_waris": label, "nama": name, "kelompok": k, "bagian": share, "dasar": g["basis"]})
    return out


def allocate(amount, people):
    raw = [p["bagian"] * amount for p in people]
    base = [int(x) for x in raw]
    left = amount - sum(base)
    order = sorted(range(len(raw)), key=lambda i: (raw[i] - base[i]), reverse=True)
    for i in order[:left]:
        base[i] += 1
    return base


def estate(case):
    a = case.amounts
    spouse = case.n("suami") + case.n("istri")
    rows = [("Harta pribadi/bawaan pewaris", a["harta"])]
    joint_heir = 0
    if a["harta_bersama"]:
        if spouse:
            joint_heir = a["harta_bersama"] - a["harta_bersama"] // 2
            rows.append(("Separuh harta bersama milik pewaris (KHI Pasal 96)", joint_heir))
            case.note("info", "harta_bersama", "Separuh harta bersama (%s) adalah hak %s yang masih hidup, bukan "
                      "warisan (KHI Pasal 96 ayat 1); yang dibagi hanya separuh milik pewaris." % (
                          rp(a["harta_bersama"] // 2), "suami" if case.n("suami") else "istri"))
            if case.n("istri") > 1:
                case.note("warning", "harta_bersama_poligami", "Ada lebih dari satu istri: harta bersama dihitung "
                          "per perkawinan (KHI Pasal 94). Isi harta_bersama per istri secara terpisah dengan ahli "
                          "hukum; di sini dianggap satu harta bersama.")
        else:
            joint_heir = a["harta_bersama"]
            rows.append(("Harta bersama (pasangan sudah tidak ada)", joint_heir))
    gross = a["harta"] + joint_heir
    rows.append(("Biaya pengurusan jenazah", -a["biaya_jenazah"]))
    rows.append(("Utang pewaris", -a["utang"]))
    after = gross - a["biaya_jenazah"] - a["utang"]
    if gross and after < 0:
        case.note("warning", "utang_melebihi_harta", "Biaya jenazah dan utang (%s) melebihi harta (%s): tidak ada "
                  "yang diwariskan; ahli waris tidak wajib membayar kekurangan dari hartanya sendiri." % (
                      rp(a["biaya_jenazah"] + a["utang"]), rp(gross)))
        after = 0
    wasiat = a["wasiat"]
    cap = after // 3
    if wasiat > cap:
        if case.wasiat_ok:
            case.note("info", "wasiat_disetujui", "Wasiat %s melebihi 1/3 (%s); dihitung penuh karena disetujui "
                      "semua ahli waris (KHI Pasal 195 ayat 2)." % (rp(wasiat), rp(cap)))
        else:
            case.note("warning", "wasiat_lebih_sepertiga", "Wasiat %s melebihi 1/3 harta setelah utang (%s): hanya "
                      "%s yang dilaksanakan kecuali semua ahli waris setuju (isi wasiat_disetujui: ya)." % (
                          rp(wasiat), rp(cap), rp(cap)))
            wasiat = cap
    wasiat = min(wasiat, after)
    rows.append(("Wasiat (paling banyak 1/3 kecuali disetujui)", -wasiat))
    net = after - wasiat
    return rows, net, gross


def analyse(data):
    case = Case(data)
    if not any(case.people.values()) and not case.arham:
        raise InputError("No heirs given. Example: istri: 1, anak_laki: 2, anak_perempuan: 1, ibu: 1")
    rows, net, gross = estate(case)
    groups, blocked, info = solve(case)
    people = persons(case, groups)
    amounts = allocate(net, people) if net else [0] * len(people)
    for p, amt in zip(people, amounts):
        p["rupiah"] = amt
    base = 1
    for p in people:
        base = lcm(base, p["bagian"].denominator)
    for p in people:
        p["saham"] = int(p["bagian"] * base)
    if info["aul"]:
        case.note("info", "aul", "Jumlah bagian tetap melebihi harta: asal masalah %d di-'aul menjadi %d, sehingga "
                  "semua bagian berkurang seimbang." % info["aul"])
    if info["radd"]:
        case.note("info", "radd", "Sisa %s tanpa asabah dikembalikan (radd) kepada %s sebanding bagiannya%s." % (
            frac(info["radd"]["sisa"]), ", ".join(HEIRS[k][0].lower() for k in info["radd"]["kepada"]),
            "" if case.radd_pasangan or not (case.n("suami") or case.n("istri")) else
            "; suami/istri tidak ikut radd menurut jumhur"))
        if case.hukum == "khi" and not case.radd_pasangan and (case.n("suami") or case.n("istri")):
            case.note("info", "radd_khi", "KHI Pasal 193 membagi sisa secara berimbang tanpa mengecualikan suami/istri; "
                      "bila pengadilan memakai tafsir itu, hitung ulang dengan radd_pasangan: ya.")
    if info["gharrawain"]:
        case.note("info", "gharrawain", "Gharrawain: ibu mendapat 1/3 dari sisa setelah bagian suami/istri agar "
                  "bagian ayah tidak lebih kecil dari ibu.")
    left = info["sisa_tidak_terbagi"]
    if left:
        case.note("warning", "sisa_tidak_terbagi", "Sisa %s (%s) tidak ada yang berhak sebagai ashabul furud atau "
                  "asabah: menurut jumhur diberikan kepada dzawil arham (misalnya cucu dari anak perempuan, anak "
                  "saudara perempuan, bibi), bila tidak ada kepada suami/istri (radd_pasangan: ya) atau Baitul Mal." %
                  (frac(left), rp(int(left * net))))
    if case.hukum == "khi" and case.n("anak_perempuan") and not case.n("anak_laki") and not case.anak_menghijab and \
            any(k in groups for k in SIBLINGS[:4] + COLLATERAL):
        case.note("info", "anak_perempuan_saudara", "Putusan MA No. 86 K/AG/1994 memandang anak perempuan menghijab "
                  "saudara pewaris; bila pengadilan mengikutinya, hitung ulang dengan anak_menghijab_saudara: ya.")
    for d in case.deceased:
        if case.hukum == "khi" and d["jenis"] == "L" and case.n("anak_perempuan") and not case.anak_menghijab:
            case.note("info", "pengganti_batas", "KHI Pasal 185 ayat 2: bagian ahli waris pengganti tidak boleh "
                      "melebihi bagian ahli waris yang sederajat dengan yang diganti; hakim dapat membatasi bagian "
                      "pengganti %s setara bagian anak perempuan." % d["nama"])
    if case.anak_angkat:
        case.note("info", "anak_angkat", "Anak angkat (%s) bukan ahli waris. %s" % (
            ", ".join(x or "anak angkat" for x in case.anak_angkat),
            "Menurut KHI Pasal 209 ayat 2 ia mendapat wasiat wajibah paling banyak 1/3 harta bila tidak menerima "
            "wasiat: isi jumlahnya di kolom wasiat." if case.hukum == "khi" else
            "Ia dapat menerima wasiat paling banyak 1/3 (isi kolom wasiat); KHI Pasal 209 mengatur wasiat wajibah."))
    sev = {}
    for c in case.notes:
        sev[c["severity"]] = sev.get(c["severity"], 0) + 1
    excluded = [{"ahli_waris": HEIRS[k][0], "jumlah": case.n(k), "alasan": why} for k, why in blocked.items()]
    excluded += [{"ahli_waris": name, "jumlah": 1, "alasan": why} for name, why in case.arham]
    return OrderedDict([
        ("hukum", case.hukum), ("pewaris", case.pewaris), ("harta", OrderedDict([
            ("rincian", [{"pos": a, "jumlah": b} for a, b in rows]), ("bruto", gross), ("harta_waris", net)])),
        ("asal_masalah", base), ("aul", "%d menjadi %d" % info["aul"] if info["aul"] else None),
        ("radd", frac(info["radd"]["sisa"]) if info["radd"] else None),
        ("sisa_tidak_terbagi", frac(left) if left else None), ("kasus_khusus", info["khusus"]),
        ("ahli_waris", [OrderedDict([("ahli_waris", p["ahli_waris"]), ("nama", p["nama"]), ("kelompok", p["kelompok"]),
                                     ("bagian", frac(p["bagian"])), ("saham", p["saham"]), ("persen", pct(p["bagian"])),
                                     ("rupiah", p["rupiah"]), ("dasar", p["dasar"])]) for p in people]),
        ("tidak_mewarisi", excluded), ("jumlah_catatan", sev), ("catatan", case.notes)])


def to_markdown(res):
    out = ["# Pembagian waris %s" % ("menurut KHI" if res["hukum"] == "khi" else "(faraid)"), ""]
    h = res["harta"]
    heirs = res["ahli_waris"]
    sev = res["jumlah_catatan"]
    act = sev.get("warning", 0) + sev.get("error", 0)
    method = ("Kompilasi Hukum Islam (Inpres 1/1991), selebihnya faraid jumhur" if res["hukum"] == "khi"
              else "faraid jumhur ulama (mazhab Syafi'i)")
    extra = []
    if res["aul"]:
        extra.append("'aul dari asal masalah " + res["aul"])
    if res["radd"]:
        extra.append("radd sisa " + res["radd"])
    what = ("harta waris %s dibagi kepada" % rp(h["harta_waris"])) if h["bruto"] else \
        "harta tidak diisi, jadi hanya bagian yang dihitung untuk"
    out.append("**Ringkasan:** %s %d orang, saham dari %d%s. Dasar: %s. %s" % (
        what, len(heirs), res["asal_masalah"], (" (" + "; ".join(extra) + ")") if extra else "",
        method, ("%d catatan perlu diperiksa." % act) if act else "Tidak ada yang perlu diperbaiki."))
    if res["pewaris"]:
        out.append("")
        out.append("Pewaris: %s." % res["pewaris"])
    if h["bruto"]:
        out += ["", "## Harta yang dibagi", "", "| Pos | Jumlah |", "|---|---:|"]
        for r in h["rincian"]:
            if r["jumlah"] or r["pos"].startswith("Harta pribadi"):
                out.append("| %s | %s |" % (r["pos"], rp(r["jumlah"])))
        out.append("| **Harta waris** | **%s** |" % rp(h["harta_waris"]))
    out += ["", "## Bagian ahli waris", "",
            "| Ahli waris | Nama | Bagian per orang | Saham dari %d | Persen | Rupiah per orang | Dasar |" %
            res["asal_masalah"], "|---|---|---:|---:|---:|---:|---|"]
    rows = []
    for p in heirs:
        last = rows[-1] if rows else None
        if last and not p["nama"] and not last[0]["nama"] and last[0]["ahli_waris"] == p["ahli_waris"] and \
                last[0]["bagian"] == p["bagian"]:
            last.append(p)
        else:
            rows.append([p])
    for grp in rows:
        p = grp[0]
        who = p["ahli_waris"] + (" (%d orang)" % len(grp) if len(grp) > 1 else "")
        money = "-" if not h["bruto"] else rp(p["rupiah"]) if len(set(x["rupiah"] for x in grp)) == 1 else \
            "%s s.d. %s" % (rp(min(x["rupiah"] for x in grp)), rp(max(x["rupiah"] for x in grp)))
        out.append("| %s | %s | %s | %d | %s | %s | %s |" % (who, p["nama"] or "-", p["bagian"], p["saham"],
                                                            p["persen"], money, p["dasar"]))
    total = sum(p["rupiah"] for p in heirs)
    if h["bruto"]:
        out.append("| **Jumlah dibagikan** | | | | | **%s** | |" % rp(total))
    if res["tidak_mewarisi"]:
        out += ["", "## Tidak mendapat bagian", "", "| Kerabat | Jumlah | Alasan |", "|---|---:|---|"]
        for x in res["tidak_mewarisi"]:
            out.append("| %s | %d | %s |" % (x["ahli_waris"], x["jumlah"], x["alasan"]))
    if res["catatan"]:
        out += ["", "## Catatan", ""]
        order = {"error": 0, "warning": 1, "info": 2}
        for c in sorted(res["catatan"], key=lambda c: order[c["severity"]]):
            out.append("- **%s:** %s" % (SEV_LABEL[c["severity"]], c["teks"]))
    out.append("")
    return "\n".join(out)


def build_parser():
    ap = argparse.ArgumentParser(description="Hitung pembagian waris Islam (faraid / KHI).")
    ap.add_argument("kasus", nargs="?", help="file teks 'kunci: nilai' (lihat SKILL.md)")
    grp = ap.add_argument_group("ahli waris dan harta tanpa file")
    for k in list(HEIRS) + list(ESTATE) + ["pewaris", "anak_angkat"]:
        grp.add_argument("--" + k.replace("_", "-"), dest="d_" + k)
    grp.add_argument("--anak-wafat", dest="d_anak_wafat", action="append",
                     help="anak yang wafat sebelum pewaris: 'Dedi (L) -> Rafi (L), Laila (P)'")
    ap.add_argument("--hukum", choices=("faraid", "khi"), help="faraid (default) atau khi")
    ap.add_argument("--radd-pasangan", action="store_true", help="suami/istri ikut menerima radd")
    ap.add_argument("--anak-menghijab-saudara", action="store_true",
                    help="anak perempuan juga menghijab saudara (Putusan MA 86 K/AG/1994)")
    ap.add_argument("--wasiat-disetujui", action="store_true", help="semua ahli waris setuju wasiat lebih dari 1/3")
    ap.add_argument("--json", action="store_true")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    given = {k[2:]: v for k, v in vars(args).items() if k.startswith("d_") and v is not None}
    try:
        if args.kasus and given:
            raise InputError("Give either a case file or heir options, not both.")
        if args.kasus:
            data = read_case(args.kasus)
        elif given:
            data = dict(given)
        else:
            raise InputError("Give a case file or heirs such as --istri 1 --anak-laki 2 --harta 900000000 (see --help).")
        for flag in ("hukum",):
            if getattr(args, flag):
                data[flag] = getattr(args, flag)
        for flag in ("radd_pasangan", "anak_menghijab_saudara", "wasiat_disetujui"):
            if getattr(args, flag):
                data[flag] = "ya"
        res = analyse(data)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(to_markdown(res))
    return 1 if any(c["severity"] in ("error", "warning") for c in res["catatan"]) else 0


if __name__ == "__main__":
    sys.exit(main())
