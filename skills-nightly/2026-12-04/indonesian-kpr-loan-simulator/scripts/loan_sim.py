#!/usr/bin/env python3
"""Simulate Indonesian KPR and loans: fixed-then-floating rates, flat vs effective rates, offer comparison.

    python3 loan_sim.py kpr --price 850jt --dp 20% --tenor 20y --rates "3.75:3y,11"
                            [--provisi 1%] [--admin 500rb] [--stress 2] [--income 25jt]
                            [--prepay 60:100jt] [--payoff-at 5y] [--penalty 3%] [--csv schedule.csv] [--json]
    python3 loan_sim.py flat --loan 30jt --rate 7% --tenor 3y
    python3 loan_sim.py compare offers.csv --loan 680jt --tenor 20y [--horizon 5y]

Amounts accept Indonesian shorthand: 850jt / 850 juta, 1,2M / 1.2 miliar, 500rb, or
plain Rp850.000.000. Rates are yearly percentages. --rates lists periods as
"rate:length", the last one with no length runs to the end; banks recompute the
installment at each rate change on the remaining balance (annuity). Standard
library only; writes only the --csv file you name. Figures are a simulation: the
bank's offer letter (SPK) and its rounding are what count.
"""
import argparse
import csv
import json
import math
import re
import sys

MULT = {"rb": 10 ** 3, "ribu": 10 ** 3, "k": 10 ** 3, "jt": 10 ** 6, "juta": 10 ** 6,
        "m": 10 ** 9, "miliar": 10 ** 9, "milyar": 10 ** 9, "t": 10 ** 12, "triliun": 10 ** 12}


def parse_money(text):
    s = str(text).strip().lower().replace("rp", "").replace("idr", "").replace(" ", "")
    m = re.match(r"^([\d.,]+)([a-z]*)$", s)
    if not m:
        raise ValueError("not an amount: %r" % text)
    num, unit = m.group(1), m.group(2)
    if unit and unit not in MULT:
        raise ValueError("unknown unit %r in %r (use rb, jt, M/miliar)" % (unit, text))
    if unit:
        value = float(num.replace(",", "."))  # 1,2M = 1.2 miliar
        return int(round(value * MULT[unit]))
    if "," in num and "." in num:
        num = num.replace(".", "").replace(",", ".") if num.rfind(",") > num.rfind(".") else num.replace(",", "")
    elif "." in num and len(num.split(".")[-1]) == 3:
        num = num.replace(".", "")
    elif "," in num and len(num.split(",")[-1]) == 3:
        num = num.replace(",", "")
    else:
        num = num.replace(",", ".")
    return int(round(float(num)))


def parse_pct(text):
    return float(str(text).strip().rstrip("%").replace(",", "."))


def parse_months(text):
    s = str(text).strip().lower().replace(" ", "")
    m = re.match(r"^(\d+(?:[.,]\d+)?)(y|yr|th|tahun|thn|m|mo|bln|bulan)?$", s)
    if not m:
        raise ValueError("not a period: %r (use 20y, 240m, 3th, 36bln)" % text)
    n = float(m.group(1).replace(",", "."))
    unit = m.group(2) or "m"
    return int(round(n * 12)) if unit in ("y", "yr", "th", "tahun", "thn") else int(round(n))


def parse_tiers(text, tenor):
    tiers, used = [], 0
    parts = [p.strip() for p in text.split(",") if p.strip()]
    for i, p in enumerate(parts):
        rate, _, length = p.partition(":")
        if not length or length.lower() in ("rest", "sisa"):
            if i != len(parts) - 1:
                raise ValueError("only the last rate period can run to the end")
            months = tenor - used
        else:
            months = parse_months(length)
        if months <= 0:
            raise ValueError("rate periods are longer than the tenor")
        tiers.append((parse_pct(rate), months))
        used += months
    if used < tenor:
        tiers[-1] = (tiers[-1][0], tiers[-1][1] + tenor - used)  # last rate runs to the end
    if used > tenor:
        raise ValueError("rate periods add up to %d months, more than the %d-month tenor" % (used, tenor))
    return tiers


def payment(balance, annual_rate, months):
    r = annual_rate / 100 / 12
    if months <= 0:
        return balance
    if r == 0:
        return balance / months
    return balance * r / (1 - (1 + r) ** -months)


def rupiah(n):
    neg = n < 0
    s = "{:,}".format(int(round(abs(n)))).replace(",", ".")
    return ("-Rp" if neg else "Rp") + s


def simulate(loan, tiers, prepays=None, prepay_mode="installment", payoff_at=None, penalty_pct=0.0):
    """Monthly schedule. Returns rows and events. Installments are rounded up to the Rupiah."""
    prepays = dict(prepays or {})
    rows, events = [], []
    balance, month = float(loan), 0
    tenor = sum(m for _, m in tiers)
    tier_starts, start = {}, 1
    for rate, months in tiers:
        tier_starts[start] = rate
        start += months
    rate = tiers[0][0]
    inst = None
    while balance > 0.5 and month < tenor:
        month += 1
        if month in tier_starts:
            rate = tier_starts[month]
            inst = math.ceil(payment(balance, rate, tenor - month + 1))
            events.append({"month": month, "rate": rate, "installment": inst, "balance": round(balance)})
        interest = round(balance * rate / 100 / 12)
        pay = int(min(inst, round(balance) + interest))
        principal = pay - interest
        balance -= principal
        rows.append({"month": month, "rate": rate, "installment": pay, "interest": interest, "principal": principal,
                     "balance": max(round(balance), 0), "prepay": 0, "penalty": 0})
        if month in prepays and balance > 0:
            amount = min(prepays[month], balance)
            fee = round(amount * penalty_pct / 100)
            balance -= amount
            rows[-1].update(prepay=amount, penalty=fee, balance=max(round(balance), 0))
            if balance > 0.5:
                if prepay_mode == "installment":
                    inst = math.ceil(payment(balance, rate, tenor - month))
                events.append({"month": month, "prepay": amount, "penalty": fee, "installment": inst,
                               "balance": round(balance)})
        if payoff_at and month == payoff_at and balance > 0.5:
            fee = round(balance * penalty_pct / 100)
            rows[-1].update(prepay=rows[-1]["prepay"] + round(balance), penalty=rows[-1]["penalty"] + fee, balance=0)
            events.append({"month": month, "payoff": round(balance), "penalty": fee})
            balance = 0
    return rows, events


def irr_annual(amount_received, payments):
    """Yearly cost (12 x monthly IRR) of receiving amount_received and paying the list of monthly payments."""
    lo, hi = 0.0, 0.1
    def npv(r):
        return sum(p / (1 + r) ** (i + 1) for i, p in enumerate(payments)) - amount_received
    if npv(hi) > 0:
        hi = 1.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2 * 12 * 100


def summarize(loan, rows, fees, tiers):
    total_inst = sum(r["installment"] for r in rows)
    total_interest = sum(r["interest"] for r in rows)
    extra = sum(r["prepay"] + r["penalty"] for r in rows)
    flows = [r["installment"] + r["prepay"] + r["penalty"] for r in rows]
    return {"loan": loan, "months_paid": len(rows), "total_installments": total_inst, "total_interest": total_interest,
            "prepaid_and_penalties": extra, "upfront_fees": fees, "total_cost": total_inst + extra + fees - loan,
            "effective_yearly_cost_pct": round(irr_annual(loan - fees, flows), 2) if flows else None,
            "periods": [{"from_month": e["month"], "rate": e["rate"], "installment": e["installment"]}
                        for e in summarize_events(rows, tiers)]}


def summarize_events(rows, tiers):
    out, start = [], 1
    for rate, months in tiers:
        r = next((x for x in rows if x["month"] == start), None)
        if r:
            out.append({"month": start, "rate": rate, "installment": r["installment"]})
        start += months
    return out


def yearly(rows):
    out = {}
    for r in rows:
        y = (r["month"] - 1) // 12 + 1
        d = out.setdefault(y, {"year": y, "paid": 0, "interest": 0, "principal": 0, "prepay": 0, "balance": 0,
                               "installments": set()})
        d["paid"] += r["installment"]
        d["interest"] += r["interest"]
        d["principal"] += r["principal"]
        d["prepay"] += r["prepay"]
        d["balance"] = r["balance"]
        d["installments"].add(r["installment"])
    for d in out.values():
        d["installments"] = sorted(d["installments"])
    return list(out.values())


def kpr(args):
    tenor = parse_months(args.tenor)
    if args.loan:
        loan = parse_money(args.loan)
        price = parse_money(args.price) if args.price else None
    else:
        if not args.price:
            raise ValueError("give --loan, or --price with --dp")
        price = parse_money(args.price)
        dp = args.dp or "0"
        dp_amount = round(price * parse_pct(dp) / 100) if str(dp).strip().endswith("%") else parse_money(dp)
        loan = price - dp_amount
    tiers = parse_tiers(args.rates, tenor)
    fees = round(loan * parse_pct(args.provisi) / 100) if args.provisi else 0
    fees += parse_money(args.admin) if args.admin else 0
    prepays = {}
    for p in args.prepay or []:
        when, _, amount = p.partition(":")
        prepays[parse_months(when)] = parse_money(amount)
    payoff = parse_months(args.payoff_at) if args.payoff_at else None
    penalty = parse_pct(args.penalty) if args.penalty else 0.0
    rows, events = simulate(loan, tiers, prepays, args.prepay_mode, payoff, penalty)
    report = {"price": price, "loan": loan, "tenor_months": tenor, "tiers": [{"rate": r, "months": m} for r, m in tiers],
              "summary": summarize(loan, rows, fees, tiers), "events": events, "yearly": yearly(rows), "warnings": []}
    periods = report["summary"]["periods"]
    if len(periods) > 1:
        jump = periods[-1]["installment"] - periods[0]["installment"]
        report["jump"] = {"from": periods[0]["installment"], "to": periods[-1]["installment"], "change": jump,
                          "month": periods[-1]["from_month"],
                          "pct": round(100.0 * jump / periods[0]["installment"], 1) if periods[0]["installment"] else None}
    if args.stress:
        st = [(r + parse_pct(args.stress), m) if i == len(tiers) - 1 else (r, m) for i, (r, m) in enumerate(tiers)]
        srows, _ = simulate(loan, st, prepays, args.prepay_mode, payoff, penalty)
        ss = summarize(loan, srows, fees, st)
        report["stress"] = {"floating_rate": st[-1][0], "installment": ss["periods"][-1]["installment"],
                            "total_interest": ss["total_interest"]}
    if args.income:
        income = parse_money(args.income)
        top = max(p["installment"] for p in periods)
        report["affordability"] = {"income": income, "highest_installment": top, "ratio_pct": round(100.0 * top / income, 1)}
        if args.stress:
            report["affordability"]["stress_ratio_pct"] = round(100.0 * report["stress"]["installment"] / income, 1)
    if len(tiers) > 1:
        report["warnings"].append("The floating rate is the bank's to set after the fixed period; %.2f%% is an assumption. "
                                  "Ask the bank for its current floating rate and how it has moved." % tiers[-1][0])
    return report, rows


def flat(args):
    loan, n = parse_money(args.loan), parse_months(args.tenor)
    rate = parse_pct(args.rate)
    interest = round(loan * rate / 100 * n / 12)
    inst = math.ceil((loan + interest) / n)
    eff = irr_annual(loan, [inst] * n)
    return {"loan": loan, "months": n, "flat_rate_pct": rate, "installment": inst, "total_interest": interest,
            "effective_rate_pct": round(eff, 2),
            "note": "A flat rate charges interest on the original loan every month, even as you repay it; the effective "
                    "(annuity) rate is what it really costs, and what KPR and bank loans quote."}


def compare(args):
    loan, tenor = parse_money(args.loan), parse_months(args.tenor)
    horizon = parse_months(args.horizon) if args.horizon else None
    with open(args.offers, encoding="utf-8-sig", newline="") as f:
        sample = f.read()
    dialect = csv.Sniffer().sniff(sample[:2048], delimiters=",;\t") if sample.strip() else csv.excel
    rows = list(csv.DictReader(sample.splitlines(), dialect=dialect))
    out = []
    for o in rows:
        name = o.get("name") or o.get("bank") or "?"
        tiers = parse_tiers(o["rates"], tenor)
        fees = (round(loan * parse_pct(o["provisi"]) / 100) if o.get("provisi") else 0) + \
               (parse_money(o["admin"]) if o.get("admin") else 0)
        penalty = parse_pct(o["penalty"]) if o.get("penalty") else 0.0
        sched, _ = simulate(loan, tiers, payoff_at=horizon, penalty_pct=penalty)
        s = summarize(loan, sched, fees, tiers)
        full = summarize(loan, simulate(loan, tiers)[0], fees, tiers)  # installments over the whole tenor
        out.append({"name": name, "rates": o["rates"], "first_installment": full["periods"][0]["installment"],
                    "after_fixed": full["periods"][-1]["installment"], "fees": fees,
                    "cost_over_period": s["total_cost"], "effective_yearly_cost_pct": s["effective_yearly_cost_pct"]})
    out.sort(key=lambda x: x["cost_over_period"])
    return {"loan": loan, "tenor_months": tenor, "horizon_months": horizon, "offers": out,
            "note": ("Cost if you pay the loan off after %d months, with each bank's penalty." % horizon) if horizon
                    else "Cost over the full tenor at the assumed floating rates."}


def md_kpr(r):
    s = r["summary"]
    out = ["# KPR simulation", ""]
    if r.get("price"):
        out.append("Price %s, loan %s (%s down), %d years." % (rupiah(r["price"]), rupiah(r["loan"]),
                                                             rupiah(r["price"] - r["loan"]), r["tenor_months"] // 12))
    else:
        out.append("Loan %s, %d months." % (rupiah(r["loan"]), r["tenor_months"]))
    out += ["", "| From month | Rate | Installment |", "|---|---|---|"]
    out += ["| %d | %.2f%% | %s |" % (p["from_month"], p["rate"], rupiah(p["installment"])) for p in s["periods"]]
    out.append("")
    if r.get("jump"):
        j = r["jump"]
        out += ["**The installment goes from %s to %s in month %d (%+.1f%%).**" % (
            rupiah(j["from"]), rupiah(j["to"]), j["month"], j["pct"]), ""]
    if r.get("stress"):
        out += ["If the floating rate is %.2f%% instead: %s a month." % (r["stress"]["floating_rate"],
                                                                         rupiah(r["stress"]["installment"])), ""]
    out += ["| | |", "|---|---|",
            "| Total installments | %s |" % rupiah(s["total_installments"]),
            "| Total interest | %s |" % rupiah(s["total_interest"]),
            "| Upfront fees (provisi, admin) | %s |" % rupiah(s["upfront_fees"]),
            "| Prepayments and penalties | %s |" % rupiah(s["prepaid_and_penalties"]),
            "| Effective yearly cost, fees included | %.2f%% |" % s["effective_yearly_cost_pct"], ""]
    for e in r["events"]:
        if "prepay" in e:
            out.append("- Month %d: prepay %s (penalty %s); new installment %s, balance %s." % (
                e["month"], rupiah(e["prepay"]), rupiah(e["penalty"]), rupiah(e["installment"]), rupiah(e["balance"])))
        if "payoff" in e:
            out.append("- Month %d: pay off the remaining %s (penalty %s)." % (e["month"], rupiah(e["payoff"]), rupiah(e["penalty"])))
    if any("prepay" in e or "payoff" in e for e in r["events"]):
        out.append("")
    if r.get("affordability"):
        a = r["affordability"]
        line = "Highest installment is %.1f%% of a %s monthly income" % (a["ratio_pct"], rupiah(a["income"]))
        if "stress_ratio_pct" in a:
            line += " (%.1f%% in the stress case)" % a["stress_ratio_pct"]
        out += [line + ". Many banks cap total installments at roughly 30-40% of take-home income.", ""]
    out += ["## By year", "", "| Year | Installment | Paid | Interest | Principal | Balance at year end |",
            "|---|---|---|---|---|---|"]
    for y in r["yearly"]:
        out.append("| %d | %s | %s | %s | %s | %s |" % (
            y["year"], " / ".join(rupiah(i) for i in y["installments"][:2]), rupiah(y["paid"] + y["prepay"]),
            rupiah(y["interest"]), rupiah(y["principal"] + y["prepay"]), rupiah(y["balance"])))
    out.append("")
    for w in r["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def md_flat(r):
    return "\n".join([
        "# Flat vs effective rate", "",
        "Loan %s over %d months at %.2f%% flat a year:" % (rupiah(r["loan"]), r["months"], r["flat_rate_pct"]), "",
        "- Installment: **%s** a month" % rupiah(r["installment"]),
        "- Total interest: %s" % rupiah(r["total_interest"]),
        "- Effective (annuity) rate: **%.2f%% a year**" % r["effective_rate_pct"], "",
        r["note"], ""])


def md_compare(r):
    out = ["# Loan offers compared", "", "Loan %s, %d months. %s" % (rupiah(r["loan"]), r["tenor_months"], r["note"]), "",
           "| Offer | Rates | First installment | After fixed period | Fees | Cost over the period | Effective yearly cost |",
           "|---|---|---|---|---|---|---|"]
    out += ["| %s | %s | %s | %s | %s | %s | %.2f%% |" % (o["name"], o["rates"], rupiah(o["first_installment"]),
                                                        rupiah(o["after_fixed"]), rupiah(o["fees"]),
                                                        rupiah(o["cost_over_period"]), o["effective_yearly_cost_pct"])
            for o in r["offers"]]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Indonesian KPR and loan simulator.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("kpr", help="fixed-then-floating KPR schedule")
    k.add_argument("--price")
    k.add_argument("--dp", help="down payment: 20%% or an amount")
    k.add_argument("--loan", help="loan amount (instead of --price and --dp)")
    k.add_argument("--tenor", required=True)
    k.add_argument("--rates", required=True, help='"3.75:3y,11" = 3.75%% for 3 years, then 11%%')
    k.add_argument("--provisi", help="provision fee, e.g. 1%%")
    k.add_argument("--admin", help="fixed admin fee")
    k.add_argument("--stress", help="also show the floating rate plus this many points, e.g. 2")
    k.add_argument("--income", help="monthly take-home income, for the installment-to-income ratio")
    k.add_argument("--prepay", action="append", help="partial prepayment month:amount, e.g. 60:100jt (repeatable)")
    k.add_argument("--prepay-mode", choices=["installment", "tenor"], default="installment",
                   help="after a prepayment, lower the installment (default) or keep it and finish sooner")
    k.add_argument("--payoff-at", help="pay everything off after this many months, e.g. 5y")
    k.add_argument("--penalty", help="penalty on prepaid amounts, e.g. 3%%")
    k.add_argument("--csv", help="write the month-by-month schedule to this CSV")
    k.add_argument("--json", action="store_true")
    f = sub.add_parser("flat", help="flat rate -> installment and effective rate")
    f.add_argument("--loan", required=True)
    f.add_argument("--rate", required=True)
    f.add_argument("--tenor", required=True)
    f.add_argument("--json", action="store_true")
    c = sub.add_parser("compare", help="compare offers from a CSV: name,rates,provisi,admin,penalty")
    c.add_argument("offers")
    c.add_argument("--loan", required=True)
    c.add_argument("--tenor", required=True)
    c.add_argument("--horizon", help="compare the cost if you pay off after this period, e.g. 5y")
    c.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "kpr":
            r, rows = kpr(args)
            if args.csv:
                with open(args.csv, "w", newline="", encoding="utf-8") as fh:
                    w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                    w.writeheader()
                    w.writerows(rows)
            print(json.dumps(r, indent=2, default=list) if args.json else md_kpr(r), end="" if not args.json else "\n")
        elif args.cmd == "flat":
            r = flat(args)
            print(json.dumps(r, indent=2) if args.json else md_flat(r), end="" if not args.json else "\n")
        else:
            r = compare(args)
            print(json.dumps(r, indent=2) if args.json else md_compare(r), end="" if not args.json else "\n")
    except (ValueError, KeyError) as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
