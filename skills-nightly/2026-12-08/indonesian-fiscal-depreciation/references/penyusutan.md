# Legal basis, conventions and worked examples

## Legal basis

- **UU PPh Pasal 11** (as amended, most recently by UU HPP, UU 7/2021): depreciation of tangible
  assets with a useful life over one year. Groups and rates as in SKILL.md. Buildings use straight
  line only. Depreciation starts in the month of the expenditure; for an asset under construction,
  in the month construction is finished. With DJP approval it may start in the month the asset is
  used or starts producing income.
- **Pasal 11 ayat (7)**: on transfer or withdrawal of an asset, the remaining book value is a loss and
  the sale price or insurance compensation is income, in the year of the transfer.
- **Pasal 11A**: amortisation of intangible assets and certain deferred costs, using the same four
  groups and rates.
- **PMK 72/2023**: the current implementing regulation, with the lists of assets per group
  (replacing PMK 96/2009) and the rules for buildings with a useful life over 20 years.
- **Land** is not depreciated (except in specific cases such as land used for production with a
  limited life, which this tool does not model).

## Conventions where practice differs

1. **First year:** months from the acquisition month to December, the acquisition month counting in
   full.
2. **End of useful life:** the useful life ends `masa x 12` months after the start month. Whatever
   book value is left is depreciated in full in the year that contains the last month. For a January
   start this is the 4th/8th/16th/20th year; for a mid-year start it is the following calendar year.
3. **Disposal year:** depreciation for the months before the disposal month, then the remaining book
   value against the proceeds. Taking no depreciation in that year gives the same total deduction.
4. **Rounding:** half up to whole Rupiah per year; the final year takes the remainder.

## Worked examples

**Elucidation of Pasal 11 ayat (2):** machine, January, Rp150,000,000, 4 years, saldo menurun 50%:
75,000,000; 37,500,000; 18,750,000; then the remaining 18,750,000 in full.

**Laptop, Kelompok 1, July 2023, Rp24,000,000, garis lurus:** 2023: 24,000,000 x 25% x 6/12 =
3,000,000; 2024-2026: 6,000,000 each; 2027: 3,000,000.

**Delivery van, Kelompok 2, July 2022, Rp400,000,000, saldo menurun 25%:** 2022: 50,000,000;
2023: 87,500,000; 2024: 65,625,000; 2025: 49,218,750; ... 2030 (useful life ends June 2030): the
remaining book value in full.

**Car sold September 2025:** Kelompok 2, July 2022, Rp240,000,000, garis lurus 12.5% (30,000,000 a
year). Book value 1 January 2025: 165,000,000. Depreciation January-August 2025: 20,000,000. Book
value at sale 145,000,000; sold for 150,000,000: laba pengalihan 5,000,000.

## Checks the script reports

| Kind | Severity | Meaning |
|---|---|---|
| `kelompok` | error | Unknown type or group. The row is skipped. |
| `harga` | error | Cost missing, unreadable, zero or negative. Skipped. |
| `tanggal` | error | Unreadable date. Skipped. |
| `jual_sebelum_beli` | error | Disposal before acquisition. Skipped. |
| `bangunan_sm` | error | Building on saldo menurun; computed as straight line. |
| `metode` | error | Unknown method; computed as straight line. |
| `kode_ganda` | error | Duplicate code; both rows counted. |
| `mulai` | error | Start month before acquisition; acquisition month used. |
| `tanah_disusutkan` | warning | Commercial depreciation on land: all of it is koreksi positif. |
| `harga_jual_kosong` | warning | Disposal without proceeds; 0 assumed. |
| `masa_manfaat` | warning / info | Useful life given where the law fixes it / building over 20 years used. |
| `komersial` | warning | Commercial depreciation unreadable; no koreksi for that asset. |
| `baris_jumlah` | warning | A Jumlah row does not match the rows above it. |
| `kelompok_hint` | info | Vehicles, AC or office equipment in an unusual group. |
| `belum_diperoleh`, `sudah_dijual`, `belum_mulai` | info | Not in this year's list, or not started yet. |
