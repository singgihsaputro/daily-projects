# The rules the script applies

Figures that change are flags. Check them before each payroll year: BPJS
publishes the Jaminan Pensiun ceiling every year (usually effective March), and
each region publishes its UMK in November or December for the next year.

## THR Keagamaan (Permenaker 6/2016)

| Rule | Script |
|---|---|
| Entitled after 1 month of continuous service | `months >= 1` (completed months up to the holiday) |
| 12 months or more: 1 month's wage | basic + fixed allowances (`tunjangan tetap`) |
| 1 to 11 months: months / 12 of a month's wage | rounded to the nearest Rupiah |
| Daily (harian lepas): average monthly wage of the last 12 months, or of the months worked if fewer | `avg_wage` column |
| Piece-rate (satuan hasil): average of the last 12 months | `avg_wage` column |
| Pay at the latest 7 days before the holiday | `deadline` |
| Late payment: fine of 5% of the total THR due, on top of the THR | `--paid-on` |
| PKWTT employee dismissed within 30 days before the holiday: still entitled | `end_date` + `contract` |
| PKWT (fixed-term) contract that ended before the holiday: not entitled | `contract = PKWT` |

Company rules, a collective agreement (PKB) or the employment contract that give
more than this win. THR is paid once a year for the employee's own religious
holiday (Idul Fitri, Natal, Nyepi, Waisak, Imlek...) unless agreed otherwise; run
the calculation per holiday for the employees it applies to.

## BPJS contributions (employer / employee)

| Program | Employer | Employee | Wage base |
|---|---|---|---|
| BPJS Kesehatan | 4% | 1% | wage capped at Rp12.000.000 (Perpres 64/2020); not below the UMK |
| Additional family members (beyond spouse and 3 children) | - | 1% each | same base |
| JHT (Jaminan Hari Tua) | 3.7% | 2% | wage, no cap |
| JP (Jaminan Pensiun) | 2% | 1% | wage capped at Rp10.547.400 (from March 2025; revised yearly) |
| JKK (Jaminan Kecelakaan Kerja) | 0.24% / 0.54% / 0.89% / 1.27% / 1.74% | - | by workplace risk group |
| JKM (Jaminan Kematian) | 0.30% | - | wage |
| JKP (Jaminan Kehilangan Pekerjaan) | funded by the government and from JKK/JKM, no extra cost | - | - |

Wage = basic + fixed allowances. Employees past the pension age stop paying JP
(`jp = no`).

## PPh 21 for permanent employees

Monthly withholding January to November uses TER (Tarif Efektif Rata-rata, PP
58/2023 and PMK 168/2023): the month's gross income times the rate for the
employee's TER category (A: TK/0, TK/1, K/0; B: TK/2, TK/3, K/1, K/2; C: K/3).
The script does not include the TER tables; enter what was withheld.

The last month of the year (December, or the month the employee leaves) settles
the year with the annual calculation:

1. **Gross (bruto):** salary and allowances, overtime, THR, bonus, plus the
   premiums the employer pays: JKK, JKM and BPJS Kesehatan (4%). Employer JHT and
   JP are not income.
2. **Biaya jabatan:** 5% of gross, at most Rp500.000 per month worked (Rp6.000.000 a year).
3. **Employee JHT and JP contributions** are deducted.
4. **PTKP:** Rp54.000.000 for the employee, +Rp4.500.000 if married, +Rp4.500.000
   per dependent up to 3 (K/3 = Rp72.000.000). Status as of 1 January.
5. **PKP** = neto - PTKP, rounded down to thousands.
6. **Pasal 17 rates (UU HPP):** 5% up to Rp60 juta, 15% to Rp250 juta, 25% to
   Rp500 juta, 30% to Rp5 miliar, 35% above.
7. **Last month's withholding** = annual tax - TER withheld in the earlier months.
   Negative: refund the excess to the employee.

Employees who join mid-year are not annualized (months worked only, full PTKP).
Employees who arrive from or leave Indonesia mid-year are annualized under the
rules; the script doesn't do that.

## Not covered

- TER monthly tables and daily TER for non-permanent workers.
- PPh 21 for non-employees (consultants, commissions), severance (pesangon) and
  pensions paid as a lump sum: they have their own rates.
- Overtime pay (1/173 of the monthly wage per hour) and BPJS for non-wage
  recipients (BPU).
