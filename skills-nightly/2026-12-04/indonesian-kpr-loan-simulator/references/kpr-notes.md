# KPR notes

## Terms

| Term | Meaning |
|---|---|
| Bunga fix / fixed rate | Rate locked for the first months or years |
| Bunga berjenjang | Tiered fixed rates (e.g. 3.5% year 1-2, 5.5% year 3) |
| Bunga floating | Variable rate after the fixed period, set by the bank; often several points above the fixed rate |
| Anuitas | Equal installments; early installments are mostly interest |
| Bunga flat | Interest on the original loan for the whole tenor; roughly 1.8-1.9 times the same number as an effective rate |
| Bunga efektif | Interest on the remaining balance; the rate to compare loans with |
| Provisi | Fee as a percentage of the loan, paid at signing |
| Denda pelunasan dipercepat | Penalty for early or partial repayment, often a percentage of the amount repaid, sometimes waived after the fixed period |
| DP (uang muka) | Down payment |
| Take over KPR | Moving the loan to another bank, usually when the fixed period ends |

## Questions to ask the bank

1. What is your current floating rate, and how has it moved in the last years?
2. Is the floating rate tied to a reference rate (for example BI Rate plus a margin)?
3. What is the penalty for partial and full prepayment, during and after the fixed period?
4. Which costs come at signing: provisi, admin, appraisal, notary, insurance (life and fire)?
5. Can I choose to lower the installment or shorten the tenor after a partial prepayment?

## Reading the result

- The jump at the end of the fixed period is the number to plan for, not the first
  installment.
- Check the installment-to-income ratio at the stress rate too. Banks commonly cap
  total installments at roughly 30-40% of take-home income.
- If the buyer plans to take over the KPR when the fixed period ends, compare offers
  with `--horizon` set to the fixed period plus the penalty.
- A long fixed period at a slightly higher rate often beats a very low short teaser
  rate once the floating years are counted.
