# Rules the script applies

Check the figures that change before relying on them: BPJS revises the Jaminan Pensiun wage cap every year
(usually from March), regions publish UMK in November or December, and the tax office can change PTKP.

## Take-home

| Step | Rule |
|---|---|
| Upah (wage) | gaji pokok + tunjangan tetap. Base for THR and BPJS. |
| Tunjangan tidak tetap | paid with salary, but not in the THR or BPJS base. |
| BPJS employee share | Kesehatan 1% of upah capped at Rp12.000.000; JHT 2% of upah; JP 1% of upah capped at the JP cap. |
| BPJS employer share | Kesehatan 4%, JHT 3.7%, JP 2%, JKK 0.24-1.74% by risk group, JKM 0.30%. |
| Taxable gross | salary + allowances + THR + bonus + employer-paid Kesehatan, JKK and JKM. Employer JHT and JP are not income. |
| Biaya jabatan | 5% of gross, at most Rp6.000.000 a year. |
| Neto | gross - biaya jabatan - employee JHT and JP. |
| PTKP | Rp54.000.000, +Rp4.500.000 if married, +Rp4.500.000 per dependent up to 3. |
| PKP | neto - PTKP, rounded down to thousands. |
| Pasal 17 (UU HPP) | 5% to Rp60 juta, 15% to Rp250 juta, 25% to Rp500 juta, 30% to Rp5 miliar, 35% above. |
| THR and bonus tax | the extra annual tax they add on top of the regular salary (marginal), shown against each. |
| Ditanggung / gross-up | the employee does not pay PPh 21; BPJS is still deducted. |
| JHT + JP saved | employee + employer JHT and JP: money that belongs to the employee, shown apart from take-home. |

Guaranteed a year = 12 x monthly take-home + THR after tax (+ bonus after tax only when `bonus_dijamin = ya`).
Ranking uses guaranteed a year minus 12 x monthly commute cost.

## Red flags

| Flag | Source |
|---|---|
| Gaji pokok under 75% of gaji pokok + tunjangan tetap | PP 36/2021 Pasal 7 (from UU 13/2003 Pasal 94) |
| Tunjangan tidak tetap 20% or more of monthly pay | not in THR, BPJS, overtime or severance base |
| No BPJS | employers must register employees in BPJS Kesehatan and Ketenagakerjaan |
| Probation on PKWT | PP 35/2021 Pasal 12: a PKWT cannot require probation; if it does, the probation is void |
| PKWTT probation over 3 months | UU 13/2003 Pasal 60 |
| Upah below UMK | the regional minimum wage applies (`--umk`) |
| THR under 1 month | Permenaker 6/2016: one month's upah after 12 months of service |
| Bonus not guaranteed | informational; shown but not counted |

## Target

`target` searches for the smallest gross (rounded up to Rp50.000) whose monthly take-home reaches the wanted
amount, assuming all of it is gaji pokok + tunjangan tetap, PPh 21 deducted, standard BPJS and THR of one month.
