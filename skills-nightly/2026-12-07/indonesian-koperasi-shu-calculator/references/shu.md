# SHU koperasi: rules, formulas and choices

## Legal basis

UU No. 25 Tahun 1992 tentang Perkoperasian, Pasal 45:

1. SHU is the koperasi's income in one financial year (tahun buku) minus
   costs, depreciation and other obligations, including tax, for that year.
2. After the reserve (dana cadangan) is set aside, SHU is distributed to members
   in proportion to the business each member did with the koperasi, and used
   for cooperative education and other purposes, as decided by the members'
   meeting (Rapat Anggota).
3. The size of the reserve is set by the Rapat Anggota.

The percentages for each fund are written in the AD/ART (anggaran dasar /
anggaran rumah tangga) and confirmed at the RAT (Rapat Anggota Tahunan). Check
the koperasi's own AD/ART and the regulations in force for its type.

## Typical allocation

There is no single legal split. A common pattern in AD/ART:

| Pos | Range seen in practice |
|---|---|
| Dana cadangan | 25-40% |
| Jasa anggota (jasa modal + jasa usaha) | 30-50% |
| Dana pengurus (and pengawas) | 5-10% |
| Dana karyawan | 5-10% |
| Dana pendidikan | 5% |
| Dana sosial | 2,5-5% |
| Dana pembangunan daerah kerja | 2,5-5% |

Use the koperasi's own numbers; these are only for orientation.

## Formulas

For each member *i* who takes part:

```
Jasa modal_i = simpanan_i / total simpanan * pool jasa modal
Jasa usaha_i = transaksi_i / total transaksi * pool jasa usaha
SHU_i        = Jasa modal_i + Jasa usaha_i
```

- **Simpanan** is usually simpanan pokok + simpanan wajib. Simpanan sukarela
  often already earns its own interest (jasa simpanan), so many AD/ART leave it
  out; including it rewards large savers twice.
- **Transaksi** is what the member did with the koperasi: purchases in a
  koperasi konsumen, sales in a koperasi produsen or pemasaran, interest paid
  (jasa pinjaman) in a koperasi simpan pinjam.
- The totals are those of the members who take part, so the whole pool is
  divided among them.

**Indeks** (what the RAT report often shows):

```
Indeks jasa modal = pool jasa modal / total simpanan * 1.000   (Rupiah per Rp1.000 simpanan)
Indeks jasa usaha = pool jasa usaha / total transaksi * 1.000
```

A member with Rp580.000 simpanan and an indeks of Rp495,09 gets about
580 x 495,09 = Rp287.152.

## Choices the RAT makes

- **Prorata for new members.** `bulan`: a member who joined in April counts
  9/12 of their simpanan. `saldo_rata_rata`: use the average monthly balance
  from the simpanan ledger (the fairest, if the data exists). `tidak`: year-end
  balance for everyone.
- **Members who left** during the year: some AD/ART pay them for the months
  they were members, some pay nothing. **Deceased members**: usually paid to
  the heirs. **Calon anggota** and non-members get no SHU.
- **Rounding**: payouts in cash are often rounded down to Rp100 or Rp1.000; the
  remainder is recorded by RAT decision, usually to cadangan.

## Checks before the RAT

- Allocation percentages total exactly 100%.
- SHU in the INI equals the audited laporan hasil usaha.
- The sum of simpanan in the member list equals simpanan pokok + wajib in the
  neraca (members who left have had their simpanan returned).
- The member list's Jumlah row equals the sum of the rows.
- No member number appears twice; nobody's share looks out of scale.

## What it does not do

Tax: SHU distributed to members counts as dividend income under the income tax
law; whether it is taxed or exempt depends on the member and current rules.
The koperasi's own income tax is part of "pajak" before SHU. Ask a tax adviser.
