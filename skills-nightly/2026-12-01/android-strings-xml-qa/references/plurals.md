# Plural quantities by language

Android picks the `<item quantity="…">` from the CLDR plural rules of the device
language. If the needed quantity is missing it falls back to `other`, which reads
wrong. `strings_qa.py` requires the quantities below.

| Languages | Required | Examples |
|---|---|---|
| Indonesian (`in`/`id`), Malay, Japanese, Korean, Chinese, Thai, Vietnamese, Burmese, Khmer, Lao, Javanese | `other` | 1 barang, 5 barang |
| English, German, Dutch, Nordic, Italian, Spanish, Portuguese, Catalan, French, Greek, Hungarian, Turkish, Hindi, Bengali, Persian, Tamil, Telugu, Swahili, ... | `one`, `other` | 1 item / 2 items |
| Russian, Ukrainian, Belarusian, Polish, Lithuanian, Czech, Slovak | `one`, `few`, `many`, `other` | ru: 1, 21 товар · 2–4, 22 товара · 5–20 товаров · 1.5 товара |
| Croatian, Serbian, Bosnian, Romanian | `one`, `few`, `other` | |
| Slovenian | `one`, `two`, `few`, `other` | |
| Latvian | `zero`, `one`, `other` | |
| Hebrew | `one`, `two`, `other` | |
| Irish, Maltese | `one`, `two`, `few`, `many`, `other` | |
| Arabic, Welsh | `zero`, `one`, `two`, `few`, `many`, `other` | |

Notes:

- French, Spanish, Italian, Portuguese and Catalan also have `many` (for large
  round numbers: "1 000 000 d'articles"). It's accepted, not required.
- `quantity="zero"` is only used in languages that have it (Latvian, Arabic,
  Welsh). In English or Indonesian, 0 uses `other`. For a "no items" message, use a
  separate string and choose it in code.
- In Russian, Ukrainian, Croatian, Serbian, Lithuanian, Latvian and others, `one`
  also matches 21, 31, 101 …; in French, Portuguese and Hindi it matches 0. Keep the
  number (`%d`) in their `one` text.
- `values-in` is Android's folder for Indonesian (old code `in`); `values-b+id` also
  works on API 24+.
