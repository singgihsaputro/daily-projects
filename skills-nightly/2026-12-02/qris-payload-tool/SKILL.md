---
name: qris-payload-tool
description: Decodes, validates and converts QRIS payloads, the text inside Indonesian payment QR codes (EMVCo merchant-presented QR, "000201010211..."). Explains every field (merchant name, NMID, acquirer, MCC, amount, fees), checks the CRC-16 and the QRIS rules, finds why a code is rejected ("QR tidak valid", edited name, wrong length, fee tags), and turns a static QRIS into a dynamic one with a fixed amount (QRIS dinamis) or back, recomputing the CRC. Use when the user shares a QRIS string or wants to generate payment QR codes with an amount in their app, website, POS or invoice.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# QRIS Payload Tool

A QRIS code is a string of tag-length-value fields that ends in a CRC-16 checksum.
Change one character (a merchant name, an amount) without recomputing the CRC and
every payer app rejects the code. This skill reads the string, explains it, says
what is wrong, and builds the amount-filled version a shop needs for its POS,
invoices or website.

## What you need

The QRIS **text**, not the image. Ways to get it:

- From the user's code or database, if their app stores the merchant's QRIS string.
- From the image: any QR scanner app that shows the raw text, or
  `zbarimg --raw qris.png` if zbar is installed. Don't guess the text from a photo.

Work only with the user's own merchant QRIS (or a test one): the code decides
who gets paid.

## Steps

1. Decode and validate (Python 3.8+, standard library only, nothing is sent anywhere):

   ```bash
   python3 scripts/qris.py decode "00020101021126..."     # or a file holding the text
   ```

   The report lists every field with its meaning, then **Errors** (the code will be
   rejected) and **Warnings**. Exit code 1 means errors.

2. Explain the errors in plain words and fix them. The usual ones:
   - `CRC is X but the payload's checksum is Y`: the text was edited or mistyped.
     Get the original string again, or recompute the CRC only if the edit was
     intended (step 3 does that).
   - A field longer than its limit (merchant name 25, city 15, postal code 10).
   - `tag 55 = 02 needs tag 56` and similar: fee tags that don't go together.
   - `not a QRIS one`: an EMV QR from another network, with no `ID.CO.QRIS.WWW` account.

3. Make a dynamic QRIS for one amount (whole Rupiah), optionally with a fee:

   ```bash
   python3 scripts/qris.py dynamic static.txt --amount 25000
   python3 scripts/qris.py dynamic static.txt --amount 25000 --fee 1000          # fixed fee
   python3 scripts/qris.py dynamic static.txt --amount 25000 --fee-percent 0.7   # percentage fee
   python3 scripts/qris.py static dynamic.txt                                    # back to static
   ```

   It sets tag 01 to `12`, places the amount after the currency, drops any old
   amount or fee, recomputes the CRC and validates the result. Everything else
   (merchant, NMID, acquirer) stays byte for byte the same.

4. If the user wants this in their code, port the same steps to their language:
   parse TLV, change the fields, re-encode, append `6304` and the CRC-16/CCITT-FALSE
   of everything before it. `references/qris-format.md` has the field list and a
   CRC function in Kotlin and JavaScript. Render the new string with any QR library.

## Output

The verdict (valid or not, static or dynamic, merchant, amount), the errors with the
fix for each, and the new payload when one was asked for, in a code block. Mention
that a converted code should be test-paid with a small amount before it goes on a
printed sign or invoice.

## Limits

- A converted dynamic code pays the same merchant, but it is not the acquirer's
  own per-transaction QRIS: it has no expiry or transaction reference, and the
  merchant still confirms the payment in their QRIS merchant app. For automatic
  payment confirmation, use the acquirer's or payment gateway's API.
- Reads the text inside the QR code; it doesn't scan images.
- Checks the EMVCo/QRIS format, not whether the merchant account is active.
