---
name: indonesian-koperasi-shu-calculator
description: Computes the SHU (Sisa Hasil Usaha) distribution of an Indonesian koperasi for the RAT. Takes the year's SHU (or pendapatan, biaya and pajak), the allocation percentages from the AD/ART (cadangan, jasa modal, jasa usaha or jasa anggota, pengurus, karyawan, pendidikan, sosial and others) and the member list as CSV or a spreadsheet export, then splits jasa modal by simpanan and jasa usaha by each member's transactions (pembelian, penjualan or jasa pinjaman). Handles Rupiah written as 1.250.000, prorata for members who joined mid-year, members who left or died, calon anggota, rounding to Rp100 or Rp1.000 with the remainder shown, and writes a semicolon CSV for Excel. Checks that percentages total 100, SHU matches pendapatan minus biaya, the Jumlah row and neraca totals agree, and flags duplicate members, unreadable amounts and outsized shares. Report in Indonesian. Use when a koperasi bendahara, pengurus or accountant needs SHU per anggota, the indeks per Rp1.000, or a check of an existing SHU calculation.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian Koperasi SHU Calculator

Every year a koperasi divides its SHU at the RAT: part goes to funds (cadangan,
pengurus, pendidikan, ...), and the jasa anggota part is split over members by
their simpanan (jasa modal) and their transactions (jasa usaha). This skill
does the split from the member spreadsheet and checks the numbers on the way.

## What you need

1. **The SHU**: the audited laporan perhitungan hasil usaha (SHU bersih, or
   pendapatan, biaya and pajak).
2. **The percentages** from the AD/ART or the RAT decision. Don't invent them;
   ask the user if they are not given.
3. **The member list** exported from the spreadsheet as CSV (`;`, `,` or tab),
   one row per member: number, name, simpanan pokok and wajib (sukarela if the
   AD/ART counts it), the transaction column, and optionally status and
   tanggal masuk. Title rows above the header and a Jumlah row are fine.

Write the settings to an INI file:

```ini
[koperasi]
nama = Koperasi Konsumen Sejahtera Bersama
tahun_buku = 2026

[shu]
pendapatan = 1.284.500.000
biaya = 1.187.315.000
pajak = 9.718.500
; or only: shu_bersih = 87.466.500

[alokasi]                 ; percent of SHU, must total 100
cadangan = 40
jasa_modal = 15
jasa_usaha = 25
pengurus = 5
pengawas = 2,5
karyawan = 5
pendidikan = 5
sosial = 2,5

[pembagian]
simpanan = pokok, wajib   ; columns that earn jasa modal
transaksi = pembelian     ; column for jasa usaha (jasa_pinjaman for a KSP)
prorata = bulan           ; tidak | bulan | saldo_rata_rata
pembulatan = 100          ; round each payout down to Rp100
anggota_keluar = tidak    ; members who left: ikut | tidak
total_simpanan_neraca = 26.800.000   ; optional cross-check
```

With `jasa_anggota = 40` instead of jasa_modal and jasa_usaha, add
`porsi_jasa_modal` and `porsi_jasa_usaha` (percent of jasa anggota) under
`[pembagian]`. Other optional keys: `anggota_meninggal = ikut | tidak` (default
ikut, paid to the heirs) and `total_transaksi_anggota`.

## Steps

1. Run the calculator (Python 3.8+, standard library only):

   ```bash
   python3 scripts/shu.py koperasi.ini anggota.csv
   python3 scripts/shu.py koperasi.ini anggota.csv --csv hasil_shu.csv   # full list for Excel
   python3 scripts/shu.py koperasi.ini anggota.csv --json
   ```

   Exit code 0 means computed without errors, 1 errors in the numbers or data
   (the report says which), 2 an input that can't be read. `--rows N` limits the
   member table in the report (default 100).

2. Fix every **kesalahan** before using the numbers. Read each **periksa** with
   the user: prorata for new members, sukarela in the base, a member with more
   than 20% of a pool, totals that don't match the neraca.

3. Give the user the allocation table, the indeks and the per-member list (the
   CSV for large koperasi). `references/shu.md` explains the legal basis, the
   formulas, the indeks and the usual choices, to answer questions at the RAT.

## Output

Lead with the SHU, the amount going to members and the number of members, then
any errors. Keep amounts in Rupiah format (Rp1.250.000). The report is in
Indonesian; translate only if the user writes in another language.

## Limits

- The percentages, prorata method and who is entitled come from the AD/ART and
  the RAT; the script applies them and does not decide them.
- It does not compute tax: neither the koperasi's income tax before SHU nor
  tax on members' shares. Ask a tax adviser.
- Payouts are rounded down; the remainder is reported, not assigned.
- It reads CSV, not .xlsx: save the sheet as CSV first.
- Koperasi syariah can use the same arithmetic, but their terms and rules may
  differ.
