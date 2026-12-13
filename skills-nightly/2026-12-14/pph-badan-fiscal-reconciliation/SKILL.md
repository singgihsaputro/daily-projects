---
name: pph-badan-fiscal-reconciliation
description: Computes the Indonesian corporate income tax reconciliation (rekonsiliasi fiskal PPh Badan) for one tax year from a laporan laba rugi or neraca saldo CSV. Lists koreksi fiskal positif and negatif per account - sumbangan, entertainment and promosi without daftar nominatif, PPh and tax penalties, cadangan and PSAK 24 provisions, natura before 2022, gaji sekutu CV, the KEP-220 50% rule for phones and sedans, final-taxed income (bunga deposito, sewa bangunan), dividends, and the commercial vs fiscal depreciation gap. Then works out penghasilan neto fiskal, 5-year loss compensation, PKP, PPh terutang at the Pasal 17 rate with the Pasal 31E facility, kredit PPh 22/23/24/25, PPh 29 or 28A, next year's PPh 25 and the PP 55/2022 comparison. Flags accounts that need a second look and totals that do not add up. Use when preparing SPT Tahunan PPh Badan, checking an accountant's koreksi fiskal, or estimating PPh 29 for a PT, CV or koperasi.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# PPh Badan Fiscal Reconciliation (Rekonsiliasi Fiskal)

`scripts/pph_badan.py` turns a company's income statement into the fiscal reconciliation and the PPh Badan
calculation for one tax year, with the legal basis of every correction. Offline, Python 3.8+ standard library,
whole Rupiah. The report is in Indonesian.

## What to collect

| Item | Needed for | Option |
|---|---|---|
| Laporan laba rugi or neraca saldo for the year, as CSV | everything | the file |
| Fiscal depreciation and amortisation for the year (from the fiscal asset list) | the depreciation correction | `--penyusutan-fiskal` |
| Unused fiscal losses from earlier years, per year | kompensasi kerugian | `--rugi 2023=42.500.000` (repeat) |
| PPh 22, 23 and 24 credited to the company, PPh 25 paid for the year | PPh 29/28A | `--pph22 --pph23 --pph24 --pph25` |
| Whether a daftar nominatif exists for entertainment and promotion | those two corrections | `--daftar-nominatif` |
| Legal form, and the year the company got its NPWP | gaji sekutu, PP 55/2022 period | `--bentuk cv`, `--terdaftar 2019` |
| Last year's penghasilan neto fiskal | only for donations under PP 93/2010 | `--neto-tahun-lalu` |

## Input file

A CSV (comma, semicolon or tab) exported from the accounting software or typed from the financial statements.

| Column | Example | Notes |
|---|---|---|
| `Kode` / `No. Akun` | `6-1400` | optional; codes starting 1-3 are balance sheet accounts and are skipped |
| `Nama Akun` / `Keterangan` / `Uraian` | `Beban entertainment relasi` | required |
| `Jumlah` / `Saldo` / a year such as `2025` | `48.750.000`, `(150.000.000)` | or `Debit` and `Kredit` for a trial balance |
| `Jenis` | `pendapatan` / `beban` | optional |
| `Kategori` | `sumbangan` | optional fiscal category, overrides everything |

Whether a row is income or expense comes from the `Jenis` column, the account name (beban, biaya, pendapatan,
penjualan...), the code (4 and 7 income; 5, 6, 8 and 9 expense) or the section heading above it (PENDAPATAN,
BEBAN). Rows named Jumlah, Total, Laba kotor, Laba sebelum pajak or Laba bersih are not counted; the last two are
checked against the rows. Income tax expense below Laba sebelum pajak is left out.

## Steps

1. Run it:
   ```bash
   python3 scripts/pph_badan.py laba_rugi.csv --tahun 2025 --penyusutan-fiskal 185.400.000 \
     --rugi 2022=150.000.000 --rugi 2023=42.500.000 --pph22 18.500.000 --pph23 6.240.000 --pph25 96.000.000
   ```
   Add `--json` for machine output. Exit codes: `0` nothing to check, `1` warnings or errors, `2` input not
   recognised.
2. Read **Hasil** and the summary table, then **Temuan**: each *Peringatan* is an account or number to confirm.
3. Check **Klasifikasi akun**. Accounts are categorised from their names ("kata kunci"); if one is wrong, write a
   mapping file and run again with `--map peta.csv`:
   ```csv
   Kode,Kategori
   6-1600,sumbangan_pp93
   7-1150,final
   Beban iklan*,normal
   ```
   Match by code, exact name, or a name pattern with `*`.
4. Give the user the result: PPh 29 to pay (or 28A to reclaim) and its deadline, the corrections with their legal
   basis, the losses still available, the monthly PPh 25 for next year, then every warning.

## Categories

| Category | Effect |
|---|---|
| `normal` | no correction |
| `final`, `dividen`, `bukan_objek` | income removed (negative correction) and left out of peredaran bruto |
| `sumbangan`, `sanksi`, `pph`, `pribadi`, `cadangan`, `imbalan_kerja`, `biaya_final`, `tidak_boleh` | whole expense added back |
| `entertainment`, `promosi` | added back unless `--daftar-nominatif` |
| `natura` | added back for 2021 and earlier; deductible from 2022 (UU HPP) |
| `gaji_sekutu` | added back for a CV or firma; for a PT only a warning |
| `ponsel`, `kendaraan_dinas` | 50% added back (KEP-220/PJ/2002) |
| `penyusutan` | compared with `--penyusutan-fiskal` |
| `sumbangan_pp93` | deductible up to 5% of last year's neto fiskal, never creating a loss |
| `zakat` | deductible when paid to BAZNAS or an official LAZ |
| `abaikan` | row ignored |

`--koreksi-lain "Selisih laba penjualan aset=-4.500.000"` adds a correction that has no account of its own
(positive adds to income). `references/pph-badan.md` has the rules, rates, the Pasal 31E formula with a worked
example, loss and PPh 25 rules, deadlines and PP 55/2022.

## Limits

- One calendar tax year. Fiscal years that end in another month, partial years and companies that changed
  form need manual work.
- It uses the categories it is given or guesses from names; it does not judge whether a cost meets the 3M test,
  whether a transaction is at arm's length (transfer pricing), or debt-to-equity limits (PMK 169/2015).
- Not covered: the lower rate for listed companies (Tbk), Pasal 31A and tax holiday facilities, extended loss
  periods, the PPh 24 credit limit per country, companies taxed entirely under final rules (construction,
  property, shipping and similar), and the fiscal value of assets sold. Use `--koreksi-lain` or `--tanpa-31e`
  where those apply.
- It does not decide whether the company must use PP 55/2022 in a year; it shows the period and the 0.5% estimate.
- Tax rules change; check current regulations before filing. This is a calculation aid, not tax advice.
