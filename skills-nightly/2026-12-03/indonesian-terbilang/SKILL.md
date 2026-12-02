---
name: indonesian-terbilang
description: Writes amounts in Indonesian words (terbilang) for invoices, kwitansi, Faktur, cheques and contracts ("satu juta dua ratus lima puluh ribu rupiah"), in KBBI spelling with title case, "# ... #" wrapping, sen, and English for bilingual invoices. Reads written amounts back into numbers, and checks a CSV or spreadsheet export for kwitansi whose terbilang doesn't match the figure. Parses Indonesian amount formats (Rp1.250.000,00, 15.750.000,-). Use when the user needs terbilang, "angka ke huruf", amount in words, or wants receipts and invoices checked or generated.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Indonesian Terbilang

Kwitansi, invoices and cheques in Indonesia carry the amount twice: in figures and
in words (*terbilang*). Getting the words wrong ("dua juta seratus lima ribu" for
2.115.000) makes the document disputable. This skill writes the words, reads them
back, and checks whole exports for mismatches.

## Steps

Pick the task. Every command uses Python 3.8+ and the standard library only, and
writes only the file you name with `--out`.

1. **One amount → words:**

   ```bash
   python3 scripts/terbilang.py words 1250000
   # satu juta dua ratus lima puluh ribu rupiah
   python3 scripts/terbilang.py words "Rp1.250.000" --style title --wrap "#"
   # # Satu Juta Dua Ratus Lima Puluh Ribu Rupiah #
   python3 scripts/terbilang.py words 1250000 --lang en      # bilingual invoices
   ```

   `--style lower|sentence|title|upper`, `--wrap "#"`, `--currency ""` (no word, or
   another one such as "dolar AS"), `--cents digits` for "koma" decimals.

2. **Words → amount** (to verify a document someone else wrote):

   ```bash
   python3 scripts/terbilang.py number "Dua Juta Seratus Lima Ribu Rupiah"   # 2105000
   ```

3. **Check a whole export** (CSV from Excel, Google Sheets, an accounting app):

   ```bash
   python3 scripts/terbilang.py check kwitansi.csv --amount total --words terbilang
   ```

   It detects `;` or `,` delimiters, reads Indonesian amounts, and lists each row
   whose words don't match the figure, with the correct words. Exit code 1 when any
   row is wrong or unreadable.

4. **Fill a column** for a batch of documents:

   ```bash
   python3 scripts/terbilang.py fill invoices.csv --amount total --out invoices_terbilang.csv --style title
   ```

   Never overwrite the user's file: write a new one and tell them where it is.

5. If they want the function inside their own app (Excel formula, Laravel, Node,
   Kotlin), port `words_id` from the script: it's short, and
   `references/rules.md` lists the rules and the test cases to copy.

## Output

The words in the style the user asked for, ready to paste; for a check, the wrong
rows with line numbers and the correct words.

## Limits

- Amounts up to 999 kuadriliun. Decimals become sen (2 digits) or "koma" digits.
- Reading words accepts common variants (milyar, trilyun, empatbelas) and English;
  real typos ("rupia") are reported as unreadable rather than guessed.
- A lone separator is read the Indonesian way by default (1.250 = 1250; 12,5 = 12.5);
  pass `--locale en` for English-format numbers.
