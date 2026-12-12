---
name: sak-emkm-financial-statements
description: Drafts SAK EMKM financial statements for an Indonesian micro or small business (UMKM) from a journal (jurnal umum) or cash book (buku kas) CSV - Laporan Laba Rugi, Laporan Posisi Keuangan with the balance check, and draft CALK - and flags the bookkeeping mistakes that make them wrong, with adjusting entries (jurnal penyesuaian). Catches unbalanced entries, negative cash or bank, personal and household spending booked as business expense (prive), equipment expensed instead of capitalised, missing depreciation, KUR or loan instalments booked as expense, loan proceeds or owner's money booked as revenue, periodic HPP without a stock count (stock opname), Saldo column errors, missing opening balances and accounts it cannot classify. Reads Indonesian number and date formats and exports from spreadsheets or bookkeeping apps. Use when a UMKM owner, bookkeeper or accountant needs laporan keuangan SAK EMKM for a bank loan (KUR), tax return or investor, or wants a cash book checked before closing the books.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# SAK EMKM Financial Statements

`scripts/sak_emkm.py` turns a journal or cash book into the three statements SAK EMKM requires (Laporan Posisi
Keuangan, Laporan Laba Rugi, Catatan atas Laporan Keuangan) and lists what has to be corrected first. It needs
Python 3.8+ and nothing else, and makes no network calls.

## What to collect

1. **The transactions**, as CSV (Excel or Google Sheets: File > Download > CSV; bookkeeping apps: export to
   Excel, then save as CSV). Either:
   - a journal: `Tanggal, No Bukti, Akun (or Kode Akun + Nama Akun), Keterangan, Debit, Kredit`, or
   - a cash book: `Tanggal, Keterangan, Kategori, Masuk, Keluar` (an optional `Saldo` column is checked, and
     its first value gives the opening cash).
   Column names may be in Indonesian or English; `,` `;` or tab separated; amounts like `1.250.000`,
   `Rp 1.250.000` or `1250000`; dates like `31/01/2026`, `2026-01-31` or `31 Januari 2026`.
2. **Opening balances** (saldo awal), optional but needed for a correct Laporan Posisi Keuangan: a CSV with
   `Akun, Debit, Kredit` (or `Akun, Saldo`) listing what the business owned and owed on the first day.
3. **Closing stock** for a business that sells goods: the value at cost of the stock count (stock opname) on the
   last day of the period.

Never ask for bank passwords or app logins; an exported file is enough.

## Steps

1. Run the script:
   ```bash
   python3 scripts/sak_emkm.py jurnal.csv saldo_awal.csv --closing-stock 14250000 --entity "UD Contoh Jaya"
   python3 scripts/sak_emkm.py buku_kas.csv --entity "Warung Contoh"
   python3 scripts/sak_emkm.py jurnal.csv --json
   ```
   Exit codes: `0` nothing to fix, `1` problems found, `2` input not recognised (stderr says which columns
   it expected).
2. Read the **Verdict**: profit or loss, the balance check (assets = liabilities + equity) and the first
   problem to fix.
3. Work through the **Findings**, errors first:
   - `unknown_accounts`: ask the user what the category is, then re-run with
     `--map "Transfer=Modal Pemilik"` (or `=Utang Bank`, `=Beban Lain-lain`, or a code such as `=1-2100`).
   - `unbalanced_entries`, `negative_cash`, `saldo_mismatch`, `unreadable_cells`: the source data is wrong;
     ask the user to check the listed rows against receipts or the bank statement.
   - `funding_as_revenue`, `personal_expense`, `asset_expensed`, `missing_depreciation`: each comes with
     adjusting entries. Confirm the facts with the user (was it really a loan? is the useful life right?).
   - `loan_instalment_expensed`: needs the bank's repayment schedule to split principal and interest.
   - `hpp_without_stock_count`: ask for the stock count and re-run with `--closing-stock`.
4. When the user agrees with the adjustments, run again with `--adjust` to get the statements after the
   proposed entries, and give the user the adjusting entries to post in their books.
5. Deliver the final statements and the CALK. The CALK is a draft: fill in the business details it lists
   (legal form, owner, address, NIB) and the useful lives used.

## What to output

The verdict, the findings that still apply with their adjusting entries, then the Laporan Laba Rugi, the Laporan
Posisi Keuangan and the CALK, in Indonesian as the script prints them. Say clearly when the statements are not
final yet (errors left, or the balance check fails).

## Options

| Option | Use |
|---|---|
| `--closing-stock N` | stock count at cost on the last day; needed when purchases are booked to Pembelian |
| `--entity NAME` | business name in the headings and CALK |
| `--map NAME=ACCOUNT` | treat an unknown account or category as a known one (repeatable) |
| `--adjust` | show the statements after the proposed adjusting entries |
| `--cap-threshold N` | smallest purchase treated as equipment (default 1000000) |
| `--useful-life N` | useful life of equipment in years for depreciation estimates (default 4) |
| `--json` | machine-readable output |

`references/sak-emkm.md` has the default chart of accounts, how each check decides, and the SAK EMKM rules
behind them.

## Limits

- It prepares statements from the records given; it is not an audit and does not replace an accountant's sign-off.
- Accounts are recognised by code (1 assets to 8 other expenses) or by Indonesian names; unusual names need `--map`.
- The period runs from the first day of the first month to the last day of the last month in the data.
- Depreciation is straight line with estimated lives; it does not keep a fixed-asset register.
- Loan instalments are flagged but not split, because the split needs the bank's schedule.
- It does not compute tax (PPh final or PPN) or prepare a cash flow statement, which SAK EMKM does not require.
