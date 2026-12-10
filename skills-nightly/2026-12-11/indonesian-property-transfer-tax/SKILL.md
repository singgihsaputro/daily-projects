---
name: indonesian-property-transfer-tax
description: Calculates and checks the taxes on selling, gifting or inheriting land and houses in Indonesia - BPHTB for the buyer (UU 1/2022 HKPD, NPOP vs NJOP PBB, NPOPTKP for the first acquisition and for inheritance), final PPh for the seller (PP 34/2016 - 2.5%, 1% for a developer's rumah sederhana, 0% for public-use land, and the SKB cases), and PPN when a PKP developer sells, including the 2026 PPN DTP incentive (PMK 90/2025, parameters for the period and limits), exempt rumah sederhana and luxury homes. Reads a CSV or one transaction, writes each calculation in Indonesian with who pays it, and flags prices below NJOP, amounts paid that differ from the calculation, taxes paid after the AJB date, PPAT fees above 1%, a 1% rate used by a non-developer and a buyer using the PPN DTP twice. Use when someone in Indonesia asks how much tax a property sale, hibah or waris costs, or a notary office or developer wants to check its tax figures before signing.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian Property Transfer Tax

`scripts/property_tax.py` calculates BPHTB, PPh final and PPN for transfers of land and buildings in
Indonesia and checks the amounts already paid. The report is in Indonesian. It needs Python 3.8+ and nothing
else, and makes no network calls.

## What to ask the user for

For each transaction (the more, the better the checks):

| Column | Meaning |
|---|---|
| `jenis` | `jual_beli` (default), `hibah`, `hibah_wasiat`, `waris`, `tukar_menukar`, `lelang`, `pengadaan_kepentingan_umum` |
| `harga` | transaction price before PPN (`850000000`, `850.000.000`, `850 juta`, `1,2 miliar`) |
| `njop` | NJOP PBB of this year, from the SPPT PBB (land plus building) |
| `nilai_pasar` | market value; needed for hibah, waris and tukar-menukar, and for related-party sales |
| `penjual` | `orang_pribadi` (default), `developer`, `badan`; `penjual_pkp` if a company is a PKP |
| `pembeli` | name or NIK, used to catch a second PPN DTP for the same person |
| `tanggal_ajb` | date of the AJB or PPJB (`2026-03-15` or `15/03/2026`) |
| `perolehan_pertama` | `tidak` if the buyer already acquired property in this regency/city |
| `hubungan_keluarga` | `satu_derajat` (parent/child), `suami_istri` or `lain`, for hibah and waris |
| others | `hubungan_istimewa`, `rumah_baru`, `rumah_sederhana`, `penjual_di_bawah_ptkp`, `pembeli_tipe`, `bphtb_dibayar`, `pph_dibayar`, `tanggal_bayar_bphtb`, `tanggal_bayar_pph`, `biaya_ppat`, `npoptkp`, `tarif_bphtb`, `pengurangan_bphtb` |

Also ask which regency or city the property is in: the BPHTB rate (at most 5%), the NPOPTKP (at least
Rp80 juta, Rp300 juta for inheritance in a family) and any reduction are set by that region's Perda.

## Steps

1. Run it:

   ```bash
   python3 scripts/property_tax.py transaksi.csv
   python3 scripts/property_tax.py --jenis jual_beli --harga "1,5 miliar" --njop 1100000000 \
       --penjual developer --pembeli "Nama Pembeli" --tanggal-ajb 2026-05-11
   python3 scripts/property_tax.py transaksi.csv --npoptkp 100000000 --ppn-dtp 50 --json
   ```

   The CSV can use commas or semicolons and lines starting with `#` are ignored. Regional and incentive
   settings are options: `--tarif-bphtb`, `--npoptkp`, `--npoptkp-waris`, `--tarif-ppn`, `--ppn-dtp` (0 turns
   it off), `--ppn-dtp-mulai`, `--ppn-dtp-sampai`, `--ppn-dtp-batas`, `--ppn-dtp-harga-maks`,
   `--batas-mewah`, `--tarif-ppnbm`. Exit code: 0 = no problems, 1 = errors or warnings, 2 = input not
   usable.
2. Read the **Ringkasan**, then each transaction's table: the formula, the amount and who pays it. BPHTB is
   paid by whoever receives the property, PPh by whoever transfers it, PPN by the buyer through the
   developer's invoice.
3. Go through the notes. `kesalahan` (error) and `peringatan` (warning) need action: a tax paid after the
   AJB date, a payment that differs from the calculation, a price below NJOP, a duplicate PPN DTP, a PPAT
   fee above 1%. `info` notes are reminders (SKB needed, conditions of the PPN DTP).
4. If the region's Perda differs from the defaults, run it again with the right options and say which values
   were used.

## What to tell the user

- For each transaction: BPHTB, PPh and PPN with the amounts, who pays each, and the buyer's total.
- The assumptions used (rate, NPOPTKP, PPN DTP period and limits) and that the region's Bapenda and the
  KPP have the final word: BPHTB is validated by the Bapenda, PPh by the KPP, before the PPAT signs.
- What to do about each warning: pay the difference, get the SKB, or change the price basis.

## Limits

- Not tax advice. The rules come from UU 1/2022, PP 34/2016, PMK 90/2025 and the PPN rules as of 2026;
  regions can set other NPOPTKP values, rates and reductions, and incentives change by PMK.
- BPHTB is computed on the price before PPN. Some regions use the price including PPN.
- PPN DTP conditions that cannot be seen in the data are listed, not checked: ready-to-occupy, the house
  identity code, the first handover and the invoice wording.
- The rumah sederhana PPN exemption depends on the zone's price cap, which the script does not know.
- Tukar-menukar is one row per direction; the other party's taxes need their own row.
- Amounts are rounded to whole Rupiah, half up. PNBP BPN, notary fees other than the PPAT cap, and PBB
  arrears are not included.

The rules, with the articles they come from, are in `references/pajak-properti.md`.
