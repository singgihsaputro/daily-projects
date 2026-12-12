# SAK EMKM reference

## What SAK EMKM asks for

SAK EMKM (Standar Akuntansi Keuangan Entitas Mikro, Kecil, dan Menengah) is the simplest Indonesian accounting
standard, meant for businesses without public accountability. Its main rules:

- **Statements**: at least a Laporan Posisi Keuangan (statement of financial position) at the end of the period,
  a Laporan Laba Rugi (income statement) for the period, and Catatan atas Laporan Keuangan (notes). No cash flow
  statement or statement of changes in equity is required.
- **Business entity**: the business is separate from its owner. The owner's personal spending paid with
  business money is **prive** (drawings), a reduction of equity, never an expense.
- **Accrual basis** and **historical cost**: sales are income when goods are handed over or the service is done,
  even if unpaid (piutang); costs are expenses when incurred, even if unpaid (utang).
- **Inventory** at cost; HPP is the cost of the goods sold.
- **Fixed assets** at cost, depreciated over their useful life; land is not depreciated.
- **Loans** are liabilities; money the owner puts in is equity (modal).
- **Notes** state that the statements follow SAK EMKM, the basis of preparation and the accounting policies,
  plus details of significant items.

## Default chart of accounts

Give accounts these codes, or names the script recognises, so every line lands in the right statement. Any
code starting with the group digit works (`1-1150 Kas Kecil` is cash, `6-1250 Beban Internet` is an expense).

| Code | Account | Statement |
|---|---|---|
| 1-1100 | Kas | Aset lancar |
| 1-1200 | Bank | Aset lancar |
| 1-1300 | Piutang Usaha | Aset lancar |
| 1-1400 | Persediaan Barang Dagang | Aset lancar |
| 1-1500 | Perlengkapan | Aset lancar |
| 1-1600 | Sewa Dibayar di Muka | Aset lancar |
| 1-2100 | Peralatan | Aset tidak lancar |
| 1-2200 | Kendaraan | Aset tidak lancar |
| 1-2300 | Bangunan | Aset tidak lancar |
| 1-2400 | Tanah | Aset tidak lancar (not depreciated) |
| 1-2900 | Akumulasi Penyusutan | Aset tidak lancar (deduction) |
| 2-1100 | Utang Usaha | Liabilitas jangka pendek |
| 2-1200 | Utang Gaji | Liabilitas jangka pendek |
| 2-1300 | Utang Pajak | Liabilitas jangka pendek |
| 2-2100 | Utang Bank (KUR, kredit) | Liabilitas jangka panjang |
| 3-1000 | Modal Pemilik | Ekuitas |
| 3-2000 | Prive | Ekuitas (deduction) |
| 3-3000 | Saldo Laba | Ekuitas |
| 4-1000 | Penjualan | Laba rugi: pendapatan |
| 4-1100 | Retur dan Potongan Penjualan | Laba rugi: deduction from sales |
| 5-1000 | Harga Pokok Penjualan | Laba rugi: HPP (perpetual) |
| 5-1100 | Pembelian | Laba rugi: HPP (periodic) |
| 5-1200 | Retur dan Potongan Pembelian | Laba rugi: HPP (periodic) |
| 5-1300 | Ongkos Angkut Pembelian | Laba rugi: HPP (periodic) |
| 6-1000 to 6-1900 | Beban Gaji, Sewa, Listrik Air dan Telepon, Transportasi, Perlengkapan, Penyusutan, Pemasaran, Perbaikan, Lain-lain | Laba rugi: beban usaha |
| 7-1000 | Pendapatan Lain-lain (bunga bank) | Laba rugi: di luar usaha |
| 8-1000 | Beban Bunga | Laba rugi: di luar usaha |
| 8-1100 | Beban Administrasi Bank | Laba rugi: di luar usaha |
| 8-2000 | Beban Pajak Penghasilan | Laba rugi: after profit before tax |

Without a code, the account or cash book category is recognised by words: kas, bank, piutang, persediaan,
peralatan, kendaraan, akumulasi penyusutan, utang, pinjaman/KUR, modal, prive, penjualan/jualan, pembelian/
belanja stok/kulakan, HPP, beban/biaya, gaji, sewa, listrik, bensin, pendapatan lain, bunga. Anything else is
reported as unknown; map it with `--map "Name=Account"`.

## How each check decides

| Finding | Rule |
|---|---|
| unbalanced_entries | an entry's debits differ from its credits. Entries are grouped by No Bukti, or, without that column, by date until debits equal credits |
| negative_cash | a cash or bank account below zero at the end of a day (opening balance plus that day's movements) |
| saldo_mismatch | the cash book's Saldo column differs from the running total of Masuk minus Keluar |
| personal_expense | a debit to an expense or purchase account whose description mentions household, family, school fees, arisan, holidays, the owner's own salary and similar |
| asset_expensed | a debit to an expense of at least `--cap-threshold` whose description names equipment (etalase, kulkas, freezer, mesin, laptop, motor, renovasi ...) and not a repair, rent, fuel or instalment |
| missing_depreciation | fixed assets other than land have a balance but no depreciation was booked in the period |
| loan_instalment_expensed | an expense whose description says angsuran, cicilan, bayar pinjaman/KUR |
| funding_as_revenue | a credit to revenue whose description says pencairan, pinjaman, KUR (loan) or setoran/tambahan modal, uang pribadi (owner's money) |
| hpp_without_stock_count | purchases are booked to Pembelian (periodic method) and no `--closing-stock` was given |
| wrong_side_balances | receivables, stock or fixed assets below zero, or debts with a debit balance |
| no_opening_balances | no opening balance file, no Saldo column and no capital account used |

## Calculations

- **Periodic HPP**: persediaan awal + pembelian + ongkos angkut pembelian - retur pembelian - persediaan akhir.
  Without a stock count the closing stock is taken as equal to the opening stock, so HPP equals net purchases.
- **Perpetual HPP with a stock count**: HPP in the books plus the difference between book stock and counted stock.
- **Depreciation estimate**: straight line, cost x months / (useful life x 12), counting the month of purchase.
  Default lives: equipment 4 years (`--useful-life`), vehicles 8, buildings 20. These are starting estimates;
  the owner decides the life that fits each asset and states it in the notes.
- **Balance check**: total assets minus (liabilities + equity) equals the total of all unbalanced entries and
  opening balance differences. It is zero once those are fixed.

## Adjusting entries the script proposes

| Problem | Jurnal penyesuaian |
|---|---|
| Household spending in Beban Lain-lain | Dr Prive / Cr Beban Lain-lain |
| Display case bought, booked as Beban Perlengkapan | Dr Peralatan / Cr Beban Perlengkapan, then Dr Beban Penyusutan / Cr Akumulasi Penyusutan Peralatan |
| KUR proceeds booked as income | Dr Pendapatan Lain-lain / Cr Utang Bank |
| Owner's top-up booked as income | Dr Pendapatan / Cr Modal Pemilik |
| No depreciation | Dr Beban Penyusutan / Cr Akumulasi Penyusutan |
| Instalment booked as Beban Bunga | Dr Utang Bank (principal from the schedule) / Cr Beban Bunga |
| Periodic closing | Dr Persediaan (akhir), Dr HPP / Cr Persediaan (awal), Cr Pembelian |

## Preparing the files

- Spreadsheet journal: one row per account line; repeat or leave blank the date on the following lines of the
  same entry; keep a No Bukti column so entries are grouped exactly.
- Cash book apps usually export Tanggal, Catatan, Kategori, Pemasukan, Pengeluaran, Saldo; save as CSV as is.
- A bank statement (rekening koran) uses Debit for money out; rename its columns to Masuk and Keluar first.
- Opening balances: list every asset with its value at cost, every debt, then put the difference in Modal
  Pemilik so debits equal credits.
