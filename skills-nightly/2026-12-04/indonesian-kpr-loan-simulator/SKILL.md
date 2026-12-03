---
name: indonesian-kpr-loan-simulator
description: Simulates Indonesian KPR (home loans) and other loans the way banks calculate them, and compares offers. Shows the installment jump when a fixed rate (bunga fix) ends and the floating rate starts, with a stress case; total interest and the effective yearly cost including provisi and admin fees; partial prepayments and early payoff with the bank's penalty (denda pelunasan); the installment-to-income ratio; and converts flat rates (bunga flat, common for KTA, car and motorcycle credit) into the effective rate. Compares several bank offers over the period the buyer expects to keep the loan. Accepts Indonesian amounts (850jt, 1,2M, Rp850.000.000). Use when the user is choosing a KPR or loan, asks what the installment will be after the fixed period, or compares flat and effective rates.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian KPR and Loan Simulator

Indonesian KPR offers lead with a low fixed rate ("3,75% fix 3 tahun"). What
matters more is what comes after: the floating rate, the installment jump, the
fees, and the penalty for paying off early. Consumer loans quote flat rates that
look half as expensive as they are. This skill does the arithmetic the way banks
do (annuity, recalculated at each rate change) and puts offers side by side.

## Steps

1. Get the numbers from the user or the bank's offer: price and down payment (or
   the loan amount), tenor, the rate periods, provisi and admin fees, the penalty
   for early repayment, and their monthly take-home income if they want the ratio.
   If the floating rate isn't known, ask the bank; otherwise use the bank's current
   published floating rate and say it's an assumption.

2. Run the simulation (Python 3.8+, standard library only, offline):

   ```bash
   python3 scripts/loan_sim.py kpr --price 850jt --dp 20% --tenor 20y \
       --rates "3.75:3y,11" --provisi 1% --admin 500rb --stress 2 --income 25jt
   ```

   `--rates` lists rate periods as `rate:length`; the last one runs to the end
   (`"3.5:2y,5.5:1y,11"` for tiered fixed rates). Add `--prepay 60:100jt` for a
   partial prepayment (`--prepay-mode tenor` to keep the installment and finish
   sooner), `--payoff-at 5y --penalty 3%` for paying off early, `--csv file.csv`
   for the month-by-month schedule, `--json` for machine-readable output.

3. For a flat-rate offer (KTA, car, motorcycle, electronics credit):

   ```bash
   python3 scripts/loan_sim.py flat --loan 30jt --rate 7% --tenor 3y
   ```

4. To compare offers, write them to a CSV (`name;rates;provisi;admin;penalty`) and run:

   ```bash
   python3 scripts/loan_sim.py compare offers.csv --loan 680jt --tenor 20y --horizon 5y
   ```

   `--horizon` compares the cost if the buyer sells, refinances (take over KPR) or
   pays off after that long; leave it out to compare the full tenor. Run both: the
   cheapest offer usually changes with the horizon.

5. Explain the result in plain words: the installment after the fixed period, how
   much of the first years' payments is interest, what the stress case does to the
   ratio, and which offer wins for the buyer's plans. `references/kpr-notes.md`
   covers the terms and what to ask the bank.

## Output

The installment per rate period with the jump, total interest and effective cost,
the affordability ratio, and for comparisons a ranked table with the horizon
stated. Say clearly which numbers are assumptions (the floating rate).

## Limits

- A simulation: the bank's offer letter (SPK) and its rounding are what count.
- Floating rates change over the years; the stress case is one scenario, not a forecast.
- Insurance, notary, appraisal and BPHTB costs aren't included unless passed as admin fees.
- Syariah KPR (murabahah) margins are fixed for the whole tenor: enter them as one rate.
