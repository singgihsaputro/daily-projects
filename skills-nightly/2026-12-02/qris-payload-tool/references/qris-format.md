# QRIS format reference

QRIS follows the EMVCo QR Code Specification for Payment Systems, merchant-presented
mode. Each field is `TT LL VALUE`: a 2-digit tag, a 2-digit length (characters),
then the value. Templates (26–51, 62, 64) hold more TLV fields inside.

## Top-level tags

| Tag | Field | Notes |
|---|---|---|
| 00 | Payload Format Indicator | Always first, always `01` |
| 01 | Point of Initiation | `11` static (payer types the amount), `12` dynamic (amount in the code) |
| 26–45 | Merchant Account Information | The acquirer's account: `00` GUI such as `ID.CO.<ACQUIRER>.WWW`, `01` merchant PAN, `02` merchant ID, `03` criteria |
| 51 | National QRIS account | `00` = `ID.CO.QRIS.WWW`, `02` = NMID (national merchant ID, starts with `ID`), `03` = criteria |
| 52 | Merchant Category Code | 4 digits, e.g. 5411 grocery, 5812 restaurants |
| 53 | Currency | `360` = Rupiah |
| 54 | Amount | Digits, optional `.` and up to 2 decimals, max 13 characters. Rupiah: whole numbers |
| 55 | Tip / fee indicator | `01` ask payer for a tip, `02` fixed fee (needs 56), `03` percentage fee (needs 57) |
| 56 | Fixed fee | Rupiah |
| 57 | Percentage fee | e.g. `0.7` |
| 58 | Country | `ID` |
| 59 | Merchant Name | Max 25 characters |
| 60 | Merchant City | Max 15 characters |
| 61 | Postal Code | Max 10 characters |
| 62 | Additional Data | `01` bill number, `05` reference label, `07` terminal label, ... |
| 63 | CRC | Always last: `6304` + 4 uppercase hex digits |

Merchant criteria codes: `UMI` micro, `UKE` small, `UME` medium, `UBE` large.

## The CRC

CRC-16/CCITT-FALSE (polynomial 0x1021, initial value 0xFFFF, no reflection, no final
XOR) over the whole payload **including** the characters `6304`, written as 4
uppercase hex digits. Check value: CRC of `123456789` is `29B1`.

Kotlin:

```kotlin
fun crc16(data: String): String {
    var crc = 0xFFFF
    for (b in data.toByteArray(Charsets.UTF_8)) {
        crc = crc xor ((b.toInt() and 0xFF) shl 8)
        repeat(8) { crc = if (crc and 0x8000 != 0) (crc shl 1) xor 0x1021 else crc shl 1 }
        crc = crc and 0xFFFF
    }
    return "%04X".format(crc)
}
```

JavaScript:

```js
function crc16(data) {
  let crc = 0xffff;
  for (const b of new TextEncoder().encode(data)) {
    crc ^= b << 8;
    for (let i = 0; i < 8; i++) crc = (crc & 0x8000 ? (crc << 1) ^ 0x1021 : crc << 1) & 0xffff;
  }
  return crc.toString(16).toUpperCase().padStart(4, "0");
}
```

## Static to dynamic, by hand

1. Parse the fields; drop `63` and any `54`–`57`.
2. Set `01` to `12`.
3. Insert `54` with the amount right after `53` (and `55`/`56` or `55`/`57` for a fee).
4. Re-encode every field as `TT` + 2-digit length + value.
5. Append `6304`, then the CRC of the whole string so far.

Lengths count characters; keep values ASCII so they match bytes.
