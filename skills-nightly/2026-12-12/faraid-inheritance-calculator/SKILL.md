---
name: faraid-inheritance-calculator
description: Calculates Islamic inheritance (faraid) shares in exact fractions and Rupiah, as taught by the majority of scholars (Syafi'i school) or under Indonesia's Kompilasi Hukum Islam (KHI). Works out the estate first (half of the joint marital property goes to the surviving spouse, then funeral costs, debts and bequests capped at one third), then the fixed shares, residuaries in order, who is excluded and by whom, 'aul and radd, and the special cases - gharrawain, musytarakah, the grandfather with siblings (Zaid, with mu'addah) and akdariyah. In KHI mode, grandchildren replace a child who died first (ahli waris pengganti, Pasal 185). Flags bequests above one third, debts larger than the estate, a remainder nobody can take, adopted children and the points where courts differ. Use when someone asks how to divide an inheritance (pembagian warisan, faraid, waris Islam) among a spouse, children, parents or siblings.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Faraid Inheritance Calculator

`scripts/faraid.py` divides an estate under Islamic inheritance law and writes the result in Indonesian: who
inherits, the fraction, the shares (saham) of the corrected base, the percentage and the Rupiah amount, plus
who gets nothing and why. It needs Python 3.8+ and nothing else, and makes no network calls.

## What to ask the user for

1. **The heirs alive when the deceased died**, by relationship, with names or a count. Leave out anyone who
   is not Muslim or who killed the deceased: they do not inherit. A child born outside marriage inherits only
   from the mother.
2. **Children who died before the deceased**, with their own children: they matter for KHI.
3. **The estate:** the deceased's own property, the joint marital property (harta bersama / gono-gini), the
   funeral costs, debts, and any bequest (wasiat) with whether all heirs agreed to it.
4. **Which rule to use:** `faraid` (default, the majority view, Syafi'i school) or `khi` (what Indonesia's
   religious courts apply).

Write a case file, one `key: value` per line (`#` starts a comment):

```
pewaris: Bapak Sutrisno (laki-laki)
hukum: faraid
harta: 1.250.000.000
harta_bersama: 900 juta
biaya_jenazah: 12.500.000
utang: 85 juta
wasiat: 50 juta
istri: Sri
anak_laki: Agus, Dimas
anak_perempuan: Ratna
ibu: 1
anak_wafat: Arif (L) -> Raka (L), Salsa (P)
```

Heir keys: `suami`, `istri`, `anak_laki`, `anak_perempuan`, `cucu_laki`, `cucu_perempuan` (children of a
son), `ayah`, `ibu`, `kakek` (father's father), `nenek_ibu`, `nenek_ayah`, `saudara_laki_kandung`,
`saudara_perempuan_kandung`, `saudara_laki_seayah`, `saudara_perempuan_seayah`, `saudara_laki_seibu`,
`saudara_perempuan_seibu`, `keponakan_laki_kandung`, `keponakan_laki_seayah`, `paman_kandung`, `paman_seayah`,
`sepupu_laki_kandung`, `sepupu_laki_seayah`. Others: `anak_wafat` (several separated by `;`), `anak_angkat`,
`wasiat_disetujui`, `radd_pasangan`, `anak_menghijab_saudara`.

## Steps

1. Run it:

   ```bash
   python3 scripts/faraid.py kasus.txt
   python3 scripts/faraid.py kasus.txt --hukum khi
   python3 scripts/faraid.py --istri 1 --anak-laki 2 --anak-perempuan 1 --ibu 1 --harta "1,2 miliar" --json
   ```

   Exit code: 0 = done, nothing to check; 1 = done, with warnings; 2 = input not usable (the message says
   what to fix).
2. Read **Harta yang dibagi**: half of the joint property belongs to the surviving spouse and is not
   inherited; costs, debts and the bequest come off before anything is divided.
3. Read **Bagian ahli waris** and **Tidak mendapat bagian**. Every heir has the basis of the share (fixed
   share, residuary, 'aul, radd, special case), and every excluded relative has the heir who excludes them.
4. Go through **Catatan**. Warnings need action: a bequest above one third without the heirs' agreement, debts
   above the estate, a remainder nobody can take. Info notes mark where schools or courts differ.
5. When the family follows KHI or the case may go to a Pengadilan Agama, run it again with `--hukum khi` and
   show both if they differ. Rerun with `--anak-menghijab-saudara` or `--radd-pasangan` when the notes say a
   court may follow that view.

## What to tell the user

- Each heir's fraction and Rupiah amount, and the total, which always equals the estate.
- Who gets nothing and why, in plain words (for example "saudara terhalang oleh anak laki-laki").
- The rule used and the points of difference from the notes. Say that the family may also agree to divide
  differently after each heir knows their share (tasaluh, KHI Pasal 183), and that a court ruling or a
  Penetapan Ahli Waris settles disputes.

## Limits

- Not a fatwa or legal advice; complex family situations need a scholar, a notary or the Pengadilan Agama.
- Distant relatives (dzawil arham: children of daughters, children of sisters, aunts, maternal grandfather)
  are not calculated; the report says when a remainder would go to them.
- Grandchildren are one generation; great-grandchildren, the freed-slave patron and a missing person or an
  unborn child are not handled.
- KHI replacement covers children of a child who died first, not other replacements; the Pasal 185(2) cap is
  reported, not applied.
- The grandfather with siblings follows Zaid bin Tsabit; Abu Hanifah's view (the grandfather excludes
  siblings) is mentioned, not computed.
- Harta bersama is one pool; with several wives it must be split per marriage first.

The rules, with their sources, are in `references/faraid.md`.
