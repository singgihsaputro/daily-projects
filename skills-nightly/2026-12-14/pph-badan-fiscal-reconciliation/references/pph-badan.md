# PPh Badan reference

All amounts in whole Rupiah. "UU PPh" is UU 7/1983 as last amended by UU 7/2021 (HPP) and UU 6/2023 (Cipta Kerja).

## From commercial profit to PPh 29

```
Laba sebelum pajak (komersial)
+ koreksi fiskal positif        (expenses not deductible, income not in the books)
- koreksi fiskal negatif        (income taxed elsewhere or not taxable, extra deductions)
= penghasilan neto fiskal
- kompensasi kerugian           (losses of the last 5 years, oldest first)
= Penghasilan Kena Pajak        (rounded down to whole thousands)
x tarif Pasal 17, with Pasal 31E
= PPh terutang
- kredit pajak                  (PPh 22, 23, 24 and the PPh 25 paid)
= PPh 29 kurang bayar, or PPh 28A lebih bayar when negative
```

## Rates (Pasal 17 ayat (1) huruf b)

| Tax years | Rate |
|---|---|
| 2009 | 28% |
| 2010-2019 | 25% |
| 2020-2021 | 22% (Perppu 1/2020) |
| 2022 onward | 22% (UU HPP) |

Listed companies (Tbk) with at least 40% of shares traded can pay 3 percentage points less (PP 30/2020); not
handled by the script.

## Pasal 31E

A resident company with peredaran bruto up to Rp50 miliar gets a 50% rate cut on the part of PKP that belongs to
the first Rp4,8 miliar of turnover:

```
PKP fasilitas       = Rp4.800.000.000 / peredaran bruto x PKP    (all of PKP when turnover <= Rp4,8 miliar)
PPh                 = PKP fasilitas x 50% x tarif + (PKP - PKP fasilitas) x tarif
```

Peredaran bruto is all income of the year after returns and discounts, before costs, without income taxed
under final rules and without non-object income (SE-66/PJ/2010). The script takes it from the income statement;
override it with `--peredaran-bruto` when the statement nets items differently.

Worked example (fixture `laba_rugi_sinar_kemuning_2025.csv`): PKP Rp1.098.499.000, peredaran bruto
Rp9.707.300.000.

```
PKP fasilitas       = 4.800.000.000 / 9.707.300.000 x 1.098.499.000 = 543.178.350
PPh fasilitas       = 543.178.350 x 11% = 59.749.618
PPh tanpa fasilitas = (1.098.499.000 - 543.178.350) x 22% = 122.170.543
PPh terutang        = 181.920.161
```

## Common corrections

| Item | Treatment | Basis |
|---|---|---|
| Donations, gifts to non-employees | not deductible | Pasal 9 ayat (1) huruf g |
| Donations for national disasters, research, education, sport, social infrastructure | deductible up to 5% of last year's neto fiskal, must not create a loss, not to related parties | Pasal 6 ayat (1) huruf i-m, PP 93/2010 |
| Zakat paid to BAZNAS or an official LAZ | deductible | Pasal 9 ayat (1) huruf g, PP 60/2010 |
| Entertainment, representation | deductible only with a daftar nominatif | SE-27/PJ.22/1986 |
| Promotion costs given to other parties | deductible with a daftar nominatif | PMK 02/PMK.03/2010 |
| Income tax (PPh 25, 29, PPh 21 borne by the company without a tax allowance) | not deductible | Pasal 9 ayat (1) huruf h |
| Tax interest, fines and surcharges; criminal fines | not deductible | Pasal 9 ayat (1) huruf k |
| Personal costs of shareholders or partners | not deductible | Pasal 9 ayat (1) huruf b |
| Provisions (doubtful debts, inventory write-down, PSAK 24 employee benefits) | not deductible until written off or paid; banks, insurers and a few industries excepted | Pasal 9 ayat (1) huruf c |
| Bad debts actually written off | deductible when charged in the books, listed to DJP and pursued (lawsuit, written acknowledgement or publication) | Pasal 6 ayat (1) huruf h |
| Salaries of partners in a CV or firma | not deductible | Pasal 9 ayat (1) huruf i |
| Excessive pay to shareholders | the excess is not deductible | Pasal 9 ayat (1) huruf f |
| Mobile phones, sedans and jeeps used by certain employees | 50% deductible | KEP-220/PJ/2002 |
| Costs of earning final-taxed or non-object income | not deductible; shared costs are allocated | Pasal 6 ayat (1), PP 94/2010 |
| Depreciation and amortisation | fiscal amount replaces the commercial one | Pasal 11 and 11A |

### Natura and benefits in kind

- Tax years up to 2021: not deductible (Pasal 9 ayat (1) huruf e), except meals for all employees at work,
  benefits in remote areas and items required for the job.
- From tax year 2022 (UU HPP): deductible for the employer and income for the employee. Employer withholding on
  natura started 1 July 2023 (PMK 66/2023), with exemptions for meals, certain items and amounts.

### Dividends received

- From 2 November 2020 (UU Cipta Kerja): dividends from Indonesian companies received by a resident company are
  not taxable, with no minimum shareholding.
- Before that: not taxable only when paid from retained earnings to a shareholder owning at least 25%.

### Income taxed under final rules (Pasal 4 ayat (2))

| Income | Final rate |
|---|---|
| Interest on deposits, savings and jasa giro | 20% |
| Rent of land and buildings | 10% |
| Transfer of land and buildings | 2.5% (PP 34/2016) |
| Construction services | 1.75%-6% by qualification (PP 9/2022) |
| Bond interest | 10% |

Remove such income with a negative correction; the final tax already paid is not a credit.

## Loss compensation (Pasal 6 ayat (2))

A fiscal loss is set against neto fiskal of the next five years, oldest loss first. Whatever is left after the
fifth year is lost. Give the remaining balance of each year with `--rugi YEAR=AMOUNT`; the script reports what was
used, what expires and what carries forward.

## Credits, PPh 25 and deadlines

- Kredit pajak: PPh 22 (imports, purchases by government treasurers and certain industries), PPh 23 withheld by
  customers, PPh 24 paid abroad (limited per country to the Indonesian tax on that income) and the PPh 25 paid.
  PPh 21 and final PPh are not credits for the company.
- PPh 25 for the next year (Pasal 25 ayat (1)): (PPh terutang - PPh 22, 23 and 24) / 12. Months before the SPT
  deadline keep last December's installment; the new amount applies after the SPT is filed.
- SPT Tahunan PPh Badan is due four months after the end of the tax year (30 April for a calendar year). PPh 29
  must be paid before the SPT is filed. Late filing costs Rp1.000.000 (KUP Pasal 7); late payment carries monthly
  interest at the rate set by the Ministry of Finance.

## PP 55/2022 (0.5% final on turnover)

Companies with turnover up to Rp4,8 miliar a year may pay 0.5% of turnover as final tax instead, for a limited
number of tax years counted from registration (or from 2018 for companies registered earlier):

| Form | Years |
|---|---|
| PT | 3 |
| CV, firma, koperasi, PT perorangan, BUM Desa | 4 |

A company can opt out in writing and use the normal rules. In a year under PP 55 the normal calculation does not
apply to business income. After the period, or once turnover exceeds Rp4,8 miliar, the normal rules (with Pasal
31E) apply from the next year.
