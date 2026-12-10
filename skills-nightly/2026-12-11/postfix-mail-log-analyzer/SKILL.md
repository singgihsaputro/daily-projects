---
name: postfix-mail-log-analyzer
description: Explains why email sent through a Postfix server bounces, is deferred or piles up in the queue. Reads mail.log (plain or .gz, syslog, journalctl or docker logs) and optional mailq output, follows each message by queue ID to its final status per recipient, and groups failures by cause and destination - outbound port 25 blocked by the hosting provider, missing PTR or IPv6 trouble, SPF, DKIM and DMARC rejections (including web forms that send as the visitor's Gmail address), block lists such as Spamhaus and Microsoft S3150, Yahoo and Gmail rate limits, unknown users, typo domains, DNS failures in the chroot, relay or smarthost login errors, mail loops and greylisting. Spots a mailbox or web script that is sending spam, SMTP password guessing that later succeeded, and configuration errors (missing Dovecot auth socket, tables not rebuilt with postmap, Spamhaus open-resolver errors), and gives the commands and main.cf settings that fix each one. Use when mail from a VPS or office server is not arriving.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Postfix Mail Log Analyzer

`scripts/postfix_analyzer.py` turns a Postfix log into a short list of reasons why mail is not delivered,
with the fix for each one. It needs Python 3.8+ and nothing else, and makes no network calls.

## What to ask the user for

1. **The mail log** covering the time the problem happened. Depending on the system:

   ```bash
   sudo cp /var/log/mail.log* ~/            # Debian, Ubuntu (also mail.log.1, mail.log.2.gz)
   sudo cp /var/log/maillog* ~/             # RHEL, Alma, Rocky
   journalctl -u postfix --since "2 days ago" -o short-iso > mail.log
   docker logs mailserver > mail.log 2>&1   # containers such as docker-mailserver
   ```

2. **The queue** if mail is stuck: `mailq > mailq.txt` (same as `postqueue -p`).
3. **The domain(s) the server sends for**, if the log mixes several. The script guesses them from logged-in
   users and local senders.

Logs contain email addresses and client IPs. Tell the user to share them only with people they trust.

## Steps

1. Run it:

   ```bash
   python3 scripts/postfix_analyzer.py mail.log mail.log.1 mail.log.2.gz mailq.txt
   python3 scripts/postfix_analyzer.py mail.log --domain toko.example --year 2026 --json
   ```

   Old syslog lines have no year: pass `--year` when the log is from another year. `--top N` lists more
   destinations and addresses per finding. Exit code: 0 = nothing wrong, 1 = delivery or server problems
   found, 2 = input not recognised.
2. Read the **Verdict**, then the table. Findings are sorted by severity and by how many recipients they
   affect. `error` findings are problems on this server or its IP that block most mail; `warning` findings
   are usually about single recipients; `info` is normal behaviour (greylisting, full mailboxes, inbound
   spam that the server rejected).
3. For each finding the report shows the receivers' replies, one log line as evidence and the fix. Fix the
   server-side `error` findings first, in this order: a compromised sender (stop the spam), port 25 or DNS
   (nothing can be delivered), PTR and SPF/DKIM/DMARC (mail is rejected), then block lists (delisting only
   helps after the cause is fixed).
4. After a change, retry the queue with `postqueue -f`, send a test message, and run the script again on
   the new log lines to confirm.

## What to tell the user

- The main reason in one sentence, with the numbers ("12 of 12 messages wait in the queue because the
  hosting provider blocks outgoing port 25").
- The exact commands or main.cf lines from the report, and which ones need the hosting provider or the DNS
  panel (PTR records, SPF, DKIM and port 25 are usually changed there, not on the server).
- When a sender looks compromised: change that password first, then remove its spam from the queue, then
  request delisting.
- Recipients who do not exist or domains with typos, so they can be corrected at the source.

## Limits

- It reads the log only. It does not query DNS, block lists or the receiving servers, so it cannot confirm
  an SPF record or a listing: the report says which lookup to make.
- Causes are recognised from the receivers' reply texts (Gmail, Microsoft, Yahoo, common Postfix and Exim
  answers). Unknown replies are grouped as other 5xx or 4xx failures with their text.
- A message whose earlier lines are in an older rotated file shows less detail; pass all rotated files.
- The compromised-sender check uses volume, domains, failure rate and login IPs. A genuine newsletter sent
  through one mailbox can trigger it.

More detail on Postfix log fields, DSN codes and the main.cf settings used in the fixes is in
`references/postfix.md`.
