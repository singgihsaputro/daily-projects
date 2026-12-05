---
name: indonesian-invoice-tax-checker
description: Checks the PPN and withholding tax on Indonesian invoices (faktur) from a CSV export, offline. Recomputes per invoice the DPP, the PPN for the invoice date (10%, 11%, and from 2025 12% of DPP nilai lain 11/12 for ordinary goods and services, 12% of the full price for luxury goods from February 2025), the withholding the buyer owes (PPh 23 2% or 15%, doubled without NPWP; final PPh 4(2) 10% on land and building rent and the PP 9/2022 construction rates; 0,5% final for a vendor with an SK PP 55), the total and the amount to transfer. Explains each error - 12% charged on the full price, PPN added on top of a PPN-inclusive price, PPh 23 computed on the total with PPN, 2% withheld on rent or construction, a non-PKP charging PPN, line arithmetic, 15-digit NPWP. Use when reviewing supplier invoices before payment, preparing PPN or PPh returns, or checking sales invoices before issuing them.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian Invoice Tax Checker

The 2025 PPN change (12% on DPP nilai lain, which still comes to 11% for
ordinary goods) and the split between PPh 23 and final PPh 4(2) cause most
invoice errors in Indonesian purchasing and finance. This skill recomputes each
invoice and says what is wrong, by how much and what to ask for.

## What you need

A CSV of invoice lines: an export from the accounting system, or a recap sheet
saved as CSV (comma, semicolon or tab separated; a title row above the header is
fine). Rows with the same `no_faktur` are lines of one invoice; a row with a blank
number continues the invoice above it. Column names are matched loosely, in
Indonesian or English:

| Column | Meaning |
|---|---|
| `no_faktur`, `tanggal` | Invoice number and date (YYYY-MM-DD, DD/MM/YYYY or `5 Mei 2025`) |
| `penjual`, `npwp_penjual`, `penjual_pkp` (ya/tidak), `sk_pp55` (ya) | Seller |
| `jenis` | barang, jasa, sewa, sewa_bangunan, konstruksi, konstruksi_terintegrasi, konsultansi_konstruksi, royalti |
| `kualifikasi` | For construction: kecil, perseorangan, menengah, besar or tanpa_sertifikat |
| `qty`, `harga_satuan`, `diskon`, `harga_jual` | Line amounts, excluding PPN |
| `termasuk_ppn`, `mewah`, `bebas_ppn` (ya) | Price includes PPN, luxury goods, exempt line |
| `ppn`, `pph`, `total`, `dibayar` | What the invoice charged, what was withheld and transferred |
| `pemotong_pph`, `pemungut_ppn` (ya/tidak) | Whether the buyer withholds PPh (default ya) or collects PPN itself |

Only the amount is required; every other column adds a check.

## Steps

1. Run the checker (Python 3.8+, standard library only; it only reads the file):

   ```bash
   python3 scripts/faktur_check.py rekap_pembelian.csv
   python3 scripts/faktur_check.py rekap_pembelian.csv --json
   ```

   Exit code 0 means every invoice checks out, 1 means errors or things to
   check, 2 means the file has no invoice columns or doesn't exist.

2. Read the **Verdict** and the table: DPP, PPN due and charged, withholding due
   and withheld, and the amount to transfer for each invoice.

3. Go through **Findings** per invoice. Each error names the rule and the likely
   cause, for example "That is 12% of the full price" or "Rent of land or
   buildings is final PPh 4(2) at 10%".

4. Act on it, with `references/rules.md` for the rates and the regulation behind
   each:
   - Wrong PPN on a supplier invoice: ask for a replacement faktur (faktur
     pengganti) before crediting the input tax.
   - Wrong withholding: correct it before the payment; if the bukti potong was
     already issued, correct it and the withholding return.
   - Paid as billed on a wrong invoice: settle the difference shown.
   - Own sales invoices: fix them before uploading to Coretax.

## Output

The verdict, a table per invoice, totals, and findings with the cause and the
fix. With `--json`, the same as data.

## Limits

- It checks the general rules. Special DPP nilai lain rates (for example
  package delivery, travel agents, used vehicles, gold jewellery), PPN
  facilities and PPnBM amounts are not computed; mark such lines `bebas_ppn`
  or check them by hand.
- It trusts the `jenis`, `kualifikasi`, PKP and NPWP data you give it.
- Payments to individuals for their own services fall under PPh 21, which it
  doesn't compute.
- Rates follow the rules in force from 2022 to 2025; check `references/rules.md`
  against later changes.
- It is a check, not tax advice; a tax consultant has the last word on unusual
  cases.
