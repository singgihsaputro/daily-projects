# Rates and rules the checker uses

## PPN

| Invoice date | Goods and services | Luxury goods (subject to PPnBM) |
|---|---|---|
| Before 1 April 2022 | 10% x DPP | 10% x DPP |
| 1 April 2022 - 31 December 2024 | 11% x DPP (UU HPP) | 11% x DPP |
| January 2025 | 12% x DPP nilai lain (11/12 x price) = 11% | 12% x 11/12 x price (transition) |
| From 1 February 2025 | 12% x DPP nilai lain (11/12 x price) = 11% | 12% x price (PMK 131/2024) |

- DPP is the price excluding PPN, after discounts on the invoice.
- PPN-inclusive price: DPP = price / 1,11 (1,12 for luxury goods from February
  2025), PPN = price - DPP. Adding PPN on top of an inclusive price is the
  most common error on retail receipts turned into invoices.
- Exempt (dibebaskan) and not-collected (tidak dipungut) supplies carry no PPN:
  basic foodstuffs such as rice and fresh produce, medical, education and some
  financial services, among others. Mark those lines `bebas_ppn`.
- Only a PKP may charge PPN. A seller below the Rp4,8 billion turnover threshold
  that hasn't registered as PKP charges none, and PPN on its invoice can't be
  credited by the buyer.
- A buyer that is a VAT collector (pemungut PPN: government treasurers, BUMN,
  some state-linked companies) pays the PPN to the state itself; the vendor
  receives the DPP minus withholding.
- Wrong PPN on a supplier faktur: the seller issues a replacement faktur
  (faktur pengganti) in Coretax. The buyer credits the corrected amount.

## PPh 23 (withheld by the buyer)

| Payment | Rate |
|---|---|
| Services (technical, management, consulting, cleaning, maintenance, and the others listed in PMK 141/2015) | 2% |
| Rent of assets other than land and buildings (vehicles, equipment) | 2% |
| Royalties, interest, prizes | 15% |
| Vendor without NPWP | the rate above + 100% (4% or 30%) |

- The base is the amount before PPN. When a service contract shows materials
  separately, the materials are not part of the base.
- Withheld by a company buyer (or an appointed individual), paid to the state by
  the 15th of the next month, reported in the withholding return, with a bukti
  potong to the vendor.
- Services by an individual for their own work fall under PPh 21 instead.

## Final PPh 4(2)

| Payment | Rate | Rule |
|---|---|---|
| Rent of land and/or buildings (ruko, office, warehouse) | 10% | PP 34/2017 |
| Pekerjaan konstruksi, certified kecil or perseorangan | 1,75% | PP 9/2022 |
| Pekerjaan konstruksi, certified menengah or besar | 2,65% | PP 9/2022 |
| Pekerjaan konstruksi without a certificate | 4% | PP 9/2022 |
| Konstruksi terintegrasi, certified / not certified | 2,65% / 4% | PP 9/2022 |
| Konsultansi konstruksi, certified / not certified | 3,5% / 6% | PP 9/2022 |

These are final and don't double without an NPWP. Withholding 2% PPh 23 on rent
or construction is a common error; the difference is owed by the buyer.

## UMKM final tax (PP 55/2022)

A vendor with a valid Surat Keterangan (SK) PP 55 pays 0,5% final on its
turnover. The buyer, when it is a withholding agent, withholds 0,5% final
instead of PPh 23 on services and rent of equipment. Keep a copy of the SK with
the payment; without it, PPh 23 applies. Land and building rent and
construction stay under PPh 4(2).

## NPWP

- From 2025 (Coretax), tax documents use the 16-digit NPWP: the NIK for resident
  individuals, and a 0 followed by the old 15 digits for companies and others.
- A branch is identified by the NITKU: the NPWP plus 6 digits (22 digits).
- A 15-digit NPWP in the master data should be updated.

## Arithmetic

- Line: qty x unit price - discount = line amount, within Rp1.
- PPN and withholding are compared within Rp1 per invoice line (plus Rp1 for
  the 11/12 rounding).
- Total = DPP + PPN (+ exempt lines). Amount to transfer = total - withholding,
  or DPP - withholding when the buyer collects the PPN.
