#!/usr/bin/env python3
"""Decode, validate and convert QRIS (Indonesian EMVCo merchant-presented QR) payloads.

    python3 qris.py decode  PAYLOAD_OR_FILE [--json]
    python3 qris.py dynamic PAYLOAD_OR_FILE --amount 25000 [--fee 1000 | --fee-percent 0.7] [--json]
    python3 qris.py static  PAYLOAD_OR_FILE [--json]

PAYLOAD_OR_FILE is the text inside the QR code ("000201010211...") or a file that
holds it. `decode` explains every field and checks the CRC and the QRIS rules;
`dynamic` turns a static QRIS into one with a fixed amount (and optional fee);
`static` removes the amount again. Standard library only; nothing is sent anywhere.
Exit code 1 when the payload has errors.
"""
import argparse
import json
import os
import re
import sys

TOP = {
    "00": "Payload Format Indicator",
    "01": "Point of Initiation Method",
    "52": "Merchant Category Code (MCC)",
    "53": "Transaction Currency",
    "54": "Transaction Amount",
    "55": "Tip or Convenience Fee Indicator",
    "56": "Convenience Fee (fixed)",
    "57": "Convenience Fee (percentage)",
    "58": "Country Code",
    "59": "Merchant Name",
    "60": "Merchant City",
    "61": "Postal Code",
    "62": "Additional Data",
    "63": "CRC",
    "64": "Merchant Information, other language",
}
MERCHANT_SUB = {"00": "Globally Unique Identifier", "01": "Merchant PAN", "02": "Merchant ID",
                "03": "Merchant Criteria"}
ADDITIONAL_SUB = {"01": "Bill Number", "02": "Mobile Number", "03": "Store Label", "04": "Loyalty Number",
                  "05": "Reference Label", "06": "Customer Label", "07": "Terminal Label",
                  "08": "Purpose of Transaction", "09": "Additional Consumer Data Request"}
LANGUAGE_SUB = {"00": "Language Preference", "01": "Merchant Name (alternate)", "02": "Merchant City (alternate)"}
CRITERIA = {"UMI": "micro business, Usaha Mikro", "UKE": "small business, Usaha Kecil",
            "UME": "medium business, Usaha Menengah", "UBE": "large business, Usaha Besar"}
QRIS_GUI = "ID.CO.QRIS.WWW"
MAX_LEN = {"59": 25, "60": 15, "61": 10}


class ParseError(ValueError):
    pass


def crc16(data):
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF), as EMVCo QR specifies."""
    crc = 0xFFFF
    for byte in data.encode("utf-8"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return "%04X" % crc


def parse_tlv(text, where="payload"):
    """List of (tag, value). Raises ParseError with the position of the problem."""
    out, i = [], 0
    while i < len(text):
        head = text[i:i + 4]
        if len(head) < 4 or not head.isdigit():
            raise ParseError("%s: expected a 2-digit tag and 2-digit length at position %d, found %r"
                             % (where, i, head))
        tag, length = head[:2], int(head[2:])
        value = text[i + 4:i + 4 + length]
        if len(value) < length:
            raise ParseError("%s: tag %s says %d characters but only %d are left" % (where, tag, length, len(value)))
        out.append((tag, value))
        i += 4 + length
    return out


def encode(fields):
    return "".join("%s%02d%s" % (t, len(v), v) for t, v in fields)


def tag_name(tag):
    if tag in TOP:
        return TOP[tag]
    n = int(tag)
    if 2 <= n <= 25:
        return "Merchant Account (card network)"
    if 26 <= n <= 51:
        return "Merchant Account Information"
    if 80 <= n <= 99:
        return "Unreserved template"
    return "Reserved"


def nested(tag):
    n = int(tag)
    if 26 <= n <= 51 or 80 <= n <= 99:
        return MERCHANT_SUB if n <= 51 else {"00": "Globally Unique Identifier"}
    if tag == "62":
        return ADDITIONAL_SUB
    if tag == "64":
        return LANGUAGE_SUB
    return None


def explain(tag, value):
    if tag == "00":
        return "version 01" if value == "01" else None
    if tag == "01":
        return {"11": "static: the payer types the amount", "12": "dynamic: the amount is in the code"}.get(value)
    if tag == "53":
        return "Indonesian Rupiah" if value == "360" else None
    if tag == "54" and re.match(r"^\d+(\.\d{1,2})?$", value):
        return rupiah(value)
    if tag == "55":
        return {"01": "payer is asked for a tip", "02": "fixed fee in tag 56", "03": "percentage fee in tag 57"}.get(value)
    if tag == "58":
        return "Indonesia" if value == "ID" else None
    return None


def rupiah(value):
    whole, _, cents = value.partition(".")
    return "Rp" + "{:,}".format(int(whole)).replace(",", ".") + ("," + cents if cents else "")


def load_payload(arg):
    text = arg
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            text = f.read()
    return text.strip()


def decode(payload):
    """Returns a report: fields (with nested fields), errors, warnings, facts."""
    report = {"payload": payload, "fields": [], "errors": [], "warnings": [], "summary": {}}
    err, warn = report["errors"], report["warnings"]
    try:
        fields = parse_tlv(payload)
    except ParseError as e:
        err.append(str(e))
        return report
    tags = [t for t, _ in fields]
    values = dict(fields)
    for tag, value in fields:
        entry = {"tag": tag, "name": tag_name(tag), "value": value}
        note = explain(tag, value)
        if note:
            entry["meaning"] = note
        subnames = nested(tag)
        if subnames is not None:
            try:
                entry["fields"] = []
                for st, sv in parse_tlv(value, "tag %s" % tag):
                    sub = {"tag": st, "name": subnames.get(st, "Reserved / payment-system specific"), "value": sv}
                    if st == "03" and 26 <= int(tag) <= 51 and sv in CRITERIA:
                        sub["meaning"] = CRITERIA[sv]
                    entry["fields"].append(sub)
            except ParseError as e:
                err.append(str(e))
        report["fields"].append(entry)

    for t in sorted(set(t for t in tags if tags.count(t) > 1)):
        err.append("tag %s appears %d times" % (t, tags.count(t)))
    if not tags or tags[0] != "00" or values.get("00") != "01":
        err.append('the payload must start with tag 00 = "01" (000201)')
    if tags and tags[-1] != "63":
        err.append("tag 63 (CRC) must be the last field")
    if "63" in values:
        expected = crc16(payload[:-4]) if payload.endswith(values["63"]) and len(values["63"]) == 4 else None
        if len(values["63"]) != 4:
            err.append("tag 63 must be 4 hex characters")
        elif expected != values["63"].upper():
            err.append("CRC is %s but the payload's checksum is %s: the code was edited or mistyped, and payer apps "
                       "will reject it" % (values["63"], expected))
    else:
        err.append("no CRC (tag 63)")

    poi = values.get("01")
    if poi is None:
        warn.append("no tag 01 (static or dynamic); QRIS codes always carry it")
    elif poi not in ("11", "12"):
        err.append('tag 01 must be "11" (static) or "12" (dynamic), not %r' % poi)
    accounts = [f for f in report["fields"] if 2 <= int(f["tag"]) <= 51]
    if not accounts:
        err.append("no merchant account (tags 02-51): the code says who gets paid there")
    guis = [s["value"] for f in accounts for s in f.get("fields", []) if s["tag"] == "00"]
    if accounts and QRIS_GUI not in guis:
        warn.append("no %s merchant account: this is an EMV QR code, but not a QRIS one" % QRIS_GUI)
    for t, n in (("52", 4), ("53", 3)):
        if t not in values:
            err.append("tag %s (%s) is required" % (t, TOP[t]))
        elif not (values[t].isdigit() and len(values[t]) == n):
            err.append("tag %s must be %d digits, not %r" % (t, n, values[t]))
    if values.get("53") not in (None, "360"):
        warn.append("currency %s is not Rupiah (360)" % values["53"])
    for t in ("58", "59", "60"):
        if t not in values:
            err.append("tag %s (%s) is required" % (t, TOP[t]))
    if values.get("58") not in (None, "ID"):
        warn.append("country %r is not ID" % values["58"])
    for t, n in MAX_LEN.items():
        if t in values and len(values[t]) > n:
            err.append("tag %s (%s) is %d characters; the limit is %d" % (t, TOP[t], len(values[t]), n))
    amount = values.get("54")
    if amount is not None:
        if not re.match(r"^\d+(\.\d{1,2})?$", amount) or len(amount) > 13:
            err.append("amount %r must be digits with an optional . and up to 2 decimals, at most 13 characters" % amount)
        elif float(amount) <= 0:
            err.append("amount must be more than 0")
        elif "." in amount:
            warn.append("Rupiah amounts have no decimals; some payer apps reject %r" % amount)
    if poi == "11" and amount is not None:
        warn.append("static code (01=11) with an amount: most apps expect 01=12 when the amount is fixed")
    if poi == "12" and amount is None:
        warn.append("dynamic code (01=12) without an amount (tag 54)")
    tip = values.get("55")
    if tip == "02" and "56" not in values:
        err.append("tag 55 = 02 (fixed fee) needs tag 56")
    if tip == "03" and "57" not in values:
        err.append("tag 55 = 03 (percentage fee) needs tag 57")
    if "56" in values and tip != "02":
        err.append("tag 56 (fixed fee) is only allowed when tag 55 = 02")
    if "57" in values and tip != "03":
        err.append("tag 57 (percentage fee) is only allowed when tag 55 = 03")
    if "57" in values and not re.match(r"^\d{1,3}(\.\d{1,2})?$", values["57"]):
        err.append("tag 57 must be a percentage like 0.7 or 2")
    if any(ord(c) > 126 or ord(c) < 32 for c in payload):
        warn.append("non-ASCII or control characters: lengths count characters, and some apps reject them")

    nmid = next((s["value"] for f in accounts if any(x["value"] == QRIS_GUI for x in f.get("fields", []))
                 for s in f.get("fields", []) if s["tag"] == "02"), None)
    report["summary"] = {
        "type": {"11": "static", "12": "dynamic"}.get(poi, "unknown"),
        "merchant": values.get("59"), "city": values.get("60"), "nmid": nmid,
        "amount": amount, "currency": values.get("53"), "crc_ok": not any(e.startswith("CRC") for e in err),
        "valid": not err,
    }
    return report


def strip_amount(fields):
    return [(t, v) for t, v in fields if t not in ("54", "55", "56", "57", "63")]


def with_crc(fields):
    body = encode(fields) + "6304"
    return body + crc16(body)


def to_dynamic(payload, amount, fee=None, fee_percent=None):
    """Static (or dynamic) QRIS -> dynamic QRIS for `amount` Rupiah, with an optional fee."""
    if not re.match(r"^[1-9]\d{0,12}$", str(amount)):
        raise ValueError("amount must be a whole number of Rupiah between 1 and 13 digits, e.g. 25000")
    fields = strip_amount(parse_tlv(payload))
    fields = [(t, "12" if t == "01" else v) for t, v in fields]
    extra = [("54", str(amount))]
    if fee is not None and fee_percent is not None:
        raise ValueError("use either a fixed fee or a percentage, not both")
    if fee is not None:
        if not re.match(r"^[1-9]\d{0,12}$", str(fee)):
            raise ValueError("fee must be a whole number of Rupiah")
        extra += [("55", "02"), ("56", str(fee))]
    if fee_percent is not None:
        if not re.match(r"^\d{1,3}(\.\d{1,2})?$", str(fee_percent)) or not 0 < float(fee_percent) <= 100:
            raise ValueError("fee percentage must be like 0.7 or 2 (more than 0, at most 100)")
        extra += [("55", "03"), ("57", str(fee_percent))]
    anchor = next((i + 1 for i, (t, _) in enumerate(fields) if t == "53"),
                  next((i for i, (t, _) in enumerate(fields) if t == "58"), len(fields)))
    return with_crc(fields[:anchor] + extra + fields[anchor:])


def to_static(payload):
    fields = [(t, "11" if t == "01" else v) for t, v in strip_amount(parse_tlv(payload))]
    return with_crc(fields)


def to_markdown(r, title="QRIS payload"):
    out = ["# " + title, ""]
    s = r.get("summary") or {}
    if s:
        out.append("**%s** · %s%s · %s · %s" % (
            "Valid" if s["valid"] else "Invalid", s["type"], " (%s)" % rupiah(s["amount"])
            if s.get("amount") and re.match(r"^\d+(\.\d{1,2})?$", s["amount"]) else "",
            s.get("merchant") or "?", s.get("city") or "?"))
        if s.get("nmid"):
            out.append("NMID: `%s`" % s["nmid"])
        out.append("")
    if r.get("converted"):
        out += ["New payload:", "", "```", r["converted"], "```", ""]
    if r["fields"]:
        out += ["| Tag | Field | Value |", "|---|---|---|"]
        for f in r["fields"]:
            meaning = " (%s)" % f["meaning"] if f.get("meaning") else ""
            value = "" if f.get("fields") else "`%s`%s" % (f["value"], meaning)
            out.append("| %s | %s | %s |" % (f["tag"], f["name"], value))
            for sub in f.get("fields", []):
                m = " (%s)" % sub["meaning"] if sub.get("meaning") else ""
                out.append("| %s.%s | ↳ %s | `%s`%s |" % (f["tag"], sub["tag"], sub["name"], sub["value"], m))
        out.append("")
    if r["errors"]:
        out += ["## Errors", ""] + ["- %s" % e for e in r["errors"]] + [""]
    if r["warnings"]:
        out += ["## Warnings", ""] + ["- %s" % w for w in r["warnings"]] + [""]
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Decode, validate and convert QRIS payloads.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_text in (("decode", "explain and validate a payload"),
                            ("dynamic", "set a fixed amount (static -> dynamic)"),
                            ("static", "remove the amount (dynamic -> static)")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("payload", help="the QR text (000201...) or a file containing it")
        p.add_argument("--json", action="store_true", help="print JSON")
        if name == "dynamic":
            p.add_argument("--amount", required=True, help="whole Rupiah, e.g. 25000")
            p.add_argument("--fee", help="fixed convenience fee in Rupiah (tag 55=02, 56)")
            p.add_argument("--fee-percent", help="percentage convenience fee, e.g. 0.7 (tag 55=03, 57)")
    args = ap.parse_args(argv)
    payload = load_payload(args.payload)
    title = "QRIS payload"
    try:
        if args.cmd == "dynamic":
            before = decode(payload)
            if before["errors"]:
                before["errors"].insert(0, "fix the original payload first; it is not valid")
                report = before
            else:
                converted = to_dynamic(payload, args.amount, args.fee, args.fee_percent)
                report = decode(converted)
                report["converted"] = converted
                title = "Dynamic QRIS"
        elif args.cmd == "static":
            converted = to_static(payload)
            report = decode(converted)
            report["converted"] = converted
            title = "Static QRIS"
        else:
            report = decode(payload)
    except (ValueError, ParseError) as e:
        report = {"payload": payload, "fields": [], "errors": [str(e)], "warnings": [], "summary": {}}
    sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n" if args.json
                     else to_markdown(report, title))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
