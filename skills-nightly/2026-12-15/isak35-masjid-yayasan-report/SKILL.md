---
name: isak35-masjid-yayasan-report
description: Drafts ISAK 35 financial statements for an Indonesian masjid, musala or yayasan from its cash book (buku kas) CSV - Laporan Posisi Keuangan, Laporan Penghasilan Komprehensif and Laporan Perubahan Aset Neto, with aset neto tanpa and dengan pembatasan - plus the per-fund cash report (laporan kas per dana) and a weekly report for the Friday announcement. Checks how restricted money was used - funds that went below zero because another fund paid for them, zakat spent outside the eight asnaf, amil share over 12.5%, wakaf uang principal spent, zakat fitrah and qurban money left over, restricted money moved to other funds, spending outside a fund's purpose (infak pembangunan used for electricity) - and bookkeeping errors such as duplicate kotak infak rows, unmatched setor and tarik tunai, Saldo column mismatches and unreadable rows. Reads Indonesian dates and Rupiah amounts. Use when a takmir, bendahara masjid or yayasan treasurer needs laporan keuangan ISAK 35 or a checked cash report.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# ISAK 35 Masjid & Yayasan Report

`scripts/isak35_report.py` turns a cash book into the reports a masjid or yayasan shows its jamaah, donors and
pengurus, and lists what must be fixed first. Python 3.8+, standard library only, no network calls.

## What to collect

1. **The cash book**, as CSV (Excel or Google Sheets: File > Download > CSV), one file per cash account (kas tunai,
   each bank account) or one file with a `Kas` / `Rekening` column. Columns, in Indonesian or English:
   `Tanggal`, `Keterangan`, `Dana`, `Kategori`, `Masuk`, `Keluar` (or one signed `Jumlah`), optional `No Bukti`,
   `Kas` and `Saldo`. `Dana` is the fund (Infak Umum, Zakat Fitrah, Infak Pembangunan, Santunan Yatim, Wakaf Uang,
   Qurban...): without it every rupiah is treated as one unrestricted fund and the fund checks cannot run.
2. **Opening balances** as rows with Kategori `Saldo Awal`, one per fund and cash account, dated on the first day.
3. **Transfers** between cash accounts or funds as two rows with the same date and amount, Kategori such as
   `Setor Tunai`, `Tarik Tunai`, `Pindah Buku` or `Pemindahan Dana`: one out, one in.
4. Optional: a **funds file** (INI) when a fund's name does not show what it is, an alias is needed, or the purpose
   words should be set; the format is in `references/isak35-funds.md`.

Do not ask for internet banking logins; an exported mutasi rekening or the treasurer's spreadsheet is enough. Muzaki
and mustahik names can stay out of the file; the checks need only the purpose.

## Steps

1. Run it:
   ```bash
   python3 scripts/isak35_report.py kas-tunai.csv rekening-bank.csv --entity "Masjid Al-Contoh" --weekly
   python3 scripts/isak35_report.py buku-kas.csv --funds dana.ini --from 01/01/2026 --to 31/12/2026
   python3 scripts/isak35_report.py buku-kas.csv --json
   ```
   Options: `--funds`, `--entity`, `--from` and `--to` (rows before `--from` become the opening balance),
   `--weekly` with `--week-ends kamis` (default: weeks end on Thursday, for the Friday announcement), `--amil-max`
   (default 12.5, in percent of zakat collected), `--json`. Exit codes: `0` nothing to review, `1` findings to
   review, `2` input not recognised.
2. Read **How the funds were classified** first: each fund's pembatasan (tanpa or dengan) and type, taken from its
   name or the funds file. If one is wrong, write a funds file and run again; every statement depends on it.
3. Resolve the **Findings**, errors first. A fund below zero means another fund's money paid for it: record a
   loan between funds approved by the pengurus, or move the spending. Zakat, amil and wakaf findings are for the
   amil or dewan pengurus to decide; the script shows the rows and amounts, not a fatwa.
4. Correct the cash book (not the report) and run it again until the findings are cleared or explained.
5. Present the statements with the per-fund report. Add what the cash book cannot show (fixed assets, debts,
   receivables, Laporan Arus Kas, CALK) from the pengurus's records.

## What to output

The verdict, the findings with their rows and what to do, then the per-fund report and the three ISAK 35
statements as tables, and the weekly report if asked. Say that it is a draft from the cash book that the pengurus
reviews and signs, not an audit. `references/isak35-funds.md` explains the statement layout, how restricted funds
are released, every check and its keywords, and the funds file format.

## Limits

- Cash basis: no receivables, payables, fixed assets, depreciation, Laporan Arus Kas or CALK. A building or land
  bought from infak pembangunan shows as spending, not as an asset; add it from the asset register.
- Zakat, fidyah and purpose checks use keywords in Kategori and Keterangan; a payment described vaguely is flagged
  for review even when it is right, and a mislabeled one can pass.
- The amil limit and the zakat fitrah timing are common rules, not the only ones; set `--amil-max` to your
  amil's rule.
- An amil zakat organisation (LAZ, UPZ) reports under PSAK 109 and a nazhir wakaf under PSAK 112; the script's
  zakat and wakaf checks still help, but their statements have a different layout.
