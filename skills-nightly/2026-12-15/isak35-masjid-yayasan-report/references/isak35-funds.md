# ISAK 35 statements and fund checks

ISAK 35 (Penyajian Laporan Keuangan Entitas Berorientasi Nonlaba) applies to non-profit entities such as masjid,
musala, yayasan, pesantren and social organisations. It replaces the profit statement with a statement of
comprehensive income and splits net assets by whether the giver restricted their use.

## Net assets

| Class | Holds | Examples in a masjid or yayasan |
|---|---|---|
| Tanpa pembatasan dari pemberi sumber daya | Money the pengurus may use for any purpose of the entity | Kotak infak Jumat, infak umum, bank profit share, SPP, rent |
| Dengan pembatasan dari pemberi sumber daya | Money the giver tied to a purpose, a time, or to keep forever | Zakat, fidyah, infak pembangunan, santunan yatim, takjil Ramadhan, qurban, wakaf uang |

A decision by the pengurus to set aside unrestricted money (e.g. "cadangan renovasi") does not make it restricted:
keep it as an unrestricted fund with `pembatasan = tanpa` in the funds file.

## How the statements are built from the cash book

- **Laporan kas per dana**: per fund, opening balance, receipts, spending, net transfers between funds, closing.
- **Laporan Posisi Keuangan**: assets are the closing cash of each cash account; there are no liabilities in a
  cash book; net assets are the closing balances of the unrestricted funds and of each restricted fund. Total
  assets always equal total net assets.
- **Laporan Penghasilan Komprehensif**:
  - Tanpa pembatasan: income of unrestricted funds by Kategori, plus "Aset neto yang dibebaskan dari pembatasan"
    (what restricted funds spent on their purpose in the period). Expenses are all spending, restricted or not, by
    Kategori. Net transfers between the two classes are shown on their own line.
  - Dengan pembatasan: income of restricted funds by fund, minus the same released amount, plus net transfers.
  - The total equals the change in total net assets.
- **Laporan Perubahan Aset Neto**: opening, surplus (deficit) and closing for each class.
- **Weekly report**: weeks end on the chosen day (Thursday by default, so the Friday announcement covers Friday to
  Thursday). Each week shows opening, receipts, spending and closing for all funds, and the last week per fund.

Transfers (Kategori such as Setor Tunai, Tarik Tunai, Pindah Buku, Pemindahan Dana, Transfer, Mutasi Kas) are not
income or spending. Each needs an "out" row and an "in" row with the same date and amount, in the same file or
another one given in the same run.

## Fund types and how they are recognised

Without a funds file, the fund's name decides (case does not matter):

| Name contains | Type | Restricted | Checks |
|---|---|---|---|
| zakat fitrah, fitrah | zakat fitrah | yes | asnaf, amil share, left over after the period |
| zakat (mal, maal, profesi) | zakat | yes | asnaf, amil share |
| fidyah | fidyah | yes | spent on food or support for fakir and miskin |
| wakaf uang, wakaf tunai, wakaf produktif, wakaf abadi | wakaf uang | yes | principal kept whole; only returns spent |
| wakaf (other) | wakaf | yes | purpose words from the name (e.g. Wakaf Pembangunan) |
| qurban, kurban | qurban | yes | money left over after the slaughter |
| yatim, dhuafa, santunan, beasiswa, pembangunan, renovasi, bencana, Palestina, Ramadhan, takjil, ambulans, TPA/TPQ, tahfidz, madrasah, pesantren, sumur, sembako, titipan | restricted to a purpose | yes | purpose words |
| anything else (Infak Umum, Kas Masjid, Operasional, Kotak Jumat) | general | no | none beyond the common ones |

Purpose words are the words of the fund's name plus a list for the common purposes, for example pembangunan:
semen, pasir, bata, besi, keramik, cat, kayu, genteng, tukang, upah, kontraktor, kubah, menara, wudhu; yatim:
santunan, beasiswa, sekolah, seragam, SPP; Ramadhan: takjil, buka puasa, sahur, kurma, konsumsi, penceramah,
tarawih. A payment passes when its Kategori or Keterangan contains any of them.

## Funds file (`--funds dana.ini`)

```ini
; one section per fund, named as in the Dana column
[Infak Umum]
pembatasan = tanpa
alias = Kas Masjid, Infak            ; other names used for this fund in the cash book

[Zakat Fitrah]
jenis = zakat_fitrah

[Infak Pembangunan]
pembatasan = dengan
tujuan = pembangunan, renovasi, semen, pasir, bata, tukang, material, wudhu, keramik

[Wakaf Uang Al-Ikhlas]
jenis = wakaf_pokok

[Cadangan Renovasi]
pembatasan = tanpa                   ; set aside by the pengurus, not by donors
```

Keys: `pembatasan` (`tanpa` or `dengan`), `jenis` (`umum`, `zakat`, `zakat_fitrah`, `fidyah`, `wakaf`,
`wakaf_pokok`, `qurban`, `tujuan`), `tujuan` (comma-separated purpose words; replaces the automatic list), `alias`.
English keys `restriction`, `type` and `purpose` also work.

## Checks

| Check | Severity | Rule |
|---|---|---|
| Fund below zero | error | A fund's balance at the end of a day is negative: its spending was paid with other funds' money (often restricted money). The report says how much restricted money the other funds held then |
| Cash below zero | error | A cash account's balance at the end of a day is negative: missing receipt, wrong date or opening balance |
| Wakaf principal spent | error | A wakaf uang fund paid out more than its returns (rows with hasil, bagi hasil, nisbah, margin, bonus) |
| Unreadable date or amount | error | Row skipped and listed |
| Zakat outside the asnaf | warning | A zakat payment whose Kategori or Keterangan names none of: fakir, miskin, dhuafa, amil, panitia zakat, mualaf, riqab, gharim, utang, fisabilillah, ibnu sabil, musafir, santunan |
| Amil share over the limit | warning | Payments naming amil (hak amil, bagian amil, panitia zakat) above `--amil-max` percent (default 12.5, i.e. 1/8) of the zakat collected in the period, per fund |
| Zakat fitrah left over | warning | Balance above zero at the end of the period and the last fitrah received more than 14 days before it (info when 14 days or less) |
| Purpose mismatch | warning | A restricted fund's payment matches none of its purpose words |
| Fidyah use | warning | A fidyah payment names neither fakir/miskin nor food |
| Restricted money moved | warning | A transfer out of a restricted fund into another fund (zakat to amil excepted) |
| Unmatched transfer | warning | Transfer rows whose amounts on a date do not add up to zero |
| Duplicate rows | warning | Same date, fund, cash account, amount, Keterangan, Kategori and No Bukti |
| Saldo column mismatch | warning | The running balance from Masuk and Keluar differs from the Saldo column (first row per account) |
| Both Masuk and Keluar | warning | The difference is used |
| Opening balance not split | warning | The Saldo column implies an opening balance with no Saldo Awal rows per fund |
| Rows without a fund | warning | Put in "(tanpa dana)", treated as unrestricted |
| Qurban left over | info | Balance above zero more than 14 days after the last qurban payment |
| No Dana column | info | Everything is one unrestricted fund |

## Common situations

- **Operating costs paid from infak pembangunan or zakat when the general fund is empty**: shows as a purpose
  mismatch or zakat warning and, on the general fund, as a fund below zero once moved. Record a loan between funds
  (dana talangan) approved by the pengurus and pay it back from later kotak infak.
- **Amil share**: if the panitia takes the share, record it as a payment from the zakat fund with Kategori Amil;
  if it is moved to the general fund for amil costs, record it as a Pemindahan Dana with "amil" in Keterangan.
- **Wakaf uang placed in a deposito**: record the placement as a Pindah Buku between two cash accounts of the same
  fund, and the returns as income with "bagi hasil" in Keterangan. Pay beneficiaries only from the returns; a
  separate fund "Hasil Wakaf" keeps them apart.
- **Kotak infak counted twice**: the duplicate check catches rows typed twice; keep the berita acara penghitungan
  number in No Bukti so real repeats (two boxes with the same amount) differ.
