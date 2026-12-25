---
name: excel-csv-damage-checker
description: Finds what Excel silently broke in a CSV and restores what can be proven. Catches leading zeros lost from phone numbers, postcodes, barcodes, routing numbers and IDs, long numbers saved as 8.99E+12, the 16th digit and later replaced by 0 (NIK, card and order numbers), sizes, codes and gene names turned into dates (1-2 to 2-Jan), codes such as 12E5 read as numbers, broken accents, characters lost as ?, ##### and #NAME? cells, .0 added by pandas, and files cut at the row limit. Compares the file with an untouched export or the .xlsx workbook, puts back only the values Excel changed and keeps real edits. Use when a CSV was opened or saved in Excel and an import now fails or rejects IDs, when barcodes, SKUs, phone numbers or zip codes look wrong or show E+, or before importing a CSV somebody edited in Excel.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Excel CSV Damage Checker

Opening a CSV in Excel and saving it changes data without asking: `00417` becomes
`417`, `8991002101234` becomes `8.991E+12`, size `1-2` becomes `2-Jan`. Nobody
notices until an import fails or two customers share one ID. This skill lists every
changed value with its row, says which ones can be restored, and restores them
into a new file.

## What you need

1. **The damaged file**: `.csv`, `.tsv` or `.xlsx`. Separator and encoding are detected.
2. **Best: something to compare with.** Ask the user for one of these before giving up on
   lost digits:
   - the export as it was before Excel (download it again, or look in email attachments,
     the browser's downloads folder, a backup);
   - the `.xlsx` workbook, if they kept one. It still holds the first 15 digits of numbers
     that the CSV shows as `8.991E+12`.

Work on the file itself. Do not open it in Excel first, and do not retype values from a
screenshot.

## Steps

1. Check the file (Python 3.8+, standard library only, offline):

   ```bash
   python3 scripts/excel_csv_damage.py orders.csv
   ```

   Exit code 0 = no damage, 1 = damage found, 2 = file not readable. Rows are numbered as
   in Excel, with the header as row 1.

2. If there is an original, compare with it:

   ```bash
   python3 scripts/excel_csv_damage.py orders.csv --original export.csv --fix orders-fixed.csv
   ```

   Rows are matched on an ID column, even when the IDs themselves were damaged, so
   sorting, deleting or adding rows is fine. Check the "Rows matched on" line: if the column
   is not the row's identifier, name the right one with `--key "SKU"`. Every difference is
   either Excel damage (restored) or a real edit (kept). Read the list of real edits to the
   user when it is short; ask about any that look accidental.

3. Without an original, restore what the file itself proves:

   ```bash
   python3 scripts/excel_csv_damage.py orders.csv --fix orders-fixed.csv
   ```

   This restores leading zeros, broken accents, `.0` endings and complete numbers in
   scientific notation. It never writes a guess.

4. Give the script what it cannot know, if the report missed something:

   | Option | When |
   |---|---|
   | `--country US` | phone numbers and postcodes. Postcodes: US, DE, FR, IT, ES, MY, AU. Phones: ID, GB, AU, FR, DE, NL, MY |
   | `--width "Store Code=5"` | a code with a fixed number of digits; repeat per column |
   | `--sheet "Products"` | a workbook sheet other than the first |
   | `--delimiter ";"` | the separator was guessed wrong |
   | `--mask` | hides the middle of long numbers in the report |
   | `--examples 20` | more rows per finding |
   | `--json` | every affected row, for further processing |

5. Read the certainty before acting:
   - **certain**: a check digit, a pattern only Excel makes, or lost digits.
   - **likely**: fits the column's name, length or its other rows. Show the user two or three
     examples and confirm, above all for leading zeros.
   - **possible**: listed under "Worth checking", never fixed, and does not fail the check.

6. For what cannot be restored, follow [references/recovery.md](references/recovery.md):
   where the lost digits may still be, and how to ask for them.

7. Verify: run step 1 again on the fixed file. Then tell the user how to open and save the
   file without breaking it again (same reference). The fixed file is a CSV, so
   double-clicking it in Excel starts the damage over.

## What to tell the user

- One sentence first: how many values are damaged, in which columns, and how many are back.
- A short table per column: row, value in the file, restored value.
- What is still lost, and the one thing that would recover it.
- A warning when IDs collapsed ("10 rows now share 2 values"): the file must not be imported,
  matched or deduplicated on that column.
- The name of the new file. The input is never changed.

## Do not

- Do not invent digits. `8.991E+12` and a number ending in `0000` after the 15th digit cannot
  be completed by reasoning, only from a source.
- Do not turn `2-Jan` back into `1-2` without the original or the user's word: it may have
  been `2-1` or `1/2`.
- Do not pad a column with zeros only because some values are shorter. IDs that count up
  (1 to 1000) are fine as they are.

## Limits

- Without an original, damage that leaves no trace is missed: `1.10` saved as `1.1`, a date
  rewritten from day-month to month-day, or a column in which every value lost its zeros and
  whose name says nothing (use `--width`).
- Column names are recognised in English and Indonesian. Month names too; Excel in another
  language writes others.
- Restored values come from the original as it is. If the original is damaged as well, the
  report says so and leaves those columns alone.
- Rows whose damaged ID cannot be tied to one original row (same collapsed ID, no other
  column that tells them apart) are listed, not restored.
- Compares one sheet with one file. Old `.xls` files must be saved as `.xlsx` first.
- The whole file is read into memory; a million rows needs a few GB.
