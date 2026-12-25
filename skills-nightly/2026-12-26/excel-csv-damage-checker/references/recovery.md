# Getting values back, and keeping them

## Where the lost data may still be

| Damage | Still in the .xlsx workbook? | Still in the CSV? | Otherwise |
|---|---|---|---|
| Leading zeros lost | No, unless the column was Text or has a 00000 format | Yes, when the length or a check digit is known | Source export |
| `8.991E+12`, number of 12 to 15 digits | Yes, all digits | No | Source export |
| `5.79012E+17`, number of 16 digits or more | Only the first 15 digits | No | Source export |
| Digits after the 15th are 0 | No | No | Source export |
| `2-Jan` instead of `1-2` | No, it stores a date | No | Source export, or the user knows |
| `1.20E+06` instead of `12E5` | No, it stores 1200000 | Only a guess | Source export |
| `Ã©` instead of `é` | Same damage | Yes | Not needed |
| `?` instead of a letter | Yes, if the workbook was saved before the CSV | No | Source export |
| `#####` | Yes: widen the column | No | Not needed |
| Rows after 1,048,576 | No | No | Source export |

"Source export" means the system that made the CSV: the shop, marketplace, bank, HR or
accounting software. Export only the affected period or IDs again.

Other places to look: the email the file came in, the browser's downloads folder, OneDrive
or Google Drive version history, the import history of the target system.

A second system can also give the digits back when another column identifies the row. An
order number, for example, can be looked up by customer, date and amount. Build a small
CSV with that column and the true IDs and pass it as `--original` with `--key`. The key
must be unique for each row, and the column names must be the same in both files.

## Message to ask for a new export

> The file {name} was changed by Excel when it was saved: in the column {column}, {count}
> values lost digits (for example row {row} shows {value}). Please export it again and send
> the file straight from {system}, without opening it in Excel first.

## Opening a CSV in Excel without damage

1. Start with an empty workbook, not by double-clicking the file.
2. **Data > From Text/CSV**, choose the file, set File Origin to **65001: Unicode (UTF-8)**.
3. Click **Transform Data**. Select the ID, phone, code and size columns, then
   **Data Type > Text > Replace current**.
4. **Close & Load**.

Microsoft 365 also has switches under **File > Options > Data > Automatic Data Conversion**:
turn off removing leading zeros, keeping 15 digits of long numbers, digits around the
letter E, and letters with numbers to dates. The last one covers `MARCH1`, not `1-2`, so
size and range columns still need step 3.

Google Sheets: **File > Import**, and clear "Convert text to numbers, dates, and formulas".
LibreOffice: in the import window, click each column header and set the type to Text.

## Saving without damage

- Save as **CSV UTF-8 (Comma delimited)**, not "CSV (Comma delimited)", which replaces
  characters it does not know with `?`.
- A Text column is saved as it looks. Make columns wide enough that no `#####` shows.
- Better, keep the `.xlsx` as the working file and only export to CSV at the end.

## If you write the software that exports the file

- Offer `.xlsx` with ID columns written as text cells: Excel then leaves them alone.
- In pandas, read with `dtype=str` and `keep_default_na=False`; otherwise zeros are lost and
  a column with empty cells turns into decimals (`6281234567890.0`).
- Give IDs a letter prefix (`INV-000417`), so no spreadsheet reads them as numbers.
