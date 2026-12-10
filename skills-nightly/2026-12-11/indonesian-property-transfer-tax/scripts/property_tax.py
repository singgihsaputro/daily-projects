#!/usr/bin/env python3
"""Hitung pajak jual beli, hibah dan waris tanah/bangunan di Indonesia: BPHTB, PPh final dan PPN.

Computes Indonesian property transfer taxes per transaction and checks them:
  - BPHTB (UU 1/2022 HKPD): tarif x (NPOP - NPOPTKP); NPOP is the price, auction value or market value, and the
    NJOP PBB when that is higher; NPOPTKP only for the first acquisition in the region, higher for inheritance.
  - PPh final (PP 34/2016): 2.5%, 1% for rumah sederhana sold by a developer, 0% to the government for public
    use; inheritance, gifts to parents/children and small transfers by people below PTKP need an SKB instead.
  - PPN when a PKP developer sells (11% effective), the 2026 PPN DTP incentive (parameters), exempt rumah
    sederhana, and luxury houses (12% PPN plus PPnBM).
It flags prices below NJOP, amounts paid that differ from the computed ones, taxes paid after the AJB date,
PPAT fees above 1%, the 1% PPh rate used by a non-developer, and buyers using the PPN DTP twice.

Usage:
  property_tax.py transaksi.csv [--tarif-bphtb 5] [--npoptkp 80000000] [--json]
  property_tax.py --jenis jual_beli --harga "850 juta" --njop 600000000
Exit codes: 0 no problems, 1 problems or missing checks flagged, 2 input not usable.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
from collections import Counter, OrderedDict
from decimal import ROUND_HALF_UP, Decimal

JENIS = OrderedDict([
    ("jual_beli", "jual beli"), ("hibah", "hibah"), ("hibah_wasiat", "hibah wasiat"), ("waris", "waris"),
    ("tukar_menukar", "tukar-menukar"), ("lelang", "lelang"),
    ("pengadaan_kepentingan_umum", "pengadaan tanah untuk kepentingan umum")])
JENIS_ALIAS = {"jual beli": "jual_beli", "jualbeli": "jual_beli", "jb": "jual_beli", "beli": "jual_beli",
               "warisan": "waris", "hibah wasiat": "hibah_wasiat", "tukar menukar": "tukar_menukar",
               "tukar": "tukar_menukar", "kepentingan_umum": "pengadaan_kepentingan_umum",
               "pengadaan": "pengadaan_kepentingan_umum"}
PENJUAL = ("orang_pribadi", "developer", "badan")
HUBUNGAN = ("satu_derajat", "suami_istri", "lain")
SEV_LABEL = {"error": "kesalahan", "warning": "peringatan", "info": "info"}
SEV_ORDER = {"error": 0, "warning": 1, "info": 2}
COLUMNS = ("id", "jenis", "harga", "njop", "nilai_pasar", "penjual", "penjual_pkp", "penjual_di_bawah_ptkp",
           "hubungan_keluarga", "hubungan_istimewa", "rumah_baru", "rumah_sederhana", "pembeli", "pembeli_tipe",
           "perolehan_pertama", "tanggal_ajb", "tanggal_bayar_bphtb", "tanggal_bayar_pph", "bphtb_dibayar",
           "pph_dibayar", "biaya_ppat", "npoptkp", "tarif_bphtb", "pengurangan_bphtb")
COLUMN_ALIAS = {"harga_transaksi": "harga", "harga_jual": "harga", "njop_pbb": "njop", "jenis_perolehan": "jenis",
                "penjual_tipe": "penjual", "nik_pembeli": "pembeli", "tanggal": "tanggal_ajb",
                "perolehan_pertama_di_daerah": "perolehan_pertama", "baru_dari_developer": "rumah_baru",
                "fee_ppat": "biaya_ppat", "honor_ppat": "biaya_ppat"}
UNITS = {"triliun": 10 ** 12, "miliar": 10 ** 9, "milyar": 10 ** 9, "m": 10 ** 9, "juta": 10 ** 6, "jt": 10 ** 6,
         "ribu": 10 ** 3, "rb": 10 ** 3}


class InputError(Exception):
    pass


def rp(n):
    if n is None:
        return "-"
    s = "{:,}".format(int(n)).replace(",", ".")
    return ("-Rp" + s[1:]) if n < 0 else "Rp" + s


def pct(d):
    return "{:f}".format(Decimal(d).normalize()).replace(".", ",") + "%"


def parse_amount(value, field):
    """'850.000.000', 'Rp 850.000.000', '850 juta', '1,2 miliar', '1.2M' -> int Rupiah."""
    if value is None:
        return None
    s = str(value).strip().lower().replace("rp.", "").replace("rp", "").replace("idr", "").strip()
    if s in ("", "-"):
        return None
    m = re.match(r"^(-?[\d.,]+)\s*([a-z]+)?$", s)
    if not m:
        raise InputError("%s: '%s' is not an amount (use 850000000, 850.000.000 or 850 juta)" % (field, value))
    num, unit = m.group(1), m.group(2)
    if unit:
        if unit not in UNITS:
            raise InputError("%s: unknown unit '%s' in '%s' (use juta or miliar)" % (field, unit, value))
        if re.match(r"^-?\d{1,3}(\.\d{3})+$", num):
            num = num.replace(".", "")
        num = num.replace(",", ".")
        try:
            return int((Decimal(num) * UNITS[unit]).to_integral_value(ROUND_HALF_UP))
        except Exception:
            raise InputError("%s: '%s' is not an amount" % (field, value))
    if re.match(r"^-?\d+$", num):
        return int(num)
    if re.match(r"^-?\d{1,3}(\.\d{3})+$", num) or re.match(r"^-?\d{1,3}(,\d{3})+$", num):
        return int(re.sub(r"[.,]", "", num))
    if re.match(r"^-?\d{1,3}(\.\d{3})+,\d{1,2}$", num):
        return int(Decimal(num.replace(".", "").replace(",", ".")).to_integral_value(ROUND_HALF_UP))
    raise InputError("%s: '%s' is ambiguous; write whole Rupiah like 850000000" % (field, value))


def parse_percent(value, field):
    if value is None or str(value).strip() in ("", "-"):
        return None
    s = str(value).strip().rstrip("%").strip().replace(",", ".")
    try:
        d = Decimal(s)
    except Exception:
        raise InputError("%s: '%s' is not a percentage (use 5 or 2,5)" % (field, value))
    if d < 0 or d > 100:
        raise InputError("%s: %s%% is outside 0-100" % (field, s))
    return d


def parse_bool(value, field, default=None):
    if value is None:
        return default
    s = str(value).strip().lower()
    if s == "":
        return default
    if s in ("ya", "y", "yes", "true", "1", "iya", "benar"):
        return True
    if s in ("tidak", "t", "no", "n", "false", "0", "bukan", "tdk"):
        return False
    raise InputError("%s: '%s' should be ya or tidak" % (field, value))


def parse_date(value, field):
    if value is None or str(value).strip() == "":
        return None
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise InputError("%s: '%s' is not a date (use 2026-03-15 or 15/03/2026)" % (field, value))


def norm_choice(value, choices, field, alias=None, default=None):
    if value is None or str(value).strip() == "":
        return default
    s = re.sub(r"[\s-]+", "_", str(value).strip().lower())
    s = (alias or {}).get(s) or (alias or {}).get(s.replace("_", " ")) or s
    if s not in choices:
        raise InputError("%s: '%s' is not one of %s" % (field, value, ", ".join(choices)))
    return s


def tax(base, rate):
    return int((Decimal(base) * Decimal(rate) / 100).to_integral_value(ROUND_HALF_UP))


def read_rows(path):
    try:
        with io.open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
    except (IOError, OSError, UnicodeDecodeError) as e:
        raise InputError("Cannot read %s: %s" % (path, e))
    lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    if not lines:
        raise InputError("%s is empty" % path)
    delim = ";" if lines[0].count(";") > lines[0].count(",") else ","
    reader = csv.DictReader(lines, delimiter=delim)
    if not reader.fieldnames:
        raise InputError("%s has no header row" % path)
    fields = [COLUMN_ALIAS.get(f.strip().lower(), f.strip().lower()) for f in reader.fieldnames]
    if "harga" not in fields and "nilai_pasar" not in fields:
        raise InputError("%s: no 'harga' or 'nilai_pasar' column. Header found: %s. Expected columns such as: "
                         "id,jenis,harga,njop,penjual,pembeli,tanggal_ajb" % (path, ", ".join(reader.fieldnames)))
    unknown = [f for f in fields if f not in COLUMNS]
    rows = []
    for raw in reader:
        row = {}
        for k, v in raw.items():
            if k is None:
                continue
            row[COLUMN_ALIAS.get(k.strip().lower(), k.strip().lower())] = v
        rows.append(row)
    if not rows:
        raise InputError("%s has a header but no transactions" % path)
    return rows, unknown


def flag(t, sev, code, text):
    t["catatan"].append({"severity": sev, "kode": code, "teks": text})


def compute(row, n, opt, dtp_buyers):
    rid = (row.get("id") or "").strip() or "T%d" % n
    where = "transaction %s" % rid
    jenis = norm_choice(row.get("jenis"), tuple(JENIS), where + " jenis", JENIS_ALIAS, "jual_beli")
    harga = parse_amount(row.get("harga"), where + " harga")
    njop = parse_amount(row.get("njop"), where + " njop")
    pasar = parse_amount(row.get("nilai_pasar"), where + " nilai_pasar")
    for name, v in (("harga", harga), ("njop", njop), ("nilai_pasar", pasar)):
        if v is not None and v < 0:
            raise InputError("%s: %s is negative" % (where, name))
    penjual = norm_choice(row.get("penjual"), PENJUAL, where + " penjual", default="orang_pribadi")
    pkp = parse_bool(row.get("penjual_pkp"), where + " penjual_pkp", default=(penjual == "developer"))
    bawah_ptkp = parse_bool(row.get("penjual_di_bawah_ptkp"), where + " penjual_di_bawah_ptkp", False)
    hub = norm_choice(row.get("hubungan_keluarga"), HUBUNGAN, where + " hubungan_keluarga",
                      {"anak": "satu_derajat", "orang_tua": "satu_derajat", "orangtua": "satu_derajat",
                       "suami": "suami_istri", "istri": "suami_istri", "saudara": "lain", "kakak": "lain",
                       "adik": "lain", "cucu": "lain", "tidak_ada": "lain"})
    istimewa = parse_bool(row.get("hubungan_istimewa"), where + " hubungan_istimewa", False)
    baru = parse_bool(row.get("rumah_baru"), where + " rumah_baru", default=(penjual == "developer"))
    sederhana = parse_bool(row.get("rumah_sederhana"), where + " rumah_sederhana", False)
    pembeli = (row.get("pembeli") or "").strip()
    pembeli_badan = norm_choice(row.get("pembeli_tipe"), ("orang_pribadi", "badan", "pemerintah"),
                                where + " pembeli_tipe", default="orang_pribadi")
    pertama = parse_bool(row.get("perolehan_pertama"), where + " perolehan_pertama", True)
    t_ajb = parse_date(row.get("tanggal_ajb"), where + " tanggal_ajb")
    t_bphtb = parse_date(row.get("tanggal_bayar_bphtb"), where + " tanggal_bayar_bphtb")
    t_pph = parse_date(row.get("tanggal_bayar_pph"), where + " tanggal_bayar_pph")
    bphtb_paid = parse_amount(row.get("bphtb_dibayar"), where + " bphtb_dibayar")
    pph_paid = parse_amount(row.get("pph_dibayar"), where + " pph_dibayar")
    ppat = parse_amount(row.get("biaya_ppat"), where + " biaya_ppat")
    npoptkp_row = parse_amount(row.get("npoptkp"), where + " npoptkp")
    tarif_row = parse_percent(row.get("tarif_bphtb"), where + " tarif_bphtb")
    pengurangan = parse_percent(row.get("pengurangan_bphtb"), where + " pengurangan_bphtb") or Decimal(0)

    transfer_value = jenis in ("jual_beli", "lelang", "pengadaan_kepentingan_umum")
    if transfer_value and harga is None:
        raise InputError("%s: harga is required for %s" % (where, JENIS[jenis]))
    if not transfer_value and pasar is None and harga is None and njop is None:
        raise InputError("%s: %s needs nilai_pasar (or at least njop)" % (where, JENIS[jenis]))

    t = OrderedDict([("id", rid), ("jenis", jenis), ("harga", harga), ("njop", njop), ("nilai_pasar", pasar),
                     ("penjual", penjual), ("pembeli", pembeli), ("tanggal_ajb", str(t_ajb) if t_ajb else None),
                     ("catatan", [])])
    if pembeli_badan == "pemerintah" and jenis != "pengadaan_kepentingan_umum":
        flag(t, "info", "pembeli_pemerintah", "Pembeli pemerintah: periksa apakah ini pengadaan tanah untuk "
             "kepentingan umum (jenis pengadaan_kepentingan_umum: BPHTB tidak terutang, PPh 0%).")

    # ---------------- BPHTB (paid by the one who acquires)
    b = OrderedDict()
    tarif = tarif_row if tarif_row is not None else opt.tarif_bphtb
    if jenis == "pengadaan_kepentingan_umum":
        b.update(terutang=False, alasan="perolehan oleh pemerintah untuk kepentingan umum bukan objek BPHTB",
                 jumlah=0)
    else:
        if transfer_value:
            npop, npop_src = harga, ("harga lelang (risalah lelang)" if jenis == "lelang" else "harga transaksi")
        elif pasar is not None:
            npop, npop_src = pasar, "nilai pasar"
        else:
            npop, npop_src = None, None
        if npop is None and njop is None:
            npop, npop_src = harga, "harga (nilai pasar tidak diisi)"
        dasar, dasar_src = npop, npop_src
        if njop is not None and (npop is None or njop > npop):
            dasar, dasar_src = njop, "NJOP PBB (lebih tinggi dari %s)" % npop_src if npop is not None else \
                "NJOP PBB (nilai pasar tidak diisi)"
            if npop is not None:
                flag(t, "warning", "harga_di_bawah_njop",
                     "%s %s lebih rendah dari NJOP %s: BPHTB dihitung dari NJOP, %s lebih besar dari "
                     "perhitungan atas %s." % (npop_src.capitalize(), rp(npop), rp(njop),
                                               rp(tax(njop - npop, tarif)), npop_src))
        elif njop is None:
            flag(t, "info", "njop_kosong", "NJOP tidak diisi: bila NJOP PBB tahun ini lebih tinggi dari %s, "
                 "Bapenda memakai NJOP." % npop_src)
        keluarga = hub in (None, "satu_derajat", "suami_istri") if jenis == "waris" else \
            hub in ("satu_derajat", "suami_istri")
        if npoptkp_row is not None:
            npoptkp, npoptkp_src = npoptkp_row, "NPOPTKP dari data transaksi"
        elif jenis in ("waris", "hibah_wasiat") and keluarga:
            npoptkp, npoptkp_src = opt.npoptkp_waris, "NPOPTKP waris/hibah wasiat keluarga"
        elif pertama:
            npoptkp, npoptkp_src = opt.npoptkp, "NPOPTKP perolehan pertama di daerah ini"
        else:
            npoptkp, npoptkp_src = 0, "tanpa NPOPTKP (bukan perolehan pertama di daerah ini)"
            flag(t, "info", "bukan_perolehan_pertama", "NPOPTKP tidak dikurangkan karena ini bukan perolehan "
                 "pertama pembeli di daerah ini.")
        if jenis == "waris" and hub == "lain":
            flag(t, "info", "waris_bukan_keluarga_inti", "Ahli waris bukan orang tua, anak atau suami/istri: "
                 "periksa NPOPTKP waris di Perda daerah ini.")
        dpp = max(0, dasar - npoptkp)
        bphtb = tax(dpp, tarif)
        potong = tax(bphtb, pengurangan) if pengurangan else 0
        b.update(terutang=True, npop=npop, npop_sumber=npop_src, dasar=dasar, dasar_sumber=dasar_src,
                 npoptkp=npoptkp, npoptkp_sumber=npoptkp_src, dpp=dpp, tarif=str(tarif), sebelum_pengurangan=bphtb,
                 pengurangan_persen=str(pengurangan), pengurangan=potong, jumlah=bphtb - potong)
        if tarif > opt.tarif_bphtb_maks:
            flag(t, "error", "tarif_bphtb_terlalu_tinggi", "Tarif BPHTB %s melebihi batas %s dalam UU HKPD." %
                 (pct(tarif), pct(opt.tarif_bphtb_maks)))
        if jenis in ("waris", "hibah_wasiat") and not pengurangan:
            flag(t, "info", "pengurangan_waris", "Banyak daerah memberi pengurangan BPHTB untuk waris dan hibah "
                 "wasiat keluarga; tanyakan ke Bapenda dan isi kolom pengurangan_bphtb bila ada.")
    t["bphtb"] = b

    # ---------------- PPh final (paid by the one who transfers)
    p = OrderedDict()
    if jenis == "waris":
        p.update(terutang=False, alasan="pengalihan karena warisan dikecualikan dari PPh (PP 34/2016); ahli waris "
                 "mengurus Surat Keterangan Bebas (SKB) PPh di KPP sebelum balik nama", jumlah=0)
        flag(t, "info", "skb_waris", "PPh tidak dibayar, tetapi SKB PPh waris dari KPP diperlukan sebelum balik "
             "nama di BPN.")
    elif jenis in ("hibah", "hibah_wasiat") and hub == "satu_derajat" and penjual == "orang_pribadi":
        p.update(terutang=False, alasan="hibah orang pribadi kepada orang tua atau anak kandung dikecualikan dari "
                 "PPh (PP 34/2016) dengan SKB dari KPP", jumlah=0)
        flag(t, "info", "skb_hibah", "Ajukan SKB PPh hibah keluarga satu derajat ke KPP sebelum AJB/akta hibah "
             "ditandatangani.")
    else:
        if jenis in ("jual_beli", "lelang", "pengadaan_kepentingan_umum"):
            dasar, src = harga, {"lelang": "harga menurut risalah lelang",
                                 "pengadaan_kepentingan_umum": "nilai menurut keputusan pejabat berwenang"}.get(
                jenis, "harga yang diterima")
            if jenis == "jual_beli" and istimewa:
                if pasar is not None and pasar > harga:
                    dasar, src = pasar, "nilai pasar (jual beli dengan hubungan istimewa)"
                    flag(t, "warning", "hubungan_istimewa", "Jual beli dengan hubungan istimewa: PPh dihitung dari "
                         "nilai pasar %s, bukan harga %s." % (rp(pasar), rp(harga)))
                elif pasar is None:
                    flag(t, "warning", "hubungan_istimewa_tanpa_nilai_pasar", "Ada hubungan istimewa tetapi "
                         "nilai_pasar kosong: PPh harus dihitung dari nilai yang seharusnya diterima (harga pasar).")
        else:
            if pasar is not None:
                dasar, src = pasar, "nilai pasar"
            else:
                dasar = max(x for x in (harga, njop) if x is not None)
                src = "nilai tertinggi dari harga/NJOP (nilai pasar tidak diisi)"
                flag(t, "warning", "nilai_pasar_kosong", "%s memakai nilai pasar sebagai dasar PPh; isi kolom "
                     "nilai_pasar (penilaian atau harga wajar)." % JENIS[jenis].capitalize())
            if hub == "suami_istri":
                flag(t, "info", "hibah_suami_istri", "Antara suami dan istri dengan harta bersama biasanya tidak "
                     "ada pengalihan yang dikenai PPh; pastikan ke KPP.")
        if jenis == "pengadaan_kepentingan_umum":
            rate = Decimal(0)
        elif sederhana and penjual == "developer":
            rate = Decimal(1)
        else:
            rate = Decimal("2.5")
        if sederhana and penjual != "developer":
            flag(t, "warning", "tarif_1_bukan_developer", "Tarif PPh 1% hanya untuk rumah sederhana yang dijual "
                 "Wajib Pajak yang usaha pokoknya pengalihan tanah/bangunan; penjual ini membayar 2,5%.")
        if bawah_ptkp and penjual == "orang_pribadi" and dasar < opt.batas_ptkp_pph:
            p.update(terutang=False, dasar=dasar, dasar_sumber=src, alasan="penjual orang pribadi berpenghasilan di "
                     "bawah PTKP dan nilai pengalihan di bawah %s (dengan SKB, tidak dipecah-pecah)" %
                     rp(opt.batas_ptkp_pph), jumlah=0)
            flag(t, "info", "skb_ptkp", "PPh dikecualikan bila KPP menerbitkan SKB; nilai tidak boleh dipecah "
                 "menjadi beberapa transaksi.")
        else:
            p.update(terutang=True, dasar=dasar, dasar_sumber=src, tarif=str(rate), jumlah=tax(dasar, rate))
            if harga is not None and njop is not None and harga < njop and jenis == "jual_beli":
                flag(t, "info", "pph_harga_rendah", "Saat validasi PPh, KPP dapat meneliti harga yang lebih "
                     "rendah dari NJOP; siapkan bukti harga (kuitansi, transfer bank).")
    t["pph"] = p

    # ---------------- PPN (PKP seller)
    v = OrderedDict(terutang=False, jumlah=0, dtp=0, dibayar_pembeli=0, ppnbm=0)
    if pkp and penjual in ("developer", "badan") and jenis in ("jual_beli", "lelang") and harga:
        if sederhana:
            v.update(alasan="rumah sederhana/rumah umum: PPN dibebaskan bila harga di bawah batas zona")
            flag(t, "info", "ppn_dibebaskan", "PPN dibebaskan hanya bila rumah memenuhi syarat rumah umum dan "
                 "batas harga zonanya; bila tidak, PPN %s terutang." % pct(opt.tarif_ppn))
        elif harga >= opt.batas_mewah:
            ppn = tax(harga, opt.tarif_ppn_mewah)
            ppnbm = tax(harga, opt.tarif_ppnbm)
            v.update(terutang=True, dpp=harga, tarif=str(opt.tarif_ppn_mewah), jumlah=ppn, dibayar_pembeli=ppn,
                     ppnbm=ppnbm, alasan="hunian mewah: PPN penuh dan PPnBM")
            flag(t, "warning", "hunian_mewah", "Harga %s mencapai batas hunian mewah %s: PPN %s dan PPnBM %s "
                 "(%s). Periksa ketentuan PPnBM terbaru." % (rp(harga), rp(opt.batas_mewah),
                                                             pct(opt.tarif_ppn_mewah), pct(opt.tarif_ppnbm),
                                                             rp(ppnbm)))
        else:
            ppn = tax(harga, opt.tarif_ppn)
            v.update(terutang=True, dpp=harga, tarif=str(opt.tarif_ppn), jumlah=ppn, dibayar_pembeli=ppn)
            reasons = []
            if not opt.ppn_dtp:
                reasons = None
            else:
                if not baru:
                    reasons.append("bukan rumah baru")
                if harga > opt.ppn_dtp_harga_maks:
                    reasons.append("harga %s di atas %s" % (rp(harga), rp(opt.ppn_dtp_harga_maks)))
                if pembeli_badan != "orang_pribadi":
                    reasons.append("pembeli bukan orang pribadi")
                if t_ajb and not (opt.ppn_dtp_mulai <= t_ajb <= opt.ppn_dtp_sampai):
                    reasons.append("tanggal AJB/PPJB %s di luar masa insentif %s s.d. %s" % (
                        t_ajb, opt.ppn_dtp_mulai, opt.ppn_dtp_sampai))
                key = pembeli.lower()
                if not reasons and key and key in dtp_buyers:
                    reasons.append("pembeli %s sudah memakai PPN DTP untuk %s" % (pembeli, dtp_buyers[key]))
            if reasons == []:
                dtp = tax(min(harga, opt.ppn_dtp_batas), opt.tarif_ppn * opt.ppn_dtp / 100)
                v.update(dtp=dtp, dibayar_pembeli=ppn - dtp)
                if pembeli:
                    dtp_buyers[pembeli.lower()] = rid
                else:
                    flag(t, "warning", "ppn_dtp_tanpa_pembeli", "Kolom pembeli (nama/NIK) kosong: tidak bisa "
                         "dicek bahwa satu orang hanya memakai PPN DTP untuk satu rumah.")
                if not t_ajb:
                    flag(t, "warning", "ppn_dtp_tanpa_tanggal", "tanggal_ajb kosong: PPN DTP hanya berlaku untuk "
                         "AJB/PPJB %s s.d. %s." % (opt.ppn_dtp_mulai, opt.ppn_dtp_sampai))
                flag(t, "info", "ppn_dtp", "PPN DTP %s atas bagian harga sampai %s: %s ditanggung pemerintah. "
                     "Pastikan rumah siap huni, punya kode identitas rumah, dan faktur pajak mencantumkan "
                     "keterangan PPN DTP." % (pct(opt.ppn_dtp), rp(opt.ppn_dtp_batas), rp(dtp)))
            elif reasons:
                flag(t, "warning" if any("sudah memakai" in r for r in reasons) else "info", "ppn_dtp_tidak_berlaku",
                     "PPN DTP tidak berlaku: %s." % "; ".join(reasons))
    elif pkp and penjual == "orang_pribadi":
        v.update(alasan="penjual orang pribadi")
    else:
        v.update(alasan="penjual bukan PKP" if jenis in ("jual_beli", "lelang") else "bukan penyerahan oleh PKP")
    t["ppn"] = v

    # ---------------- checks on what was paid
    bphtb_amount, pph_amount = b.get("jumlah", 0), p.get("jumlah", 0)
    for name, paid, due, who in (("BPHTB", bphtb_paid, bphtb_amount, "pembeli"),
                                 ("PPh", pph_paid, pph_amount, "penjual")):
        if paid is not None and paid != due:
            diff = paid - due
            flag(t, "warning" if abs(diff) > 1000 else "info", "%s_berbeda" % name.lower(),
                 "%s yang dibayar %s %s dari hitungan %s (selisih %s)." % (
                     name, rp(paid), "lebih kecil" if diff < 0 else "lebih besar", rp(due), rp(abs(diff))))
    if t_ajb:
        for name, paid_on, due in (("BPHTB", t_bphtb, bphtb_amount), ("PPh", t_pph, pph_amount)):
            if paid_on and paid_on > t_ajb and due:
                flag(t, "error", "%s_setelah_ajb" % name.lower(), "%s dibayar %s, setelah AJB %s: PPAT hanya boleh "
                     "menandatangani akta setelah bukti bayar diserahkan." % (name, paid_on, t_ajb))
    if ppat is not None and harga:
        batas = tax(harga, opt.batas_ppat)
        if ppat > batas:
            flag(t, "warning", "honor_ppat", "Biaya PPAT %s melebihi batas %s dari nilai akta (%s), termasuk honor "
                 "saksi (PP 24/2016)." % (rp(ppat), pct(opt.batas_ppat), rp(batas)))
    t["biaya_ppat"] = ppat
    t["total_pembeli"] = ((harga or 0) if transfer_value else 0) + v["dibayar_pembeli"] + v["ppnbm"] + bphtb_amount
    t["diterima_penjual"] = (harga - pph_amount) if transfer_value else None
    t["catatan"].sort(key=lambda c: SEV_ORDER[c["severity"]])
    return t


def analyse(rows, opt):
    out, buyers = [], {}
    for n, row in enumerate(rows, 1):
        out.append(compute(row, n, opt, buyers))
    ids = Counter(t["id"] for t in out)
    for t in out:
        if ids[t["id"]] > 1:
            flag(t, "warning", "id_ganda", "ID %s dipakai %d kali." % (t["id"], ids[t["id"]]))
    sev = Counter(c["severity"] for t in out for c in t["catatan"])
    total = OrderedDict([("bphtb", sum(t["bphtb"]["jumlah"] for t in out)),
                         ("pph", sum(t["pph"]["jumlah"] for t in out)),
                         ("ppn", sum(t["ppn"]["jumlah"] for t in out)),
                         ("ppn_dtp", sum(t["ppn"]["dtp"] for t in out)),
                         ("ppn_dibayar", sum(t["ppn"]["dibayar_pembeli"] for t in out)),
                         ("ppnbm", sum(t["ppn"]["ppnbm"] for t in out))])
    return OrderedDict([("asumsi", assumptions(opt)), ("total", total), ("jumlah_catatan", dict(sev)),
                        ("transaksi", out)])


def assumptions(opt):
    return OrderedDict([
        ("tarif_bphtb", str(opt.tarif_bphtb)), ("npoptkp", opt.npoptkp), ("npoptkp_waris", opt.npoptkp_waris),
        ("tarif_ppn_efektif", str(opt.tarif_ppn)), ("ppn_dtp_persen", str(opt.ppn_dtp)),
        ("ppn_dtp_masa", "%s s.d. %s" % (opt.ppn_dtp_mulai, opt.ppn_dtp_sampai)),
        ("ppn_dtp_batas_bagian_harga", opt.ppn_dtp_batas), ("ppn_dtp_harga_maks", opt.ppn_dtp_harga_maks),
        ("batas_hunian_mewah", opt.batas_mewah), ("batas_honor_ppat", str(opt.batas_ppat))])


def explain_bphtb(b):
    if not b["terutang"]:
        return "tidak terutang: " + b["alasan"]
    s = "%s x (%s - %s)" % (pct(b["tarif"]), rp(b["dasar"]), rp(b["npoptkp"]))
    if b["pengurangan"]:
        s += " = %s, dikurangi %s" % (rp(b["sebelum_pengurangan"]), pct(b["pengurangan_persen"]))
    return s + "; dasar: %s; %s" % (b["dasar_sumber"], b["npoptkp_sumber"])


def explain_pph(p):
    if not p["terutang"]:
        return "tidak terutang: " + p["alasan"]
    return "%s x %s (%s)" % (pct(p["tarif"]), rp(p["dasar"]), p["dasar_sumber"])


def explain_ppn(v):
    if not v["terutang"]:
        return "tidak terutang: " + v.get("alasan", "")
    s = "%s x %s = %s" % (pct(v["tarif"]), rp(v["dpp"]), rp(v["jumlah"]))
    if v["dtp"]:
        s += ", ditanggung pemerintah %s" % rp(v["dtp"])
    if v["ppnbm"]:
        s += "; PPnBM %s" % rp(v["ppnbm"])
    return s


def to_markdown(res):
    tr, tot = res["transaksi"], res["total"]
    sev = res["jumlah_catatan"]
    a = res["asumsi"]
    act = sev.get("error", 0) + sev.get("warning", 0)
    out = ["# Pajak pengalihan tanah dan bangunan", ""]
    out.append("**Ringkasan:** %d transaksi. BPHTB %s, PPh final %s, PPN dibayar pembeli %s%s. %s" % (
        len(tr), rp(tot["bphtb"]), rp(tot["pph"]), rp(tot["ppn_dibayar"]),
        " (PPN DTP %s)" % rp(tot["ppn_dtp"]) if tot["ppn_dtp"] else "",
        "%d catatan perlu tindakan (%d kesalahan, %d peringatan)." % (act, sev.get("error", 0), sev.get("warning", 0))
        if act else "Tidak ada yang perlu diperbaiki."))
    out += ["", "Asumsi: tarif BPHTB %s, NPOPTKP %s (waris/hibah wasiat keluarga %s), PPN efektif %s, PPN DTP %s "
            "untuk AJB/PPJB %s atas bagian harga sampai %s bila harga paling banyak %s. Ubah dengan opsi bila "
            "Perda atau PMK berbeda." % (pct(a["tarif_bphtb"]), rp(a["npoptkp"]), rp(a["npoptkp_waris"]),
                                         pct(a["tarif_ppn_efektif"]), pct(a["ppn_dtp_persen"]), a["ppn_dtp_masa"],
                                         rp(a["ppn_dtp_batas_bagian_harga"]), rp(a["ppn_dtp_harga_maks"])), ""]
    out += ["| ID | Jenis | Harga | BPHTB (pembeli) | PPh (penjual) | PPN dibayar pembeli | Catatan |",
            "|---|---|---:|---:|---:|---:|---|"]
    for t in tr:
        c = Counter(x["severity"] for x in t["catatan"])
        note = ", ".join("%d %s" % (c[s], SEV_LABEL[s]) for s in ("error", "warning", "info") if c[s]) or "-"
        out.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            t["id"], JENIS[t["jenis"]], rp(t["harga"]), rp(t["bphtb"]["jumlah"]), rp(t["pph"]["jumlah"]),
            rp(t["ppn"]["dibayar_pembeli"] + t["ppn"]["ppnbm"]), note))
    out.append("")
    for i, t in enumerate(tr, 1):
        nilai = t["harga"] if t["harga"] is not None else t["nilai_pasar"]
        out += ["## %d. %s: %s, %s" % (i, t["id"], JENIS[t["jenis"]], rp(nilai) if nilai is not None else "-"), ""]
        out += ["| Pajak | Perhitungan | Jumlah | Dibayar oleh |", "|---|---|---:|---|",
                "| BPHTB | %s | %s | pembeli/penerima |" % (explain_bphtb(t["bphtb"]), rp(t["bphtb"]["jumlah"])),
                "| PPh final | %s | %s | penjual/pemberi |" % (explain_pph(t["pph"]), rp(t["pph"]["jumlah"])),
                "| PPN | %s | %s | %s |" % (
                    explain_ppn(t["ppn"]), rp(t["ppn"]["dibayar_pembeli"] + t["ppn"]["ppnbm"]),
                    "pembeli, lewat faktur penjual" if t["ppn"]["terutang"] else "-"), ""]
        line = "Total dibayar pembeli (harga, PPN dan BPHTB): %s." % rp(t["total_pembeli"])
        if t["diterima_penjual"] is not None:
            line += " Diterima penjual setelah PPh: %s." % rp(t["diterima_penjual"])
        if t["biaya_ppat"] is not None:
            line += " Biaya PPAT: %s." % rp(t["biaya_ppat"])
        out += [line, ""]
        if t["catatan"]:
            out += ["- **%s:** %s" % (SEV_LABEL[c["severity"]], c["teks"]) for c in t["catatan"]] + [""]
    return "\n".join(out)


def build_parser():
    ap = argparse.ArgumentParser(description="Hitung BPHTB, PPh final dan PPN atas pengalihan tanah/bangunan.")
    ap.add_argument("csv", nargs="?", help="CSV, satu baris per transaksi (koma atau titik koma)")
    one = ap.add_argument_group("satu transaksi tanpa CSV")
    for col in ("jenis", "harga", "njop", "nilai_pasar", "penjual", "penjual_pkp", "penjual_di_bawah_ptkp",
                "hubungan_keluarga", "hubungan_istimewa", "rumah_baru", "rumah_sederhana", "pembeli",
                "pembeli_tipe", "perolehan_pertama", "tanggal_ajb", "tanggal_bayar_bphtb", "tanggal_bayar_pph",
                "bphtb_dibayar", "pph_dibayar", "biaya_ppat", "pengurangan_bphtb"):
        one.add_argument("--" + col.replace("_", "-"), dest="row_" + col)
    ap.add_argument("--tarif-bphtb", default="5", help="tarif BPHTB daerah, persen (default 5)")
    ap.add_argument("--npoptkp", default="80000000", help="NPOPTKP perolehan pertama (default Rp80.000.000)")
    ap.add_argument("--npoptkp-waris", default="300000000", help="NPOPTKP waris/hibah wasiat keluarga")
    ap.add_argument("--tarif-ppn", default="11", help="tarif PPN efektif, persen (default 11 = 12%% x 11/12)")
    ap.add_argument("--ppn-dtp", default="100", help="persen PPN ditanggung pemerintah; 0 untuk mematikan")
    ap.add_argument("--ppn-dtp-mulai", default="2026-01-01")
    ap.add_argument("--ppn-dtp-sampai", default="2026-12-31")
    ap.add_argument("--ppn-dtp-batas", default="2000000000", help="bagian harga yang mendapat DTP")
    ap.add_argument("--ppn-dtp-harga-maks", default="5000000000", help="harga jual maksimal untuk DTP")
    ap.add_argument("--batas-mewah", default="30000000000", help="harga hunian mewah (PPnBM)")
    ap.add_argument("--tarif-ppnbm", default="20")
    ap.add_argument("--json", action="store_true")
    return ap


def options(args):
    class O(object):
        pass
    o = O()
    o.tarif_bphtb = parse_percent(args.tarif_bphtb, "--tarif-bphtb")
    o.tarif_bphtb_maks = Decimal(5)
    o.npoptkp = parse_amount(args.npoptkp, "--npoptkp")
    o.npoptkp_waris = parse_amount(args.npoptkp_waris, "--npoptkp-waris")
    o.tarif_ppn = parse_percent(args.tarif_ppn, "--tarif-ppn")
    o.tarif_ppn_mewah = Decimal(12)
    o.ppn_dtp = parse_percent(args.ppn_dtp, "--ppn-dtp")
    o.ppn_dtp_mulai = parse_date(args.ppn_dtp_mulai, "--ppn-dtp-mulai")
    o.ppn_dtp_sampai = parse_date(args.ppn_dtp_sampai, "--ppn-dtp-sampai")
    o.ppn_dtp_batas = parse_amount(args.ppn_dtp_batas, "--ppn-dtp-batas")
    o.ppn_dtp_harga_maks = parse_amount(args.ppn_dtp_harga_maks, "--ppn-dtp-harga-maks")
    o.batas_mewah = parse_amount(args.batas_mewah, "--batas-mewah")
    o.tarif_ppnbm = parse_percent(args.tarif_ppnbm, "--tarif-ppnbm")
    o.batas_ptkp_pph = 60000000
    o.batas_ppat = Decimal(1)
    return o


def main(argv=None):
    args = build_parser().parse_args(argv)
    row = {k[4:]: v for k, v in vars(args).items() if k.startswith("row_") and v is not None}
    try:
        opt = options(args)
        if args.csv and row:
            raise InputError("Give either a CSV file or --harga/--jenis options, not both.")
        if args.csv:
            rows, unknown = read_rows(args.csv)
            if unknown:
                print("Ignoring unknown columns: %s" % ", ".join(unknown), file=sys.stderr)
        elif row:
            rows = [dict(row, id="T1")]
        else:
            raise InputError("Give a CSV file, or one transaction with --jenis and --harga (see --help).")
        res = analyse(rows, opt)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(to_markdown(res))
    return 1 if any(c["severity"] in ("error", "warning") for t in res["transaksi"] for c in t["catatan"]) else 0


if __name__ == "__main__":
    sys.exit(main())
