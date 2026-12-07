---
name: indonesian-fiscal-depreciation
description: Compute Indonesian fiscal depreciation and amortisation (penyusutan dan amortisasi fiskal, UU PPh Pasal 11 and 11A) from an asset register CSV for one tax year - Kelompok 1-4 with garis lurus or saldo menurun, bangunan permanen and tidak permanen, harta tak berwujud, tanah. Starts in the acquisition month, puts the remaining book value in the last year of the useful life, handles assets still under construction, disposals with laba/rugi pengalihan, and the koreksi fiskal against commercial depreciation. Flags buildings on declining balance, unknown groups, bad dates or amounts, duplicate codes and suspicious groupings, and prints the list in the shape of the SPT Badan depreciation attachment. Use when preparing SPT Tahunan PPh Badan, a koreksi fiskal, or checking a fixed asset schedule.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian Fiscal Depreciation (Penyusutan Fiskal)

Turns a fixed asset register into the fiscal depreciation and amortisation list for one tax year,
with the koreksi fiskal against the commercial (book) depreciation. Offline, Python standard library,
amounts in whole Rupiah.

## When to use

- Preparing the SPT Tahunan PPh Badan: the depreciation/amortisation attachment and the koreksi fiskal.
- Checking a fixed asset schedule from an accountant or ERP against UU PPh Pasal 11.
- Working out the fiscal book value and laba/rugi when an asset is sold or scrapped.
- Answering "how much can we deduct for this machine this year?" for a UMKM, CV or PT.

## Input

A CSV (comma or semicolon) with a header row. Indonesian or English column names work:

| Column | Required | Example |
|---|---|---|
| `kode` | recommended | `KND-01` |
| `nama` | recommended | `Mobil box 4 roda` |
| `jenis` | no | `bukan_bangunan` (default), `bangunan`, `tak_berwujud`, `tanah` |
| `kelompok` | yes | `1`-`4`, `II`, `Kelompok 2`, `permanen`, `tidak permanen` |
| `tanggal_perolehan` | yes | `2022-07-15`, `15/07/2022`, `07/2022`, `Juli 2022` |
| `harga_perolehan` | yes | `400000000`, `Rp 400.000.000`, `400.000.000,00` |
| `metode` | no | `GL` / garis lurus (default), `SM` / saldo menurun |
| `mulai` | no | month depreciation starts if not the acquisition month (construction finished, DJP approval) |
| `masa_manfaat` | no | only for a permanent building with an actual useful life over 20 years |
| `tanggal_jual`, `harga_jual` | no | disposal month and proceeds (or insurance compensation) |
| `komersial` | no | commercial depreciation of this asset for the tax year, for the koreksi fiskal |

A row named `Jumlah`/`Total` is checked against the rows above it instead of being counted.

## Run

```bash
python3 scripts/penyusutan.py aset.csv --tahun 2025
python3 scripts/penyusutan.py aset.csv --tahun 2025 --jadwal KND-01      # full schedule of one asset
python3 scripts/penyusutan.py aset.csv --tahun 2025 --csv lampiran.csv  # list as CSV (;, Excel-ready)
python3 scripts/penyusutan.py aset.csv --tahun 2025 --json
```

Exit codes: `0` no errors or warnings, `1` errors or warnings, `2` the file is not an asset register.

## Rules applied

| Group | Useful life | Garis lurus | Saldo menurun |
|---|---|---|---|
| Kelompok 1 | 4 years | 25% | 50% |
| Kelompok 2 | 8 years | 12.5% | 25% |
| Kelompok 3 | 16 years | 6.25% | 12.5% |
| Kelompok 4 | 20 years | 5% | 10% |
| Bangunan permanen | 20 years | 5% | not allowed |
| Bangunan tidak permanen | 10 years | 10% | not allowed |

- Depreciation starts in the month of acquisition (or `mulai`); the first year counts its months
  (acquired in July = 6/12).
- Straight line runs past the fourth calendar year when the first year was partial; the remainder
  goes in the year the useful life ends. Saldo menurun depreciates the remaining book value in full in
  that year (the example in the elucidation of Pasal 11 ayat (2)).
- Intangibles (Pasal 11A) use the same groups and rates. Land is not depreciated.
- Disposal: depreciation runs to the month before the disposal; the remaining book value is
  expensed and the proceeds are income (Pasal 11 ayat (7)), shown as laba/rugi pengalihan.
- Koreksi fiskal = commercial minus fiscal, per asset and in total: positive adds back to income.
- Each year is rounded to whole Rupiah; the last year takes the remainder so the total equals cost.

The report is in Indonesian. When you answer, give the total fiscal depreciation, the koreksi fiskal
and every *kesalahan* first, then the table. See `references/penyusutan.md` for the legal basis,
the conventions where practice differs, and worked examples.

## Limits

- It does not decide which group an asset belongs to; it uses the group you give and only hints for
  vehicles, AC and office equipment. Check the asset list in PMK 72/2023.
- It assumes the method is applied consistently since acquisition and that the register's cost is
  the fiscal cost (no revaluation, no reorganisation at book value, no specific-industry groups).
- Depreciation in the disposal year stops at the month before disposal. Some practitioners take none
  in that year; the total deduction for the year is the same either way.
- Tax rules change; check the current regulations before filing. This is a calculation aid, not tax
  advice.
