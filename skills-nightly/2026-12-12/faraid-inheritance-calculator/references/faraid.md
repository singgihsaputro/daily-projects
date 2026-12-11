# Faraid: the rules the script uses

Sources: QS An-Nisa 4:11, 4:12 and 4:176; the hadith "give the fixed shares to their owners, and what remains
goes to the nearest male relative"; the majority view (jumhur, Syafi'i school) for the cases the verses leave
open; Kompilasi Hukum Islam (Inpres No. 1 Tahun 1991) for KHI mode.

## Before dividing

1. Separate the joint marital property: on death, half of the harta bersama belongs to the surviving spouse
   (KHI Pasal 96 ayat 1). Only the deceased's half joins the estate.
2. Pay the funeral costs, then the debts. If they exceed the estate, nothing is inherited and the heirs do
   not pay the rest from their own money.
3. Carry out bequests to non-heirs up to one third of what is left; more needs the agreement of all heirs
   (KHI Pasal 195). A bequest to an heir also needs their agreement.
4. Adopted children are not heirs. KHI Pasal 209 gives them a mandatory bequest (wasiat wajibah) of at most
   one third if they received no bequest; enter the amount as `wasiat`.

## Fixed shares (ashabul furud)

| Heir | Share |
|---|---|
| Husband | 1/2; 1/4 with a child or son's child |
| Wife (one or more, shared) | 1/4; 1/8 with a child or son's child |
| Daughter | 1/2 alone, 2/3 for two or more; residuary 2:1 with a son |
| Son's daughter | as a daughter when there are no daughters; 1/6 with one daughter; excluded by a son or by two daughters unless a son's son makes her residuary |
| Father | 1/6 with a son or son's son; 1/6 plus the residue with only daughters; residuary otherwise |
| Mother | 1/6 with a child or two or more siblings (even siblings who are themselves excluded); 1/3 otherwise; 1/3 of the rest after the spouse when the heirs are spouse, father and mother (gharrawain) |
| Grandfather (father's father) | as the father when there is no father, except gharrawain and the siblings case below |
| Grandmothers | 1/6, shared; the mother excludes both, the father excludes his own mother |
| Full sister | 1/2 alone, 2/3 for two or more; residuary 2:1 with a full brother; residuary with daughters (ma'al ghair) |
| Paternal half-sister | as a full sister when there is none; 1/6 with one full sister; excluded by two full sisters unless a paternal brother joins her |
| Maternal half-siblings | 1/6 alone, 1/3 shared equally for two or more, male and female alike; excluded by any child or son's child, the father and the grandfather |

## Residuaries (asabah), in order

Son, son's son, father, grandfather, full brother (and full sister with him, or with daughters), paternal
brother (and paternal sister), full brother's son, paternal brother's son, full uncle, paternal uncle, full
uncle's son, paternal uncle's son. The first one present takes the residue; everyone below is excluded.
Sons and sons' sons, full and paternal brothers take two shares for each share of the sister with them.

## Excess and remainder

- **'Aul:** when the fixed shares add up to more than the estate, the base is raised so each share shrinks
  in proportion (for example 6 to 7, 24 to 27).
- **Radd:** when there is a remainder and no residuary, it returns to the fixed-share heirs in proportion to
  their shares, except the husband or wife (jumhur). KHI Pasal 193 does not exclude the spouse; the script
  includes them with `radd_pasangan: ya`. When the spouse is the only heir, the remainder goes to the
  dzawil arham, then to the spouse or the Baitul Mal.

## Special cases

- **Musytarakah (himariyah):** husband, mother (or grandmother), two or more maternal siblings and full
  brothers: the full siblings get nothing as residuaries, so in the Syafi'i and Maliki view they share the
  maternal siblings' third equally per head. Hanafi and Hanbali give them nothing.
- **Grandfather with full or paternal siblings (Zaid bin Tsabit):** the grandfather takes the best of
  sharing as a brother (muqasamah), one third of what remains after the fixed shares, or one sixth of the
  whole (the last two only when there are fixed-share heirs; with none, one third of the whole). The
  siblings share what is left. Abu Hanifah: the grandfather excludes siblings like the father.
- **Mu'addah:** with both full and paternal siblings, the paternal ones count against the grandfather, then
  their share goes to the full siblings; a lone full sister takes up to 1/2 (two or more up to 2/3) and any
  excess goes to the paternal siblings.
- **Akdariyah:** husband, mother, grandfather and one sister: 1/2, 1/3, 1/6 and 1/2 on a base of 6 raised to
  9, then the grandfather and the sister pool their 4/9 and split it 2:1, for 9, 6, 8 and 4 of 27.

## KHI and Indonesian court practice

- **Pasal 185 (ahli waris pengganti):** a child who died before the deceased is replaced by their own
  children, who split the parent's share 2:1. Ayat 2: the replacement's share may not exceed the share of an
  heir of the same degree as the one replaced; how this applies is left to the judge, so the script
  reports it instead of reducing the share.
- **Pasal 177 and SEMA No. 2 Tahun 1994:** the father's 1/3 is read as the case where the heirs are the
  father, the mother and the husband without children, which gives the same result as gharrawain.
- **Putusan MA No. 86 K/AG/1994:** a daughter was held to exclude the deceased's siblings, reading "walad"
  in An-Nisa 176 as any child. This is not followed by every court; use `anak_menghijab_saudara: ya` to
  compute it.
- **Pasal 183:** the heirs may agree to a different division after each knows their share.
