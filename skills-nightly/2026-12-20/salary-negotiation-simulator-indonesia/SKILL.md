---
name: salary-negotiation-simulator-indonesia
description: Salary negotiation practice for Indonesian job offers. A script compares offers on real take-home pay (BPJS employee share and PPh 21 with PTKP, biaya jabatan and Pasal 17 rates deducted, THR and bonus after the extra tax they cause, employer-paid tax, commute), turns a take-home you want into the gross to ask for, and flags offer red flags (gaji pokok under 75% of upah, big tunjangan tidak tetap left out of THR and BPJS, probation on a PKWT contract or over 3 months, no BPJS, THR under one month, non-guaranteed bonus). Then the agent plays HRD with a hidden ceiling and standard pushbacks, and the script scores the candidate's side of the transcript, in Indonesian or English (accepting on the spot, no gross/nett question, anchor below target, personal-need reasons, revealing current salary, "terserah", hedges, ultimatums, base-only talk, concessions without conditions). Use when comparing job offers in Indonesia, preparing a counteroffer, or asked to role-play HRD in a gaji negotiation.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Salary Negotiation Simulator (Indonesia)

You compare the offers, then play HRD. `scripts/nego_gaji.py` does the arithmetic and the scoring.
Python 3.8+, standard library only, no network. This is practice, not a promise of any salary or job.

## What you need from the candidate

| Item | Notes |
|---|---|
| Offers | One CSV row each (template below). Gross monthly figures from the offering letter or the HRD call. |
| PTKP status | TK/0 to K/3 as of 1 January (`--ptkp K/1`). Default TK/0. |
| Target and walk-away | Gross monthly. If they only know the take-home they want, run `target` first. |
| Current pay | Optional, gross monthly (`--current 13jt`), to show the real raise. |
| Transcript | The role-play chat as `HRD:` / `Kandidat:` lines (English: `Recruiter:` / `Me:`). |

```csv
nama,gaji_pokok,tunjangan_tetap,tunjangan_tidak_tetap,thr_bulan,bonus,bonus_dijamin,pph21,bpjs,kontrak,probation_bulan,biaya_transport
PT Contoh,14jt,2jt,1jt,1,20jt,tidak,potong,ya,PKWTT,3,1200rb
```

`pph21`: `potong` (deducted from the employee, the usual case) or `ditanggung` (employer pays, also for gross-up).
`bonus` is a yearly amount. `biaya_transport` is the monthly cost of getting to that office.
Only `gaji_pokok` is required. Never ask for salary slips, NPWP or NIK; made-up names are fine.

## Steps

1. Compare the offers:
   ```bash
   python3 scripts/nego_gaji.py compare offers.csv --ptkp TK/0 --current 13jt
   ```
   Exit `1` means a red flag (high or medium) was found. `--umk 5,4jt` adds the regional minimum wage check.
2. Turn the wanted take-home into the number to say:
   ```bash
   python3 scripts/nego_gaji.py target --takehome 17jt --ptkp TK/0
   ```
3. Build your HRD notes for the offer to negotiate (keep them hidden from the candidate):
   ```bash
   python3 scripts/nego_gaji.py plan offers.csv --offer "PT Contoh" --target 19jt --walk-away 17jt
   ```
   The hidden ceiling defaults to offer +10%, rounded to Rp250.000; set `--ceiling` for a tougher round.
4. Play HRD in the chat, in the candidate's language (see `references/hrd-roleplay.md`):
   - One message at a time. State the offer as gross, then wait.
   - Never go above the ceiling. Move only after a value reason, in steps no bigger than the plan's first step.
   - Use the pushbacks in the plan's order. At the ceiling, trade levers (sign-on, review, tunjangan tetap, WFH).
   - **No coaching until the negotiation ends** (accept, written offer, or time to decide), unless asked to pause.
   - Keep the chat as `HRD:` and `Kandidat:` lines.
5. Score it:
   ```bash
   python3 scripts/nego_gaji.py score transcript.md --offer 17jt --target 19jt --walk-away 17jt
   ```
   Exit `0`: 60 or more and nothing severe. `1`: weak, an ultimatum, or accepted below walk-away. `2`: input not recognised.
6. Debrief, then offer a second round with a lower ceiling or the deadline push, and score again.

## What to output

- The comparison table and the one-line verdict: which offer pays most in guaranteed take-home, by how much a
  month, and whether that differs from the highest gross.
- Red flags with what to ask HRD to change, one sentence each.
- After the role-play: the score and band, the outcome in take-home a month and a year, three things done well
  quoted from the candidate's lines, the top misses with a better line built from the candidate's own facts,
  and the practice plan. `references/rubric.md` explains each check and gives model lines in both languages.

## Limits

- PPh 21 uses the annual Pasal 17 calculation spread evenly over 12 months. Monthly TER withholding varies
  from month to month; the year total is the same. Overtime, PPh 21 on severance and non-employee income are
  not covered.
- BPJS caps and rates are flags (`--jp-cap`, `--kes-cap`, `--jkk-rate`) because they change; the JP cap default is
  Rp10.547.400 (March 2025). Check the current figures (`references/rules.md`).
- Red flags read only the figures given; it does not read the contract or know company rules.
- Scoring is word-pattern based. It cannot hear tone, cannot tell a real competing offer from a bluff, and can
  miss phrasing outside its lists. It does not know market salaries; the candidate brings their own range.
