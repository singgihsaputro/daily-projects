# Property transfer taxes in Indonesia: the rules the script uses

## BPHTB (Bea Perolehan Hak atas Tanah dan Bangunan)

Regional tax under UU 1/2022 on Hubungan Keuangan antara Pemerintah Pusat dan Pemerintahan Daerah (HKPD),
set in detail by each regency or city's Perda and collected by its Bapenda. Paid by whoever acquires the
right (buyer, heir, gift recipient).

- **Rate:** at most 5% (the script flags a higher rate).
- **NPOP (base):** the transaction price for a sale; the auction value (risalah lelang) for an auction; the
  market value for exchange, gift, testamentary gift, inheritance and other transfers.
- **NJOP floor:** if the NPOP is unknown or lower than the NJOP used for PBB in the year of acquisition, the
  NJOP PBB is the base.
- **NPOPTKP:** at least Rp80,000,000, for the taxpayer's first acquisition in that region. For inheritance,
  and for a testamentary gift to family in a straight line one degree up or down including the spouse, at
  least Rp300,000,000. Regions may set higher values.
- **Formula:** BPHTB = rate x (NPOP - NPOPTKP), never below zero, minus any reduction the region grants
  (many regions reduce BPHTB for inheritance).
- Acquisition by the state or regional government for public use is not a BPHTB object.
- The PPAT may sign the deed only after the taxpayer hands over proof of BPHTB payment.

## PPh final (PP 34/2016)

Final income tax on the person or company that transfers the right.

| Case | Rate |
|---|---|
| General | 2.5% of the gross transfer value |
| Rumah sederhana or rumah susun sederhana, sold by a taxpayer whose main business is property transfer | 1% |
| Transfer to the government (or SOE/regional company with a special assignment) for land procurement for public use | 0% |

Gross transfer value: the value decided by the authorised official (government), the auction value
(auction), the value actually received (sale without a special relationship), the value that should have
been received (sale between related parties), or the market value (exchange, release of rights, gift,
inheritance or other agreed transfers).

Excluded, with a Surat Keterangan Bebas (SKB) from the KPP:

- individuals with income below PTKP transferring less than Rp60,000,000, not split into several
  transactions;
- gifts by an individual to family in a straight line one degree (parents, children), religious,
  education or social bodies, cooperatives, or micro and small businesses, if unrelated to business;
- transfers by inheritance;
- mergers and similar approved by the Minister of Finance, and non-subjects of tax.

The PPh is paid before the deed is signed; the KPP validates the payment (and may examine prices that look
too low).

## PPN

- Due when a PKP (usually a developer) delivers land and buildings. Rate since 2025: 12% on a DPP of 11/12
  of the price for non-luxury goods, so 11% of the price.
- Luxury homes subject to PPnBM: the script uses a price of at least Rp30 miliar, PPN 12% of the price and
  PPnBM 20% (`--batas-mewah`, `--tarif-ppnbm`). Check current rules.
- Rumah umum / rumah sederhana within the zone's price cap are exempt from PPN; houses that received an
  exemption cannot also use the PPN DTP.

### PPN DTP 2026 (PMK 90/2025)

- Government-borne PPN for new landed houses or apartment units delivered ready to occupy, with a selling
  price of at most Rp5 miliar.
- The incentive covers the PPN on the part of the price up to Rp2 miliar (100% for 2026 by default in the
  script; `--ppn-dtp` changes it).
- Counted at the date the AJB or PPJB is signed, within the incentive period (2026-01-01 to 2026-12-31 by
  default).
- One unit per individual (WNI with NPWP or NIK; some foreigners). It does not need to be the first house.
- The house needs a house identity code, and the tax invoice must state that the PPN is borne by the
  government under PMK 90/2025.

## PPAT fee

PP 24/2016: the PPAT's fee, including witnesses, may not exceed 1% of the transaction value in the deed.

## Worked example

Used house, Rp850,000,000, NJOP Rp600,000,000, buyer's first acquisition in the city, rate 5%:

- BPHTB = 5% x (850,000,000 - 80,000,000) = Rp38,500,000 (buyer)
- PPh = 2.5% x 850,000,000 = Rp21,250,000 (seller)
- No PPN (seller is an individual)
