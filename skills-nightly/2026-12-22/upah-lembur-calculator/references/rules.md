# Overtime rules used by lembur.py

Source: Peraturan Pemerintah Nomor 35 Tahun 2021 (PKWT, alih daya, waktu kerja
dan waktu istirahat, dan PHK), the implementing regulation of the Job Creation
law for working time; the overtime articles sit in its chapter on working time
and rest. Check the current text when a rule matters in a dispute.

## Normal working time

| Pattern | Per day | Per week |
|---|---|---|
| 5 days | 8 hours | 40 hours |
| 6 days | 7 hours, one shortest day of 5 hours | 40 hours |

Rest breaks (at least 30 minutes after 4 hours of continuous work) are not
working time. The script subtracts the `istirahat` column, or 60 minutes when the
span is over 4 hours and the column is empty.

## Limits

- Overtime on workdays: at most **4 hours a day** and **18 hours a week**.
- Overtime on weekly rest days and public holidays does not count toward those
  limits.
- Overtime needs a written order from the employer and the employee's consent
  (the script reads the `spl` column for this).
- The employer must give the chance to rest and, when overtime is **4 hours or
  more**, food and drink of at least **1,400 kcal**; this may not be replaced by
  money.

## Hourly wage

- Upah sejam = **1/173 x monthly wage**.
- When the wage is basic + fixed allowances, the base is 100% of it.
- When it also has non-fixed allowances and basic + fixed allowances are less
  than **75%** of the whole wage, the base is **75% of the whole wage**.
- Daily workers: monthly wage = daily wage x **25** (6-day week) or x **21**
  (5-day week).

## Multipliers

Workday:

| Hour | Multiplier |
|---|---|
| 1st | 1.5x |
| 2nd onwards | 2x |

Weekly rest day or public holiday, 6-day week:

| Hour | Multiplier |
|---|---|
| 1st-7th | 2x |
| 8th | 3x |
| 9th-11th | 4x |

Public holiday on the shortest workday, 6-day week:

| Hour | Multiplier |
|---|---|
| 1st-5th | 2x |
| 6th | 3x |
| 7th-9th | 4x |

Weekly rest day or public holiday, 5-day week:

| Hour | Multiplier |
|---|---|
| 1st-8th | 2x |
| 9th | 3x |
| 10th-12th | 4x |

Hours past the end of a table are paid at 4x by the script and flagged, because
the regulation stops there and that much work on one day should be checked.

## Partial hours

The regulation counts per hour and does not say how to treat minutes. The
script pays minutes pro rata by default. Use `--pembulatan 15|30|60` only when a
company rule says so, and never in a way that leaves the employee with less
than the rule promises.

## Day types

- Weekly rest day: Saturday and Sunday on a 5-day week, Sunday on a 6-day week,
  unless the attendance row says otherwise in `jenis_hari`.
- Public holiday: a date in the `--libur` list or a row marked `libur_nasional`.
- Cuti bersama is annual leave taken together, not a public holiday: work on
  that day is a normal workday.

## Not covered

Positions with unlimited working time, sector schemes approved by the ministry,
shift allowances, and the tax on overtime pay (it is part of taxable income for
PPh 21).
