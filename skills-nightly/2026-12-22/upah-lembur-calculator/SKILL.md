---
name: upah-lembur-calculator
description: Calculates and checks Indonesian overtime pay (upah lembur) under PP 35/2021 from an attendance export (clock-in and clock-out per employee per day) and a staff list. Works out overtime minutes per day for 5-day and 6-day weeks (including the 5-hour shortest day), applies 1.5x for the first hour and 2x after on workdays and the 2x/3x/4x tables on weekly rest days and public holidays (with the separate table for a holiday on the shortest day), uses 1/173 of the monthly wage, the 75% rule when non-fixed allowances are large, and the 25 or 21 day factor for daily workers. Flags more than 4 hours of workday overtime in a day, more than 18 hours in a week, hours past the holiday table, overtime without a written order, missing clock-outs, duplicate rows, employees missing from the staff list, the 1,400 kcal meal duty and overtime paid below what is due. Use when HR, payroll or a small-business owner in Indonesia asks how much lembur to pay, whether it was paid right, or to check attendance against the limits.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Upah Lembur Calculator (Indonesia, PP 35/2021)

Small businesses in Indonesia often pay overtime as a flat hourly amount, forget
that the first hour is 1.5x and the rest 2x, pay Sunday work at the workday rate,
or let staff work 5 hours of overtime a day. This skill reads the attendance
export, does the PP 35/2021 arithmetic per day, and lists what is underpaid or
over the legal limits.

## What you need

1. **Attendance CSV** (from the fingerprint machine, a spreadsheet or an HR app;
   comma, semicolon or tab separated; Indonesian or English headers):

   | Column | Required | Example |
   |---|---|---|
   | `nama` / `name` | yes | Dewi Lestari |
   | `tanggal` / `date` | yes | 04/01/2027 or 2027-01-04 |
   | `masuk` / `clock_in` | yes | 08:00 |
   | `pulang` / `clock_out` | yes | 19:00 (before `masuk` = overnight shift) |
   | `istirahat` / `break_minutes` | no | 60 (empty: `--istirahat`, default 60, when the span is over 4 hours) |
   | `jenis_hari` / `day_type` | no | kerja, libur, libur_nasional, cuti_bersama (overrides the calendar) |
   | `spl` / `overtime_order` | no | ya / tidak (written overtime order and consent) |

   Two rows for one person on one date with different times are treated as a
   split shift and added up; identical rows are dropped as duplicates.

2. **Staff CSV** (`--karyawan`):

   | Column | Example |
   |---|---|
   | `nama` / `name` | Dewi Lestari |
   | `gaji_pokok` / `basic` | Rp5.000.000, 5jt, 5,000,000 |
   | `tunjangan_tetap` / `fixed_allowance` | 500.000 |
   | `tunjangan_tidak_tetap` / `variable_allowance` | monthly average, used for the 75% rule |
   | `upah_harian` / `daily_wage` | daily workers instead of `gaji_pokok` |
   | `hari_kerja` / `workdays` | 5 or 6 (default 5) |
   | `hari_terpendek` / `short_day` | 6-day week only, default sabtu (5 hours) |
   | `lembur_dibayar` / `ot_paid` | overtime already paid for the period (optional, to check it) |

3. **Public holidays** of the period (`--libur file` with one `YYYY-MM-DD,name`
   per line, or `--libur-tanggal 2027-01-01`). Take them from the official SKB
   list for the year. Cuti bersama is not a public holiday; leave it out.

Ask the user for anything missing. If they only have a printout, type the rows
into a CSV with the columns above.

## Steps

1. Run the check (Python 3.8+, standard library only, offline):

   ```bash
   python3 scripts/lembur.py absensi.csv --karyawan karyawan.csv --libur libur-2027.txt
   ```

   Options: `--pembulatan 30` rounds each day's overtime down to 30 minutes (15
   and 60 also work; default is per minute) when that is the company rule;
   `--umk 5.400.000` flags wages below the minimum; `--json` for machines.
   Exit code 0 = nothing wrong, 1 = problems to fix, 2 = input not readable
   (the message names the missing column).

2. Read "Perlu dibereskan" first. Bold lines are errors: underpaid overtime,
   more than 4 hours of workday overtime on a day, more than 18 hours in a week,
   hours past the holiday table, employees missing from the staff list. The
   rest are checks: missing clock-out, duplicates, overtime without an order.

3. Confirm the inputs the result depends on: the 5- or 6-day pattern, the
   holiday list, the break minutes, and whether the company rounds minutes. If
   one is wrong, fix the CSV or flag and run again.

4. Explain the result per employee in plain words: the hourly wage (base / 173
   and why that base), each overtime day with its multipliers, the total due,
   and the shortfall to pay. `references/rules.md` has every rule with where it
   comes from; quote it when the user asks why.

5. For limit breaches, suggest the fix: spread the work, add a shift or staff,
   and make sure there is a written order and the employee's consent. Overtime
   that was worked must still be paid even when it broke the limit.

## Output

Answer in the user's language (the report is in Bahasa Indonesia; translate when
they write in English). Give: the total overtime pay due, a table per employee
(due, paid, difference), the problems to fix, and the day-by-day breakdown for
anyone the user asks about. Offer the `--json` output when they want to load it
into payroll.

## Limits

- Follows PP 35/2021 only. A company regulation (PP), collective agreement (PKB)
  or contract that pays more wins; one that pays less does not.
- Employees in positions whose working time is not limited (thinkers, planners,
  executives, supervisors with higher pay per PP 35/2021) are not entitled to
  overtime pay; the script cannot tell who they are, so leave them out of the
  staff file.
- Sectors with their own working-time schemes (mining, offshore, shift
  arrangements approved by the ministry) are not covered.
- Normal hours are assumed at 8 a day (5-day week) or 7 and 5 (6-day week); a
  different agreed schedule shows as wrong overtime.
- The 18-hour weekly limit is counted per calendar week, Monday to Sunday.
- The meal duty (at least 1,400 kcal when overtime is 4 hours or more) is listed
  as a reminder; the script cannot see whether food was given.
- This is a check of the arithmetic, not legal advice. A labour office
  (Disnaker) or the company's payroll is what counts in a dispute.
