# Terbilang rules

Spelling follows KBBI: **miliar** (not milyar), **triliun** (not trilyun).

| Number | Words | Rule |
|---|---|---|
| 10 | sepuluh | "se-" replaces "satu" before puluh, belas, ratus, ribu |
| 11 | sebelas | |
| 12–19 | dua belas … sembilan belas | "belas" is a separate word |
| 20–99 | dua puluh, dua puluh satu | |
| 100 | seratus | |
| 1.000 | seribu | only for exactly one thousand in the thousands group |
| 101.000 | seratus satu ribu | not "seratus seribu" |
| 1.001.000 | satu juta seribu | |
| 1.000.000 | satu juta | "sejuta" is informal; documents use "satu juta" |
| 10^9 / 10^12 / 10^15 | miliar / triliun / kuadriliun | |
| 0 | nol | |
| 12,5 | dua belas koma lima | decimals read digit by digit after "koma" |
| Rp1.500,50 | seribu lima ratus rupiah lima puluh sen | |
| -5.000 | minus lima ribu rupiah | |

On printed kwitansi the words are usually in Title Case and often fenced with
`#` or `=` so nothing can be added before or after.

## Test cases to copy when porting

```
0 nol | 11 sebelas | 19 sembilan belas | 101 seratus satu | 111 seratus sebelas
1001 seribu satu | 1100 seribu seratus | 11000 sebelas ribu | 101000 seratus satu ribu
1001000 satu juta seribu | 1250000 satu juta dua ratus lima puluh ribu
21500000 dua puluh satu juta lima ratus ribu | 2500000000000 dua triliun lima ratus miliar
```

## Excel / Google Sheets

There is no built-in TERBILANG function. Options: generate the column with
`terbilang.py fill` and paste it back, write an Apps Script / VBA function that ports
`words_id`, or (Google Sheets) call the Apps Script function from a cell.
