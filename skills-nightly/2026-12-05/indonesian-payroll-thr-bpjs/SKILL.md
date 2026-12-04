---
name: indonesian-payroll-thr-bpjs
description: Calculates Indonesian payroll obligations for a whole staff list or one employee - THR Keagamaan (full or prorated by months of service, daily and piece-rate workers, PKWT/PKWTT leavers, the H-7 deadline and the 5% late fine), BPJS Kesehatan and BPJS Ketenagakerjaan contributions (JHT, JP, JKK, JKM) with the wage caps and UMK floor split into employer and employee shares, and the year-end PPh 21 (Pasal 17, PTKP, biaya jabatan) that tells how much to withhold in December after TER. Reads a CSV with Indonesian or English headers and amounts like 7,5jt or Rp7.500.000. Use when a business owner, HR or finance person asks how much THR to pay, what BPJS costs per employee, or what the December PPh 21 should be.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian Payroll: THR, BPJS and Year-end PPh 21

Small businesses in Indonesia get three payroll calculations wrong most often:
THR for employees with less than a year of service or who just left, the BPJS
split and its wage caps, and the December PPh 21 that must make up for what TER
withheld during the year. This skill does the arithmetic from a staff list and
shows each step, so the owner can check it and explain it to employees.

## What you need

A CSV of employees (comma or semicolon separated; Indonesian or English headers):

| Column | Used by | Example |
|---|---|---|
| `nama` / `name` | all | Budi Santoso |
| `tanggal_masuk` / `join_date` | thr, pph21 | 2019-03-01 |
| `tanggal_keluar` / `end_date` | thr, pph21 | (empty if still employed) |
| `gaji_pokok` / `basic` | all | 7.500.000 |
| `tunjangan_tetap` / `fixed_allowance` | all | 1.000.000 |
| `tunjangan_tidak_tetap` / `variable_pay` (monthly) | pph21 | 500.000 |
| `status_ptkp` / `ptkp` | pph21 | K/1 |
| `jenis` / `type`: bulanan, harian, borongan | thr, bpjs | bulanan |
| `rata_rata_upah` / `avg_wage` (daily and piece-rate workers) | thr, bpjs | 3.900.000 |
| `kontrak` / `contract`: PKWTT or PKWT | thr | PKWTT |
| `anggota_tambahan` / `extra_family` | bpjs | 0 |
| `thr`, `bonus`, `pph21_dipotong` / `withheld` (this year so far) | pph21 | 8.500.000 |

For one employee, use flags instead: `--name Budi --join 2019-03-01 --basic 7,5jt
--allowance 1jt --ptkp K/1`.

## Steps

1. Run the calculation (Python 3.8+, standard library only, offline):

   ```bash
   python3 scripts/payroll_id.py thr staff.csv --holiday 2026-12-25 --holiday-name "Natal 2026"
   python3 scripts/payroll_id.py bpjs staff.csv --umk 5.400.000 --jkk-rate 0.24
   python3 scripts/payroll_id.py pph21 staff.csv --year 2026
   ```

   - `thr`: add `--paid-on DATE` to check the deadline (7 days before the holiday)
     and compute the 5% fine when it's late.
   - `bpjs`: `--umk` is the regency/city minimum wage (the lowest BPJS wage base);
     `--jkk-rate` by risk group (0.24, 0.54, 0.89, 1.27, 1.74). The Jaminan
     Pensiun ceiling changes every year: pass the current one with `--jp-cap`.
   - `pph21`: fill `withheld` with the TER withholding of the earlier months;
     the result is the last month's withholding (negative = refund).
   - `--json` for machine-readable output. Exit code 1 means there are warnings
     to check, 2 means the input couldn't be read.

2. Check the "Check these" list first: employees below the UMK, daily workers
   without an average wage, unknown PTKP status, THR paid late.

3. Explain the result in plain words. For THR: who gets a full month, who gets a
   share and why, the payment deadline. For BPJS: the company's cost and the
   deduction on the payslip. For PPh 21: why December's withholding differs from
   the other months (THR and bonus months under TER, the annual settlement).

4. Say which figures are inputs the user should confirm: the UMK, the JKK risk
   group, the JP ceiling for the year. `references/rules.md` lists every rule
   with its regulation.

## Output

Per employee and in total: the THR with the reason for each amount and the
deadline; employer and employee BPJS shares and the monthly cost to the company;
the annual PPh 21 with its steps and the last month's withholding.

## Limits

- Monthly PPh 21 by TER is not calculated (the TER tables are not included);
  only the annual settlement is. Daily and non-permanent workers, severance and
  non-employee payments have other rules.
- Employees who arrive from or leave Indonesia mid-year are not annualized.
- A company regulation or collective agreement that gives more THR wins.
- Payroll software or the tax office's own calculation is what counts; this is a
  check, not tax advice.
